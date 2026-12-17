"""Automatic and user-editable lecture chapters on the original media timeline.

Supports:
1. Zero-extra-API extraction of structured JSON chapters piggybacked onto final note merge.
2. Strict schema, bounds, monotonic-order, and over-segmentation validation with safe fallback.
3. Pure offline / no-API-key rule-based chaptering from PPT/OCR slides, transcript cues, and note headings.
4. User manual edits persisted atomically in session_dir/chapters.json.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Iterable, Optional

from ..provider import Problem
from ..timeline import enrich_frames_with_timeline, enrich_transcript_with_timeline


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, value: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(value, ensure_ascii=False, indent=2))
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)

CHAPTERS_FENCE_RE = re.compile(
    r"(?:\r?\n)*```lecture-chapters\s*\r?\n(.*?)\r?\n```\s*",
    re.IGNORECASE | re.DOTALL,
)
_CLOCK_STRICT_RE = re.compile(r"^(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,3}):(?P<s>\d{2}(?:\.\d+)?)$")
_LEADING_TS_RE = re.compile(r"^(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*[-–—:·]*\s*)")
_MD_HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$", re.MULTILINE)
_CITATION_TIME_RE = re.compile(r"(?:课堂|PPT|打点|视频)\s*(\d{1,2}:\d{2}(?::\d{2})?)")
_TRANSITION_RE = re.compile(
    r"(?:上节课回顾|回顾一下|复习一下|接下来(?:我们|来看|讲|进入)|下面(?:我们|来看|讲|介绍)|"
    r"第[一二三四五六七八九十\d]+[章节部分讲节]|首先(?:我们)?(?:来看|讲|介绍)|"
    r"最后(?:我们)?(?:总结|来看|讲)|总结一下|小结一下|典型例题|举个例子|案例分析|"
    r"\b(?:part|section|chapter)\s*\d+\b|\b(?:summary|review|overview|introduction)\b)",
    re.IGNORECASE,
)
_BOILERPLATE_SLIDE_RE = re.compile(
    r"^(?:第?\s*\d+\s*[/／]\s*\d+\s*页?|page\s*\d+|p\.?\s*\d+|目录|contents|outline|thank\s*you|谢谢|提问|q&a|\d+)$",
    re.IGNORECASE,
)


def parse_strict_timestamp(value: Any) -> Optional[float]:
    """Parse non-negative seconds or MM:SS / HH:MM:SS strictly (rejects negative, NaN, out-of-range clock fields)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return round(num, 2) if (math.isfinite(num) and num >= 0.0) else None
    text = str(value).strip()
    if not text or text.startswith("-"):
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        num = float(text)
        return round(num, 2) if (math.isfinite(num) and num >= 0.0) else None
    m = _CLOCK_STRICT_RE.fullmatch(text)
    if not m:
        return None
    hours = int(m.group("h")) if m.group("h") is not None else 0
    minutes = int(m.group("m"))
    seconds = float(m.group("s"))
    if seconds >= 60.0:
        return None
    if m.group("h") is not None and minutes >= 60:
        return None
    total = hours * 3600.0 + minutes * 60.0 + seconds
    return round(total, 2) if (math.isfinite(total) and total >= 0.0) else None


