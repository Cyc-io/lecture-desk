"""Bounded, source-preserving splitting for long lectures."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .models import LectureMaterial, format_timestamp


@dataclass(frozen=True)
class MaterialRecord:
    id: str
    source_id: str
    kind: str
    recorded_time: Optional[float]
    text: str
    page_number: Optional[int] = None
    image_payload: Optional[dict] = None
    order: int = 0
    image_available: bool = False

    def render(self) -> str:
        stamp = format_timestamp(self.recorded_time)
        kind = {"transcript": "课堂", "frame": "PPT", "ocr": "OCR",
                "slide": "课件", "bookmark": "用户打点"}[self.kind]
        location = f"第 {self.page_number} 页" if self.page_number is not None else stamp
        label = f"{kind} {location}"
        text = f" {self.text}" if self.text else ""
        if self.kind == "frame":
            text += "（图片可用）" if self.image_available else "（图片不可用或未提供）"
        return f"[{label} · {self.source_id}]{text}"


@dataclass(frozen=True)
class LectureChunk:
    id: str
    index: int
    records: tuple[MaterialRecord, ...]
    source_ids: tuple[str, ...]
    start_time: Optional[float]
    end_time: Optional[float]
    text: str
    images: tuple[dict, ...]
    reason: str

    @property
    def char_count(self) -> int:
        return len(self.text)


@dataclass(frozen=True)
class ChunkPlan:
    chunks: tuple[LectureChunk, ...]
    strategy: str
    total_records: int
    total_characters: int


_TOPIC_BOUNDARY = re.compile(r"(?:^|[。！？\n])\s*(?:接下来|下面(?:我们)?(?:来)?(?:讲|看|说)|下一部分|换一个(?:话题|问题)|总结一下|最后看(?:一下)?)")


def material_records(material: LectureMaterial) -> tuple[MaterialRecord, ...]:
    records: list[MaterialRecord] = []
    order = 0
    for item in material.transcript_segments:
        records.append(MaterialRecord(item.id, item.source_id or item.id, "transcript", item.recorded_time,
                                      item.text, order=order))
        order += 1
    for item in material.frames:
        text = "\n".join(part for part in (item.ocr_text, item.slide_text) if part)
        image_payload = item.image_payload if item.available and item.image_payload else None
        records.append(MaterialRecord(item.id, item.source_id or item.id, "frame", item.recorded_time,
                                      text, item.page_number, image_payload, order, bool(image_payload)))
        order += 1
    for item in material.ocr_text:
        records.append(MaterialRecord(item.id, item.source_id or item.id, "ocr", item.recorded_time,
                                      item.text, item.page_number, order=order))
        order += 1
    for item in material.slide_text:
        records.append(MaterialRecord(item.id, item.source_id or item.id, "slide", item.recorded_time,
                                      item.text, item.page_number, order=order))
        order += 1
    for item in material.bookmarks:
        text = " · ".join(part for part in (item.label, item.note) if part)
        records.append(MaterialRecord(item.id, item.source_id or item.id, "bookmark", item.recorded_time,
                                      text, order=order))
        order += 1
    return tuple(sorted(records, key=lambda item: (item.recorded_time is None,
                                                    item.recorded_time if item.recorded_time is not None else item.order,
                                                    item.order)))


class LectureChunker:
    """Create finite chunks using time, topic, source and character boundaries."""

    STRATEGIES = {"hybrid", "time", "topic", "source"}

    def __init__(self, *, max_chars: int = 10000, max_duration_seconds: float = 600,
                 topic_gap_seconds: float = 180, max_records: int = 80) -> None:
        if max_chars < 512 or max_duration_seconds <= 0 or topic_gap_seconds <= 0 or max_records < 1:
            raise ValueError("chunk limits must be positive and max_chars must be at least 512")
        self.max_chars = max_chars
        self.max_duration_seconds = max_duration_seconds
        self.topic_gap_seconds = topic_gap_seconds
        self.max_records = max_records

    def plan(self, material: LectureMaterial, *, strategy: str = "hybrid", max_images: Optional[int] = None) -> ChunkPlan:
        if strategy not in self.STRATEGIES:
            raise ValueError(f"unknown chunk strategy: {strategy}")
        records = material_records(material)
        if not records:
            return ChunkPlan((), strategy, 0, 0)
        groups: list[list[MaterialRecord]] = []
        current: list[MaterialRecord] = []
        current_chars = 0
        current_start: Optional[float] = None
        current_end: Optional[float] = None
        current_kind: Optional[str] = None
        group_reasons: list[str] = []

        for record in records:
            for piece in self._split_record(record, self.max_chars):
                piece_text = piece.render()
                boundary = None
                if current:
                    if strategy in {"hybrid", "time"} and piece.recorded_time is not None and current_start is not None:
                        if piece.recorded_time - current_start > self.max_duration_seconds:
                            boundary = "time boundary"
                    if boundary is None and strategy == "hybrid" and current_end is not None and piece.recorded_time is not None:
                        if piece.recorded_time - current_end > self.topic_gap_seconds:
                            boundary = "time gap"
                    if boundary is None and strategy == "topic" and _TOPIC_BOUNDARY.search(piece.text):
                        boundary = "topic boundary"
                    if boundary is None and strategy == "source" and current_kind != piece.kind:
                        boundary = "source boundary"
                    if boundary is None and current_chars + len(piece_text) + 1 > self.max_chars:
                        boundary = "character limit"
                    if boundary is None and max_images and piece.image_payload and sum(
                        bool(item.image_payload) for item in current
                    ) >= max_images:
                        boundary = "image limit"
                    if boundary is None and len(current) >= self.max_records:
                        boundary = "record limit"
                if boundary:
                    groups.append(current)
                    group_reasons.append(boundary)
                    current = []
                    current_chars = 0
                    current_start = None
                    current_end = None
                current.append(piece)
                current_chars += len(piece_text) + (1 if len(current) > 1 else 0)
                if piece.recorded_time is not None:
                    current_start = piece.recorded_time if current_start is None else min(current_start, piece.recorded_time)
                    current_end = piece.recorded_time if current_end is None else max(current_end, piece.recorded_time)
                current_kind = piece.kind
        if current:
            groups.append(current)
            group_reasons.append("lecture end")

        chunks = tuple(self._make_chunk(index, group, group_reasons[index - 1])
                       for index, group in enumerate(groups, start=1))
        all_text = sum(len(record.render()) for record in records)
        return ChunkPlan(chunks, strategy, len(records), all_text)

    @staticmethod
    def _split_record(record: MaterialRecord, max_chars: int) -> tuple[MaterialRecord, ...]:
        rendered_length = len(record.render())
        if rendered_length <= max_chars:
            return (record,)
        text_limit = max_chars - rendered_length + len(record.text)
        if text_limit <= 0:
            raise ValueError("source label exceeds chunk character limit")
        text = record.text
        pieces: list[MaterialRecord] = []
        cursor = 0
        while cursor < len(text):
            end = min(len(text), cursor + text_limit)
            if end < len(text):
                break_at = max(text.rfind(mark, cursor, end) for mark in ("。", "\n", "！", "？", "；", "，", " "))
                if break_at > cursor + text_limit // 2:
                    end = break_at + 1
            piece_text = text[cursor:end].strip()
            if not piece_text:
                end = min(len(text), cursor + text_limit)
                piece_text = text[cursor:end]
            pieces.append(MaterialRecord(
                id=f"{record.id}:part:{len(pieces) + 1}",
                source_id=record.source_id,
                kind=record.kind,
                recorded_time=record.recorded_time,
                text=piece_text,
                page_number=record.page_number,
                image_payload=record.image_payload if not pieces else None,
                order=record.order,
                image_available=record.image_available,
            ))
            cursor = end
        return tuple(pieces)

    @staticmethod
    def _make_chunk(index: int, records: list[MaterialRecord], reason: str) -> LectureChunk:
        times = [item.recorded_time for item in records if item.recorded_time is not None]
        ids = tuple(dict.fromkeys(item.source_id for item in records))
        images = tuple(item.image_payload for item in records if item.image_payload is not None)
        text = "\n".join(item.render() for item in records)
        first = ids[0] if ids else "empty"
        last = ids[-1] if ids else "empty"
        return LectureChunk(
            id=f"chunk:{index:04d}:{first}:{last}",
            index=index,
            records=tuple(records),
            source_ids=ids,
            start_time=min(times) if times else None,
            end_time=max(times) if times else None,
            text=text,
            images=images,
            reason=reason,
        )
