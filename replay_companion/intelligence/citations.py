"""Citation parsing and validation for model-produced notes."""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Iterable, Optional

from .models import LectureMaterial, format_timestamp, parse_timestamp


_CITATION_RE = re.compile(
    r"\[(?P<label>课堂|PPT|用户打点|课件|OCR)\s+(?P<body>[^\]\n]*)\]"
)
_SOURCE_ONLY_RE = re.compile(r"\b(?:transcript|frame|bookmark|ocr|slide|lecture):[A-Za-z0-9:_-]+\b")


@dataclass(frozen=True)
class Citation:
    raw: str
    label: str
    value: str
    source_id: str
    valid: bool
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class CitationValidation:
    citations: tuple[Citation, ...]
    report: str
    invalid_count: int
    missing_count: int
    unverified_quotes: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        return self.invalid_count == 0 and self.missing_count == 0 and not self.unverified_quotes

    def to_dict(self) -> dict:
        return {
            "citations": [item.to_dict() for item in self.citations],
            "report": self.report,
            "invalid_count": self.invalid_count,
            "missing_count": self.missing_count,
            "valid": self.valid,
            "unverified_quotes": list(self.unverified_quotes),
        }


def extract_citations(text: str) -> tuple[Citation, ...]:
    result = []
    for match in _CITATION_RE.finditer(text or ""):
        parts = re.split(r"[·|]", match.group("body"), maxsplit=1)
        result.append(Citation(match.group(), match.group("label"), parts[0].strip(),
                               parts[1].strip() if len(parts) == 2 else "", False))
    return tuple(result)


def validate_citations(text: str, material: LectureMaterial, *, require_citation: bool = False) -> CitationValidation:
    citations = list(extract_citations(text))
    source_index: dict[str, list[tuple[str, Optional[float], Optional[int]]]] = {}
    for collection, kind in (
        (material.transcript_segments, "课堂"),
        (material.frames, "PPT"),
        (material.bookmarks, "用户打点"),
        (material.slide_text, "课件"),
        (material.ocr_text, "OCR"),
    ):
        for item in collection:
            source_index.setdefault(item.source_id or item.id, []).append(
                (kind, getattr(item, "recorded_time", None), getattr(item, "page_number", None))
            )
    validated: list[Citation] = []
    for citation in citations:
        candidates = source_index.get(citation.source_id, [])
        candidate = next((item for item in candidates if item[0] == citation.label), None)
        reason = ""
        valid = candidate is not None
        if not candidates:
            reason = "source ID 不存在于本次课堂材料"
        elif candidate is None:
            reason = "来源类型与 source ID 不匹配"
        else:
            _, recorded_time, page_number = candidate
            page_match = re.fullmatch(r"第\s*(\d{1,9})\s*页", citation.value)
            cited_page = int(page_match.group(1)) if page_match else None
            cited_time = parse_timestamp(citation.value) if re.fullmatch(
                r"(?:(?:\d{1,6}:)?\d{1,3}:[0-5]\d|\d{1,10})(?:\.\d+)?", citation.value
            ) else None
            if cited_page is not None:
                if page_number is None or cited_page != page_number:
                    valid = False
                    reason = "页码与对应素材不匹配"
            elif citation.value == "未知时间" and recorded_time is None and page_number is None:
                pass
            elif cited_time is not None:
                if recorded_time is None or int(round(cited_time)) != int(round(recorded_time)):
                    valid = False
                    reason = "时间戳与对应素材不匹配"
            else:
                valid = False
                reason = "引用缺少可核对的时间戳或页码"
        validated.append(Citation(**{**citation.to_dict(), "valid": valid, "reason": reason}))
    invalid = sum(not item.valid for item in validated)
    source_mentions = set(_SOURCE_ONLY_RE.findall(_CITATION_RE.sub(" ", text or "")))
    missing = sum(mention not in source_index for mention in source_mentions if mention not in {item.source_id for item in citations})
    if require_citation and not citations:
        missing += 1
    # Check only explicit attributed quotations. Paraphrases require human review.
    quotes = re.finditer(
        r'(?:老师|教师|教授)(?:原话|强调|指出|说过|说|提到|表示)?\s*[:：]?\s*[“「"]([^”」"\n]+)[”」"]',
        text or "",
    )
    unverified = tuple(dict.fromkeys(
        match.group() for match in quotes
        if not any(match.group(1) in item.text for item in material.transcript_segments)
    ))
    if invalid or missing or unverified:
        report = "引用校验未通过："
        if unverified:
            report += f"{len(unverified)} 处引语未匹配逐字稿；"
        if invalid:
            report += f"{invalid} 个引用的 source ID 不存在或定位信息不匹配；"
        if missing:
            report += f"{missing} 处来源标记缺少有效对应；"
        report += "已将相关内容标记为待核对。引用校验不能完全消除模型幻觉。"
    else:
        report = "引用格式与素材 source ID 校验通过；仍需人工核对课堂事实。"
    return CitationValidation(tuple(validated), report, invalid, missing, unverified)


def repair_invalid_citations(text: str, validation: CitationValidation) -> str:
    """Make invalid citations visible without inventing a replacement source."""

    invalid = {item.raw for item in validation.citations if not item.valid}
    result = text or ""
    for quote in validation.unverified_quotes:
        result = result.replace(quote, "（待核对：逐字稿未找到此引语）")
    for raw in invalid:
        result = result.replace(raw, f"{raw}（待核对：来源或位置无效）")
    if validation.missing_count:
        result += "\n\n> 待核对：缺少可验证的来源标记。"
    return result


def source_context(material: LectureMaterial) -> str:
    rows: list[str] = []
    for item in material.transcript_segments:
        rows.append(f"[课堂 {format_timestamp(item.recorded_time)} · {item.source_id}] {item.text}")
    for item in material.frames:
        page = f" 第 {item.page_number} 页" if item.page_number is not None else ""
        text = item.ocr_text or item.slide_text
        image = "图片可用" if item.available and item.image_payload else "图片不可用"
        rows.append(f"[PPT{page} · {item.source_id} · {format_timestamp(item.recorded_time)} · {image}] {text}".rstrip())
    for item in material.ocr_text:
        page = f" 第 {item.page_number} 页" if item.page_number is not None else ""
        rows.append(f"[OCR{page} · {item.source_id} · {format_timestamp(item.recorded_time)}] {item.text}")
    for item in material.slide_text:
        page = f" 第 {item.page_number} 页" if item.page_number is not None else ""
        rows.append(f"[课件{page} · {item.source_id}] {item.text}")
    for item in material.bookmarks:
        extra = f" {item.label}" if item.label else ""
        if item.note:
            extra += f"：{item.note}"
        rows.append(f"[用户打点 {format_timestamp(item.recorded_time)} · {item.source_id}]{extra}")
    return "\n".join(rows)
