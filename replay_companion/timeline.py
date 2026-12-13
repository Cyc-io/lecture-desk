"""Dual-timeline alignment between local recording clock and original video playback."""

from __future__ import annotations

import json
import math
import os
import re
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

_TRANSCRIPT_TS_RE = re.compile(r"^\s*\[([0-9]+(?:\.[0-9]+)?)s\]\s*(.*)$")
DIRECT_TIMELINE_SOURCES = frozenset({
    "mp4",
    "audio",
    "local_audio",
    "local_video",
    "local_media",
    "offline_cloud",
})


def _clean_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num >= 0 else None


class TimelineTracker:
    """Thread-safe recorder of (recordedTime, videoTime, rate, paused) anchor points."""

    def __init__(self, initial_points: Optional[Iterable[dict[str, Any]]] = None) -> None:
        self._lock = threading.Lock()
        self._points: list[dict[str, Any]] = []
        if initial_points:
            for item in initial_points:
                if not isinstance(item, dict):
                    continue
                rec = _clean_float(item.get("recordedTime"))
                vid = _clean_float(item.get("videoTime"))
                rate = _clean_float(item.get("rate"))
                if rec is not None and vid is not None:
                    self._points.append({
                        "recordedTime": round(rec, 3),
                        "videoTime": round(vid, 3),
                        "rate": round(rate if rate is not None else 1.0, 3),
                        "paused": bool(item.get("paused", False)),
                    })

    def record(self, recorded_time: float, video_time: float, rate: Optional[float], paused: bool) -> None:
        rec = _clean_float(recorded_time)
        vid = _clean_float(video_time)
        if rec is None or vid is None:
            return
        spd = _clean_float(rate)
        spd = spd if spd is not None and spd > 0 else 1.0
        paused_flag = bool(paused)
        with self._lock:
            if not self._points:
                self._points.append({
                    "recordedTime": round(rec, 3),
                    "videoTime": round(vid, 3),
                    "rate": round(spd, 3),
                    "paused": paused_flag,
                })
                return
            last = self._points[-1]
            dt_rec = rec - last["recordedTime"]
            if dt_rec < 0:
                return
            expected_vid = last["videoTime"] + (0.0 if last["paused"] else dt_rec * last["rate"])
            jumped = abs(vid - expected_vid) >= 2.0
            state_changed = paused_flag != last["paused"] or abs(spd - last["rate"]) >= 0.05
            periodic = dt_rec >= 10.0
            if state_changed or jumped or periodic:
                self._points.append({
                    "recordedTime": round(rec, 3),
                    "videoTime": round(vid, 3),
                    "rate": round(spd, 3),
                    "paused": paused_flag,
                })

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._points]


def save_timeline(directory: Path, points: list[dict[str, Any]]) -> None:
    if not points:
        return
    path = Path(directory) / "timeline.json"
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(points, ensure_ascii=False))
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def load_timeline(directory: Path) -> list[dict[str, Any]]:
    path = Path(directory) / "timeline.json"
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        result = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            rec = _clean_float(item.get("recordedTime"))
            vid = _clean_float(item.get("videoTime"))
            if rec is None or vid is None:
                continue
            rate = _clean_float(item.get("rate"))
            result.append({
                "recordedTime": rec,
                "videoTime": vid,
                "rate": rate if rate is not None and rate > 0 else 1.0,
                "paused": bool(item.get("paused", False)),
            })
        result.sort(key=lambda p: p["recordedTime"])
        return result
    except (OSError, ValueError):
        return []


