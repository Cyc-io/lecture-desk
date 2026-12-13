"""AI note enhancement APIs for Lecture Desk."""

from .chapters import (
    extract_chapters_block,
    format_chapter_clock,
    generate_rule_chapters,
    load_chapters,
    parse_and_validate_ai_chapters,
    save_chapters,
    validate_manual_chapters,
)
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
from .review import (
    REVIEW_SECTIONS,
    REVIEW_SOURCE_TYPE,
    PersistentReviewCache,
    estimate_course_review,
    generate_course_review,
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
    "PersistentReviewCache",
    "REVIEW_SECTIONS",
    "REVIEW_SOURCE_TYPE",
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
    "estimate_course_review",
    "extract_chapters_block",
    "format_chapter_clock",
    "format_timestamp",
    "from_engine_payload",
    "generate_course_review",
    "generate_rule_chapters",
    "load_chapters",
    "parse_and_validate_ai_chapters",
    "parse_timestamp",
    "price_from_config",
    "save_chapters",
    "validate_citations",
    "validate_manual_chapters",
]
