"""Local-only Chinese ASR powered by SenseVoice and resumable verified downloads."""
from __future__ import annotations

import hashlib
import os
import threading
import wave
from pathlib import Path
from typing import Callable

import numpy as np

from .diagnostics.environment import ModelFile
from .downloads import (
    DownloadCancelled,
    DownloadControl,
    DownloadError,
    DownloadProgress,
    DownloadSpec,
    ModelDownloader,
)
from .provider import Problem

REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main"
FILES = {
    "tokens.txt": (315894, "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"),
    "model.int8.onnx": (239233841, "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"),
}
SENSEVOICE_TRUSTED_HOSTS = (
    "huggingface.co",
    "hf-mirror.com",
    "hf.co",
    "cdn-lfs.hf.co",
    "cdn-lfs-us-1.hf.co",
    "cdn-lfs-eu-1.hf.co",
    "cdn-lfs.huggingface.co",
    "cas-bridge.xethub.hf.co",
    "cas-bridge-direct.xethub.hf.co",
    "xethub.hf.co",
)

ASR_MODEL_VERSION = "sensevoice-int8-2024-07-17"

_HASH_CACHE_LOCK = threading.Lock()
_HASH_CACHE: dict[tuple[str, int, int], bool] = {}

_RECOGNIZER_LOCK = threading.Lock()
_SHARED_RECOGNIZER: dict[str, object] = {
    "key": None,
    "instance": None,
}
_DECODE_LOCK = threading.Lock()


def sensevoice_specs(folder: Path, *, replace_existing: bool = False) -> list[DownloadSpec]:
    folder = Path(folder)
    specs: list[DownloadSpec] = []
    for name, (size, digest) in FILES.items():
        specs.append(DownloadSpec(
            name=name,
            destination=folder / name,
            sources=(
                f"https://huggingface.co/{REPO}/{name}",
                f"https://hf-mirror.com/{REPO}/{name}",
            ),
            sha256=digest,
            expected_size=size,
            trusted_hosts=SENSEVOICE_TRUSTED_HOSTS,
            replace_existing=replace_existing,
        ))
    return specs


def sensevoice_model_files(folder: Path) -> list[ModelFile]:
    folder = Path(folder)
    return [
        ModelFile(name=name, path=folder / name, sha256=digest, expected_size=size)
        for name, (size, digest) in FILES.items()
    ]


def _verify_cached_sha256(path: Path, expected_digest: str) -> bool:
    stat = path.stat()
    cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _HASH_CACHE_LOCK:
        cached = _HASH_CACHE.get(cache_key)
    if cached is not None:
        return cached
    with path.open("rb") as src:
        actual = hashlib.file_digest(src, "sha256").hexdigest()
    valid = actual.lower() == expected_digest.lower()
    with _HASH_CACHE_LOCK:
        _HASH_CACHE[cache_key] = valid
    return valid


def sensevoice_status(folder: Path, *, verify_hash: bool = False) -> dict:
    """Return read-only integrity & partial download state for SenseVoice files."""
    folder = Path(folder)
    items = []
    total_expected = 0
    total_present = 0
    all_ready = True
    any_corrupt = False
    any_partial = False
    for name, (expected_size, digest) in FILES.items():
        total_expected += expected_size
        dest = folder / name
        part = folder / (name + ".part")
        part_bytes = part.stat().st_size if part.is_file() else 0
        if dest.is_file():
            size = dest.stat().st_size
            size_ok = size == expected_size
            hash_ok = _verify_cached_sha256(dest, digest) if (verify_hash and size_ok) else None
            valid = size_ok and (hash_ok is not False)
            state = "ready" if valid else "mismatch"
            if valid:
                total_present += size
            else:
                all_ready = False
                any_corrupt = True
            items.append({
                "name": name,
                "status": state,
                "exists": True,
                "size": size,
                "expectedSize": expected_size,
                "sha256": digest,
                "hashVerified": hash_ok is True,
                "partialBytes": part_bytes,
            })
        else:
            all_ready = False
            if part_bytes > 0:
                any_partial = True
                total_present += min(part_bytes, expected_size)
            items.append({
                "name": name,
                "status": "partial" if part_bytes > 0 else "missing",
                "exists": False,
                "size": 0,
                "expectedSize": expected_size,
                "sha256": digest,
                "hashVerified": False,
                "partialBytes": part_bytes,
            })
    overall = "ready" if all_ready else "mismatch" if any_corrupt else "partial" if any_partial else "missing"
    return {
        "modelId": "sensevoice-int8",
        "displayName": "SenseVoice INT8 中文离线语音模型",
        "status": overall,
        "totalExpectedBytes": total_expected,
        "totalPresentBytes": total_present,
        "files": items,
    }


