"""Offline local slide OCR using Windows WinRT OcrEngine (zero extra dependencies)
with optional rapidocr-onnxruntime acceleration when installed."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

OCR_ENGINE_VERSION = "winrt-ocr-v1"

_PS_OCR_WORKER = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
[void][Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($op, $resultType) {
    $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

$engine = $null
foreach ($tag in @('zh-Hans-CN', 'zh-CN', 'zh-Hant-TW', 'en-US')) {
    try {
        $lang = [Windows.Globalization.Language]::new($tag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($null -ne $engine) { break }
        }
    } catch {}
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    [Console]::Out.WriteLine('{"ready":false,"error":"no_ocr_language"}')
    [Console]::Out.Flush()
    exit 0
}
[Console]::Out.WriteLine(('{"ready":true,"lang":"' + $engine.RecognizerLanguage.LanguageTag + '"}'))
[Console]::Out.Flush()

while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line -eq 'QUIT') { break }
    try {
        $req = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) | ConvertFrom-Json
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($req.path)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            try {
                $ocrResult = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                $lines = @()
                foreach ($l in $ocrResult.Lines) {
                    $t = $l.Text.Trim()
                    if ($t.Length -gt 0) { $lines += $t }
                }
                $joined = ($lines -join "`n")
                $outJson = @{ ok = $true; text = $joined } | ConvertTo-Json -Compress
                $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($outJson))
                [Console]::Out.WriteLine($b64)
                [Console]::Out.Flush()
            } finally {
                $bitmap.Dispose()
            }
        } finally {
            $stream.Dispose()
        }
    } catch {
        $errJson = @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($errJson))
        [Console]::Out.WriteLine($b64)
        [Console]::Out.Flush()
    }
}
"""


class SlideOcrEngine:
    """Reusable local slide OCR engine with lazy startup and clean fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rapid = None
        self._rapid_checked = False
        self._proc: Optional[subprocess.Popen] = None
        self._ready = False
        self._available: Optional[bool] = None
        self._backend_name = "unavailable"
        self._language = ""

    def _try_rapidocr(self) -> bool:
        if self._rapid_checked:
            return self._rapid is not None
        self._rapid_checked = True
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore
            self._rapid = RapidOCR()
            self._available = True
            self._backend_name = "rapidocr-onnxruntime"
            self._language = "zh+en"
            return True
        except Exception:
            self._rapid = None
            return False

    def _ensure_winrt_worker(self) -> bool:
        if sys.platform != "win32":
            self._available = False
            return False
        if self._proc is not None and self._proc.poll() is None and self._ready:
            return True
        self._stop_worker()
        try:
            exe = os.path.join(
                os.environ.get("SystemRoot", r"C:\Windows"),
                "System32",
                "WindowsPowerShell",
                "v1.0",
                "powershell.exe",
            )
            if not Path(exe).is_file():
                self._available = False
                return False
            self._proc = subprocess.Popen(
                [exe, "-NoProfile", "-NonInteractive", "-Command", _PS_OCR_WORKER],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            assert self._proc.stdout is not None
            banner = self._proc.stdout.readline().strip()
            if not banner:
                self._stop_worker()
                self._available = False
                return False
            info = json.loads(banner)
            if not info.get("ready"):
                self._stop_worker()
                self._available = False
                return False
            self._ready = True
            self._available = True
            self._backend_name = "windows-winrt-ocr"
            self._language = str(info.get("lang") or "")
            return True
        except Exception:
            self._stop_worker()
            self._available = False
            return False

    def _stop_worker(self) -> None:
        proc, self._proc, self._ready = self._proc, None, False
        if proc is None:
            return
        try:
            if proc.stdin and proc.poll() is None:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
        for pipe in (proc.stdin, proc.stdout):
            if pipe:
                try:
                    pipe.close()
                except Exception:
                    pass

    @property
    def engine_version(self) -> str:
        with self._lock:
            if self._available is None:
                if not self._try_rapidocr():
                    self._ensure_winrt_worker()
            return f"{self._backend_name}:{self._language or 'none'}"

    def status(self) -> dict:
        with self._lock:
            if self._available is None:
                if not self._try_rapidocr():
                    self._ensure_winrt_worker()
            return {
                "available": bool(self._available),
                "backend": self._backend_name,
                "language": self._language,
            }

    def recognize_file(self, image_path: Path) -> str:
        """Run offline OCR on a single local image file. Returns cleaned text or ''."""
        path = Path(image_path).resolve()
        if not path.is_file():
            return ""
        with self._lock:
            if self._try_rapidocr() and self._rapid is not None:
                try:
                    result, _ = self._rapid(str(path))
                    if not result:
                        return ""
                    lines = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
                    return "\n".join(lines)
                except Exception:
                    return ""
            if not self._ensure_winrt_worker():
                return ""
            try:
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                req = json.dumps({"path": str(path)}, ensure_ascii=False).encode("utf-8")
                self._proc.stdin.write(base64.b64encode(req).decode("ascii") + "\n")
                self._proc.stdin.flush()
                raw = self._proc.stdout.readline().strip()
                if not raw:
                    self._stop_worker()
                    return ""
                payload = json.loads(base64.b64decode(raw).decode("utf-8"))
                if payload.get("ok"):
                    return str(payload.get("text") or "").strip()
                return ""
            except Exception:
                self._stop_worker()
                return ""

    def close(self) -> None:
        with self._lock:
            self._stop_worker()


_SHARED_OCR_LOCK = threading.Lock()
_SHARED_OCR: Optional[SlideOcrEngine] = None


def shared_ocr() -> SlideOcrEngine:
    global _SHARED_OCR
    with _SHARED_OCR_LOCK:
        if _SHARED_OCR is None:
            _SHARED_OCR = SlideOcrEngine()
        return _SHARED_OCR


def close_shared_ocr() -> None:
    global _SHARED_OCR
    with _SHARED_OCR_LOCK:
        if _SHARED_OCR is not None:
            _SHARED_OCR.close()
            _SHARED_OCR = None
