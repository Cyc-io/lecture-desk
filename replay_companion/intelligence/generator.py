"""Composable classroom-note generation pipeline with bounded long-course work."""

from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol

from .chapters import extract_chapters_block, parse_and_validate_ai_chapters
from .chunking import ChunkPlan, LectureChunk, LectureChunker
from .citations import CitationValidation, repair_invalid_citations, validate_citations
from .emphasis import EmphasisExtractor, EmphasisReport
from .models import LectureMaterial, ensure_material
from .templates import TemplateRegistry, default_registry
from .usage import UsageTracker, response_text


class CompletionClient(Protocol):
    def complete(self, model: str, prompt: str, images: Any = ()) -> Any:
        """Return text or an OpenAI-compatible response containing choices."""


class GenerationCancelled(RuntimeError):
    pass


@dataclass
class CancellationToken:
    _event: threading.Event = field(default_factory=threading.Event, repr=False)
    _callbacks: list[Callable[[], None]] = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_callback(self, callback: Callable[[], None]) -> None:
        call_now = False
        with self._lock:
            if self._event.is_set():
                call_now = True
            else:
                self._callbacks.append(callback)
        if call_now:
            try:
                callback()
            except Exception:
                pass

    def cancel(self) -> None:
        with self._lock:
            self._event.set()
            callbacks = list(self._callbacks)
            self._callbacks.clear()
        for callback in callbacks:
            try:
                callback()
            except Exception:
                pass

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise GenerationCancelled("生成已由用户取消")


@dataclass
class ChunkState:
    chunk_id: str
    index: int
    status: str = "pending"
    attempts: int = 0
    summary: Optional[str] = None
    error: Optional[str] = None
    source_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "index": self.index,
            "status": self.status,
            "attempts": self.attempts,
            "summary": self.summary,
            "error": self.error,
            "source_ids": list(self.source_ids),
        }


@dataclass
class GenerationResult:
    task_id: str
    course_name: str
    template_id: str
    report: str
    chunks: tuple[dict[str, Any], ...]
    chunk_states: list[ChunkState]
    emphasis: EmphasisReport
    citation_validation: Optional[CitationValidation]
    usage: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    chapters: list[dict[str, Any]] = field(default_factory=list)
    cancelled: bool = False
    complete: bool = False
    _context: Any = field(default=None, repr=False)

    @property
    def failed_chunks(self) -> tuple[ChunkState, ...]:
        return tuple(item for item in self.chunk_states if item.status == "failed")

    @property
    def pending_chunks(self) -> tuple[ChunkState, ...]:
        return tuple(item for item in self.chunk_states if item.status == "pending")

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "course_name": self.course_name,
            "template_id": self.template_id,
            "report": self.report,
            "chunks": list(self.chunks),
            "chunk_states": [item.to_dict() for item in self.chunk_states],
            "emphasis": self.emphasis.to_dict(),
            "citation_validation": self.citation_validation.to_dict() if self.citation_validation else None,
            "usage": self.usage,
            "warnings": list(self.warnings),
            "chapters": list(self.chapters),
            "cancelled": self.cancelled,
            "complete": self.complete,
        }


class SummaryCache:
    """Thread-safe optional in-memory cache; callers may inject a persistent implementation."""

    def __init__(self) -> None:
        self._entries: dict[str, str] = {}
        self._lock = threading.RLock()

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            return self._entries.get(key)

    def set(self, key: str, value: str) -> None:
        with self._lock:
            self._entries[key] = value

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


@dataclass
class _RunContext:
    owner: object
    digest: str
    material: LectureMaterial
    plan: ChunkPlan
    states: list[ChunkState]
    tracker: UsageTracker
    emphasis: EmphasisReport
    template_id: str
    model: str
    cache_namespace: str
    images_enabled: bool
    max_images_per_chunk: int
    max_attempts: int
    max_merge_levels: int
    merge_fan_in: int
    progress: Optional[Callable[[dict[str, Any]], None]]
    cancellation: CancellationToken
    image_fallback: bool
    task_id: str
    warnings: list[str] = field(default_factory=list)


