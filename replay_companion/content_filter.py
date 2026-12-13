"""Lightweight local classroom content filtering (energy/ZCR VAD, blank screens, ASR loop dedup).
Non-destructive: never deletes original video, never alters original timestamps, always restorable."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Any, Optional
import wave


from .engine import read, save

TRANSCRIPT_RE = re.compile(r"^\[(\d+(?:\.\d+)?)s\]\s*(.*)$")


def detect_silence_intervals(
    wav_files: list[Path],
    *,
    frame_ms: int = 100,
    rms_threshold: float = 0.008,
    min_edge_silence_sec: float = 8.0,
    min_mid_silence_sec: float = 18.0,
    total_duration: float = 0.0,
) -> list[dict[str, Any]]:
    """Lightweight energy + zero-crossing-rate VAD over 16 kHz mono PCM16 WAV segments.
    Conservative mid-lecture threshold (18s) protects normal teacher pauses from false removal."""
    import numpy as np

    silent_spans: list[tuple[float, float]] = []
    for path in sorted(wav_files):
        parts = path.stem.split("-")
        offset = int(parts[1]) / 1000.0 if len(parts) >= 2 and parts[1].isdigit() else 0.0
        try:
            with wave.open(str(path), "rb") as w:
                rate = w.getframerate()
                if w.getnchannels() != 1 or w.getsampwidth() != 2 or rate <= 0:
                    continue
                step = max(1, int(rate * frame_ms / 1000))
                raw = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        except (OSError, wave.Error):
            continue
        if raw.size < step:
            continue
        n_frames = raw.size // step
        frames = raw[:n_frames * step].reshape(n_frames, step)
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        # Zero-crossing rate helps distinguish quiet speech/fricative sounds from pure flat silence
        zcr = np.mean(np.abs(np.diff(np.signbit(frames), axis=1)), axis=1)
        is_silent = (rms < rms_threshold) & (zcr < 0.25)

        cur_start: Optional[float] = None
        for idx, flag in enumerate(is_silent):
            t0 = offset + idx * (frame_ms / 1000.0)
            t1 = t0 + (frame_ms / 1000.0)
            if flag:
                if cur_start is None:
                    cur_start = t0
            else:
                if cur_start is not None:
                    silent_spans.append((cur_start, t0))
                    cur_start = None
        if cur_start is not None:
            silent_spans.append((cur_start, offset + n_frames * (frame_ms / 1000.0)))

    # Merge contiguous spans across WAV chunk boundaries
    merged: list[tuple[float, float]] = []
    for s, e in sorted(silent_spans):
        if merged and s <= merged[-1][1] + 0.3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    results: list[dict[str, Any]] = []
    for s, e in merged:
        span = e - s
        if s <= 1.5 and span >= min_edge_silence_sec:
            results.append({
                "kind": "pre_class_waiting",
                "label": "课前等待静音",
                "start": round(s, 2),
                "end": round(e, 2),
                "reason": f"开场连续静音 {span:.1f} 秒",
            })
        elif total_duration > 0 and (total_duration - e) <= 2.0 and span >= min_edge_silence_sec:
            results.append({
                "kind": "post_class_silence",
                "label": "课后空白静音",
                "start": round(s, 2),
                "end": round(e, 2),
                "reason": f"结尾连续静音 {span:.1f} 秒",
            })
        elif span >= min_mid_silence_sec:
            kind = "intermission_break" if span >= 45.0 else "long_silence"
            label = "疑似课间休息" if span >= 45.0 else "长时间静音"
            results.append({
                "kind": kind,
                "label": label,
                "start": round(s, 2),
                "end": round(e, 2),
                "reason": f"连续无语音 {span:.1f} 秒（正常停顿 < {min_mid_silence_sec:.0f}s 不跳过）",
            })
    return results


def filter_asr_repetitions(
    lines: list[str],
    *,
    min_repeat: int = 3,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Identify obvious consecutive ASR repetition loops (>=3 identical lines) without losing the first line."""
    kept: list[str] = []
    skipped: list[dict[str, Any]] = []
    parsed: list[tuple[Optional[float], str, str]] = []
    for raw in lines:
        m = TRANSCRIPT_RE.match(raw.strip())
        if m:
            parsed.append((float(m.group(1)), m.group(2).strip(), raw))
        else:
            parsed.append((None, raw.strip(), raw))

    i = 0
    while i < len(parsed):
        t0, text0, raw0 = parsed[i]
        norm0 = re.sub(r"[\s，。！？、,.!?]+", "", text0)
        j = i + 1
        while j < len(parsed):
            norm_j = re.sub(r"[\s，。！？、,.!?]+", "", parsed[j][1])
            if norm0 and norm_j == norm0:
                j += 1
            else:
                break
        run_len = j - i
        if run_len >= min_repeat and len(norm0) >= 2:
            kept.append(raw0)
            removed_lines = [parsed[k][2] for k in range(i + 1, j)]
            start_t = parsed[i + 1][0] if parsed[i + 1][0] is not None else (t0 or 0.0)
            end_t = parsed[j - 1][0] if parsed[j - 1][0] is not None else start_t
            skipped.append({
                "kind": "asr_repetition",
                "label": "ASR 重复识别片段",
                "start": round(start_t, 2),
                "end": round(end_t, 2),
                "reason": f"连续重复识别 {run_len} 次「{text0[:24]}」，保留首条，可随时恢复",
                "originalLines": removed_lines,
            })
        else:
            for k in range(i, j):
                kept.append(parsed[k][2])
        i = j
    return kept, skipped


