"""Weekly timetable schedule normalization and lesson metadata parsing."""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Iterable

WEEKDAY_LABELS = ("", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
SHORT_WEEKDAY_LABELS = ("", "周一", "周二", "周三", "周四", "周五", "周六", "周日")

_WEEKDAY_MAP = {
    "一": 1, "1": 1, "mon": 1, "monday": 1,
    "二": 2, "2": 2, "tue": 2, "tuesday": 2,
    "三": 3, "3": 3, "wed": 3, "wednesday": 3,
    "四": 4, "4": 4, "thu": 4, "thursday": 4,
    "五": 5, "5": 5, "fri": 5, "friday": 5,
    "六": 6, "6": 6, "sat": 6, "saturday": 6,
    "日": 7, "天": 7, "7": 7, "sun": 7, "sunday": 7,
}

_WEEK_RE = re.compile(r"第\s*(\d{1,2})\s*周")
_WEEKDAY_RE = re.compile(r"(?:星期|周)\s*([一二三四五六日天1-7])")
_SECTION_RE = re.compile(r"第?\s*(\d{1,2})\s*(?:[-~～至]\s*(\d{1,2})\s*)?(?:节次?|大节)")
_DATE_TIME_RE = re.compile(
    r"((?:19|20)\d{2})[-_.年]?([01]\d)[-_.月]?([0-3]\d)日?"
    r"(?:[T _.-]*([0-2]\d)[:_.时-]?([0-5]\d)(?:[:_.分-]?([0-5]\d))?)?"
)
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def parse_weekday(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 1 <= value <= 7 else None
    text = str(value or "").strip().lower()
    if not text:
        return None
    m = _WEEKDAY_RE.search(text)
    if m:
        return _WEEKDAY_MAP.get(m.group(1))
    return _WEEKDAY_MAP.get(text)


def parse_section_range(text: str) -> tuple[int, int] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    m = _SECTION_RE.search(raw)
    if m:
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if 1 <= a <= 20 and 1 <= b <= 20:
            return (min(a, b), max(a, b))
    m_plain = re.fullmatch(r"(\d{1,2})(?:\s*[-~～至]\s*(\d{1,2}))?", raw)
    if m_plain:
        a = int(m_plain.group(1))
        b = int(m_plain.group(2)) if m_plain.group(2) else a
        if 1 <= a <= 20 and 1 <= b <= 20:
            return (min(a, b), max(a, b))
    return None


def normalize_section_label(text: str) -> str:
    rng = parse_section_range(text)
    if not rng:
        return str(text or "").strip()[:40]
    a, b = rng
    return f"第{a}节次" if a == b else f"第{a}-{b}节"


def _hhmm_minutes(hhmm: str) -> int | None:
    m = _HHMM_RE.fullmatch(str(hhmm or "").strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_lesson_descriptor(text: str, *, timestamp_ms: int | float | None = None) -> dict[str, Any]:
    """Extract week, date, weekday, section, and HH:MM from a lesson title or filename."""
    raw = str(text or "").strip()
    week = ""
    m_week = _WEEK_RE.search(raw)
    if m_week:
        week = f"第{int(m_week.group(1))}周"

    date_str = ""
    time_hhmm = ""
    weekday: int | None = None
    m_dt = _DATE_TIME_RE.search(raw)
    if m_dt:
        year, month, day = int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3))
        try:
            dt = datetime(year, month, day)
            date_str = dt.strftime("%Y-%m-%d")
            weekday = dt.isoweekday()
        except ValueError:
            pass
        if m_dt.group(4) is not None and m_dt.group(5) is not None:
            hh, mm = int(m_dt.group(4)), int(m_dt.group(5))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                time_hhmm = f"{hh:02d}:{mm:02d}"

    m_wd = _WEEKDAY_RE.search(raw)
    if m_wd:
        weekday = _WEEKDAY_MAP.get(m_wd.group(1), weekday)

    if timestamp_ms is not None and (weekday is None or not time_hhmm):
        try:
            dt = datetime.fromtimestamp(float(timestamp_ms) / 1000.0)
            if weekday is None:
                weekday = dt.isoweekday()
            if not date_str:
                date_str = dt.strftime("%Y-%m-%d")
            if not time_hhmm:
                time_hhmm = dt.strftime("%H:%M")
        except (OSError, OverflowError, ValueError):
            pass

    section = ""
    if parse_section_range(raw):
        section = normalize_section_label(raw)

    weekday_label = WEEKDAY_LABELS[weekday] if weekday and 1 <= weekday <= 7 else ""
    week_meta = " ".join(part for part in (week, weekday_label) if part)
    return {
        "week": week,
        "weekMeta": week_meta,
        "date": date_str,
        "weekday": weekday,
        "weekdayLabel": weekday_label,
        "section": section,
        "time": time_hhmm,
    }


def normalize_weekly_schedule(raw: Any) -> list[dict[str, Any]]:
    """Validate and canonicalize user's weekly class timetable entries."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 120:
        raise ValueError("每周课表格式无效或条数过多（最多 120 条）")
    items: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("课表条目格式无效")
        wd = parse_weekday(entry.get("weekday"))
        if wd is None:
            raise ValueError("课表条目缺少有效的星期几（星期一至星期日）")
        course = re.sub(r"\s+", " ", str(entry.get("course") or "")).strip()[:80]
        if not course:
            raise ValueError("课表条目缺少课程名称")
        section_raw = str(entry.get("section") or "").strip()
        section = normalize_section_label(section_raw) if section_raw else ""
        start_time = str(entry.get("startTime") or "").strip()
        end_time = str(entry.get("endTime") or "").strip()
        if start_time or end_time:
            s_min = _hhmm_minutes(start_time)
            e_min = _hhmm_minutes(end_time)
            if s_min is None or e_min is None or e_min <= s_min:
                raise ValueError("课表时间段无效，请使用 HH:MM 且结束时间晚于开始时间")
        elif not parse_section_range(section):
            raise ValueError("请为每条课表填写节次（如 第1-2节）或时间段（如 08:00-09:40）")
        tpl = str(entry.get("templateId") or "").strip()
        if tpl and not _TEMPLATE_ID_RE.fullmatch(tpl):
            tpl = ""
        items.append({
            "weekday": wd,
            "weekdayLabel": WEEKDAY_LABELS[wd],
            "section": section,
            "startTime": start_time,
            "endTime": end_time,
            "course": course,
            "templateId": tpl,
        })
    items.sort(key=lambda r: (r["weekday"], _hhmm_minutes(r["startTime"]) or 9999, (parse_section_range(r["section"]) or (99, 99))[0]))
    return items


def match_schedule_entry(
    rules: Iterable[dict[str, Any]],
    *,
    text: str = "",
    weekday: int | None = None,
    section: str = "",
    time_hhmm: str = "",
    timestamp_ms: int | float | None = None,
) -> dict[str, Any]:
    """Match a filename, lesson card title, or timestamp against user's weekly schedule."""
    parsed = parse_lesson_descriptor(text, timestamp_ms=timestamp_ms)
    eff_wd = weekday if (isinstance(weekday, int) and 1 <= weekday <= 7) else parsed["weekday"]
    eff_sec_range = parse_section_range(section) or parse_section_range(parsed["section"])
    eff_minutes = _hhmm_minutes(time_hhmm) if time_hhmm else _hhmm_minutes(parsed["time"])

    best: dict[str, Any] | None = None
    best_score = -1
    for rule in rules or ():
        if not isinstance(rule, dict):
            continue
        if rule.get("weekday") != eff_wd:
            continue
        score = 0
        rule_sec = parse_section_range(str(rule.get("section") or ""))
        if eff_sec_range and rule_sec:
            if not (eff_sec_range[1] < rule_sec[0] or eff_sec_range[0] > rule_sec[1]):
                score += 20
                if eff_sec_range == rule_sec:
                    score += 5
        s_min = _hhmm_minutes(str(rule.get("startTime") or ""))
        e_min = _hhmm_minutes(str(rule.get("endTime") or ""))
        if eff_minutes is not None and s_min is not None and e_min is not None:
            # Allow 15 min pre-class arrival / recording lead-in before startTime
            if s_min - 15 <= eff_minutes <= e_min:
                score += 15
                if s_min <= eff_minutes <= e_min:
                    score += 5
        if score > best_score:
            best_score = score
            best = rule

    if best and best_score > 0:
        return {
            "matched": True,
            "course": best["course"],
            "templateId": best.get("templateId") or "",
            "section": parsed["section"] or best.get("section") or "",
            **{k: parsed[k] for k in ("week", "weekMeta", "date", "weekday", "weekdayLabel", "time")},
        }
    return {
        "matched": False,
        "course": "",
        "templateId": "",
        **parsed,
    }