class NoteGenerator:
    """Generate traceable study notes using a caller-injected chat client.

    The client is expected to expose ``complete(model, prompt, images=())``;
    the repository's current provider can be passed directly without modifying it.
    """

    def __init__(
        self,
        client: CompletionClient,
        model: str,
        *,
        templates: Optional[TemplateRegistry] = None,
        chunker: Optional[LectureChunker] = None,
        cache: Optional[Any] = None,
        prices: Optional[Mapping[str, Any]] = None,
        default_price: Any = None,
        max_attempts: int = 3,
        max_merge_levels: int = 4,
        merge_fan_in: int = 5,
        max_images_per_chunk: int = 4,
        require_citations: bool = True,
    ) -> None:
        if max_attempts < 1 or max_attempts > 5:
            raise ValueError("max_attempts must be between 1 and 5")
        if max_merge_levels < 1 or max_merge_levels > 8:
            raise ValueError("max_merge_levels must be between 1 and 8")
        if merge_fan_in < 2 or merge_fan_in > 12:
            raise ValueError("merge_fan_in must be between 2 and 12")
        if max_images_per_chunk < 0 or max_images_per_chunk > 16:
            raise ValueError("max_images_per_chunk must be between 0 and 16")
        self._owner = object()
        self.client = client
        self.model = model
        self.templates = templates or default_registry()
        self.chunker = chunker or LectureChunker()
        self.cache = cache if cache is not None else SummaryCache()
        self.prices = dict(prices or {})
        self.default_price = default_price
        self.max_attempts = max_attempts
        self.max_merge_levels = max_merge_levels
        self.merge_fan_in = merge_fan_in
        self.max_images_per_chunk = max_images_per_chunk
        self.require_citations = require_citations

    def generate(
        self,
        material: LectureMaterial | Mapping[str, Any],
        *,
        template_id: str = "standard",
        chunk_strategy: str = "hybrid",
        images_enabled: bool = True,
        task_id: Optional[str] = None,
        cache_namespace: Optional[str] = None,
        cancellation: Optional[CancellationToken] = None,
        progress: Optional[Callable[[dict[str, Any]], None]] = None,
        user_requirements: Optional[str] = None,
        max_attempts: Optional[int] = None,
    ) -> GenerationResult:
        lecture = ensure_material(material)
        if max_attempts is not None and not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        if user_requirements is not None:
            lecture = LectureMaterial.from_dict({**lecture.to_dict(), "user_requirements": user_requirements})
        self.templates.get(template_id)
        plan = self.chunker.plan(lecture, strategy=chunk_strategy,
                                 max_images=self.max_images_per_chunk if images_enabled else None)
        if not plan.chunks:
            raise ValueError("lecture contains no transcript, slides, frames, OCR, or bookmark material")
        identifier = task_id if task_id is not None else uuid.uuid4().hex
        namespace = cache_namespace or lecture.source_id
        tracker = UsageTracker(task_id=identifier, model=self.model, prices=self.prices, default_price=self.default_price)
        emphasis = EmphasisExtractor().extract(lecture)
        run = _RunContext(
            owner=self._owner,
            digest=lecture.digest,
            material=lecture,
            plan=plan,
            states=[ChunkState(chunk.id, chunk.index, source_ids=chunk.source_ids) for chunk in plan.chunks],
            tracker=tracker,
            emphasis=emphasis,
            template_id=template_id,
            model=self.model,
            cache_namespace=namespace,
            images_enabled=images_enabled,
            max_images_per_chunk=self.max_images_per_chunk,
            max_attempts=max_attempts or self.max_attempts,
            max_merge_levels=self.max_merge_levels,
            merge_fan_in=self.merge_fan_in,
            progress=progress,
            cancellation=cancellation or CancellationToken(),
            image_fallback=True,
            task_id=identifier,
        )
        result = GenerationResult(
            task_id=identifier,
            course_name=lecture.course_name,
            template_id=template_id,
            report="",
            chunks=tuple(self._chunk_metadata(chunk) for chunk in plan.chunks),
            chunk_states=run.states,
            emphasis=emphasis,
            citation_validation=None,
            usage=tracker.snapshot().to_dict(),
            _context=run,
        )
        self._process_chunks(run, result, only=None)
        self._finalize(run, result)
        return result

    def retry_failed(
        self,
        result: GenerationResult,
        chunk_ids: Optional[list[str]] = None,
        *,
        cancellation: Optional[CancellationToken] = None,
    ) -> GenerationResult:
        """Retry selected failed chunks only; retry attempts remain hard-bounded."""

        run = result._context
        if not isinstance(run, _RunContext) or run.owner is not self._owner:
            raise ValueError("result does not belong to this generator instance")
        selected = set(chunk_ids if chunk_ids is not None else
                       [item.chunk_id for item in (*result.failed_chunks, *result.pending_chunks)])
        valid = {item.chunk_id for item in result.chunk_states}
        unknown = selected - valid
        if unknown:
            raise ValueError(f"unknown chunk IDs: {sorted(unknown)}")
        run.cancellation = cancellation or CancellationToken()
        result.cancelled = False
        run.warnings = [item for item in run.warnings if "生成已取消" not in item
                        and not item.startswith(("分层合并失败", "生成在合并阶段", "引用校验", "引用格式"))]
        self._process_chunks(run, result, only=selected)
        self._finalize(run, result)
        return result

    @staticmethod
    def _chunk_metadata(chunk: LectureChunk) -> dict[str, Any]:
        return {
            "id": chunk.id,
            "index": chunk.index,
            "start_time": chunk.start_time,
            "end_time": chunk.end_time,
            "source_ids": list(chunk.source_ids),
            "character_count": chunk.char_count,
            "split_reason": chunk.reason,
        }

    def _process_chunks(self, run: _RunContext, result: GenerationResult, only: Optional[set[str]]) -> None:
        chunk_by_id = {item.id: item for item in run.plan.chunks}
        relevant = [item for item in run.states if (only is None or item.chunk_id in only)
                    and item.status in {"pending", "failed"}]
        for position, state in enumerate(relevant, start=1):
            if state.attempts >= run.max_attempts:
                continue
            try:
                run.cancellation.raise_if_cancelled()
            except GenerationCancelled:
                result.cancelled = True
                state.status = "pending"
                run.warnings.append("生成已取消；未开始的分段保留为待处理。")
                break
            chunk = chunk_by_id[state.chunk_id]
            self._emit(run, "chunk_started", chunk, position, len(relevant))
            image_payloads = chunk.images[:run.max_images_per_chunk] if run.images_enabled else ()
            if run.images_enabled and any(record.kind == "frame" and record.image_payload is None for record in chunk.records):
                warning = f"分段 {state.index} 有关键帧图片不可用，已使用可用文字素材。"
                if warning not in run.warnings:
                    run.warnings.append(warning)
            if not image_payloads and not any(record.text.strip() for record in chunk.records):
                state.status = "failed"
                state.error = "无可用图片或文字，待核对"
                run.warnings.append(f"分段 {state.index} {state.error}")
                self._emit(run, "chunk_failed", chunk, position, len(relevant), state.error)
                continue
            prompt = self.templates.prompt_for(
                run.template_id,
                material_context=chunk.text if image_payloads else chunk.text.replace("（图片可用）", "（未附图）"),
                emphasis_context=self._emphasis_for_chunk(run.emphasis, chunk),
                course_name=run.material.course_name,
                subject_preset=run.material.subject_preset,
                user_requirements=run.material.user_requirements,
            )
            key = self._cache_key(run, "chunk", chunk.id, prompt, bool(image_payloads))
            cached = self.cache.get(key)
            if cached is not None:
                state.summary = cached
                state.status = "success"
                state.error = None
                run.tracker.record_cache_hit()
                self._emit(run, "chunk_cached", chunk, position, len(relevant))
                continue
            self._request_with_fallback(run, state, prompt, image_payloads, key,
                                        attempt_limit=min(run.max_attempts, state.attempts + 1),
                                        has_text=any(record.text.strip() for record in chunk.records))
            if state.status == "failed":
                run.warnings.append(f"分段 {state.index} 生成失败（尝试 {state.attempts}/{run.max_attempts}）：{state.error}")
            elif state.status == "success" and only is not None:
                failure_prefix = f"分段 {state.index} 生成失败"
                run.warnings = [item for item in run.warnings if not item.startswith(failure_prefix)]
            self._emit(run, f"chunk_{state.status}", chunk, position, len(relevant), state.error)
        result.chunk_states = run.states
        result.usage = run.tracker.snapshot().to_dict()
        result.cancelled = result.cancelled or run.cancellation.cancelled

    def _request_with_fallback(self, run: _RunContext, state: ChunkState, prompt: str,
                               images: Any, cache_key: str, *, attempt_limit: int, has_text: bool) -> None:
        last_error: Optional[Exception] = None
        while state.attempts < attempt_limit:
            try:
                run.cancellation.raise_if_cancelled()
            except GenerationCancelled:
                state.status = "pending"
                return
            state.attempts += 1
            try:
                text = self._request(run, prompt, images)
                if not text.strip():
                    raise ValueError("model returned empty text")
                state.summary = text.strip()
                state.status = "success"
                state.error = None
                self.cache.set(cache_key, state.summary)
                return
            except GenerationCancelled:
                state.status = "pending"
                return
            except Exception as exc:
                last_error = exc
                if images and self._is_image_rejection(exc) and run.image_fallback and has_text:
                    run.warnings.append(f"分段 {state.index} 的图片请求被服务拒绝，已退回纯文本。")
                    prompt = prompt.replace("（图片可用）", "（未附图）")
                    fallback_key = self._cache_key(run, "chunk", state.chunk_id, prompt, False)
                    try:
                        text = self.cache.get(fallback_key)
                        if text is None:
                            text = self._request(run, prompt)
                        else:
                            run.tracker.record_cache_hit()
                        if not text.strip():
                            raise ValueError("model returned empty text")
                        state.summary = text.strip()
                        state.status = "success"
                        state.error = None
                        self.cache.set(fallback_key, state.summary)
                        return
                    except GenerationCancelled:
                        state.status = "pending"
                        return
                    except Exception as fallback_error:
                        last_error = fallback_error
                state.error = self._safe_error(last_error)
        if state.status != "success":
            state.status = "failed"
            state.error = self._safe_error(last_error) if last_error else "未知错误"

    def _request(self, run: _RunContext, prompt: str, images: Any = ()) -> str:
        run.cancellation.raise_if_cancelled()
        started = run.tracker.start_request(image_count=len(images))
        try:
            response = self.client.complete(run.model, prompt, images=images)
            output = response_text(response)
            run.tracker.record_success(response, prompt, started_at=started)
            return output
        except Exception:
            run.tracker.record_failure(started_at=started, prompt=prompt, image_count=len(images))
            raise

    def _finalize(self, run: _RunContext, result: GenerationResult) -> None:
        successes = [item for item in run.states if item.status == "success" and item.summary]
        result.report = ""
        result.citation_validation = None
        merge_ok = False
        if successes:
            summaries = [item.summary or "" for item in successes]
            try:
                merged = self._merge_bounded(run, summaries)
                run.cancellation.raise_if_cancelled()
                merge_ok = True
            except GenerationCancelled:
                result.cancelled = True
                run.warnings.append("生成在合并阶段被取消；已保留成功分段摘要。")
                merged = "\n\n---\n\n".join(summaries)
            except Exception as exc:
                run.warnings.append(f"分层合并失败：{self._safe_error(exc)}；已返回各分段摘要。")
                merged = "\n\n---\n\n".join(summaries)
            merged, raw_chapters = extract_chapters_block(merged)
            if raw_chapters is not None:
                mat_duration = float(run.material.metadata.get("duration") or 0.0)
                if mat_duration <= 0.0:
                    times = [
                        t for t in (
                            *(s.original_video_time if s.original_video_time is not None else s.recorded_time for s in run.material.transcript_segments),
                            *(f.original_video_time if f.original_video_time is not None else f.recorded_time for f in run.material.frames),
                        )
                        if isinstance(t, (int, float))
                    ]
                    mat_duration = max(times) if times else 0.0
                parsed_chapters, chapter_warnings = parse_and_validate_ai_chapters(raw_chapters, duration=mat_duration)
                result.chapters = parsed_chapters
                run.warnings.extend(chapter_warnings)
            else:
                result.chapters = []
            validation = validate_citations(merged, run.material, require_citation=self.require_citations)
            result.citation_validation = validation
            run.warnings.append(validation.report)
            result.report = repair_invalid_citations(merged, validation)
        failed = [item for item in run.states if item.status == "failed"]
        pending = [item for item in run.states if item.status == "pending"]
        if failed:
            marker = "\n\n> ⚠️ 部分分段生成失败，以下笔记不完整；可单独重试失败分段。\n> " + ", ".join(
                f"{item.index}（{item.chunk_id}）" for item in failed
            )
            result.report += marker
        if pending or result.cancelled:
            result.report += "\n\n> ⚠️ 生成已取消或仍有待处理分段；请勿将当前笔记视为完整课程总结。"
        result.warnings = list(dict.fromkeys(run.warnings))
        result.usage = run.tracker.snapshot().to_dict()
        result.complete = not failed and not pending and not result.cancelled and merge_ok
        result.chunk_states = run.states
        self._emit(run, "generation_complete" if result.complete else "generation_partial", None,
                   len(run.states) - len(pending), len(run.states), None,
                   failed_chunks=[item.chunk_id for item in failed],
                   pending_chunks=[item.chunk_id for item in pending],
                   complete=result.complete)

    def _merge_bounded(self, run: _RunContext, summaries: list[str]) -> str:
        level = 0
        current = summaries
        while len(current) > run.merge_fan_in:
            if level >= run.max_merge_levels:
                raise RuntimeError("达到最大分层合并层数，未继续递归压缩")
            next_level: list[str] = []
            for group_index in range(0, len(current), run.merge_fan_in):
                run.cancellation.raise_if_cancelled()
                group = current[group_index:group_index + run.merge_fan_in]
                prompt = self._merge_prompt(run, group, final=False, level=level + 1)
                key = self._cache_key(run, f"merge:{level}", str(group_index), prompt, False)
                cached = self.cache.get(key)
                if cached is not None:
                    run.tracker.record_cache_hit()
                    next_level.append(cached)
                else:
                    output = self._request(run, prompt)
                    if not output.strip():
                        raise ValueError("model returned empty merge summary")
                    output = output.strip()
                    self.cache.set(key, output)
                    next_level.append(output)
                self._emit(run, "merge_progress", None, min(group_index + run.merge_fan_in, len(current)), len(current), None,
                           merge_level=level + 1)
            current = next_level
            level += 1
        run.cancellation.raise_if_cancelled()
        final_prompt = self._merge_prompt(run, current, final=True, level=level)
        key = self._cache_key(run, "merge-final", str(level), final_prompt, False)
        cached = self.cache.get(key)
        if cached is not None:
            run.tracker.record_cache_hit()
            return cached
        output = self._request(run, final_prompt)
        if not output.strip():
            raise ValueError("model returned empty final note")
        result = output.strip()
        self.cache.set(key, result)
        return result

    def _merge_prompt(self, run: _RunContext, summaries: list[str], *, final: bool, level: int) -> str:
        context = "\n\n--- 分段摘要边界 ---\n\n".join(
            f"[分段摘要 {index + 1}]\n{summary}" for index, summary in enumerate(summaries)
        )
        if not final:
            instructions = (
                "仅合并同一课程的分段摘要，去除重复表述，保留有效知识点的精确来源 ID、公式、重点、疑点和时间信息，删除重复引文与空段说明。"
                "不要把未在输入中出现的事实补充进来。输出可供下一层合并的结构化 Markdown。"
            )
        else:
            instructions = (
                "将全部分段摘要合并成一份可复习的完整笔记，去重但不得遗漏课程尾部内容、关键公式、老师明确重点、"
                "老师明确排除内容或疑点。每个独立结论保留最直接的原始引用与精确 ID，删除空转写示例和重复引用；不要新增引用或将推测写成老师原话。"
            )
        return self.templates.prompt_for(
            run.template_id,
            task=f"第 {level + 1} 层合并：{instructions}",
            material_context=context,
            emphasis_context="重点及排除项以各段摘要为准，保留原有分类。",
            course_name=run.material.course_name,
            subject_preset=run.material.subject_preset,
            user_requirements=run.material.user_requirements,
            final=final,
        )

    @staticmethod
    def _emphasis_for_chunk(report: EmphasisReport, chunk: LectureChunk) -> str:
        ids = set(chunk.source_ids)
        findings = [item for item in report.findings if item.source_id in ids]
        if not findings:
            return "暂无本段明确重点表达；不要据此断言没有考试重点。"
        # A very long quoted clause may itself span many chunks.
        return EmphasisReport(tuple(item for item in findings if item.quote in chunk.text)).as_prompt_text()

    @staticmethod
    def _cache_key(run: _RunContext, stage: str, item_id: str, prompt: str, images: bool) -> str:
        payload = {
            "namespace": run.cache_namespace,
            "material": run.digest,
            "model": run.model,
            "template": run.template_id,
            "stage": stage,
            "item": item_id,
            "prompt": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "images": images,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    @staticmethod
    def _safe_error(error: Optional[BaseException]) -> str:
        if error is None:
            return "未知错误"
        message = " ".join(str(error).split())
        return message[:300] or error.__class__.__name__

    @staticmethod
    def _is_image_rejection(error: BaseException) -> bool:
        if error.__class__.__name__ == "ImagesRejected":
            return True
        text = str(error).lower()
        return any(token in text for token in (
            "image input unsupported", "vision not supported", "images are not supported",
            "multimodal not supported", "image rejected", "图片请求被拒绝", "不支持图片",
        ))

    @staticmethod
    def _emit(run: _RunContext, event: str, chunk: Optional[LectureChunk], current: int, total: int,
              error: Optional[str] = None, **extra: Any) -> None:
        if run.progress is None:
            return
        payload = {
            "task_id": run.task_id,
            "event": event,
            "current": current,
            "total": total,
            "progress": (current / total) if total else 1.0,
            "chunk_id": chunk.id if chunk else None,
            "chunk_index": chunk.index if chunk else None,
            "source_ids": list(chunk.source_ids) if chunk else [],
            "error": error,
            **extra,
        }
        try:
            run.progress(payload)
        except Exception:
            # A UI callback must not abort note generation.
            return