def run_content_filter(
    session_dir: Path,
    wav_files: list[Path],
    transcript_lines: list[str],
    *,
    blank_ranges: list[dict[str, Any]] | None = None,
    duplicate_slide_count: int = 0,
    total_duration: float = 0.0,
    enabled: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    """Run optional non-destructive content filter and persist filter_report.json."""
    session_dir = Path(session_dir)
    if not enabled:
        report = {
            "enabled": False,
            "updatedAt": datetime.now().astimezone().isoformat(),
            "duplicateSlidesSkipped": int(duplicate_slide_count),
            "segments": [],
            "rawTranscript": list(transcript_lines),
        }
        save(session_dir / "filter_report.json", report)
        return list(transcript_lines), report

    silences = detect_silence_intervals(wav_files, total_duration=total_duration)
    kept_lines, rep_segments = filter_asr_repetitions(transcript_lines)
    blanks = [
        {
            "kind": "blank_screen",
            "label": "无效黑屏/空白画面",
            "start": float(b.get("start", 0)),
            "end": float(b.get("end", 0)),
            "reason": "检测到纯黑或无内容空白帧（静态 PPT 已保留）",
        }
        for b in (blank_ranges or [])
    ]

    all_segments: list[dict[str, Any]] = []
    for idx, seg in enumerate(sorted([*silences, *blanks, *rep_segments], key=lambda x: x.get("start", 0.0)), 1):
        entry = {
            "id": f"flt-{idx:03d}",
            "restored": False,
            **seg,
        }
        all_segments.append(entry)

    report = {
        "enabled": True,
        "updatedAt": datetime.now().astimezone().isoformat(),
        "duplicateSlidesSkipped": int(duplicate_slide_count),
        "filteredDurationSec": round(
            sum(max(0.0, s["end"] - s["start"]) for s in all_segments if s["kind"] != "asr_repetition"), 2
        ),
        "segments": all_segments,
        "rawTranscript": list(transcript_lines),
    }
    save(session_dir / "filter_report.json", report)
    return kept_lines, report


def load_filter_report(session_dir: Path) -> Optional[dict[str, Any]]:
    p = Path(session_dir) / "filter_report.json"
    if not p.is_file():
        return None
    try:
        data = read(p)
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k != "rawTranscript"}
    except (OSError, ValueError):
        pass
    return None


def restore_filtered_segment(
    session_dir: Path,
    segment_id: Optional[str] = None,
    *,
    restore_all: bool = False,
) -> dict[str, Any]:
    """Restore one or all filtered segments into transcript.json without altering original video/timestamps."""
    session_dir = Path(session_dir)
    report_path = session_dir / "filter_report.json"
    if not report_path.is_file():
        return {"restored": 0, "segments": []}
    report = read(report_path)
    segments = report.get("segments") or []
    changed = 0
    restored_lines: list[str] = []
    for seg in segments:
        if restore_all or (segment_id and seg.get("id") == segment_id):
            if not seg.get("restored"):
                seg["restored"] = True
                changed += 1
                if seg.get("originalLines"):
                    restored_lines.extend(seg["originalLines"])
    if restored_lines:
        tr_path = session_dir / "transcript.json"
        existing = read(tr_path) if tr_path.is_file() else []
        merged = list(existing) + restored_lines

        def sort_key(line: str) -> float:
            m = TRANSCRIPT_RE.match(line.strip())
            return float(m.group(1)) if m else 1e12

        merged.sort(key=sort_key)
        save(tr_path, merged)
    report["updatedAt"] = datetime.now().astimezone().isoformat()
    save(report_path, report)
    return {
        "restored": changed,
        "segments": segments,
    }
