"""AI note enhancement APIs for Lecture Desk."""

from .chunking import ChunkPlan, LectureChunk, LectureChunker
from .citations import Citation, CitationValidation, validate_citations
from .emphasis import EmphasisExtractor, EmphasisFinding, EmphasisReport
from .generator import (
    CancellationToken,
    ChunkState,
    CompletionClient,
    GenerationCancelled,
    GenerationResult,
    NoteGenerator,
    SummaryCache,
)
from .models import (
    Bookmark,
    FrameReference,
    LectureMaterial,
    OcrFragment,
    SlideText,
    TranscriptSegment,
    ensure_material,
    format_timestamp,
    parse_timestamp,
)
from .templates import NoteTemplate, TemplateError, TemplateRegistry, builtin_templates, default_registry
from .usage import ModelPrice, UsageSnapshot, UsageTracker, price_from_config


def from_engine_payload(
    course_name: str,
    transcript=(),
    frames=(),
    bookmarks=(),
    *,
    subject_preset="general",
    recorded_at=None,
    original_video_time=None,
    reference_text=None,
    ocr_text=(),
    slide_text=(),
    user_requirements="",
    source_id=None,
) -> LectureMaterial:
    """Adapt existing Engine ``transcript``, ``frames`` and ``bookmarks`` values."""

    return LectureMaterial.from_legacy(
        course_name,
        transcript,
        frames,
        bookmarks,
        subject_preset=subject_preset,
        recorded_at=recorded_at,
        original_video_time=original_video_time,
        reference_text=reference_text,
        ocr_text=ocr_text,
        slide_text=slide_text,
        user_requirements=user_requirements,
        source_id=source_id,
    )


__all__ = [
    "Bookmark",
    "CancellationToken",
    "ChunkPlan",
    "ChunkState",
    "Citation",
    "CitationValidation",
    "CompletionClient",
    "EmphasisExtractor",
    "EmphasisFinding",
    "EmphasisReport",
    "FrameReference",
    "GenerationCancelled",
    "GenerationResult",
    "LectureChunk",
    "LectureChunker",
    "LectureMaterial",
    "ModelPrice",
    "NoteGenerator",
    "NoteTemplate",
    "OcrFragment",
    "SlideText",
    "SummaryCache",
    "TemplateError",
    "TemplateRegistry",
    "TranscriptSegment",
    "UsageSnapshot",
    "UsageTracker",
    "builtin_templates",
    "default_registry",
    "ensure_material",
    "format_timestamp",
    "from_engine_payload",
    "parse_timestamp",
    "price_from_config",
    "validate_citations",
]
