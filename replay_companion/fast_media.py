"""High-speed offline media engine: audio-first demux, HTTP Range on-demand IO,
and keyframe-seeking adaptive sparse PPT extraction."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import io
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Optional
import wave


from .capture import Board
from .errors import friendly_media_error
from .provider import Problem

AUDIO_SAMPLE_RATE = 16000
DEFAULT_AUDIO_SEGMENT_SEC = 60

SUPPORTED_VIDEO_EXTENSIONS = frozenset({".mp4", ".m4v", ".mov", ".mkv", ".webm"})
SUPPORTED_AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"})
SUPPORTED_MEDIA_EXTENSIONS = SUPPORTED_VIDEO_EXTENSIONS | SUPPORTED_AUDIO_EXTENSIONS

MEDIA_MIME_TYPES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
}

_FORMAT_TO_MIME: dict[str, tuple[str, str]] = {
    # format_key -> (audio_mime, video_mime)
    "mp4": ("audio/mp4", "video/mp4"),
    "m4a": ("audio/mp4", "video/mp4"),
    "mov": ("audio/mp4", "video/mp4"),
    "mp3": ("audio/mpeg", "audio/mpeg"),
    "wav": ("audio/wav", "audio/wav"),
    "aac": ("audio/aac", "audio/aac"),
    "flac": ("audio/flac", "audio/flac"),
    "ogg": ("audio/ogg", "audio/ogg"),
    "matroska": ("audio/webm", "video/x-matroska"),
    "webm": ("audio/webm", "video/webm"),
}


def _is_real_video_stream(stream) -> bool:
    """Return True only for actual video tracks, excluding embedded cover art (attached_pic)."""
    import av

    try:
        disp = getattr(stream, "disposition", None)
        if disp is not None:
            attached_flag = getattr(getattr(av.stream, "Disposition", None), "attached_pic", 0x0400)
            if isinstance(disp, int) and bool(disp & int(attached_flag)):
                return False
    except Exception:
        pass
    try:
        codec_name = (stream.codec_context.name or "").lower()
        if codec_name in ("mjpeg", "png", "bmp", "gif", "webp") and int(stream.frames or 0) <= 1:
            return False
    except Exception:
        pass
    try:
        if not stream.width or not stream.height:
            return False
    except Exception:
        return False
    return True


def _detect_header_hints(head: bytes) -> list[Optional[str]]:
    """Inspect leading bytes to suggest PyAV demuxer format fallbacks (never trusts extension alone)."""
    hints: list[Optional[str]] = [None]
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return ["mov"]
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ["wav", None]
    if head.startswith(b"fLaC"):
        return ["flac", None]
    if head.startswith(b"OggS"):
        return ["ogg", None]
    if head.startswith(b"ID3"):
        return [None, "mp3", "aac"]
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0:
        # ADTS AAC frame sync (0xFFF0 / 0xFFF1 / 0xFFF8 / 0xFFF9)
        return [None, "aac", "mp3"]
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return [None, "mp3", "aac"]
    return hints


def _normalize_container_format(raw_name: str, has_video: bool, audio_codec: Optional[str]) -> str:
    tokens = {t.strip().lower() for t in str(raw_name or "").split(",") if t.strip()}
    if "wav" in tokens:
        return "wav"
    if "flac" in tokens:
        return "flac"
    if "ogg" in tokens:
        return "ogg"
    if "mp3" in tokens:
        return "mp3"
    if "aac" in tokens or "adts" in tokens:
        return "aac"
    if "mov" in tokens or "mp4" in tokens or "m4a" in tokens:
        return "mp4" if has_video else "m4a"
    if "webm" in tokens:
        return "webm"
    if "matroska" in tokens:
        return "matroska"
    if not has_video and audio_codec:
        c = audio_codec.lower()
        if "mp3" in c:
            return "mp3"
        if "aac" in c:
            return "aac"
        if "flac" in c:
            return "flac"
        if "opus" in c or "vorbis" in c:
            return "ogg"
        if "pcm" in c:
            return "wav"
    return next(iter(tokens), "unknown")


def infer_media_mime(container_format: str, has_video: bool, suffix: str = "") -> str:
    pair = _FORMAT_TO_MIME.get(str(container_format or "").lower())
    if pair is not None:
        return pair[1] if has_video else pair[0]
    ext = str(suffix or "").lower()
    if ext in MEDIA_MIME_TYPES:
        return MEDIA_MIME_TYPES[ext]
    return "video/mp4" if has_video else "application/octet-stream"


def _open_media_container(stream) -> av.container.InputContainer:
    """Open any supported local/Range media stream via PyAV purely by stream content."""
    import av

    if isinstance(stream, RangeFileIO):
        stream.seek(0)
        return av.open(stream, format="mov", options={"protocol_whitelist": "none"})
    stream.seek(0)
    head = stream.read(64)
    if not head:
        raise Problem("媒体文件为空")
    hints = _detect_header_hints(head)
    last_err: Optional[Exception] = None
    for fmt in hints:
        stream.seek(0)
        try:
            kwargs: dict[str, Any] = {"options": {"protocol_whitelist": "none"}}
            if fmt is not None:
                kwargs["format"] = fmt
            return av.open(stream, **kwargs)
        except av.FFmpegError as exc:
            last_err = exc
    raise Problem("无法识别该音视频容器或文件已损坏，请确认是未加密的标准音视频文件") from last_err


class RangeFallbackRequired(Problem):
    """Raised when on-demand HTTP Range reading is unsupported or unsuitable."""


def parse_clock(value: str | int | float) -> float:
    """Parse seconds or HH:MM:SS / MM:SS strings into non-negative float seconds."""
    if isinstance(value, (int, float)):
        val = float(value)
        if not math.isfinite(val) or val < 0:
            raise Problem("时间参数必须是非负数字")
        return val
    text = str(value or "").strip()
    if not text:
        raise Problem("时间格式不能为空")
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    parts = text.split(":")
    if len(parts) not in (2, 3) or not all(re.fullmatch(r"\d+(?:\.\d+)?", p.strip()) for p in parts):
        raise Problem(f"无法解析时间格式：{text}（请使用 MM:SS 或 HH:MM:SS）")
    nums = [float(p.strip()) for p in parts]
    if len(nums) == 2:
        return nums[0] * 60.0 + nums[1]
    return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]


def parse_time_ranges(spec: Any, duration: float | None = None) -> list[tuple[float, float]]:
    """Normalize user custom processing ranges into sorted non-overlapping (start, end) tuples.
    Returns [] when full media should be processed."""
    if spec is None or spec == "" or spec == []:
        return []
    raw_items: list[tuple[float, float]] = []
    if isinstance(spec, str):
        # Accept comma/semicolon/newline separated ranges like "00:10:00 - 00:35:00, 00:40:00-00:50:00"
        chunks = [c.strip() for c in re.split(r"[,，;；\n]+", spec) if c.strip()]
        for chunk in chunks:
            pair = re.split(r"\s*[-–~至到]+\s*", chunk)
            if len(pair) != 2:
                raise Problem(f"时间区间格式无效：{chunk}（示例：00:10:00 - 00:35:00）")
            s, e = parse_clock(pair[0]), parse_clock(pair[1])
            if e <= s:
                raise Problem(f"时间区间结束时间必须大于开始时间：{chunk}")
            raw_items.append((s, e))
    elif isinstance(spec, (list, tuple)):
        for item in spec:
            if isinstance(item, dict):
                s = parse_clock(item.get("start", 0))
                e = parse_clock(item.get("end", 0))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                s, e = parse_clock(item[0]), parse_clock(item[1])
            else:
                raise Problem("时间区间列表格式无效")
            if e <= s:
                raise Problem("时间区间结束时间必须大于开始时间")
            raw_items.append((s, e))
    else:
        raise Problem("不支持的时间区间参数")

    if not raw_items:
        return []
    clipped: list[tuple[float, float]] = []
    for s, e in sorted(raw_items):
        if duration is not None and duration > 0:
            s = max(0.0, min(s, duration))
            e = max(0.0, min(e, duration))
            if e - s < 0.25:
                continue
        if clipped and s <= clipped[-1][1] + 0.5:
            clipped[-1] = (clipped[-1][0], max(clipped[-1][1], e))
        else:
            clipped.append((round(s, 3), round(e, 3)))
    if not clipped:
        raise Problem("指定的时间区间超出了视频总时长")
    return clipped


def inspect_mp4_atoms(stream) -> dict[str, Any]:
    """Inspect top-level MP4 boxes to see if moov precedes mdat (faststart)."""
    pos = stream.tell()
    try:
        stream.seek(0)
        head = stream.read(64)
        if len(head) < 12 or head[4:8] != b"ftyp":
            return {"valid": False, "faststart": False, "boxes": []}
        stream.seek(0, io.SEEK_END)
        total = stream.tell()
        offset = 0
        boxes: list[str] = []
        moov_pos = None
        mdat_pos = None
        truncated = False
        for _ in range(32):
            if offset + 8 > total:
                break
            stream.seek(offset)
            hdr = stream.read(16)
            if len(hdr) < 8:
                break
            size = int.from_bytes(hdr[:4], "big")
            btype = hdr[4:8].decode("latin1", errors="replace")
            if size == 1 and len(hdr) >= 16:
                size = int.from_bytes(hdr[8:16], "big")
            elif size == 0:
                size = total - offset
            if size < 8:
                truncated = True
                break
            if offset + size > total:
                truncated = True
                break
            boxes.append(btype)
            if btype == "moov" and moov_pos is None:
                moov_pos = offset
            elif btype == "mdat" and mdat_pos is None:
                mdat_pos = offset
            offset += size
        return {
            "valid": True,
            "truncated": truncated or (moov_pos is None),
            "faststart": moov_pos is not None and (mdat_pos is None or moov_pos < mdat_pos),
            "moovOffset": moov_pos,
            "mdatOffset": mdat_pos,
            "boxes": boxes,
        }
    finally:
        stream.seek(pos)


class RangeFileIO(io.RawIOBase):
    """Seekable read-only file-like stream backed by bounded-cache HTTP 206 Range reads.
    Allows PyAV to inspect MP4 container indices and demux only needed tracks/ranges."""

    def __init__(
        self,
        fetch_range: Callable[[int, int, Optional[tuple[int, str]]], tuple[bytes, tuple[int, str]]],
        *,
        block_size: int = 256 * 1024,
        max_cached_blocks: int = 16,
        max_bytes: Optional[int] = None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        super().__init__()
        self._fetch = fetch_range
        self._block_size = max(16 * 1024, int(block_size))
        self._max_blocks = max(4, int(max_cached_blocks))
        self._max_bytes = max_bytes
        self._cancelled = cancelled
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._pos = 0
        self._identity: Optional[tuple[int, str]] = None
        self._total_size: int = 0
        self.bytes_downloaded: int = 0
        self.requests_made: int = 0
        self.cache_hits: int = 0
        # Prime block 0 to verify MP4 header, total size, and HTTP 206 validator.
        first = self._load_block(0)
        if len(first) < 12 or first[4:8] != b"ftyp":
            raise RangeFallbackRequired("远程媒体不是标准 MP4 文件头")

    @property
    def total_size(self) -> int:
        return self._total_size

    @property
    def transfer_ratio(self) -> float:
        return round(self.bytes_downloaded / self._total_size, 4) if self._total_size > 0 else 0.0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._pos + offset
        elif whence == io.SEEK_END:
            target = self._total_size + offset
        else:
            raise ValueError(f"Unsupported whence: {whence}")
        self._pos = max(0, min(int(target), self._total_size))
        return self._pos

    def _load_block(self, block_index: int) -> bytes:
        cached = self._cache.get(block_index)
        if cached is not None:
            self._cache.move_to_end(block_index)
            self.cache_hits += 1
            return cached
        if self._cancelled():
            raise Problem("任务已取消")
        start = block_index * self._block_size
        if self._total_size and start >= self._total_size:
            return b""
        end = start + self._block_size - 1
        if self._total_size:
            end = min(end, self._total_size - 1)
        if self._max_bytes is not None and self.bytes_downloaded + (end - start + 1) > self._max_bytes:
            raise RangeFallbackRequired("按需读取超出单次预算上限")
        try:
            data, identity = self._fetch(start, end, self._identity)
        except Problem as exc:
            raise RangeFallbackRequired(str(exc)) from None
        if self._identity is None:
            self._identity = identity
            self._total_size = identity[0]
        elif self._identity != identity:
            raise RangeFallbackRequired("媒体资源在按需读取期间发生变化")
        self.requests_made += 1
        self.bytes_downloaded += len(data)
        self._cache[block_index] = data
        while len(self._cache) > self._max_blocks:
            self._cache.popitem(last=False)
        return data

    def read(self, size: int = -1) -> bytes:
        if self._pos >= self._total_size:
            return b""
        if size is None or size < 0:
            # Guard against unbounded full read in memory
            size = min(self._block_size, self._total_size - self._pos)
        remaining = min(int(size), self._total_size - self._pos)
        if remaining <= 0:
            return b""
        chunks: list[bytes] = []
        while remaining > 0 and self._pos < self._total_size:
            bidx = self._pos // self._block_size
            boff = self._pos % self._block_size
            block = self._load_block(bidx)
            if not block or boff >= len(block):
                break
            take = min(remaining, len(block) - boff)
            chunks.append(block[boff:boff + take])
            self._pos += take
            remaining -= take
        return b"".join(chunks)

    def readinto(self, b) -> int:
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n


def probe_media(source: Path | io.IOBase) -> dict[str, Any]:
    """Fast container & real stream probe (MP4/MP3/WAV/M4A/AAC/FLAC/OGG) without decoding video frames.
    Determines audio-only vs video strictly from real media streams, never by file extension."""
    import av

    close_after = False
    size_bytes = 0
    source_suffix = ""
    if isinstance(source, (str, Path)):
        path = Path(source)
        if not path.is_file():
            raise Problem("媒体文件不存在")
        size_bytes = path.stat().st_size
        source_suffix = path.suffix.lower()
        stream = path.open("rb")
        close_after = True
    else:
        stream = source
        pos = stream.tell()
        stream.seek(0, io.SEEK_END)
        size_bytes = stream.tell()
        stream.seek(pos)
    try:
        if size_bytes <= 0:
            raise Problem("媒体文件为空")
        atoms = inspect_mp4_atoms(stream)
        if atoms["valid"] and atoms.get("truncated"):
            raise Problem("MP4 文件不完整或已截断，请重新下载或改用实时录制")
        stream.seek(0)
        with _open_media_container(stream) as container:
            duration = float(container.duration / av.time_base) if container.duration else 0.0
            v_streams = [s for s in container.streams.video if _is_real_video_stream(s)]
            v_stream = v_streams[0] if v_streams else None
            a_stream = container.streams.audio[0] if container.streams.audio else None
            if v_stream is None and a_stream is None:
                raise Problem("文件中未检测到有效的音频或视频轨道")

            # Fallback duration estimation for headerless audio streams (e.g. raw ADTS AAC / MP3)
            if duration <= 0.0 and a_stream is not None:
                if a_stream.duration and a_stream.time_base:
                    duration = max(0.0, float(a_stream.duration * a_stream.time_base))
                elif not isinstance(source, RangeFileIO) and size_bytes <= 10 * 1024 * 1024:
                    # Quick bounded packet duration scan (no full decode)
                    total_pts_sec = 0.0
                    try:
                        for pkt in container.demux(a_stream):
                            if pkt.duration and pkt.time_base:
                                total_pts_sec += float(pkt.duration * pkt.time_base)
                        duration = total_pts_sec
                    except av.FFmpegError:
                        pass

            has_video = v_stream is not None
            has_audio = a_stream is not None
            audio_codec = a_stream.codec_context.name if a_stream else None
            video_codec = v_stream.codec_context.name if v_stream else None
            container_fmt = _normalize_container_format(container.format.name, has_video, audio_codec)
            mime_type = infer_media_mime(container_fmt, has_video, source_suffix)
            fps = float(v_stream.average_rate) if (v_stream and v_stream.average_rate) else 0.0
            estimated_frames = (
                int(duration * fps) if (duration > 0 and fps > 0)
                else int(v_stream.frames or 0) if v_stream else 0
            )
            return {
                "sizeBytes": size_bytes,
                "duration": round(max(0.0, duration), 2),
                "hasVideo": has_video,
                "hasAudio": has_audio,
                "mediaType": "video" if has_video else "audio",
                "containerFormat": container_fmt,
                "mimeType": mime_type,
                "width": int(v_stream.width) if v_stream else 0,
                "height": int(v_stream.height) if v_stream else 0,
                "fps": round(fps, 2),
                "estimatedFrames": estimated_frames,
                "videoCodec": video_codec,
                "audioCodec": audio_codec,
                "audioSampleRate": int(a_stream.rate) if (a_stream and a_stream.rate) else None,
                "audioChannels": int(a_stream.channels) if (a_stream and getattr(a_stream, "channels", None)) else None,
                "faststart": bool(atoms["faststart"]) if atoms["valid"] else False,
                "moovOffset": atoms.get("moovOffset") if atoms["valid"] else None,
                "mdatOffset": atoms.get("mdatOffset") if atoms["valid"] else None,
            }
    except Problem:
        raise
    except (av.FFmpegError, OSError) as exc:
        raise Problem(friendly_media_error(exc, stage="音视频容器探测")) from None
    finally:
        if close_after:
            stream.close()


def _wait_if_paused(pause_event: Optional[threading.Event], cancel_check: Callable[[], bool]) -> None:
    if pause_event is None:
        return
    while not pause_event.is_set():
        if cancel_check():
            raise Problem("任务已取消")
        pause_event.wait(0.15)


@dataclass
class AudioExtractionResult:
    files: list[Path] = field(default_factory=list)
    duration: float = 0.0
    processed_seconds: float = 0.0
    wall_seconds: float = 0.0
    has_audio: bool = False
    ranges_applied: list[tuple[float, float]] = field(default_factory=list)
    bytes_downloaded: Optional[int] = None
    total_size: Optional[int] = None
    transfer_ratio: Optional[float] = None


def extract_audio_segments(
    source: Path | io.IOBase,
    output_dir: Path,
    *,
    time_ranges: list[tuple[float, float]] | None = None,
    segment_seconds: int = DEFAULT_AUDIO_SEGMENT_SEC,
    on_chunk_ready: Optional[Callable[[Path, float, float], None]] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    cancel_check: Callable[[], bool] = lambda: False,
    pause_event: Optional[threading.Event] = None,
) -> AudioExtractionResult:
    """Audio-only MP4 extraction -> 16 kHz mono PCM16 WAV segments with original video timestamps.
    Zero video frames are decoded."""
    import av

    started = time.monotonic()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    close_after = False
    if isinstance(source, (str, Path)):
        stream = Path(source).open("rb")
        close_after = True
    else:
        stream = source
        stream.seek(0)

    res = AudioExtractionResult()
    max_seg_samples = max(10, int(segment_seconds)) * AUDIO_SAMPLE_RATE

    try:
        with _open_media_container(stream) as container:
            duration = float(container.duration / av.time_base) if container.duration else 0.0
            res.duration = round(max(0.0, duration), 2)
            if not container.streams.audio:
                res.has_audio = False
                res.wall_seconds = round(time.monotonic() - started, 3)
                return res
            res.has_audio = True
            audio_stream = container.streams.audio[0]
            ranges = time_ranges if time_ranges else [(0.0, duration if duration > 0 else 1e9)]
            res.ranges_applied = [(round(a, 3), round(b, 3)) for a, b in ranges]
            total_target_sec = sum(max(0.1, (b - a) if b < 1e8 else max(duration - a, 1.0)) for a, b in ranges)
            processed = 0.0
            max_seen_sec = 0.0
            start_offset = (container.start_time or 0) / av.time_base

            for r_idx, (r_start, r_end) in enumerate(ranges):
                resampler = av.AudioResampler(format="s16", layout="mono", rate=AUDIO_SAMPLE_RATE)
                if cancel_check():
                    raise Problem("任务已取消")
                _wait_if_paused(pause_event, cancel_check)
                sought = False
                if r_start > 0.5 or r_idx > 0:
                    try:
                        container.seek(int((r_start + start_offset) * av.time_base), backward=True, any_frame=False)
                        sought = True
                    except av.FFmpegError:
                        try:
                            container.seek(0)
                        except av.FFmpegError:
                            pass

                wav_file = None
                wav_path: Optional[Path] = None
                wav_start_sec = r_start
                wav_samples = 0
                decoded_clock = r_start if sought else 0.0

                def flush_chunk(chunk_end_sec: float) -> None:
                    nonlocal wav_file, wav_path, wav_samples
                    if wav_file is not None and wav_path is not None:
                        wav_file.close()
                        wav_file = None
                        if wav_samples > 0:
                            res.files.append(wav_path)
                            if on_chunk_ready is not None:
                                on_chunk_ready(wav_path, wav_start_sec, chunk_end_sec)
                        else:
                            wav_path.unlink(missing_ok=True)
                        wav_path = None
                        wav_samples = 0

                try:
                    for packet in container.demux(audio_stream):
                        if cancel_check():
                            raise Problem("任务已取消")
                        _wait_if_paused(pause_event, cancel_check)
                        if packet.dts is None and packet.pts is None:
                            pkt_sec = decoded_clock
                        else:
                            raw_t = packet.pts if packet.pts is not None else packet.dts
                            pkt_sec = max(0.0, float(raw_t) * float(packet.time_base) - start_offset)
                        if pkt_sec > r_end + 1.5:
                            break
                        for frame in packet.decode():
                            f_dur = float(frame.samples) / float(frame.sample_rate or AUDIO_SAMPLE_RATE)
                            if frame.time is not None:
                                f_time = max(0.0, float(frame.time) - start_offset)
                                decoded_clock = f_time + f_dur
                            else:
                                f_time = decoded_clock
                                decoded_clock += f_dur
                            max_seen_sec = max(max_seen_sec, f_time + f_dur)
                            if f_time + f_dur < r_start:
                                continue
                            if f_time >= r_end:
                                break
                            for resampled in resampler.resample(frame):
                                arr = resampled.to_ndarray()
                                if arr.ndim > 1:
                                    arr = arr[0]
                                raw_bytes = arr.astype("<i2", copy=False).tobytes()
                                n_samples = resampled.samples
                                if wav_file is None:
                                    wav_start_sec = max(r_start, f_time)
                                    stamp_ms = int(round(wav_start_sec * 1000))
                                    candidate = output_dir / f"audio-{stamp_ms:012}.wav"
                                    while candidate.exists():
                                        stamp_ms += 1
                                        candidate = output_dir / f"audio-{stamp_ms:012}.wav"
                                    wav_path = candidate
                                    wav_file = wave.open(str(wav_path), "wb")
                                    wav_file.setparams((1, 2, AUDIO_SAMPLE_RATE, 0, "NONE", "NONE"))
                                    wav_samples = 0
                                wav_file.writeframes(raw_bytes)
                                wav_samples += n_samples
                                processed += n_samples / AUDIO_SAMPLE_RATE
                                if wav_samples >= max_seg_samples:
                                    flush_chunk(wav_start_sec + wav_samples / AUDIO_SAMPLE_RATE)
                                    if progress:
                                        pct = min(99.0, processed / max(total_target_sec, 0.1) * 100.0)
                                        progress(pct, f"音频提取 {pct:.0f}% · {int(wav_start_sec)}s")
                    # Flush resampler tail for this range
                    for tail in resampler.resample(None):
                        if wav_file is not None:
                            arr = tail.to_ndarray()
                            if arr.ndim > 1:
                                arr = arr[0]
                            wav_file.writeframes(arr.astype("<i2", copy=False).tobytes())
                            wav_samples += tail.samples
                    flush_chunk(wav_start_sec + wav_samples / AUDIO_SAMPLE_RATE)
                finally:
                    if wav_file is not None:
                        wav_file.close()
                        if wav_path and wav_samples == 0:
                            wav_path.unlink(missing_ok=True)
            if max_seen_sec > res.duration:
                res.duration = round(max_seen_sec, 2)
    except Problem:
        raise
    except (av.FFmpegError, OSError) as exc:
        raise Problem(friendly_media_error(exc, stage="音频轨道解码")) from None
    finally:
        if close_after:
            stream.close()

    res.processed_seconds = round(processed, 2)
    res.wall_seconds = round(time.monotonic() - started, 3)
    if isinstance(source, RangeFileIO):
        res.bytes_downloaded = source.bytes_downloaded
        res.total_size = source.total_size
        res.transfer_ratio = source.transfer_ratio
    if progress:
        progress(100.0, f"音频提取完成 · {len(res.files)} 段")
    return res


@dataclass
class SlideExtractionResult:
    files: list[dict[str, Any]] = field(default_factory=list)
    duration: float = 0.0
    decoded_frames: int = 0
    sampled_points: int = 0
    estimated_total_frames: int = 0
    skipped_blank_ranges: list[dict[str, Any]] = field(default_factory=list)
    skipped_duplicate_count: int = 0
    wall_seconds: float = 0.0


def extract_slides_sparse(
    source: Path | io.IOBase,
    output_dir: Path,
    *,
    time_ranges: list[tuple[float, float]] | None = None,
    base_interval: float = 3.0,
    min_interval: float = 1.5,
    max_interval: float = 10.0,
    diff_threshold: float = 0.02,
    jpeg_quality: int = 90,
    slide_offset_sec: float = 0.0,
    on_slide_ready: Optional[Callable[[Path, float], None]] = None,
    progress: Optional[Callable[[float, str], None]] = None,
    cancel_check: Callable[[], bool] = lambda: False,
    pause_event: Optional[threading.Event] = None,
    thread_count: int = 2,
) -> SlideExtractionResult:
    """True sparse PPT keyframe extraction using keyframe-anchored seeking + adaptive intervals.
    Dramatically reduces decoded frames compared to sequential full-video decode."""
    import av
    import cv2
    import numpy as np

    started = time.monotonic()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    close_after = False
    if isinstance(source, (str, Path)):
        stream = Path(source).open("rb")
        close_after = True
    else:
        stream = source
        stream.seek(0)

    res = SlideExtractionResult()
    base_interval = max(0.5, float(base_interval))
    min_interval = max(0.5, min(float(min_interval), base_interval))
    max_interval = max(base_interval, float(max_interval))

    try:
        with _open_media_container(stream) as container:
            v_streams = [s for s in container.streams.video if _is_real_video_stream(s)]
            if not v_streams:
                res.wall_seconds = round(time.monotonic() - started, 3)
                return res
            v_stream = v_streams[0]
            if v_stream.width * v_stream.height > 16_000_000:
                raise Problem("请先将视频缩小到 4K 以内")
            v_stream.thread_type = "AUTO"
            v_stream.thread_count = max(1, int(thread_count))
            duration = float(container.duration / av.time_base) if container.duration else 0.0
            fps = float(v_stream.average_rate) if v_stream.average_rate else 25.0
            res.duration = round(duration, 2)
            res.estimated_total_frames = int(duration * fps) if duration > 0 else int(v_stream.frames or 0)
            start_offset = (container.start_time or 0) / av.time_base

            ranges = time_ranges if time_ranges else [(0.0, max(duration, 0.1))]
            total_span = sum(max(0.1, b - a) for a, b in ranges)
            covered_span = 0.0

            saved_thumb: Optional[np.ndarray] = None
            saved_sharpness: float = 0.0
            prev_thumb: Optional[np.ndarray] = None
            blank_start: Optional[float] = None
            last_saved_ts: float = -999.0

            def grab_frame_at(target_sec: float) -> Optional[tuple[float, np.ndarray]]:
                """Seek to nearest keyframe <= target_sec and decode minimally to reach target_sec."""
                pts = int(max(0.0, target_sec + start_offset) * av.time_base)
                try:
                    container.seek(pts, backward=True, any_frame=False)
                except av.FFmpegError:
                    return None
                best_frame = None
                best_time = target_sec
                decoded_here = 0
                for frame in container.decode(v_stream):
                    res.decoded_frames += 1
                    decoded_here += 1
                    ft = max(0.0, float(frame.time or target_sec) - start_offset)
                    best_frame = frame
                    best_time = ft
                    # Stop as soon as we reach target_sec or after a bounded cap (e.g. 12 frames)
                    if ft >= target_sec - 0.15 or decoded_here >= 12:
                        break
                if best_frame is None:
                    return None
                return best_time, best_frame.to_ndarray(format="bgr24")

            for r_start, r_end in ranges:
                t = r_start
                interval = base_interval
                static_streak = 0
                while t <= r_end:
                    if cancel_check():
                        raise Problem("任务已取消")
                    _wait_if_paused(pause_event, cancel_check)
                    sample = grab_frame_at(t)
                    res.sampled_points += 1
                    if sample is not None:
                        actual_t, bgr = sample
                        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                        thumb = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
                        mean_lum = float(thumb.mean())
                        std_lum = float(thumb.std())
                        sharpness = float(cv2.Laplacian(thumb, cv2.CV_32F).var())

                        # Detect blank/black screen (static PPT has std > 6 and edges > 0)
                        is_blank = (mean_lum < 12.0 and std_lum < 6.0) or (std_lum < 3.0 and sharpness < 2.0)
                        if is_blank:
                            if blank_start is None:
                                blank_start = actual_t
                            prev_thumb = thumb
                            interval = min(max_interval, interval * 1.4)
                        else:
                            if blank_start is not None:
                                if actual_t - blank_start >= 3.0:
                                    res.skipped_blank_ranges.append({
                                        "start": round(blank_start, 2),
                                        "end": round(actual_t, 2),
                                        "kind": "blank_screen",
                                    })
                                blank_start = None

                            changed_from_prev = prev_thumb is None or Board.diff(thumb, prev_thumb) > diff_threshold
                            prev_thumb = thumb

                            if changed_from_prev:
                                static_streak = 0
                                interval = min_interval
                            else:
                                static_streak += 1
                                if static_streak >= 2:
                                    interval = min(max_interval, interval * 1.5)

                            is_new_slide = (
                                saved_thumb is None
                                or Board.diff(thumb, saved_thumb) >= max(0.012, diff_threshold * 0.8)
                            )
                            if is_new_slide and (actual_t - last_saved_ts >= 0.8 or saved_thumb is None):
                                aligned_t = max(0.0, actual_t + float(slide_offset_sec))
                                stamp_ms = int(round(aligned_t * 1000))
                                path = output_dir / f"board-{stamp_ms:012}.jpg"
                                while path.exists():
                                    stamp_ms += 1
                                    path = output_dir / f"board-{stamp_ms:012}.jpg"
                                ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])
                                if ok:
                                    path.write_bytes(encoded.tobytes())
                                    saved_thumb = thumb
                                    saved_sharpness = sharpness
                                    last_saved_ts = actual_t
                                    res.files.append({
                                        "path": path,
                                        "name": path.name,
                                        "timestampMs": stamp_ms,
                                        "originalTime": round(aligned_t, 2),
                                        "sharpness": round(sharpness, 2),
                                    })
                                    if on_slide_ready is not None:
                                        on_slide_ready(path, aligned_t)
                            else:
                                res.skipped_duplicate_count += 1

                    if progress:
                        cur_cov = covered_span + min(r_end - r_start, max(0.0, t - r_start))
                        pct = min(99.0, cur_cov / max(total_span, 0.1) * 100.0)
                        progress(pct, f"PPT 稀疏采样 {pct:.0f}% · 已提取 {len(res.files)} 张")
                    next_t = t + interval
                    if t < r_end and next_t > r_end and (r_end - t) > 0.6:
                        t = r_end
                    else:
                        t = next_t
                if blank_start is not None and r_end - blank_start >= 3.0:
                    res.skipped_blank_ranges.append({
                        "start": round(blank_start, 2),
                        "end": round(r_end, 2),
                        "kind": "blank_screen",
                    })
                    blank_start = None
                covered_span += max(0.0, r_end - r_start)
    except (av.FFmpegError, OSError) as exc:
        raise Problem(friendly_media_error(exc, stage="视频关键帧提取")) from None
    finally:
        if close_after:
            stream.close()

    res.wall_seconds = round(time.monotonic() - started, 3)
    if progress:
        progress(100.0, f"PPT 提取完成 · {len(res.files)} 张（仅解码 {res.decoded_frames} 帧）")
    return res
