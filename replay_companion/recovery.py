"""Crash recovery metadata and conservative repair for incomplete PCM WAV files."""
import json
import math
import os
import re
import struct
import wave
from pathlib import Path


SESSION_ID = re.compile(r"^[a-f0-9]{32}$")


def safe_session_id(value):
    return isinstance(value, str) and SESSION_ID.fullmatch(value) is not None


def clean_metadata(session):
    return {key: value for key, value in session.items()
            if not any(part in key.casefold() for part in ("url", "cookie", "token", "ticket", "apikey"))}


def sessions(root):
    root_path = Path(root)
    try:
        if root_path.is_symlink():
            return
        root_dir = root_path.resolve()
    except OSError:
        return
    for path in root_dir.glob("*/session.json"):
        if not safe_session_id(path.parent.name):
            continue
        try:
            if path.is_symlink() or path.parent.is_symlink() or path.parent.resolve() != root_dir / path.parent.name:
                continue
            item = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(item, dict) or item.get("sessionId") != path.parent.name
                    or not all(isinstance(item.get(k), str) for k in ("course", "preset", "createdAt"))
                    or not isinstance(item.get("bookmarks"), list)
                    or any(type(t) not in (int, float) or not math.isfinite(t) or t < 0
                           for t in item["bookmarks"])):
                continue
            for key in ("speed", "playbackTime", "duration", "resumeCount", "requestedSpeed"):
                value = item.get(key)
                if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                    raise ValueError
            yield clean_metadata(item)
        except (OSError, ValueError, OverflowError, RuntimeError):
            continue


def scan_recoveries(root):
    results = []
    for session in sessions(root):
        if session.get("recordingState") != "recording" or session.get("noteCompleted"):
            continue
        results.append({key: session.get(key) for key in (
            "course", "sessionId", "preset", "createdAt", "duration", "speed", "source",
            "playbackTime", "resumeCount")})
    return sorted(results, key=lambda item: item.get("createdAt") or "", reverse=True)


def _wav_data(path):
    size = path.stat().st_size
    if size < 44 or size > 256 * 1024 * 1024:
        return None
    with path.open("rb") as source:
        header = source.read(12)
        if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
            return None
        position, fmt, data_offset, declared_data = 12, None, None, None
        while position + 8 <= size:
            source.seek(position)
            chunk = source.read(8)
            if len(chunk) != 8:
                break
            name, chunk_size = struct.unpack("<4sI", chunk)
            content = position + 8
            available = max(0, size - content)
            if name == b"fmt ":
                source.seek(content)
                fmt = source.read(min(chunk_size, 64))
            elif name == b"data":
                data_offset, declared_data = content, chunk_size
                break
            if chunk_size > available:
                break
            position = content + chunk_size + (chunk_size & 1)
        if not fmt or len(fmt) < 16 or data_offset is None:
            return None
        audio_format, channels, rate, _, block_align, sample_width = struct.unpack_from("<HHIIHH", fmt)
        if (audio_format != 1 or channels not in (1, 2) or not 1000 <= rate <= 384000 or sample_width not in (8, 16, 24, 32)
                or block_align != channels * sample_width // 8):
            return None
        available = max(0, size - data_offset)
        data_size = available if declared_data == 0 else min(declared_data, available)
        data_size -= data_size % block_align
        if data_size <= 0:
            return None
        return data_offset, data_size, channels, rate, sample_width // 8


def repair_wav(path):
    """Repair only a valid PCM payload with an incomplete RIFF/data length."""
    path = Path(path)
    metadata = None
    if path.is_file() and not path.is_symlink():
        metadata = _wav_data(path)
    if not metadata:
        return dict(path=path, repaired=False, frames=0, rate=0, error="unsupported_or_empty")
    offset, data_size, channels, rate, width = metadata
    try:
        with wave.open(str(path), "rb") as source:
            frames = source.getnframes()
            if frames * width * channels == data_size and frames > 0 and source.getframerate() == rate:
                source.setpos(frames - 1)
                if len(source.readframes(1)) == width * channels:
                    return dict(path=path, repaired=False, frames=frames, rate=rate)
    except (OSError, EOFError, wave.Error, struct.error, ValueError, RuntimeError):
        pass
    temp = path.with_name(path.name + ".repair.tmp")
    if temp.is_symlink():
        return dict(path=path, repaired=False, frames=0, rate=0, error="unsafe_temp")
    try:
        with path.open("rb") as source, wave.open(str(temp), "wb") as output:
            output.setnchannels(channels)
            output.setsampwidth(width)
            output.setframerate(rate)
            source.seek(offset)
            remaining = data_size
            while remaining:
                block = source.read(min(1024 * 1024, remaining))
                if not block:
                    break
                output.writeframesraw(block)
                remaining -= len(block)
        if remaining:
            temp.unlink(missing_ok=True)
            return dict(path=path, repaired=False, frames=0, rate=0, error="truncated_payload")
        with wave.open(str(temp), "rb") as check:
            frames, out_rate = check.getnframes(), check.getframerate()
        os.replace(temp, path)
        return dict(path=path, repaired=True, frames=frames, rate=out_rate)
    except (OSError, EOFError, wave.Error):
        temp.unlink(missing_ok=True)
        return dict(path=path, repaired=False, frames=0, rate=0, error="repair_failed")


def repair_session_wavs(directory):
    outcomes = []
    for path in sorted(Path(directory).glob("audio-*.wav")):
        if not re.fullmatch(r"audio-[0-9]{1,12}\.wav", path.name):
            continue
        try:
            info = repair_wav(path)
            if info["frames"]:
                with wave.open(str(path), "rb") as source:
                    if source.getnchannels() != 1 or source.getsampwidth() != 2:
                        info["error"] = "not_mono_pcm16"
            outcomes.append(info)
        except (OSError, EOFError, wave.Error, ValueError, ZeroDivisionError, struct.error, RuntimeError):
            outcomes.append(dict(path=path, repaired=False, frames=0, rate=0, error="repair_failed"))
    usable = [item for item in outcomes if not item.get("error") and item["frames"] and item["rate"]]
    audio_end = max((int(item["path"].stem.split("-")[-1]) / 1000
                     + item["frames"] / item["rate"] for item in usable), default=0)
    frame_stamps = [int(path.stem.split("-")[-1]) / 1000 for path in Path(directory).glob("board-*.jpg")
                    if re.fullmatch(r"board-[0-9]{1,12}\.jpg", path.name)]
    frame_end = max(frame_stamps, default=0)
    last_audio_start = max((int(item["path"].stem.split("-")[-1]) / 1000 for item in outcomes), default=0)
    return dict(outcomes=outcomes, usable=usable, audio_end=audio_end, duration=max(audio_end, frame_end, last_audio_start))