def prepare(
    folder: Path,
    progress: Callable[[str], None],
    *,
    control: DownloadControl | None = None,
    replace_existing: bool = False,
    downloader: ModelDownloader | None = None,
    detailed_progress: Callable[[DownloadProgress], None] | None = None,
) -> list[dict]:
    """Ensure verified SenseVoice model files exist using ModelDownloader."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    runner = downloader or ModelDownloader(retries=2)
    results = []
    for spec in sensevoice_specs(folder, replace_existing=replace_existing):
        def _on_progress(event: DownloadProgress, file_name: str = spec.name) -> None:
            if detailed_progress is not None:
                detailed_progress(event)
            if progress is not None:
                if event.total_bytes:
                    pct = event.percent if event.percent is not None else 0.0
                    progress(
                        f"下载中文语音模型 · {file_name} · {pct:.0f}% "
                        f"({event.bytes_received / 1e6:.1f}/{event.total_bytes / 1e6:.1f} MB · {event.source_host})"
                    )
                else:
                    progress(f"下载中文语音模型 · {file_name} · {event.bytes_received / 1e6:.1f} MB")

        try:
            res = runner.download(spec, progress=_on_progress, control=control)
            results.append({
                "name": spec.name,
                "size": res.size,
                "sha256": res.sha256,
                "sourceHost": res.source_host,
                "elapsedSeconds": round(res.elapsed_seconds, 2),
            })
        except DownloadCancelled:
            raise Problem("中文语音模型下载已取消，已完成断点已保留以便续传") from None
        except DownloadError as exc:
            raise Problem(str(exc)) from None
    return results


def import_model_file(
    folder: Path,
    name: str,
    source_path: str | Path,
    *,
    replace_existing: bool = False,
) -> dict:
    """Validate and install an offline SenseVoice model file."""
    specs = {spec.name: spec for spec in sensevoice_specs(Path(folder), replace_existing=replace_existing)}
    spec = specs.get(name)
    if spec is None:
        raise Problem(f"不支持的模型文件名：{name}（仅支持 {', '.join(specs)}）")
    try:
        res = ModelDownloader().import_file(source_path, spec)
        return {
            "name": spec.name,
            "size": res.size,
            "sha256": res.sha256,
            "sourceHost": res.source_host,
        }
    except DownloadError as exc:
        raise Problem(str(exc)) from None


def get_shared_recognizer(folder: Path, *, num_threads: int | None = None):
    """Reuse a single SenseVoice recognizer across tasks to avoid reloading the 239 MB model."""
    try:
        import sherpa_onnx
    except (ImportError, OSError):
        raise Problem("本地语音依赖未就绪，请使用 64 位 Python 3.12 重新运行 start.bat") from None
    resolved = Path(folder).resolve()
    threads = max(1, min(int(num_threads or min(os.cpu_count() or 1, 4)), os.cpu_count() or 1))
    key = (str(resolved), threads)
    with _RECOGNIZER_LOCK:
        if _SHARED_RECOGNIZER["key"] == key and _SHARED_RECOGNIZER["instance"] is not None:
            return _SHARED_RECOGNIZER["instance"]
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(resolved / "model.int8.onnx"),
            tokens=str(resolved / "tokens.txt"),
            language="zh",
            use_itn=True,
            num_threads=threads,
        )
        _SHARED_RECOGNIZER["key"] = key
        _SHARED_RECOGNIZER["instance"] = recognizer
        return recognizer


def release_shared_recognizer() -> None:
    """Explicitly release cached ASR model instance to reclaim RAM if requested."""
    with _RECOGNIZER_LOCK:
        _SHARED_RECOGNIZER["key"] = None
        _SHARED_RECOGNIZER["instance"] = None


def transcribe_chunk(
    path: Path,
    folder: Path,
    progress: Callable[[str], None] | None = None,
    *,
    recognizer=None,
    num_threads: int | None = None,
    control: DownloadControl | None = None,
    cancel_check: Callable[[], bool] | None = None,
    pause_event: threading.Event | None = None,
    offset_sec: float | None = None,
    window_sec: int = 20,
) -> list[str]:
    """Transcribe a single mono PCM16 WAV segment using the reusable recognizer."""
    path = Path(path)
    if recognizer is None:
        if progress:
            progress("正在校验本地中文语音模型…")
        prepare(Path(folder), progress or (lambda _m: None), control=control)
        if progress:
            progress("正在复用/加载 SenseVoice · CPU")
        recognizer = get_shared_recognizer(Path(folder), num_threads=num_threads)

    if offset_sec is None:
        parts = path.stem.split("-")
        offset = int(parts[1]) / 1000.0 if len(parts) >= 2 and parts[1].isdigit() else 0.0
    else:
        offset = float(offset_sec)

    lines: list[str] = []
    with wave.open(str(path), "rb") as audio:
        rate = audio.getframerate()
        if audio.getnchannels() != 1 or audio.getsampwidth() != 2:
            raise Problem("录音格式错误，需要单声道 PCM16")
        total_frames = audio.getnframes()
        while audio.tell() < total_frames:
            if pause_event is not None:
                while not pause_event.is_set():
                    if cancel_check and cancel_check():
                        return lines
                    pause_event.wait(0.15)
            if cancel_check and cancel_check():
                return lines
            stamp = offset + audio.tell() / rate
            samples = np.frombuffer(audio.readframes(rate * window_sec), dtype="<i2")
            if not samples.size:
                break
            if samples.size < rate / 10 or np.max(np.abs(samples.astype(float))) < 20:
                continue
            with _DECODE_LOCK:
                stream = recognizer.create_stream()
                stream.accept_waveform(rate, samples.astype(np.float32) / 32768.0)
                recognizer.decode_stream(stream)
                text = stream.result.text.strip()
            if text:
                lines.append(f"[{stamp:.2f}s] {text}")
    return lines


def transcribe(
    files,
    folder,
    progress,
    *,
    control: DownloadControl | None = None,
    num_threads: int | None = None,
    cancel_check: Callable[[], bool] | None = None,
):
    try:
        progress("正在校验本地中文语音模型…")
        prepare(Path(folder), progress, control=control)
        progress("正在加载 SenseVoice · CPU")
        recognizer = get_shared_recognizer(Path(folder), num_threads=num_threads)
        lines: list[str] = []
        file_list = list(files)
        for i, path in enumerate(file_list, 1):
            if cancel_check and cancel_check():
                break
            p = Path(path)
            parts = p.stem.split("-")
            offset = int(parts[1]) / 1000.0 if len(parts) >= 2 and parts[1].isdigit() else 0.0
            progress(f"本地转写 · 第 {i}/{len(file_list)} 段 · {offset:.0f} 秒")
            lines.extend(
                transcribe_chunk(
                    p,
                    Path(folder),
                    progress=None,
                    recognizer=recognizer,
                    cancel_check=cancel_check,
                    offset_sec=offset,
                )
            )
        return lines
    except Problem:
        raise
    except Exception:
        raise Problem("本地转写失败，请检查模型缓存、磁盘空间和录音文件后重试") from None
