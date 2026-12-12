"""Local-only Chinese ASR. Only public model files are fetched."""
import hashlib
import os
import wave
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
import numpy as np

from .provider import Problem

REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main"
FILES = {
    "tokens.txt": (315894, "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"),
    "model.int8.onnx": (239233841, "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"),
}


def prepare(folder, progress):
    folder.mkdir(parents=True, exist_ok=True)
    for name, (size, digest) in FILES.items():
        dest = folder / name
        if dest.exists() and dest.stat().st_size == size:
            with dest.open("rb") as src:
                if hashlib.file_digest(src, "sha256").hexdigest() == digest:
                    continue
        for host in ("huggingface.co", "hf-mirror.com"):
            progress(f"正在连接 {host} 下载中文语音模型 · {name}")
            check = hashlib.sha256()
            with NamedTemporaryFile(dir=folder, delete=False) as tmp:
                part = Path(tmp.name)
            try:
                with httpx.stream("GET", f"https://{host}/{REPO}/{name}", follow_redirects=True,
                                  timeout=30) as response, part.open("wb") as out:
                    response.raise_for_status()
                    for chunk in response.iter_bytes(256 * 1024):
                        out.write(chunk)
                        check.update(chunk)
                        if out.tell() > size:
                            break
                        progress(f"下载中文语音模型 · {name} · {out.tell()/size:.0%} "
                                 f"({out.tell()/1e6:.1f}/{size/1e6:.1f} MB)")
                if check.hexdigest() == digest:
                    part.replace(dest)
                    break
            except httpx.HTTPError:
                continue
            finally:
                part.unlink(missing_ok=True)
        else:
            raise Problem("中文模型下载或校验失败，请检查网络后重新生成，或按 README 离线安装")


def transcribe(files, folder, progress):
    try:
        import sherpa_onnx
    except (ImportError, OSError):
        raise Problem("本地语音依赖未就绪，请使用 64 位 Python 3.12 重新运行 start.bat") from None
    try:
        progress("正在校验本地中文语音模型…")
        prepare(folder, progress)
        progress("正在加载 SenseVoice · CPU")
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(folder / "model.int8.onnx"), tokens=str(folder / "tokens.txt"),
            language="zh", use_itn=True, num_threads=min(os.cpu_count() or 1, 4))
        lines = []
        for i, path in enumerate(files, 1):
            offset = int(path.stem.split("-")[1]) / 1000
            with wave.open(str(path)) as audio:
                rate = audio.getframerate()
                if audio.getnchannels() != 1 or audio.getsampwidth() != 2:
                    raise Problem("录音格式错误，需要单声道 PCM16")
                while audio.tell() < audio.getnframes():
                    stamp = offset + audio.tell() / rate
                    progress(f"本地转写 · 第 {i}/{len(files)} 段 · {stamp:.0f} 秒")
                    samples = np.frombuffer(audio.readframes(rate * 20), dtype="<i2")
                    if not samples.size:
                        break
                    if samples.size < rate / 10 or np.max(np.abs(samples.astype(float))) < 20:
                        continue
                    stream = recognizer.create_stream()
                    stream.accept_waveform(rate, samples.astype(np.float32) / 32768)
                    recognizer.decode_stream(stream)
                    if text := stream.result.text.strip():
                        lines.append(f"[{stamp:.2f}s] {text}")
        return lines
    except Problem:
        raise
    except Exception:
        raise Problem("本地转写失败，请检查模型缓存、磁盘空间和录音文件后重试") from None
