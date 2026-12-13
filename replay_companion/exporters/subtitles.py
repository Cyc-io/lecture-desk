"""Standard UTF-8 subtitle (SRT, WebVTT) and transcript (TXT, timestamped Markdown) exporters.

Key guarantees:
- Prioritizes original ASR timestamps and smartly splits overly long ASR runs by pauses, punctuation,
  and word boundaries without breaking numbers, units, formulas, or English words.
- Explicitly distinguishes original video/media time vs. recorded clock time; marks estimated
  alignment transparently when exact timestamps or video timeline mapping are unavailable.
- Enforces strict non-negative, monotonic, non-overlapping timestamps (`0 <= start < end <= next.start`).
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import re
from typing import Any, Optional

from replay_companion.intelligence.chapters import format_chapter_clock, load_chapters
from replay_companion.timeline import (
    DIRECT_TIMELINE_SOURCES,
    enrich_transcript_with_timeline,
    load_timeline,
)

from .common import (
    ExportError,
    output_root,
    publish_unique,
    safe_component,
    session_source_directory,
    temporary_file,
)

_ABBREV_RE = re.compile(r"\b(?:Dr|Prof|Mr|Mrs|Ms|St|Fig|Eq|No|Vol|Ref|vs|etc|e\.g|i\.e)\.$", re.IGNORECASE)
_STRONG_PUNCT = set("。！？!?；;")
_CLAUSE_PUNCT = set("，、：:,")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[./:_+-][A-Za-z0-9]+)*|\s+|.")


@dataclass
class SubtitleCue:
    index: int
    start: float
    end: float
    text: str
    recorded_time: Optional[float] = None
    original_video_time: Optional[float] = None
    estimated: bool = False
    alignment: str = "asr_exact"  # "asr_exact" | "estimated_split" | "recorded_fallback" | "estimated_uniform"


def _visual_units(text: str) -> float:
    """Measure subtitle visual width: CJK/wide chars ~1.0, ASCII ~0.55."""
    total = 0.0
    for ch in text:
        if ord(ch) < 128:
            total += 0.55
        else:
            total += 1.0
    return total


def _clean_subtitle_text(text: str) -> str:
    # Remove control characters while preserving CJK, Latin, digits, math/chemical symbols.
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _split_sentences(text: str) -> list[str]:
    """Split text into sentences without breaking decimals (3.14), abbreviations (Dr.), or formulas."""
    if not text:
        return []
    parts: list[str] = []
    buf: list[str] = []
    n = len(text)
    for i, ch in enumerate(text):
        buf.append(ch)
        is_break = False
        if ch in _STRONG_PUNCT:
            # Consume trailing closing quotes/brackets
            if i + 1 < n and text[i + 1] in "”’」』）)]\"'":
                continue
            is_break = True
        elif ch == ".":
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[i + 1] if i + 1 < n else ""
            # Never split inside decimals (3.14), version numbers, or domains
            if prev_ch.isdigit() and next_ch.isdigit():
                is_break = False
            elif next_ch and not next_ch.isspace() and ord(next_ch) < 128 and next_ch not in "\"')]}":
                is_break = False
            else:
                so_far = "".join(buf).strip()
                if not _ABBREV_RE.search(so_far):
                    is_break = True
        elif ch in "”’」』" and i > 0 and text[i - 1] in _STRONG_PUNCT:
            is_break = True
        if is_break:
            seg = "".join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_long_piece(text: str, max_units: float) -> list[str]:
    """Split an overly long sentence at clause punctuation or word boundaries."""
    if _visual_units(text) <= max_units:
        return [text]

    # Step 1: Try splitting at clause punctuation near balanced midpoint
    n = len(text)
    best_pos = None
    best_dist = float("inf")
    total_units = _visual_units(text)
    target_mid = total_units / 2.0
    running = 0.0
    for i, ch in enumerate(text):
        running += 0.55 if ord(ch) < 128 else 1.0
        if ch in _CLAUSE_PUNCT and 0 < i < n - 1:
            prev_ch = text[i - 1]
            next_ch = text[i + 1]
            # Do not split inside numbers like 1,000 or clocks like 12:30
            if ch in (",", ":") and prev_ch.isdigit() and next_ch.isdigit():
                continue
            left_u = running
            right_u = total_units - running
            if left_u >= 4.0 and right_u >= 4.0:
                dist = abs(left_u - target_mid)
                if dist < best_dist:
                    best_dist = dist
                    best_pos = i + 1
    if best_pos is not None:
        left = text[:best_pos].strip()
        right = text[best_pos:].strip()
        if left and right:
            return _split_long_piece(left, max_units) + _split_long_piece(right, max_units)

    # Step 2: Token-safe split (never splits inside an English word, number, or formula token)
    tokens = _TOKEN_RE.findall(text)
    out: list[str] = []
    cur: list[str] = []
    cur_u = 0.0
    for tok in tokens:
        tu = _visual_units(tok)
        if cur and cur_u + tu > max_units and cur_u >= 4.0:
            chunk = "".join(cur).strip()
            if chunk:
                out.append(chunk)
            cur = [tok.lstrip()] if tok.isspace() else [tok]
            cur_u = _visual_units("".join(cur))
        else:
            cur.append(tok)
            cur_u += tu
    rem = "".join(cur).strip()
    if rem:
        out.append(rem)
    return out or [text]


def split_text_for_subtitles(text: str, *, max_units: float = 26.0) -> list[str]:
    """Split a raw ASR transcript line into well-sized subtitle lines."""
    cleaned = _clean_subtitle_text(text)
    if not cleaned:
        return []
    if _visual_units(cleaned) <= max_units:
        return [cleaned]
    sentences = _split_sentences(cleaned)
    # Merge tiny adjacent sentences when combined fits comfortably
    merged: list[str] = []
    for sent in sentences:
        if merged and _visual_units(merged[-1]) + _visual_units(sent) + 0.5 <= max_units and _visual_units(sent) < 6.0:
            sep = " " if (ord(merged[-1][-1]) < 128 and ord(sent[0]) < 128) else ""
            merged[-1] = f"{merged[-1]}{sep}{sent}"
        else:
            merged.append(sent)
    result: list[str] = []
    for seg in merged:
        result.extend(_split_long_piece(seg, max_units))
    return [r for r in result if r]


def _format_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _format_vtt_time(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000.0)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def build_subtitle_cues(
    session: dict[str, Any],
    *,
    time_axis: str = "auto",
    max_units: float = 26.0,
    max_cue_duration: float = 7.0,
    min_cue_duration: float = 0.8,
) -> tuple[list[SubtitleCue], dict[str, Any]]:
    """Convert session transcript + timeline into strictly validated, non-overlapping SubtitleCues."""
    axis_req = str(time_axis or "auto").strip().lower()
    if axis_req not in ("auto", "original", "recorded"):
        raise ExportError("时间轴参数无效（可选 auto / original / recorded）")

    source_dir = session_source_directory(session)
    timeline = load_timeline(source_dir)
    source_type = str(session.get("source_type") or session.get("source") or "").lower()
    is_direct = source_type in DIRECT_TIMELINE_SOURCES
    duration = float(session.get("duration") or 0.0)
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0

    raw_transcript = session.get("transcript") or []
    enriched = enrich_transcript_with_timeline(raw_transcript, timeline, source_type)
    if not enriched:
        raise ExportError("该课程暂无逐字稿内容，无法导出字幕或逐字稿")

    has_any_orig = any(item.get("original_video_time") is not None for item in enriched)
    has_any_rec = any(item.get("recorded_time") is not None for item in enriched)

    if axis_req == "recorded":
        axis_used = "recorded"
        axis_label = "真实录制时间"
        axis_estimated = not has_any_rec
    elif has_any_orig:
        axis_used = "original_media" if is_direct else "original_video"
        axis_label = "原媒体时间轴" if is_direct else "原视频时间轴（时间轴映射）"
        axis_estimated = False
    elif has_any_rec:
        axis_used = "recorded_fallback"
        axis_label = "真实录制时间（未检测到原视频时间轴，估算对齐）"
        axis_estimated = True
    else:
        axis_used = "estimated_uniform"
        axis_label = "无原始时间戳（按总时长估算对齐）"
        axis_estimated = True

    def _pick_time(item: dict[str, Any]) -> Optional[float]:
        if axis_req == "recorded":
            t = item.get("recorded_time")
            if t is None:
                t = item.get("original_video_time")
        else:
            t = item.get("original_video_time")
            if t is None:
                t = item.get("recorded_time")
        if isinstance(t, (int, float)) and math.isfinite(t):
            return max(0.0, float(t))
        return None

    def _pick_end(item: dict[str, Any]) -> Optional[float]:
        raw_end = item.get("end_time", item.get("end"))
        if isinstance(raw_end, (int, float)) and math.isfinite(raw_end) and raw_end >= 0:
            return float(raw_end)
        return None

    # Pair each entry with its resolved start time
    resolved_rows: list[tuple[int, Optional[float], Optional[float], dict[str, Any]]] = []
    for idx, item in enumerate(enriched):
        t = _pick_time(item)
        end_t = _pick_end(item)
        resolved_rows.append((idx, t, end_t, item))

    # If completely missing timestamps, synthesize uniform timestamps
    if all(row[1] is None for row in resolved_rows):
        n_rows = len(resolved_rows)
        span = duration if duration > 0 else n_rows * 3.5
        step = span / max(1, n_rows)
        resolved_rows = [
            (idx, round(idx * step, 3), round((idx + 1) * step, 3), item)
            for idx, _, _, item in resolved_rows
        ]
    else:
        # Fill any isolated missing timestamp by interpolating between neighbors
        last_known = 0.0
        for i, (idx, t, end_t, item) in enumerate(resolved_rows):
            if t is None:
                resolved_rows[i] = (idx, last_known, end_t, item)
            else:
                last_known = t

    # Sort stably by start time so out-of-order raw entries cannot produce negative gaps
    resolved_rows.sort(key=lambda r: (r[1] if r[1] is not None else 0.0, r[0]))

    raw_cues: list[SubtitleCue] = []
    any_split_estimated = False

    for pos, (_, seg_start, explicit_end, item) in enumerate(resolved_rows):
        start_t = max(0.0, float(seg_start or 0.0))
        pieces = split_text_for_subtitles(item.get("text", ""), max_units=max_units)
        if not pieces:
            continue

        total_u = sum(max(1.0, _visual_units(p)) for p in pieces)
        natural_dur = max(min_cue_duration * len(pieces), min(max_cue_duration * len(pieces), total_u / 4.2 + 0.9))

        next_start: Optional[float] = None
        for nxt in resolved_rows[pos + 1:]:
            if nxt[1] is not None and nxt[1] > start_t + 0.05:
                next_start = float(nxt[1])
                break

        if explicit_end is not None and explicit_end > start_t + 0.05:
            seg_end = explicit_end
        elif next_start is not None:
            gap = next_start - start_t
            seg_end = start_t + min(gap, max(natural_dur, min(gap, max_cue_duration * len(pieces))))
        else:
            if duration > start_t + 0.2:
                seg_end = min(duration, start_t + natural_dur)
            else:
                seg_end = start_t + natural_dur

        seg_end = max(start_t + 0.05 * len(pieces), seg_end)
        rec_t = item.get("recorded_time")
        orig_t = item.get("original_video_time")

        if len(pieces) == 1:
            is_est = axis_estimated or (item.get("recorded_time") is None and item.get("original_video_time") is None)
            align = (
                "estimated_uniform" if axis_used == "estimated_uniform"
                else ("recorded_fallback" if axis_used == "recorded_fallback" else "asr_exact")
            )
            raw_cues.append(SubtitleCue(
                index=0,
                start=round(start_t, 3),
                end=round(seg_end, 3),
                text=pieces[0],
                recorded_time=rec_t,
                original_video_time=orig_t,
                estimated=is_est,
                alignment=align,
            ))
        else:
            any_split_estimated = True
            span = seg_end - start_t
            weights = [max(1.0, _visual_units(p)) for p in pieces]
            w_sum = sum(weights)
            cursor = start_t
            for p_idx, (piece, w) in enumerate(zip(pieces, weights)):
                sub_start = cursor
                sub_end = seg_end if p_idx == len(pieces) - 1 else (start_t + span * (sum(weights[:p_idx + 1]) / w_sum))
                sub_end = max(sub_start + 0.05, sub_end)
                raw_cues.append(SubtitleCue(
                    index=0,
                    start=round(sub_start, 3),
                    end=round(sub_end, 3),
                    text=piece,
                    recorded_time=round(rec_t + (sub_start - start_t), 2) if isinstance(rec_t, (int, float)) else None,
                    original_video_time=round(orig_t + (sub_start - start_t), 2) if isinstance(orig_t, (int, float)) else None,
                    estimated=True,
                    alignment="estimated_split" if not axis_estimated else axis_used,
                ))
                cursor = sub_end

    # Final strict validation pass: non-negative, strictly monotonic, zero overlap, positive duration
    validated: list[SubtitleCue] = []
    for cue in raw_cues:
        s = max(0.0, round(float(cue.start), 3))
        e = max(s + 0.05, round(float(cue.end), 3))
        if validated:
            prev = validated[-1]
            if s < prev.end:
                # Prefer trimming previous cue end cleanly if room allows
                if s >= prev.start + 0.05:
                    prev.end = s
                else:
                    s = prev.end
            if e <= s:
                e = round(s + 0.05, 3)
        cue.index = len(validated) + 1
        cue.start = s
        cue.end = e
        validated.append(cue)

    meta = {
        "course": str(session.get("course") or "未命名课程"),
        "sessionId": session.get("session_id") or "",
        "sourceType": source_type or "unknown",
        "timeAxisRequested": axis_req,
        "timeAxisUsed": axis_used,
        "timeAxisLabel": axis_label,
        "hasTimeline": bool(timeline),
        "estimatedAlignment": bool(axis_estimated or any_split_estimated),
        "axisEstimated": bool(axis_estimated),
        "splitEstimated": bool(any_split_estimated),
        "cueCount": len(validated),
        "duration": round(duration, 2),
    }
    return validated, meta


def _require_exportable_session(library, session_id: str) -> dict[str, Any]:
    session = library.get_session(session_id)
    if session.get("deleted_at"):
        raise ExportError("回收站中的课程不能直接导出")
    return session


def _write_text_export(destination: str | Path, stem: str, suffix: str, content: str) -> Path:
    root = output_root(destination)
    temp = temporary_file(root, suffix)
    try:
        temp.write_text(content, encoding="utf-8", newline="\n")
        return publish_unique(temp, root, stem, suffix)
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def render_srt(cues: list[SubtitleCue]) -> str:
    blocks = [
        f"{cue.index}\n{_format_srt_time(cue.start)} --> {_format_srt_time(cue.end)}\n{cue.text}"
        for cue in cues
    ]
    return "\n\n".join(blocks) + "\n"


def render_vtt(cues: list[SubtitleCue], meta: dict[str, Any]) -> str:
    align_note = "estimated" if meta.get("estimatedAlignment") else "asr_exact"
    header = [
        "WEBVTT",
        f"NOTE Course: {meta.get('course', '')} | TimeAxis: {meta.get('timeAxisUsed', '')} ({meta.get('timeAxisLabel', '')}) | Alignment: {align_note}",
    ]
    blocks = ["\n".join(header)]
    for cue in cues:
        blocks.append(f"{cue.index}\n{_format_vtt_time(cue.start)} --> {_format_vtt_time(cue.end)}\n{cue.text}")
    return "\n\n".join(blocks) + "\n"


def render_transcript_txt(cues: list[SubtitleCue], meta: dict[str, Any]) -> str:
    """Render clean plain-text transcript grouped into readable paragraphs."""
    paragraphs: list[str] = []
    buf: list[str] = []
    prev_end = 0.0
    char_count = 0
    for cue in cues:
        gap = cue.start - prev_end if buf else 0.0
        if buf and (gap >= 15.0 or char_count >= 240):
            paragraphs.append(" ".join(buf) if all(ord(c) < 128 for c in buf[-1][-1:]) else "".join(buf))
            buf = []
            char_count = 0
        text = cue.text
        if buf and ord(buf[-1][-1]) < 128 and ord(text[0]) < 128:
            buf.append(" " + text)
        else:
            buf.append(text)
        char_count += len(text)
        prev_end = cue.end
    if buf:
        paragraphs.append("".join(buf))
    return "\n\n".join(paragraphs) + "\n"


def render_transcript_markdown(
    cues: list[SubtitleCue],
    meta: dict[str, Any],
    *,
    chapters: Optional[list[dict[str, Any]]] = None,
) -> str:
    title = meta.get("course") or "未命名课程"
    lines = [
        f"# {title} — 课堂逐字稿",
        "",
        f"- 时间轴基准：{meta.get('timeAxisLabel', '')}",
        f"- 对齐状态：{'含估算对齐（长句拆分或缺少原视频时间轴）' if meta.get('estimatedAlignment') else 'ASR 原始时间戳'}",
        f"- 字幕/逐字稿条目：{len(cues)} 条",
        "",
    ]

    sorted_ch = sorted(
        [c for c in (chapters or []) if isinstance(c, dict) and isinstance(c.get("startTime"), (int, float))],
        key=lambda c: float(c["startTime"]),
    )
    ch_idx = 0

    for cue in cues:
        while ch_idx < len(sorted_ch) and float(sorted_ch[ch_idx]["startTime"]) <= cue.start + 0.5:
            ch = sorted_ch[ch_idx]
            lines.append(f"## {format_chapter_clock(ch['startTime'])} {ch.get('title', '')}")
            lines.append("")
            ch_idx += 1

        primary_clock = format_chapter_clock(cue.start)
        axis_tag = "原视频" if meta.get("timeAxisUsed") in ("original_video", "original_media") else "录制"
        stamp_bits = [f"{axis_tag} {primary_clock}"]
        if (
            meta.get("timeAxisUsed") == "original_video"
            and isinstance(cue.recorded_time, (int, float))
            and abs(cue.recorded_time - cue.start) >= 2.0
        ):
            stamp_bits.append(f"录制 {format_chapter_clock(cue.recorded_time)}")
        if cue.estimated:
            stamp_bits.append("估算")
        lines.append(f"- `[{' · '.join(stamp_bits)}]` {cue.text}")

    return "\n".join(lines).rstrip() + "\n"


def export_srt(library, session_id: str, destination: str | Path, *, time_axis: str = "auto") -> tuple[Path, dict[str, Any]]:
    session = _require_exportable_session(library, session_id)
    cues, meta = build_subtitle_cues(session, time_axis=time_axis)
    stem = f"{safe_component(session['course'])}-{session_id[:8]}"
    path = _write_text_export(destination, stem, ".srt", render_srt(cues))
    return path, meta


def export_vtt(library, session_id: str, destination: str | Path, *, time_axis: str = "auto") -> tuple[Path, dict[str, Any]]:
    session = _require_exportable_session(library, session_id)
    cues, meta = build_subtitle_cues(session, time_axis=time_axis)
    stem = f"{safe_component(session['course'])}-{session_id[:8]}"
    path = _write_text_export(destination, stem, ".vtt", render_vtt(cues, meta))
    return path, meta


def export_transcript_txt(library, session_id: str, destination: str | Path, *, time_axis: str = "auto") -> tuple[Path, dict[str, Any]]:
    session = _require_exportable_session(library, session_id)
    cues, meta = build_subtitle_cues(session, time_axis=time_axis)
    stem = f"{safe_component(session['course'])}-{session_id[:8]}-transcript"
    path = _write_text_export(destination, stem, ".txt", render_transcript_txt(cues, meta))
    return path, meta


def export_transcript_markdown(library, session_id: str, destination: str | Path, *, time_axis: str = "auto") -> tuple[Path, dict[str, Any]]:
    session = _require_exportable_session(library, session_id)
    cues, meta = build_subtitle_cues(session, time_axis=time_axis)
    source_dir = session_source_directory(session)
    chapters = load_chapters(source_dir).get("chapters") or []
    stem = f"{safe_component(session['course'])}-{session_id[:8]}-transcript"
    path = _write_text_export(destination, stem, ".md", render_transcript_markdown(cues, meta, chapters=chapters))
    return path, meta