def map_recorded_to_video(points: list[dict[str, Any]], recorded_time: Optional[float]) -> Optional[float]:
    """Map a recording-clock timestamp (seconds) to original video playback seconds."""
    rec = _clean_float(recorded_time)
    if rec is None or not points:
        return None
    if rec <= points[0]["recordedTime"]:
        first = points[0]
        dt = first["recordedTime"] - rec
        if first["paused"]:
            return round(first["videoTime"], 2)
        return round(max(0.0, first["videoTime"] - dt * first["rate"]), 2)
    for index in range(len(points) - 1):
        a = points[index]
        b = points[index + 1]
        if a["recordedTime"] <= rec <= b["recordedTime"]:
            span = b["recordedTime"] - a["recordedTime"]
            if span <= 1e-6:
                return round(a["videoTime"], 2)
            dt = rec - a["recordedTime"]
            if a["paused"]:
                return round(a["videoTime"], 2)
            # Detect discontinuous user seek between anchors.
            expected = a["videoTime"] + span * a["rate"]
            if abs(b["videoTime"] - expected) > max(4.0, span * 0.5):
                return round(a["videoTime"] + dt * a["rate"], 2)
            frac = dt / span
            return round(max(0.0, a["videoTime"] + frac * (b["videoTime"] - a["videoTime"])), 2)
    last = points[-1]
    dt = rec - last["recordedTime"]
    if last["paused"]:
        return round(last["videoTime"], 2)
    return round(max(0.0, last["videoTime"] + dt * last["rate"]), 2)


def enrich_transcript_with_timeline(
    transcript: Iterable[Any],
    points: list[dict[str, Any]],
    source_type: str = "",
) -> list[dict[str, Any]]:
    """Convert raw transcript strings/dicts to structured segments with optional original_video_time."""
    is_direct = str(source_type or "").lower() in DIRECT_TIMELINE_SOURCES
    result: list[dict[str, Any]] = []
    for index, item in enumerate(transcript or ()):
        if isinstance(item, str):
            text = item.strip()
            match = _TRANSCRIPT_TS_RE.match(text)
            recorded = float(match.group(1)) if match else None
            body = match.group(2).strip() if match else text
            if not body:
                continue
            orig = recorded if is_direct else map_recorded_to_video(points, recorded)
            entry: dict[str, Any] = {"id": f"transcript:{index + 1:04d}", "text": body}
            if recorded is not None:
                entry["recorded_time"] = round(recorded, 2)
            if orig is not None:
                entry["original_video_time"] = round(orig, 2)
                entry["time_basis"] = "media" if is_direct else "timeline_mapped"
            elif recorded is not None:
                entry["time_basis"] = "recorded_only"
            result.append(entry)
        elif isinstance(item, dict):
            text = str(item.get("text", item.get("content", ""))).strip()
            if not text:
                continue
            recorded = _clean_float(item.get("recorded_time", item.get("timestamp", item.get("start"))))
            if recorded is None and item.get("timestampMs") is not None:
                ms = _clean_float(item.get("timestampMs"))
                recorded = ms / 1000.0 if ms is not None else None
            orig = _clean_float(item.get("original_video_time", item.get("originalTime")))
            if orig is None:
                orig = recorded if is_direct else map_recorded_to_video(points, recorded)
            entry = dict(item)
            entry.setdefault("id", f"transcript:{index + 1:04d}")
            entry["text"] = text
            if recorded is not None:
                entry["recorded_time"] = round(recorded, 2)
            if orig is not None:
                entry["original_video_time"] = round(orig, 2)
                entry.setdefault("time_basis", "media" if is_direct else "timeline_mapped")
            elif recorded is not None:
                entry.setdefault("time_basis", "recorded_only")
            result.append(entry)
    return result


def enrich_frames_with_timeline(
    frames: Iterable[dict[str, Any]],
    points: list[dict[str, Any]],
    source_type: str = "",
) -> list[dict[str, Any]]:
    """Attach original_video_time (seconds) and stable frame IDs to keyframe dicts."""
    is_direct = str(source_type or "").lower() in DIRECT_TIMELINE_SOURCES
    enriched: list[dict[str, Any]] = []
    for index, frame in enumerate(frames or ()):
        if not isinstance(frame, dict):
            continue
        copy = dict(frame)
        ms = _clean_float(copy.get("timestampMs", copy.get("timestamp_ms")))
        recorded = (ms / 1000.0) if ms is not None else _clean_float(copy.get("recorded_time"))
        orig = _clean_float(copy.get("original_video_time", copy.get("originalTime")))
        if orig is None and recorded is not None:
            orig = recorded if is_direct else map_recorded_to_video(points, recorded)
        if orig is not None:
            copy["original_video_time"] = round(orig, 2)
        copy.setdefault("id", f"frame:{index + 1:03d}")
        copy.setdefault("page_number", index + 1)
        enriched.append(copy)
    return enriched
