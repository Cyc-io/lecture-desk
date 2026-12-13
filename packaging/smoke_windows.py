"""Test the extracted EXE with synthetic inputs produced by the test-only encoder environment."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
import zipfile

from audit_windows import APP_VERSION, ROOT, artifact_paths
from tests.test_phase1_features import make_synthetic_audio
from tests.test_release_candidate import _make_synthetic_video


def exercise(url: str, root: Path, home: Path) -> None:
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(action: str, **payload) -> dict:
        req = urllib.request.Request(f"{url}/api/{action}", data=json.dumps(payload).encode(), headers={
            "Origin": url, "X-Lecture": "1", "Content-Type": "application/json"})
        with client.open(req, timeout=20) as response:
            return json.load(response)

    videos = [root / "合成 幻灯片.mp4", root / "合成 幻灯片.webm"]
    _make_synthetic_video(videos[0], video_codec="libx264")
    _make_synthetic_video(videos[1], video_codec="libvpx-vp9", audio_codec="libopus")
    inputs = [*videos, *(make_synthetic_audio(root / f"合成 录音.{ext}", ext, duration=6)
                       for ext in ("mp3", "wav", "m4a", "aac", "flac", "ogg"))]
    for path in inputs:
        task = request("offline-enqueue", mode="assets_only", sourceKind="local", filePath=str(path),
                       course=f"Synthetic {path.suffix}", skipNote=True,
                       assets={"audio": True, "transcript": False, "slides": path in videos, "ocr": False})
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            tasks = request("status")["offlineTasks"]
            current = next(item for item in tasks if item["taskId"] == task["taskId"])
            if current["status"] == "completed":
                break
            if current["status"] in {"failed", "cancelled"}:
                raise RuntimeError(current)
            time.sleep(0.2)
        else:
            raise TimeoutError(path.name)
        result = current["result"]
        if result["noteGenerated"] or result["transcriptCount"] or result["ocrCount"]:
            raise RuntimeError("Unexpected processing in offline smoke")
        session = next(folder for folder in home.rglob(result["sessionId"]) if folder.is_dir())
        audio = next(session.glob("audio-*.wav"))
        with wave.open(str(audio)) as stream:
            seconds = stream.getnframes() / stream.getframerate()
            if (stream.getframerate(), stream.getnchannels(), stream.getsampwidth()) != (16000, 1, 2):
                raise ValueError("Invalid PCM format")
            if abs(seconds - (20 if path in videos else 6)) > 0.5 or not any(stream.readframes(16000)):
                raise ValueError(f"Silent or short WAV: {seconds}")
        metrics = result["perfMetrics"]
        if path in videos:
            images = list(session.glob("board-*.jpg"))
            if (len(images) < 2 or len(images) != metrics["slidesExtracted"]
                    or not 0 < metrics["decodedFrames"] < 200 or not metrics["sampledPoints"]
                    or not all(image.read_bytes().startswith(b"\xff\xd8") for image in images)):
                raise ValueError(f"Invalid sparse slides: {metrics}")
        print(f"{path.suffix} PCM {seconds:.3f}s {metrics}", flush=True)


def main(portable: Path) -> None:
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "SYSTEMROOT", "WINDIR", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "COMSPEC"}}
    env["PATH"] = os.path.join(os.environ["SystemRoot"], "System32")
    env["PYTHONUTF8"] = "1"
    with tempfile.TemporaryDirectory(prefix="独立 中文验收 ", ignore_cleanup_errors=True) as stage:
        root = Path(stage)
        home = root / "空白 数据"
        with zipfile.ZipFile(portable) as archive:
            archive.extractall(root)
        exe = root / "LectureDesk/LectureDesk.exe"
        for option, expected in (("--version", f"Lecture Desk v{APP_VERSION} (portable)"),
                                 ("--smoke-boot", f"SMOKE_BOOT_OK v{APP_VERSION} (portable)")):
            output = subprocess.check_output([exe, option, "--home", home], cwd=root, env=env, timeout=60)
            if expected.encode() not in output:
                raise RuntimeError(output)
            print(expected, flush=True)
        with (root / "boot.log").open("wb") as log, subprocess.Popen(
                [exe, "--headless", "--home", home], cwd=root, env=env, stdout=log, stderr=log) as process:
            try:
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    lines = (root / "boot.log").read_bytes().splitlines()
                    if process.poll() is not None:
                        raise RuntimeError(lines)
                    if lines and lines[-1].startswith(b"http://127.0.0.1:"):
                        exercise(lines[-1].decode("ascii"), root, home)
                        break
                    time.sleep(0.15)
                else:
                    raise TimeoutError("Headless EXE did not start")
            finally:
                process.terminate()
                process.wait(timeout=15)


if __name__ == "__main__":
    main(artifact_paths(ROOT / "dist")[0])
