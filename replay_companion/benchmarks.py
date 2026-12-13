"""Real historical speed tracker and honest processing-mode recommender.
Never fabricates speeds, durations, or savings ratios when history is absent."""
from __future__ import annotations

import os
from pathlib import Path
import threading
from typing import Any, Optional

from .engine import read, save

MAX_SAMPLES = 30


class SpeedHistory:
    """Stores actual measured wall-clock throughput per stage in data/speed_history.json."""

    def __init__(self, home: Path) -> None:
        self.path = Path(home) / "speed_history.json"
        self._lock = threading.RLock()
        self._data: dict[str, list[float]] = self._load()

    def _load(self) -> dict[str, list[float]]:
        if self.path.is_file():
            try:
                raw = read(self.path)
                if isinstance(raw, dict):
                    return {k: [float(x) for x in v if isinstance(x, (int, float)) and x > 0] for k, v in raw.items() if isinstance(v, list)}
            except (OSError, ValueError):
                pass
        return {}

    def _persist(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        save(self.path, self._data)

    def record_speed(self, metric: str, value: float) -> None:
        if not isinstance(value, (int, float)) or value <= 0:
            return
        with self._lock:
            bucket = self._data.setdefault(metric, [])
            bucket.append(round(float(value), 4))
            self._data[metric] = bucket[-MAX_SAMPLES:]
            self._persist()

    def record_stage(self, stage: str, media_seconds: float, wall_seconds: float) -> None:
        if media_seconds > 0 and wall_seconds > 0.01:
            # media seconds processed per 1 wall-clock second (e.g. 25.0 means 25x realtime)
            self.record_speed(f"{stage}_x", media_seconds / wall_seconds)

    def record_download(self, bytes_count: int, wall_seconds: float) -> None:
        if bytes_count > 0 and wall_seconds > 0.05:
            self.record_speed("download_bps", bytes_count / wall_seconds)

    def median(self, metric: str) -> Optional[float]:
        with self._lock:
            vals = sorted(self._data.get(metric, []))
        if not vals:
            return None
        mid = len(vals) // 2
        return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0

    def sample_count(self, metric: str) -> int:
        with self._lock:
            return len(self._data.get(metric, []))

    def summary(self) -> dict[str, Any]:
        with self._lock:
            keys = list(self._data.keys())
        return {
            "cpuCores": os.cpu_count() or 1,
            "metrics": {
                k: {"median": round(self.median(k) or 0.0, 3), "samples": self.sample_count(k)}
                for k in keys
            },
        }


def _fmt_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds <= 0:
        return "暂无法估算"
    sec = int(round(seconds))
    if sec < 60:
        return f"约 {sec} 秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"约 {mins} 分 {rem} 秒" if rem else f"约 {mins} 分钟"
    hrs, mins = divmod(mins, 60)
    return f"约 {hrs} 小时 {mins} 分"


def recommend_modes(
    history: SpeedHistory,
    *,
    duration: float = 0.0,
    size_bytes: int = 0,
    has_audio: bool = True,
    has_video: bool = True,
    supports_offline: bool = True,
    offline_reason: str = "",
    confirmed_playback_speed: Optional[float] = None,
) -> dict[str, Any]:
    """Recommend processing modes using ONLY real measured history; never fabricate numbers."""
    audio_x = history.median("audio_x")
    asr_x = history.median("asr_x")
    slides_x = history.median("slides_x")
    ocr_x = history.median("ocr_x")
    dl_bps = history.median("download_bps")

    dl_est: Optional[float] = (size_bytes / dl_bps) if (size_bytes > 0 and dl_bps and dl_bps > 0) else None

    fast_est: Optional[float] = None
    if supports_offline and duration > 0 and audio_x and asr_x:
        # Pipelined audio + ASR: dominated by max(audio, asr) plus small overhead
        fast_est = max(duration / audio_x, duration / asr_x) + (dl_est or 0.0)

    full_est: Optional[float] = None
    if supports_offline and duration > 0 and audio_x and asr_x and slides_x:
        # Parallel audio/ASR + slides/OCR
        audio_branch = max(duration / audio_x, duration / asr_x)
        slide_branch = duration / slides_x + (duration / ocr_x if ocr_x else 0.0)
        full_est = max(audio_branch, slide_branch) + (dl_est or 0.0)

    realtime_est: Optional[float] = None
    if duration > 0 and confirmed_playback_speed and confirmed_playback_speed > 0:
        realtime_est = duration / confirmed_playback_speed

    recommended = "fast_text" if supports_offline else "realtime_recording"
    if supports_offline and has_video and not has_audio:
        recommended = "full_multimedia"

    modes = [
        {
            "id": "fast_text",
            "name": "极速文字模式",
            "available": bool(supports_offline and has_audio),
            "recommended": recommended == "fast_text",
            "estimatedSeconds": round(fast_est, 1) if fast_est is not None else None,
            "estimateLabel": _fmt_eta(fast_est) if (supports_offline and has_audio) else ("缺少音轨" if supports_offline else "不支持离线解析"),
            "hasHistoricalData": fast_est is not None,
            "features": "音频优先独立解码 + 本地 ASR + 结构化文字笔记（跳过 PPT 与 OCR）",
        },
        {
            "id": "full_multimedia",
            "name": "完整图文模式",
            "available": bool(supports_offline),
            "recommended": recommended == "full_multimedia",
            "estimatedSeconds": round(full_est, 1) if full_est is not None else None,
            "estimateLabel": _fmt_eta(full_est) if supports_offline else "不支持离线解析",
            "hasHistoricalData": full_est is not None,
            "features": "音频转写 + 稀疏 PPT 关键帧 + 本地 OCR + 音画对齐 + 完整图文笔记",
        },
        {
            "id": "assets_only",
            "name": "仅保存素材模式",
            "available": bool(supports_offline),
            "recommended": False,
            "estimatedSeconds": round(dl_est, 1) if (supports_offline and dl_est is not None) else None,
            "estimateLabel": _fmt_eta(dl_est) if (supports_offline and dl_est is not None) else "暂无法估算",
            "hasHistoricalData": dl_est is not None,
            "features": "按需保存视频 / 音频 / 逐字稿 / PPT，不调用任何付费 AI 模型",
        },
        {
            "id": "realtime_recording",
            "name": "实时后台挂课",
            "available": True,
            "recommended": recommended == "realtime_recording",
            "estimatedSeconds": round(realtime_est, 1) if realtime_est is not None else None,
            "estimateLabel": (
                f"{_fmt_eta(realtime_est)}（基于已确认 {confirmed_playback_speed}× 播速）"
                if realtime_est is not None
                else "暂无法估算（需先确认播放器实际倍速与时长）"
            ),
            "hasHistoricalData": realtime_est is not None,
            "features": "兼容不支持离线 MP4 解析或受保护的播放平台",
        },
    ]

    return {
        "recommended": recommended,
        "supportsOffline": bool(supports_offline),
        "offlineReason": offline_reason,
        "cpuCores": os.cpu_count() or 1,
        "modes": modes,
        "history": history.summary(),
    }
