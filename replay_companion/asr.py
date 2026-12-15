"""Local-only Chinese ASR powered by SenseVoice and resumable verified downloads."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
import threading
import wave
from pathlib import Path
from typing import Callable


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

_PREPARE_LOCK = threading.Lock()
_RECOGNIZER_LOCK = threading.Lock()
_SHARED_RECOGNIZER: dict[str, object] = {
    "key": None,
    "instance": None,
}
MAX_POOLED_RECOGNIZERS = 4
_IDLE_RECOGNIZERS: dict[tuple[str, int], list[object]] = {}
_DECODE_LOCKS_GUARD = threading.Lock()
_DECODE_LOCKS: dict[int, threading.Lock] = {}
_DECODE_LOCK = threading.Lock()


def sensevoice_specs(folder: Path, *, replace_existing: bool = False) -> list[DownloadSpec]:
    folder = Path(folder)
    specs: list[DownloadSpec] = []
    for name, (size, digest) in FILES.items():
        specs.append(DownloadSpec(
            name=name,
            destination=folder / name,
            sources=(
                f"https://hf-mirror.com/{REPO}/{name}",
                f"https://huggingface.co/{REPO}/{name}",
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
    with _PREPARE_LOCK:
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


def _create_recognizer(resolved: Path, threads: int):
    try:
        import sherpa_onnx
    except (ImportError, OSError):
        raise Problem("本地语音依赖未就绪，请使用 64 位 Python 3.12 重新运行 start.bat") from None
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(resolved / "model.int8.onnx"),
        tokens=str(resolved / "tokens.txt"),
        language="zh",
        use_itn=True,
        num_threads=threads,
    )


def _get_decode_lock(recognizer) -> threading.Lock:
    if recognizer is None:
        return _DECODE_LOCK
    rid = id(recognizer)
    with _DECODE_LOCKS_GUARD:
        lock = _DECODE_LOCKS.get(rid)
        if lock is None:
            lock = threading.Lock()
            _DECODE_LOCKS[rid] = lock
        return lock


@contextmanager
def borrow_recognizer(folder: Path, *, num_threads: int | None = None):
    """Borrow an exclusive SenseVoice recognizer from a bounded pool for true parallel ASR."""
    resolved = Path(folder).resolve()
    threads = max(1, min(int(num_threads or min(os.cpu_count() or 1, 4)), os.cpu_count() or 1))
    key = (str(resolved), threads)
    recognizer = None
    with _RECOGNIZER_LOCK:
        bucket = _IDLE_RECOGNIZERS.get(key)
        if bucket:
            recognizer = bucket.pop()
    if recognizer is None:
        recognizer = _create_recognizer(resolved, threads)
    try:
        yield recognizer
    finally:
        kept = False
        with _RECOGNIZER_LOCK:
            total_pooled = sum(len(v) for v in _IDLE_RECOGNIZERS.values())
            if total_pooled < MAX_POOLED_RECOGNIZERS:
                _IDLE_RECOGNIZERS.setdefault(key, []).append(recognizer)
                kept = True
        if not kept:
            with _DECODE_LOCKS_GUARD:
                _DECODE_LOCKS.pop(id(recognizer), None)


def get_shared_recognizer(folder: Path, *, num_threads: int | None = None):
    """Reuse a single SenseVoice recognizer across tasks to avoid reloading the 239 MB model."""
    resolved = Path(folder).resolve()
    threads = max(1, min(int(num_threads or min(os.cpu_count() or 1, 4)), os.cpu_count() or 1))
    key = (str(resolved), threads)
    with _RECOGNIZER_LOCK:
        if _SHARED_RECOGNIZER["key"] == key and _SHARED_RECOGNIZER["instance"] is not None:
            return _SHARED_RECOGNIZER["instance"]
        recognizer = _create_recognizer(resolved, threads)
        _SHARED_RECOGNIZER["key"] = key
        _SHARED_RECOGNIZER["instance"] = recognizer
        return recognizer


def release_shared_recognizer() -> None:
    """Explicitly release cached ASR model instances to reclaim RAM if requested."""
    with _RECOGNIZER_LOCK:
        _SHARED_RECOGNIZER["key"] = None
        _SHARED_RECOGNIZER["instance"] = None
        _IDLE_RECOGNIZERS.clear()
    with _DECODE_LOCKS_GUARD:
        _DECODE_LOCKS.clear()


def _split_samples_by_pauses(
    samples: np.ndarray,
    rate: int,
    *,
    max_window_sec: float = 12.0,
    min_window_sec: float = 2.0,
    pause_sec: float = 0.35,
    silence_rms: float = 180.0,
) -> list[tuple[int, int]]:
    """Split PCM16 samples along natural low-energy speech pauses for tighter ASR timestamps."""
    import numpy as np

    total = int(samples.size)
    if total <= 0:
        return []
    frame_len = max(1, int(rate * 0.1))  # 100ms energy frames
    max_frames = max(10, int(round(max_window_sec / 0.1)))
    min_frames = max(2, int(round(min_window_sec / 0.1)))
    pause_frames = max(2, int(round(pause_sec / 0.1)))
    n_frames = (total + frame_len - 1) // frame_len
    if n_frames <= max_frames:
        return [(0, total)]

    rms = np.empty(n_frames, dtype=np.float32)
    for idx in range(n_frames):
        seg = samples[idx * frame_len: min(total, (idx + 1) * frame_len)].astype(np.float32)
        rms[idx] = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0

    # Adaptive floor so quiet recordings still split at relative pauses
    nonzero = rms[rms > 20.0]
    adaptive_thresh = max(45.0, min(silence_rms, float(np.percentile(nonzero, 20)) * 0.55)) if nonzero.size else silence_rms

    ranges: list[tuple[int, int]] = []
    start_f = 0
    while start_f < n_frames:
        if n_frames - start_f <= max_frames:
            ranges.append((start_f * frame_len, total))
            break
        search_lo = start_f + min_frames
        search_hi = min(n_frames, start_f + max_frames)
        # Prefer the last pause run >= pause_frames within [search_lo, search_hi)
        cut_f = None
        run = 0
        for f in range(search_lo, search_hi):
            if rms[f] < adaptive_thresh:
                run += 1
                if run >= pause_frames:
                    cut_f = f - run // 2
            else:
                run = 0
        if cut_f is None:
            # No clean pause found: split at the quietest frame in the second half of the window
            half_lo = start_f + max(min_frames, max_frames // 2)
            rel_min = int(np.argmin(rms[half_lo:search_hi]))
            cut_f = half_lo + rel_min
        cut_f = max(start_f + 1, min(cut_f, n_frames))
        ranges.append((start_f * frame_len, min(total, cut_f * frame_len)))
        start_f = cut_f
    return ranges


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
    import numpy as np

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
        read_sec = max(int(window_sec), 20)
        sub_max_sec = float(min(max(4, int(window_sec)), 12))
        while audio.tell() < total_frames:
            if pause_event is not None:
                while not pause_event.is_set():
                    if cancel_check and cancel_check():
                        return lines
                    pause_event.wait(0.15)
            if cancel_check and cancel_check():
                return lines
            base_frame = audio.tell()
            block = np.frombuffer(audio.readframes(rate * read_sec), dtype="<i2")
            if not block.size:
                break
            for seg_start, seg_end in _split_samples_by_pauses(block, rate, max_window_sec=sub_max_sec):
                if cancel_check and cancel_check():
                    return lines
                samples = block[seg_start:seg_end]
                if samples.size < rate / 10 or np.max(np.abs(samples.astype(float))) < 20:
                    continue
                stamp = offset + (base_frame + seg_start) / rate
                with _get_decode_lock(recognizer):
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
