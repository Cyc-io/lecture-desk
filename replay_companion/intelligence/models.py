"""Serializable classroom material models and legacy input adapters."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional


_TIMESTAMP_RE = re.compile(r"^\s*\[\s*(?P<value>[0-9]+(?:\.[0-9]+)?)\s*s\s*\]\s*(?P<text>.*)$", re.I)
_CLOCK_RE = re.compile(r"^(?:(?P<hours>\d+):)?(?P<minutes>\d{1,3}):(?P<seconds>\d{2}(?:\.\d+)?)$")


def _stable_id(prefix: str, *parts: object) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}:{digest}"


def _optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result >= 0 and math.isfinite(result) else None


def parse_timestamp(value: Any) -> Optional[float]:
    """Return seconds for numeric, clock-formatted, or timestamp-like values."""

    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 and math.isfinite(value) else None
    text = str(value).strip()
    match = _TIMESTAMP_RE.match(text)
    if match:
        return _optional_float(match.group("value"))
    clock = _CLOCK_RE.match(text)
    if clock:
        hours = int(clock.group("hours") or 0)
        minutes = int(clock.group("minutes"))
        seconds = float(clock.group("seconds"))
        return hours * 3600 + minutes * 60 + seconds
    try:
        result = float(text)
    except ValueError:
        return None
    return result if result >= 0 and math.isfinite(result) else None


def format_timestamp(value: Optional[float]) -> str:
    if value is None:
        return "未知时间"
    total = max(0, int(round(value)))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


@dataclass(frozen=True)
class TranscriptSegment:
    id: str
    text: str
    recorded_time: Optional[float] = None
    original_video_time: Optional[float] = None
    source_id: Optional[str] = None
    confidence: Optional[float] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("transcript segment text cannot be empty")
        if not self.id:
            raise ValueError("transcript segment id cannot be empty")
        if self.source_id is None:
            object.__setattr__(self, "source_id", self.id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class FrameReference:
    id: str
    recorded_time: Optional[float] = None
    original_video_time: Optional[float] = None
    page_number: Optional[int] = None
    ocr_text: str = ""
    slide_text: str = ""
    image_payload: Optional[Mapping[str, Any]] = None
    available: bool = True
    source_id: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("frame id cannot be empty")
        if self.source_id is None:
            object.__setattr__(self, "source_id", self.id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OcrFragment:
    id: str
    text: str
    source_id: Optional[str] = None
    page_number: Optional[int] = None
    recorded_time: Optional[float] = None
    original_video_time: Optional[float] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("OCR text cannot be empty")
        if self.source_id is None:
            object.__setattr__(self, "source_id", self.id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SlideText:
    id: str
    text: str
    page_number: Optional[int] = None
    source_id: Optional[str] = None
    recorded_time: Optional[float] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("slide text cannot be empty")
        if self.source_id is None:
            object.__setattr__(self, "source_id", self.id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Bookmark:
    id: str
    recorded_time: Optional[float] = None
    label: str = ""
    note: str = ""
    weight: float = 1.0
    source_id: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("bookmark id cannot be empty")
        if self.source_id is None:
            object.__setattr__(self, "source_id", self.id)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LectureMaterial:
    """Unified, source-addressable classroom material.

    The model keeps transcript, visual, OCR, slide, and user-generated sources
    separate so future page-level OCR and audio/video alignment can be added
    without changing the generation API.
    """

    course_name: str
    subject_preset: str = "general"
    transcript_segments: tuple[TranscriptSegment, ...] = ()
    recorded_at: Optional[str] = None
    original_video_time: Optional[float] = None
    frames: tuple[FrameReference, ...] = ()
    ocr_text: tuple[OcrFragment, ...] = ()
    bookmarks: tuple[Bookmark, ...] = ()
    slide_text: tuple[SlideText, ...] = ()
    user_requirements: str = ""
    source_id: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        name = self.course_name.strip()
        if not name:
            raise ValueError("course_name cannot be empty")
        object.__setattr__(self, "course_name", name)
        if not self.source_id:
            object.__setattr__(self, "source_id", _stable_id("lecture", name, self.recorded_at, self.subject_preset))

    @property
    def all_source_ids(self) -> frozenset[str]:
        values = {self.source_id}
        for collection in (self.transcript_segments, self.frames, self.ocr_text, self.bookmarks, self.slide_text):
            values.update(item.source_id or item.id for item in collection)
        return frozenset(values)

    @property
    def digest(self) -> str:
        payload = self.to_dict()
        for frame in payload.get("frames", []):
            image = frame.get("image_payload")
            frame["image_payload"] = hashlib.sha256(
                json.dumps(image, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest() if image else None
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    @classmethod
    def from_legacy(
        cls,
        course_name: str,
        transcript: Optional[Iterable[Any]] = None,
        frames: Optional[Iterable[Any]] = None,
        bookmarks: Optional[Iterable[Any]] = None,
        *,
        subject_preset: str = "general",
        recorded_at: Optional[str] = None,
        original_video_time: Optional[float] = None,
        reference_text: Optional[str] = None,
        ocr_text: Optional[Iterable[Any]] = None,
        slide_text: Optional[Iterable[Any]] = None,
        user_requirements: str = "",
        source_id: Optional[str] = None,
    ) -> "LectureMaterial":
        transcript_items = tuple(_transcript_from_legacy(item, index) for index, item in enumerate(transcript or ()))
        frame_items = tuple(_frame_from_legacy(item, index) for index, item in enumerate(frames or ()))
        bookmark_items = tuple(_bookmark_from_legacy(item, index) for index, item in enumerate(bookmarks or ()))
        ocr_items = tuple(_ocr_from_legacy(item, index) for index, item in enumerate(ocr_text or ()))
        slide_items = tuple(_slide_from_legacy(item, index) for index, item in enumerate(slide_text or ()))
        if reference_text and reference_text.strip():
            reference_id = _stable_id("slide-text", reference_text)
            slide_items += (SlideText(reference_id, reference_text.strip(), source_id=reference_id),)
        return cls(
            course_name=course_name,
            subject_preset=subject_preset,
            transcript_segments=transcript_items,
            recorded_at=recorded_at,
            original_video_time=_optional_float(original_video_time),
            frames=frame_items,
            ocr_text=ocr_items,
            bookmarks=bookmark_items,
            slide_text=slide_items,
            user_requirements=_text(user_requirements),
            source_id=source_id or "",
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "LectureMaterial":
        source = dict(value)
        return cls(
            course_name=_text(source.get("course_name", source.get("course", ""))),
            subject_preset=_text(source.get("subject_preset", source.get("preset", "general"))) or "general",
            transcript_segments=tuple(_transcript_from_legacy(item, index) for index, item in enumerate(source.get("transcript_segments", source.get("transcript", ())) or ())),
            recorded_at=source.get("recorded_at", source.get("createdAt")),
            original_video_time=_optional_float(source.get("original_video_time")),
            frames=tuple(_frame_from_legacy(item, index) for index, item in enumerate(source.get("frames", ()) or ())),
            ocr_text=tuple(_ocr_from_legacy(item, index) for index, item in enumerate(source.get("ocr_text", ()) or ())),
            bookmarks=tuple(_bookmark_from_legacy(item, index) for index, item in enumerate(source.get("bookmarks", ()) or ())),
            slide_text=tuple(_slide_from_legacy(item, index) for index, item in enumerate(source.get("slide_text", ()) or ())),
            user_requirements=_text(source.get("user_requirements", source.get("requirements", ""))),
            source_id=_text(source.get("source_id", "")),
            metadata=_mapping(source.get("metadata")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "course_name": self.course_name,
            "subject_preset": self.subject_preset,
            "transcript_segments": [item.to_dict() for item in self.transcript_segments],
            "recorded_at": self.recorded_at,
            "original_video_time": self.original_video_time,
            "frames": [item.to_dict() for item in self.frames],
            "ocr_text": [item.to_dict() for item in self.ocr_text],
            "bookmarks": [item.to_dict() for item in self.bookmarks],
            "slide_text": [item.to_dict() for item in self.slide_text],
            "user_requirements": self.user_requirements,
            "source_id": self.source_id,
            "metadata": dict(self.metadata),
        }


def _transcript_from_legacy(value: Any, index: int) -> TranscriptSegment:
    if isinstance(value, str):
        match = _TIMESTAMP_RE.match(value)
        recorded_time = parse_timestamp(match.group("value")) if match else None
        text = match.group("text").strip() if match else value.strip()
        source_id = _stable_id("transcript", index, text, recorded_time)
        return TranscriptSegment(source_id, text, recorded_time, source_id=source_id)
    item = _mapping(value)
    text = _text(item.get("text", item.get("content", "")))
    if not text:
        raise ValueError(f"transcript item {index} has no text")
    recorded_time = parse_timestamp(item.get("recorded_time", item.get("timestamp", item.get("start"))))
    if recorded_time is None:
        recorded_time = parse_timestamp(item.get("timestampMs"))
        if recorded_time is not None and item.get("timestampMs") is not None:
            recorded_time /= 1000
    original = parse_timestamp(item.get("original_video_time", item.get("originalTime")))
    source_id = _text(item.get("source_id", item.get("sourceId", item.get("id", "")))) or _stable_id("transcript", index, text, recorded_time)
    return TranscriptSegment(
        id=_text(item.get("id")) or source_id,
        source_id=source_id,
        text=text,
        recorded_time=recorded_time,
        original_video_time=original,
        confidence=_optional_float(item.get("confidence")),
        metadata=_mapping(item.get("metadata")),
    )


def _frame_from_legacy(value: Any, index: int) -> FrameReference:
    item = _mapping(value)
    timestamp_ms = item.get("timestampMs", item.get("timestamp_ms"))
    recorded = parse_timestamp(item.get("recorded_time", item.get("timestamp")))
    if recorded is None and timestamp_ms is not None:
        recorded = _optional_float(timestamp_ms)
        if recorded is not None:
            recorded /= 1000
    page = item.get("page_number", item.get("pageNumber", item.get("page")))
    try:
        page_number = int(page) if page is not None else None
    except (TypeError, ValueError):
        page_number = None
    source_id = _text(item.get("source_id", item.get("sourceId", item.get("id", "")))) or _stable_id("frame", index, recorded, page_number)
    image_payload = item.get("image_payload")
    if image_payload is None and item.get("jpegBase64"):
        image_payload = {"jpegBase64": item.get("jpegBase64")}
    return FrameReference(
        id=_text(item.get("id")) or source_id,
        source_id=source_id,
        recorded_time=recorded,
        original_video_time=parse_timestamp(item.get("original_video_time", item.get("originalTime"))),
        page_number=page_number,
        ocr_text=_text(item.get("ocr_text", item.get("ocr", ""))),
        slide_text=_text(item.get("slide_text", item.get("text", ""))),
        image_payload=image_payload if isinstance(image_payload, Mapping) else None,
        available=item.get("available", True) is not False,
        metadata=_mapping(item.get("metadata")),
    )


def _ocr_from_legacy(value: Any, index: int) -> OcrFragment:
    if isinstance(value, str):
        source_id = _stable_id("ocr", index, value)
        return OcrFragment(source_id, value.strip(), source_id=source_id)
    item = _mapping(value)
    text = _text(item.get("text", item.get("content", "")))
    if not text:
        raise ValueError(f"OCR item {index} has no text")
    source_id = _text(item.get("source_id", item.get("sourceId", item.get("id", "")))) or _stable_id("ocr", index, text)
    page = item.get("page_number", item.get("pageNumber", item.get("page")))
    try:
        page_number = int(page) if page is not None else None
    except (TypeError, ValueError):
        page_number = None
    return OcrFragment(
        id=_text(item.get("id")) or source_id,
        source_id=source_id,
        text=text,
        page_number=page_number,
        recorded_time=parse_timestamp(item.get("recorded_time", item.get("timestamp"))),
        original_video_time=parse_timestamp(item.get("original_video_time", item.get("originalTime"))),
        metadata=_mapping(item.get("metadata")),
    )


def _slide_from_legacy(value: Any, index: int) -> SlideText:
    if isinstance(value, str):
        source_id = _stable_id("slide", index, value)
        return SlideText(source_id, value.strip(), source_id=source_id)
    item = _mapping(value)
    text = _text(item.get("text", item.get("content", "")))
    if not text:
        raise ValueError(f"slide text item {index} has no text")
    source_id = _text(item.get("source_id", item.get("sourceId", item.get("id", "")))) or _stable_id("slide", index, text)
    page = item.get("page_number", item.get("pageNumber", item.get("page")))
    try:
        page_number = int(page) if page is not None else None
    except (TypeError, ValueError):
        page_number = None
    return SlideText(
        id=_text(item.get("id")) or source_id,
        source_id=source_id,
        text=text,
        page_number=page_number,
        recorded_time=parse_timestamp(item.get("recorded_time", item.get("timestamp"))),
        metadata=_mapping(item.get("metadata")),
    )


def _bookmark_from_legacy(value: Any, index: int) -> Bookmark:
    if isinstance(value, (int, float, str)) and not isinstance(value, bool):
        recorded = parse_timestamp(value)
        source_id = _stable_id("bookmark", index, recorded)
        return Bookmark(source_id, recorded_time=recorded, source_id=source_id)
    item = _mapping(value)
    recorded = parse_timestamp(item.get("recorded_time", item.get("timestamp", item.get("time"))))
    source_id = _text(item.get("source_id", item.get("sourceId", item.get("id", "")))) or _stable_id("bookmark", index, recorded, item.get("label"))
    try:
        weight = float(item.get("weight", 1.0))
    except (TypeError, ValueError):
        weight = 1.0
    return Bookmark(
        id=_text(item.get("id")) or source_id,
        source_id=source_id,
        recorded_time=recorded,
        label=_text(item.get("label", item.get("title", ""))),
        note=_text(item.get("note", item.get("text", ""))),
        weight=max(0.0, weight),
        metadata=_mapping(item.get("metadata")),
    )


def ensure_material(value: Any) -> LectureMaterial:
    if isinstance(value, LectureMaterial):
        return value
    if isinstance(value, Mapping):
        return LectureMaterial.from_dict(value)
    if isinstance(value, (str, Path)):
        path = Path(value)
        return LectureMaterial.from_dict(json.loads(path.read_text(encoding="utf-8")))
    raise TypeError("material must be LectureMaterial, mapping, or JSON path")