def format_chapter_clock(seconds: float) -> str:
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def clean_chapter_title(raw: Any, *, max_len: int = 24) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"^[#*\-\d.、)\s]+", "", text).strip()
    text = _LEADING_TS_RE.sub("", text).strip()
    text = re.sub(r"[`*_~<>]", "", text)
    text = re.sub(r"\s+", " ", text).strip(" ：:，,。.;；|-—")
    if len(text) > max_len:
        # Try cutting cleanly at punctuation or space near limit
        cut = text[:max_len]
        for sep in ("，", "、", "：", " ", "-", "·"):
            pos = cut.rfind(sep)
            if pos >= max(6, max_len // 2):
                cut = cut[:pos]
                break
        text = cut.strip(" ：:，,。.;；|-—")
    return text


def _normalize_title_key(title: str) -> str:
    return re.sub(r"[\s\-_·:：，,。.;；!！?？()（）【】\[\]]+", "", title.lower())


def _default_min_gap(duration: float) -> float:
    if duration >= 600:
        return min(60.0, max(25.0, duration / 20.0))
    if duration >= 120:
        return max(15.0, duration / 16.0)
    if duration >= 20:
        return 4.0
    return 1.5


def _finalize_chapters(items: list[dict[str, Any]], *, duration: float, source: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        start = round(max(0.0, float(item["startTime"])), 2)
        if idx + 1 < len(items):
            end = round(max(start, float(items[idx + 1]["startTime"])), 2)
        elif duration > 0:
            end = round(max(start, float(duration)), 2)
        else:
            end = start
        result.append({
            "id": f"ch-{idx + 1:02d}",
            "startTime": start,
            "endTime": end,
            "title": item["title"],
            "heading": str(item.get("heading") or "").strip(),
            "summary": str(item.get("summary") or "").strip()[:120],
            "source": str(item.get("source") or source),
        })
    return result


def extract_chapters_block(markdown: str) -> tuple[str, Optional[str]]:
    """Strip an embedded ```lecture-chapters ... ``` block from note Markdown and return (clean_md, raw_json)."""
    if not isinstance(markdown, str) or not markdown:
        return markdown or "", None
    match = CHAPTERS_FENCE_RE.search(markdown)
    if not match:
        return markdown, None
    raw_json = match.group(1).strip()
    cleaned = (markdown[:match.start()] + markdown[match.end():]).strip()
    return cleaned, raw_json


def parse_and_validate_ai_chapters(
    raw_json: str,
    *,
    duration: float = 0.0,
    max_chapters: int = 15,
    min_gap_sec: Optional[float] = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Strictly validate AI-produced chapter JSON.
    Rejects malformed JSON, negative/out-of-bounds/out-of-order timestamps, and duplicate/over-segmented titles."""
    warnings: list[str] = []
    if not isinstance(raw_json, str) or not raw_json.strip():
        return [], ["AI 未返回章节 JSON，已降级为规则划分"]

    payload_text = raw_json.strip()
    if payload_text.startswith("```"):
        payload_text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", payload_text)
        payload_text = re.sub(r"\s*```$", "", payload_text).strip()

    try:
        parsed = json.loads(payload_text)
    except ValueError:
        # Attempt single conservative recovery for trailing commas only
        repaired = re.sub(r",\s*([}\]])", r"\1", payload_text)
        try:
            parsed = json.loads(repaired)
        except ValueError:
            return [], ["AI 章节 JSON 解析失败，已降级为规则划分"]

    if isinstance(parsed, dict) and isinstance(parsed.get("chapters"), list):
        raw_list = parsed["chapters"]
    elif isinstance(parsed, list):
        raw_list = parsed
    else:
        return [], ["AI 章节输出不是合法数组，已降级为规则划分"]

    gap = float(min_gap_sec) if min_gap_sec is not None else _default_min_gap(duration)
    accepted: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    invalid_count = 0
    out_of_order_count = 0
    out_of_bounds_count = 0

    for entry in raw_list:
        if not isinstance(entry, dict):
            invalid_count += 1
            continue
        raw_t = entry.get("startTime", entry.get("start", entry.get("timestamp", entry.get("time"))))
        ts = parse_strict_timestamp(raw_t)
        if ts is None:
            invalid_count += 1
            continue
        if duration > 0 and ts > duration + 1.0:
            out_of_bounds_count += 1
            continue
        if duration > 0 and ts > duration:
            ts = round(duration, 2)

        if accepted and ts < accepted[-1]["startTime"] - 0.01:
            out_of_order_count += 1
            continue

        title = clean_chapter_title(entry.get("title") or entry.get("name") or "")
        if not title:
            invalid_count += 1
            continue
        norm_key = _normalize_title_key(title)
        if not norm_key or norm_key in seen_titles:
            continue

        if accepted and (ts - accepted[-1]["startTime"]) < gap:
            continue

        seen_titles.add(norm_key)
        accepted.append({
            "startTime": ts,
            "title": title,
            "heading": str(entry.get("heading") or "").strip()[:60],
            "summary": str(entry.get("summary") or "").strip()[:120],
            "source": "ai",
        })
        if len(accepted) >= max_chapters:
            break

    if out_of_bounds_count:
        warnings.append(f"已过滤 {out_of_bounds_count} 条超出视频时长的 AI 章节时间点")
    if out_of_order_count:
        warnings.append(f"已过滤 {out_of_order_count} 条乱序 AI 章节时间点")
    if invalid_count:
        warnings.append(f"已过滤 {invalid_count} 条格式异常的 AI 章节项")

    # If the model output was heavily corrupted (majority invalid/out-of-order), signal fallback
    total_raw = len(raw_list)
    if not accepted or (total_raw >= 3 and (out_of_order_count + out_of_bounds_count) > len(accepted)):
        warnings.append("AI 章节时间轴可靠性不足，已自动降级为本地规则章节")
        return [], warnings

    return _finalize_chapters(accepted, duration=duration, source="ai"), warnings


def _noisy_title(text: str) -> bool:
    # OCR fragments from classroom cameras often alternate isolated glyphs and zeros.
    if re.search(r"[一-鿿]", text):
        compact = re.sub(r"\s+", "", text)
        if re.search(r"[0Oo]{2,}[a-zA-Z]+[0Oo]+", compact):
            return True
        if re.search(r"(?<!\d)[0Oo]{2,}(?!\d)", compact) and not re.search(r"[一-鿿]{4}", compact):
            return True
        if len(re.findall(r"(?<![一-鿿])[一-鿿](?![一-鿿])", text)) >= 3:
            return True
        if re.search(r"[0Oo]", text) and re.search(r"""['"“”@《]""", text):
            return True
    return "�" in text


def _extract_slide_title(ocr_text: str) -> str:
    for line in str(ocr_text or "").splitlines():
        cleaned = clean_chapter_title(line, max_len=22)
        if len(cleaned) >= 2 and not _noisy_title(cleaned) and not _BOILERPLATE_SLIDE_RE.fullmatch(cleaned):
            return cleaned
    return ""


def _extract_clause_title(text: str, *, max_len: int = 18) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    # Strip leading filler phrases to keep chapter titles crisp
    raw = re.sub(
        r"^(?:好[，,。.\s]*|那么[，,。\s]*|那[，,。\s]*|同学们[，,。\s]*|大家(?:看|来看)[，,。\s]*|"
        r"现在(?:我们)?|接下来(?:我们)?|下面(?:我们)?|今天(?:我们)?(?:主要)?(?:来)?讲(?:一下)?)",
        "",
        raw,
    ).strip()
    first = re.split(r"[。！？!?；;\n]", raw, maxsplit=1)[0].strip()
    if len(first) > max_len:
        parts = re.split(r"[，,、：:]", first)
        if parts and len(parts[0].strip()) >= 4:
            first = parts[0].strip()
    return clean_chapter_title(first, max_len=max_len)


def generate_rule_chapters(
    *,
    transcript: Iterable[Any] = (),
    ocr_items: Iterable[dict[str, Any]] = (),
    frames: Iterable[dict[str, Any]] = (),
    note_markdown: str = "",
    timeline: Optional[list[dict[str, Any]]] = None,
    source_type: str = "",
    duration: float = 0.0,
    max_chapters: int = 12,
    min_gap_sec: Optional[float] = None,
) -> list[dict[str, Any]]:
    """Offline / no-API-key chaptering using PPT/OCR changes, note headings, and transcript cues."""
    points = list(timeline or [])
    tr_aligned = enrich_transcript_with_timeline(transcript or (), points, source_type)
    fr_aligned = enrich_frames_with_timeline(frames or (), points, source_type)

    def _tr_time(item: dict[str, Any]) -> Optional[float]:
        t = item.get("original_video_time")
        if t is None:
            t = item.get("recorded_time")
        return float(t) if isinstance(t, (int, float)) and math.isfinite(t) and t >= 0 else None

    def _frame_time(item: dict[str, Any]) -> Optional[float]:
        t = item.get("original_video_time")
        if t is None:
            ms = item.get("timestampMs", item.get("timestamp_ms"))
            if isinstance(ms, (int, float)) and math.isfinite(ms) and ms >= 0:
                t = float(ms) / 1000.0
            else:
                t = item.get("timestamp", item.get("recorded_time"))
        return float(t) if isinstance(t, (int, float)) and math.isfinite(t) and t >= 0 else None

    max_observed = float(duration or 0.0)
    for item in tr_aligned:
        t = _tr_time(item)
        if t is not None and t > max_observed:
            max_observed = t
    for item in fr_aligned:
        t = _frame_time(item)
        if t is not None and t > max_observed:
            max_observed = t
    for item in (ocr_items or ()):
        if isinstance(item, dict):
            t = _frame_time(item)
            if t is not None and t > max_observed:
                max_observed = t
    effective_dur = float(duration) if duration > 0 else max_observed
    gap = float(min_gap_sec) if min_gap_sec is not None else _default_min_gap(effective_dur)

    candidates: list[dict[str, Any]] = []

    # Signal 1: OCR / PPT slide changes
    ocr_list = [x for x in (ocr_items or ()) if isinstance(x, dict)]
    if ocr_list:
        for idx, item in enumerate(ocr_list):
            ts = _frame_time(item)
            if ts is None:
                continue
            if duration > 0 and ts > duration + 1.0:
                continue
            title = _extract_slide_title(item.get("text") or "")
            if not title:
                title = f"PPT 第 {idx + 1} 页"
            candidates.append({
                "startTime": min(ts, duration) if duration > 0 else ts,
                "title": title,
                "heading": "",
                "priority": 3,
            })
    elif fr_aligned:
        for idx, fr in enumerate(fr_aligned):
            ts = _frame_time(fr)
            if ts is None or (duration > 0 and ts > duration + 1.0):
                continue
            title = _extract_slide_title(fr.get("ocr_text") or fr.get("slide_text") or "") or f"课件画面 {idx + 1}"
            candidates.append({
                "startTime": min(ts, duration) if duration > 0 else ts,
                "title": title,
                "heading": "",
                "priority": 2,
            })

    # Signal 2: Existing note Markdown headings anchored to timestamps
    if note_markdown and note_markdown.strip():
        matches = list(_MD_HEADING_RE.finditer(note_markdown))
        for i, m in enumerate(matches):
            heading_text = clean_chapter_title(m.group(2), max_len=24)
            if not heading_text or heading_text in ("课堂逐字稿", "PPT 与课堂图片", "疑点与待核对", "待核对", "自测题"):
                continue
            body_start = m.end()
            body_end = matches[i + 1].start() if i + 1 < len(matches) else len(note_markdown)
            section_body = note_markdown[body_start:body_end]
            ts_match = _CITATION_TIME_RE.search(section_body)
            ts = parse_strict_timestamp(ts_match.group(1)) if ts_match else None
            if ts is not None and (duration <= 0 or ts <= duration + 1.0):
                candidates.append({
                    "startTime": min(ts, duration) if duration > 0 else ts,
                    "title": heading_text,
                    "heading": heading_text,
                    "priority": 4,
                })

    # Signal 3: Transcript transition cues & long pauses
    prev_tr_time: Optional[float] = None
    for idx, seg in enumerate(tr_aligned):
        ts = _tr_time(seg)
        if ts is None or (duration > 0 and ts > duration + 1.0):
            continue
        text = str(seg.get("text") or "").strip()
        is_first = idx == 0
        is_gap = prev_tr_time is not None and (ts - prev_tr_time) >= max(25.0, gap)
        is_transition = bool(_TRANSITION_RE.search(text))
        prev_tr_time = ts
        if is_first or is_transition or is_gap:
            title = _extract_clause_title(text) or (f"课堂内容 {format_chapter_clock(ts)}")
            candidates.append({
                "startTime": min(ts, duration) if duration > 0 else ts,
                "title": title,
                "heading": "",
                "priority": 2 if is_transition else 1,
            })

    # Sort by timestamp ascending, higher priority first at near-identical timestamps
    candidates.sort(key=lambda c: (c["startTime"], -c["priority"]))

    # Select well-spaced, non-duplicate chapters
    selected: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for cand in candidates:
        ts = round(max(0.0, float(cand["startTime"])), 2)
        title = clean_chapter_title(cand["title"])
        key = _normalize_title_key(title)
        if not title or not key:
            continue
        if selected and (ts - selected[-1]["startTime"]) < gap:
            # Replace lower-priority neighbor if timestamps are very close
            if cand["priority"] > selected[-1]["priority"] and (ts - selected[-1]["startTime"]) <= max(6.0, gap * 0.4):
                old_key = _normalize_title_key(selected[-1]["title"])
                if key not in seen_keys or key == old_key:
                    seen_keys.discard(old_key)
                    seen_keys.add(key)
                    selected[-1] = {**cand, "startTime": selected[-1]["startTime"], "title": title}
            continue
        if key in seen_keys:
            continue
        seen_keys.add(key)
        selected.append({**cand, "startTime": ts, "title": title})
        if len(selected) >= max_chapters:
            break

    # Signal 4: Balanced fallback for long audio-only lectures without slides or transition phrases
    if len(selected) < 2 and effective_dur >= 120.0 and tr_aligned:
        target_buckets = min(6, max(2, int(effective_dur // 300) + 1))
        step = effective_dur / target_buckets
        selected = []
        seen_keys = set()
        for b in range(target_buckets):
            target_t = b * step
            nearest = min(
                (seg for seg in tr_aligned if _tr_time(seg) is not None),
                key=lambda s: abs((_tr_time(s) or 0.0) - target_t),
                default=None,
            )
            ts = _tr_time(nearest) if nearest else target_t
            if duration > 0:
                ts = min(ts, duration)
            if selected and ts <= selected[-1]["startTime"] + 1.0:
                continue
            title = _extract_clause_title(nearest["text"]) if nearest else ""
            if not title or _normalize_title_key(title) in seen_keys:
                title = f"第 {len(selected) + 1} 部分"
            seen_keys.add(_normalize_title_key(title))
            selected.append({"startTime": round(ts, 2), "title": title, "heading": "", "source": "rules"})

    # Ensure at least one chapter when lecture has any material
    if not selected and (tr_aligned or fr_aligned or ocr_list or effective_dur > 0):
        first_ts = 0.0
        first_title = "课程开始"
        if tr_aligned:
            t0 = _tr_time(tr_aligned[0])
            if t0 is not None and (duration <= 0 or t0 <= duration):
                first_ts = t0
            first_title = _extract_clause_title(tr_aligned[0].get("text") or "") or first_title
        selected.append({"startTime": round(first_ts, 2), "title": first_title, "heading": "", "source": "rules"})

    return _finalize_chapters(selected, duration=effective_dur, source="rules")


def validate_manual_chapters(raw_items: Any, *, duration: float = 0.0) -> list[dict[str, Any]]:
    """Validate user-submitted chapter edits (title + startTime) strictly."""
    if not isinstance(raw_items, list):
        raise Problem("章节列表格式无效")
    if len(raw_items) > 50:
        raise Problem("单节课最多支持 50 个自定义章节")

    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items, 1):
        if not isinstance(item, dict):
            raise Problem(f"第 {idx} 个章节格式无效")
        raw_t = item.get("startTime", item.get("start", item.get("time")))
        ts = parse_strict_timestamp(raw_t)
        if ts is None:
            raise Problem(f"第 {idx} 个章节时间格式无效（请使用非负秒数或 MM:SS / HH:MM:SS）")
        if duration > 0 and ts > duration + 1.0:
            raise Problem(f"第 {idx} 个章节时间点（{format_chapter_clock(ts)}）超出了课程总时长（{format_chapter_clock(duration)}）")
        if duration > 0 and ts > duration:
            ts = round(duration, 2)
        title = clean_chapter_title(item.get("title"), max_len=40)
        if not title:
            raise Problem(f"第 {idx} 个章节标题不能为空")
        cleaned.append({
            "startTime": ts,
            "title": title,
            "heading": str(item.get("heading") or "").strip()[:60],
            "summary": str(item.get("summary") or "").strip()[:120],
            "source": "manual",
        })

    cleaned.sort(key=lambda c: c["startTime"])
    deduped: list[dict[str, Any]] = []
    for item in cleaned:
        if deduped and abs(item["startTime"] - deduped[-1]["startTime"]) < 0.01:
            raise Problem(f"存在重复的章节时间点：{format_chapter_clock(item['startTime'])}")
        deduped.append(item)

    return _finalize_chapters(deduped, duration=duration, source="manual")


def load_chapters(session_dir: Path) -> dict[str, Any]:
    path = Path(session_dir) / "chapters.json"
    if not path.is_file():
        return {"chapters": [], "source": "none", "updatedAt": None, "warnings": []}
    try:
        raw = _read_json(path)
        if isinstance(raw, dict) and isinstance(raw.get("chapters"), list):
            if raw.get("source", "rules") == "rules":
                for i, chapter in enumerate(raw["chapters"], 1):
                    if isinstance(chapter, dict) and _noisy_title(str(chapter.get("title", ""))):
                        chapter["title"] = f"课程片段 {i}"
            return {
                "chapters": raw["chapters"],
                "source": str(raw.get("source") or "rules"),
                "updatedAt": raw.get("updatedAt"),
                "warnings": list(raw.get("warnings") or []),
            }
        if isinstance(raw, list):
            return {"chapters": raw, "source": "rules", "updatedAt": None, "warnings": []}
    except (OSError, ValueError):
        pass
    return {"chapters": [], "source": "none", "updatedAt": None, "warnings": []}


def save_chapters(
    session_dir: Path,
    chapters: list[dict[str, Any]],
    *,
    source: str = "rules",
    duration: float = 0.0,
    warnings: Optional[list[str]] = None,
) -> dict[str, Any]:
    directory = Path(session_dir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "source": source,
        "duration": round(max(0.0, float(duration or 0.0)), 2),
        "updatedAt": datetime.now().astimezone().isoformat(),
        "warnings": list(warnings or []),
        "chapters": list(chapters),
    }
    _save_json(directory / "chapters.json", payload)
    return payload
