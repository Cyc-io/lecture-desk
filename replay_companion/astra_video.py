"""Official GPT-6.3 Astra direct video understanding integration (OpenAI Files + Responses API).

Implements native visual + audio video analysis using:
  1. POST /files (purpose="user_data") for authorized local MP4/WebM upload (<= 512 MB)
  2. POST /responses with model="gpt-6.3-astra", tools=[{"type": "video_read", "execution": "server"}],
     and input_video_reference(execution="server", file_id=...)
  3. Poll the accepted task on the official endpoint, without resubmitting the video
  4. Best-effort DELETE /files/{file_id} cleanup after completion, failure, or cancellation

Never fakes direct video understanding with transcripts or extracted frames, and never
auto-switches providers or models.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import io
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Mapping, Optional
from urllib.parse import quote, urlsplit

import httpx

from .errors import friendly_http_error
from .fast_media import probe_media
from .intelligence.chapters import extract_chapters_block, parse_and_validate_ai_chapters
from .intelligence.generator import CancellationToken, GenerationCancelled
from .intelligence.models import format_timestamp, parse_timestamp
from .intelligence.templates import NoteTemplate
from .intelligence.usage import UsageTracker
from .presets import PRESETS
from .provider import Problem
from .security.logging import sanitize_text

ASTRA_MODEL_ID = "gpt-6.3-astra"
ASTRA_MODEL_RE = re.compile(r"^gpt-6\.3-astra(?:-\d{4}-\d{2}-\d{2})?$", re.I)
_FILE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
ASTRA_SUPPORTED_FORMATS = frozenset({"mp4", "webm"})
ASTRA_SUPPORTED_EXTENSIONS = frozenset({".mp4", ".webm"})
ASTRA_MAX_VIDEO_BYTES = 512 * 1024 * 1024  # 512 MiB official Files/video understanding limit

ASTRA_REFERENCE_PRICE_NOTE = (
    "按模型实际检视的视频画面/音频与输出 Token 计费（OpenAI 官方标准档参考：输入 $8 / 1M tokens、"
    "缓存输入 $0.40 / 1M tokens、输出 $40 / 1M tokens；实际费用以所配置服务商账单为准）"
)

_VIDEO_CITATION_RE = re.compile(
    r"\[(?P<label>视频|课堂)\s+(?P<ts>(?:\d{1,2}:)?\d{1,3}:[0-5]\d)(?:\s*[-–~]\s*(?P<ts_end>(?:\d{1,2}:)?\d{1,3}:[0-5]\d))?(?:[^\]\n]*)\]"
)


class AstraVideoError(Problem):
    """Explicit failure during GPT-6.3 Astra direct video analysis."""

    remote_file_deleted: bool | None = None


def is_astra_video_model(model: str) -> bool:
    return bool(isinstance(model, str) and ASTRA_MODEL_RE.fullmatch(model.strip()))


def _is_loopback_url(base_url: str) -> bool:
    host = (urlsplit(str(base_url or "")).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def is_valid_remote_file_id(file_id: Any) -> bool:
    if not isinstance(file_id, str):
        return False
    cleaned = file_id.strip()
    return bool(_FILE_ID_RE.fullmatch(cleaned) and ".." not in cleaned)


def _extract_error_detail(body: str) -> str:
    text = (body or "").strip()
    if not text:
        return ""
    raw = text[:220]
    try:
        import json

        parsed = json.loads(text)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or "").strip()
                code = str(err.get("code") or err.get("type") or "").strip()
                if msg and code:
                    raw = f"{code}: {msg}"[:260]
                elif msg:
                    raw = msg[:260]
            elif isinstance(err, str) and err.strip():
                raw = err.strip()[:260]
    except Exception:
        pass
    return sanitize_text(raw)


def validate_astra_request(
    *,
    settings: Mapping[str, Any],
    api_key: str,
    video_path: Optional[Path],
    confirmed: bool,
    consent: Optional[Mapping[str, Any]] = None,
    require_consent_binding: bool = False,
    max_video_bytes: int = ASTRA_MAX_VIDEO_BYTES,
) -> dict[str, Any]:
    """Validate toggle, per-task consent binding, model, auth, and local video media before any upload."""
    if settings.get("astraDirectVideo") is not True:
        raise AstraVideoError(
            "未启用「GPT-6.3 Astra 直接从视频生成笔记」配置；请在「设置与诊断 → API 模型与密钥安全」中手动开启。"
        )
    if confirmed is not True:
        raise AstraVideoError(
            "未确认本次任务的本地视频上传授权，已拒绝上传（本地视频未离开本机）。"
        )
    if require_consent_binding and not isinstance(consent, Mapping):
        raise AstraVideoError(
            "缺少与实际文件和目标地址绑定的逐任务上传授权凭据，已拒绝上传（本地视频未离开本机）。"
        )
    base_url = str(settings.get("baseURL") or "").strip().rstrip("/")
    if not base_url:
        raise AstraVideoError("未配置有效的 API Base URL，无法发起 GPT-6.3 Astra 直接视频理解。")
    model = str(settings.get("model") or "").strip()
    if not is_astra_video_model(model):
        raise AstraVideoError(
            f"当前模型（{model or '未配置'}）不支持 GPT-6.3 Astra 直接视频理解。"
            f"请将模型设置为 {ASTRA_MODEL_ID} 后重试；系统不会自动切换服务商，也不会用逐字稿或抽帧冒充视频理解。"
        )
    if not str(api_key or "").strip() and not _is_loopback_url(base_url):
        raise AstraVideoError(
            "启用 GPT-6.3 Astra 直接视频理解前，请先在「设置与诊断」中配置并保存对应的 API Key（受 Windows DPAPI 保护）；"
            "本地视频未上传，系统不会自动切换服务商。"
        )
    if video_path is None:
        raise AstraVideoError(
            "当前课程未关联可用的本地视频文件，无法使用 GPT-6.3 Astra 直接从视频生成笔记。"
            "请先关联本地 MP4/WebM 视频，或改用原有本地转写流程（系统不会用逐字稿或抽帧冒充直接视频理解）。"
        )
    raw_path = Path(video_path)
    if raw_path.is_symlink():
        raise AstraVideoError("不支持上传符号链接视频文件。")
    try:
        resolved = raw_path.resolve(strict=True)
    except OSError:
        raise AstraVideoError("关联的本地视频文件不存在或无法读取，请重新关联后再试。") from None
    if not resolved.is_file():
        raise AstraVideoError("目标路径不是有效的本地视频文件。")
    size_bytes = resolved.stat().st_size
    if size_bytes <= 0:
        raise AstraVideoError("本地视频文件为空（0 字节），无法上传分析。")
    if size_bytes > max_video_bytes:
        limit_mb = max_video_bytes / (1024 * 1024)
        actual_mb = size_bytes / (1024 * 1024)
        raise AstraVideoError(
            f"本地视频文件大小（{actual_mb:.1f} MB）超过 GPT-6.3 Astra 官方单文件直传上限（{limit_mb:.0f} MB）。"
            "请先裁剪/分段压缩，或改用原有本地离线解析流程（系统不会自动切换服务商）。"
        )

    from .stage_cache import compute_media_fingerprint

    actual_fingerprint = compute_media_fingerprint(resolved)
    if isinstance(consent, Mapping):
        c_url = str(consent.get("baseURL") or "").strip().rstrip("/")
        c_model = str(consent.get("model") or "").strip()
        if c_url != base_url or c_model != model:
            raise AstraVideoError(
                "上传授权绑定的目标 API 地址或模型与当前配置不一致，已拒绝上传；请刷新后重新逐任务确认。"
            )
        c_size = consent.get("sizeBytes")
        if c_size is None:
            if require_consent_binding:
                raise AstraVideoError("上传授权缺少已确认文件大小信息，已拒绝上传；请重新确认。")
        else:
            try:
                if int(c_size) != size_bytes:
                    raise AstraVideoError("本地视频文件大小与确认授权时不一致（文件可能已被替换或修改），已拒绝上传。")
            except (TypeError, ValueError):
                raise AstraVideoError("上传授权中的文件大小格式无效，已拒绝上传。") from None
        c_fp = str(consent.get("fingerprint") or "").strip()
        if c_fp:
            if c_fp != actual_fingerprint:
                raise AstraVideoError("本地视频文件指纹与确认授权时不一致（文件已被替换或修改），已拒绝上传。")
        elif require_consent_binding:
            raise AstraVideoError("上传授权缺少实际文件指纹绑定，已拒绝上传；请重新确认。")
        c_name = str(consent.get("fileName") or "").strip()
        if c_name and not consent.get("allowRenamedCopy") and c_name != resolved.name:
            raise AstraVideoError("本地视频文件名与确认授权时不一致，已拒绝上传；请重新确认。")

    media_info = probe_media(resolved)
    if not media_info.get("hasVideo"):
        raise AstraVideoError(
            "当前文件为纯音频或不含有效视频轨，无法使用 GPT-6.3 Astra 直接视频理解；请改用原有本地语音转写流程。"
        )
    container = str(media_info.get("containerFormat") or "").strip().lower()
    ext = resolved.suffix.lower()
    if container not in ASTRA_SUPPORTED_FORMATS:
        raise AstraVideoError(
            f"GPT-6.3 Astra 官方视频直传仅支持 MP4 和 WebM 格式（当前检测到：{container or ext or '未知格式'}）。"
            "请先转换为 MP4/WebM，或使用原有本地离线解析流程。"
        )
    mime_type = "video/webm" if container == "webm" else "video/mp4"
    return {
        "path": resolved,
        "file_name": resolved.name,
        "size_bytes": size_bytes,
        "fingerprint": actual_fingerprint,
        "container": container,
        "mime_type": mime_type,
        "duration": float(media_info.get("duration") or 0.0),
        "has_audio": bool(media_info.get("hasAudio")),
        "has_video": bool(media_info.get("hasVideo")),
        "base_url": base_url,
        "model": model,
    }


def build_astra_video_prompt(
    *,
    course_name: str,
    template: NoteTemplate,
    subject_preset: str = "general",
    duration: float = 0.0,
    has_audio: bool = True,
    user_requirements: str = "",
) -> str:
    """Build the direct visual+audio lecture note prompt requiring original timeline citations."""
    preset_info = PRESETS.get(subject_preset) or PRESETS["general"]
    preset_label = preset_info[0]
    preset_hint = preset_info[1]
    sections = "、".join(template.required_sections) if template.required_sections else "课程概览、核心知识点、关键画面与板书、复习总结"
    dur_text = format_timestamp(duration) if duration > 0 else "以视频实际时长为准"
    audio_note = (
        "请综合分析视频的原始画面（PPT、板书、公式推导、演示操作、图表变化）与原始音频（老师讲解、强调语调、口头补充）。"
        if has_audio
        else "检测到该视频无音轨，请基于原始视频画面（PPT、板书、演示内容）整理笔记，并如实注明无音频内容，绝不编造口述内容。"
    )
    extra = f"\n- 用户附加要求：{user_requirements.strip()}" if (user_requirements and user_requirements.strip()) else ""

    return (
        f"你正在通过官方视频理解工具（video_read）直接查看课程《{course_name}》的原始课堂视频（总时长约 {dur_text}）。\n"
        f"{audio_note}\n\n"
        "请严格遵守以下规则，用清晰规范的中文 Markdown 生成结构化复习笔记：\n"
        f"1. 学科方向：{preset_label}（{preset_hint}）。\n"
        f"2. 笔记模板：{template.name} — {template.instructions}\n"
        f"3. 建议覆盖栏目：{sections}。\n"
        "4. 【原始时间轴引用（必须遵守）】：每个关键知识点、公式、PPT/板书结论或重要讲解后，必须附上原始视频时间轴引用，"
        "格式为 `[视频 MM:SS]` 或 `[视频 HH:MM:SS]`（例如 `[视频 00:12]`、`[视频 12:45]`），时间戳必须落在视频真实时长范围内，禁止编造不存在的时间点或画面。\n"
        "5. 公式请使用规范 LaTeX（行内 `$...$`，独立公式 `$$...$$`）；若画面模糊或听不清，请直接标注「待核对」，不要臆测。\n"
        "6. 请在笔记最末尾追加一个机器可读的课程章节代码块（严格 JSON 数组，时间单位为秒，按时间升序，2~10 个章节）：\n"
        "```lecture-chapters\n"
        '[{"startTime": 0, "title": "章节标题", "heading": "对应二级标题"}]\n'
        "```"
        f"{extra}\n"
    )


def validate_video_timeline_citations(markdown: str, *, duration: float) -> dict[str, Any]:
    """Validate [视频 MM:SS] timeline references against the actual video duration."""
    citations: list[dict[str, Any]] = []
    invalid_raws: list[str] = []
    max_sec = max(0.0, float(duration or 0.0))
    tolerance = 2.0

    for match in _VIDEO_CITATION_RE.finditer(markdown or ""):
        raw = match.group(0)
        label = match.group("label")
        ts_str = match.group("ts")
        ts_end_str = match.group("ts_end")
        start_sec = parse_timestamp(ts_str)
        end_sec = parse_timestamp(ts_end_str) if ts_end_str else None
        valid = True
        reason = ""
        if start_sec is None or start_sec < 0:
            valid = False
            reason = "时间戳格式无效"
        elif max_sec > 0 and start_sec > max_sec + tolerance:
            valid = False
            reason = f"时间戳超出原始视频时长（{format_timestamp(max_sec)}）"
        elif end_sec is not None:
            if end_sec < start_sec:
                valid = False
                reason = "结束时间早于开始时间"
            elif max_sec > 0 and end_sec > max_sec + tolerance:
                valid = False
                reason = f"结束时间超出原始视频时长（{format_timestamp(max_sec)}）"
        citations.append({
            "raw": raw,
            "label": label,
            "value": f"{ts_str}-{ts_end_str}" if ts_end_str else ts_str,
            "timestamp_sec": start_sec,
            "source_id": f"video:{int(round(start_sec or 0))}",
            "valid": valid,
            "reason": reason,
        })
        if not valid:
            invalid_raws.append(raw)

    missing_count = 1 if not citations else 0
    invalid_count = len(invalid_raws)
    repaired = markdown or ""
    for raw in dict.fromkeys(invalid_raws):
        repaired = repaired.replace(raw, f"{raw}（待核对：时间戳超出原始视频时长）")
    if missing_count:
        repaired = repaired.rstrip() + "\n\n> 待核对：模型输出未包含原始视频时间轴引用（如 `[视频 00:10]`），建议结合原视频核对。"
        report = "未检测到原始视频时间轴引用，已标注待核对。"
    elif invalid_count:
        report = f"检测到 {invalid_count} 处原始视频时间轴超出视频时长，已标记为待核对；仍需人工核对课堂事实。"
    else:
        report = f"已核验 {len(citations)} 处原始视频时间轴引用（均位于视频时长范围内）；仍需人工核对课堂事实。"

    return {
        "citations": citations,
        "invalid_count": invalid_count,
        "missing_count": missing_count,
        "valid": invalid_count == 0 and missing_count == 0,
        "report": report,
        "unverified_quotes": [],
        "repaired_markdown": repaired,
    }


def extract_responses_text(data: Mapping[str, Any]) -> str:
    """Extract final assistant text from an OpenAI Responses API JSON payload."""
    if not isinstance(data, Mapping):
        raise AstraVideoError("Responses API 响应格式无效")
    if data.get("error"):
        detail = _extract_error_detail(str(data.get("error")))
        raise AstraVideoError(f"GPT-6.3 Astra 视频理解接口返回错误：{detail}")
    status = str(data.get("status") or "").strip().lower()
    if status in {"incomplete", "in_progress", "queued"}:
        raise AstraVideoError("视频分析未完整返回，未将部分内容写入笔记。")
    if status == "failed":
        raise AstraVideoError("GPT-6.3 Astra 视频理解任务执行失败，请稍后重试。")
    if status == "cancelled":
        raise GenerationCancelled("生成已由用户取消")

    direct = data.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    chunks: list[str] = []
    output = data.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, Mapping):
                continue
            item_type = str(item.get("type") or "")
            if item_type == "message":
                content = item.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, Mapping):
                            continue
                        ptype = str(part.get("type") or "")
                        if ptype in ("output_text", "text") and isinstance(part.get("text"), str):
                            chunks.append(part["text"])
                elif isinstance(content, str):
                    chunks.append(content)
            elif item_type in ("output_text", "text") and isinstance(item.get("text"), str):
                chunks.append(item["text"])
    text = "\n".join(c.strip() for c in chunks if c and c.strip()).strip()
    if not text:
        raise AstraVideoError("GPT-6.3 Astra 未返回有效的笔记正文。")
    return text


def _translate_astra_http_error(
    status_code: int,
    *,
    stage: str,
    model: str,
    body: str,
    max_video_bytes: int = ASTRA_MAX_VIDEO_BYTES,
) -> AstraVideoError:
    detail = _extract_error_detail(body)
    low = f"{detail} {body[:600]}".lower()
    suffix = "系统不会自动切换服务商，也不会使用逐字稿或抽帧冒充视频理解。"

    if status_code == 401:
        return AstraVideoError(
            f"GPT-6.3 Astra {stage}鉴权失败（HTTP 401）：API Key 无效、已过期或与当前 Base URL 不匹配，请在「设置与诊断」重新核对密钥。{suffix}"
        )
    if status_code == 403:
        return AstraVideoError(
            f"GPT-6.3 Astra {stage}拒绝访问（HTTP 403）：当前账号无权限调用 {model} 或 Files/Responses 视频理解接口，请检查服务商控制台权限。{suffix}"
        )
    if status_code == 413 or any(k in low for k in ("file too large", "entity too large", "exceeds maximum size", "size limit")):
        limit_mb = max_video_bytes / (1024 * 1024)
        return AstraVideoError(
            f"GPT-6.3 Astra {stage}媒体大小超出限制（HTTP {status_code}，单文件上限 {limit_mb:.0f} MB）：{detail or '请压缩或分段后再试'}。{suffix}"
        )
    if status_code in (400, 404, 405, 415, 422):
        unsupported_hint = any(
            k in low
            for k in (
                "video_read",
                "input_video_reference",
                "model_not_found",
                "does not exist",
                "not supported",
                "unsupported",
                "unknown tool",
                "unknown parameter",
                "invalid_model",
                "responses",
                "not found",
            )
        )
        if unsupported_hint or status_code in (404, 405):
            return AstraVideoError(
                f"当前 API 服务或模型（{model}）不支持 GPT-6.3 Astra 官方视频理解接口（/files + /responses video_read，HTTP {status_code}）"
                f"{'：' + detail if detail else ''}。{suffix}"
            )
        return AstraVideoError(
            f"GPT-6.3 Astra {stage}请求参数不被接受（HTTP {status_code}）{'：' + detail if detail else ''}。{suffix}"
        )
    return AstraVideoError(f"{friendly_http_error(status_code, context='GPT-6.3 Astra ' + stage, body=body)} {suffix}")


class _CancellableFileReader(io.RawIOBase):
    """Streaming file reader that enforces cancellation and reports upload progress."""

    def __init__(
        self,
        path: Path,
        *,
        total_bytes: int,
        cancellation: CancellationToken,
        on_bytes: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        self._fp = path.open("rb")
        self._total = max(1, int(total_bytes))
        self._read_bytes = 0
        self._cancellation = cancellation
        self._on_bytes = on_bytes
        self._last_report = 0.0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._fp.fileno()

    def tell(self) -> int:
        return self._fp.tell()

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._fp.seek(offset, whence)

    def read(self, size: int = -1) -> bytes:
        self._cancellation.raise_if_cancelled()
        chunk_size = 262144 if (size is None or size < 0) else min(size, 262144)
        data = self._fp.read(chunk_size)
        if data:
            self._read_bytes += len(data)
            now = time.monotonic()
            if self._on_bytes and (now - self._last_report >= 0.1 or self._read_bytes >= self._total):
                self._last_report = now
                self._on_bytes(min(self._read_bytes, self._total), self._total)
        return data

    def close(self) -> None:
        try:
            self._fp.close()
        finally:
            super().close()


@dataclass
class AstraVideoNoteResult:
    task_id: str
    template_id: str
    model: str
    report: str
    chapters: list[dict[str, Any]] = field(default_factory=list)
    citation_validation: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    complete: bool = True
    cancelled: bool = False
    file_id: Optional[str] = None
    remote_file_deleted: Optional[bool] = None
    media_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "template_id": self.template_id,
            "model": self.model,
            "mode": "astra_direct_video",
            "complete": self.complete,
            "cancelled": self.cancelled,
            "warnings": list(self.warnings),
            "usage": dict(self.usage),
            "citation_validation": {
                k: v for k, v in self.citation_validation.items() if k != "repaired_markdown"
            },
            "chapters": list(self.chapters),
            "direct_video": {
                "api": "openai.responses.video_read",
                "execution": "server",
                "model": self.model,
                "file_name": self.media_meta.get("file_name"),
                "file_size_bytes": self.media_meta.get("size_bytes"),
                "duration_sec": self.media_meta.get("duration"),
                "media_format": self.media_meta.get("container"),
                "has_video": self.media_meta.get("has_video"),
                "has_audio": self.media_meta.get("has_audio"),
                "remote_file_deleted": self.remote_file_deleted,
            },
        }


_POLL_SECONDS = 3.0
_BACKGROUND_LIMIT = 30 * 60.0
_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def _use_background(base_url: str) -> bool:
    # Compatible endpoints may only implement synchronous POST /responses.
    return base_url.rstrip("/").lower() in {"https://api.openai.com/v1", "https://api.openai.com:443/v1"}


def _network_error(stage: str, exc: Exception) -> AstraVideoError:
    if isinstance(exc, httpx.RemoteProtocolError):
        reason = "连接中断或响应不完整，请检查网络、代理或网关的长连接限制"
    elif isinstance(exc, httpx.ConnectTimeout):
        reason = "建立连接超时，请检查网络与 API 地址"
    elif isinstance(exc, httpx.ReadTimeout):
        reason = "等待服务端响应超时"
    elif isinstance(exc, httpx.WriteTimeout):
        reason = "发送数据超时，请检查上行网络"
    else:
        reason = "通信失败，请检查网络与 API 地址"
    return AstraVideoError(f"{stage}时{reason}（{type(exc).__name__}）。")


def _cancel_background(base_url: str, api_key: str, response_id: str) -> bool:
    # Local cancellation closes the original client.
    try:
        with httpx.Client(
            base_url=base_url + "/", headers={"Authorization": "Bearer " + api_key},
            timeout=5.0, trust_env=False, follow_redirects=False,
        ) as client:
            res = client.post(f"responses/{response_id}/cancel")
            data = res.json()
            return (res.is_success and isinstance(data, dict) and data.get("id") == response_id
                    and data.get("status") in ("cancelled", "completed", "failed", "incomplete"))
    except (httpx.HTTPError, OSError, ValueError):
        return False


def _poll_response(
    client: httpx.Client, initial: dict[str, Any], *, base_url: str, api_key: str,
    token: CancellationToken, emit: Callable, warnings: list[str],
) -> dict[str, Any]:
    """Retry reads of a known job only. Never replay the upload or the billable POST."""
    rid = initial.get("id")
    if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", rid):
        raise AstraVideoError("后台任务编号无效，无法查询或取消。请先核对服务商记录，避免重复提交。")
    start = time.monotonic()
    deadline = start + _BACKGROUND_LIMIT
    status = initial["status"]
    failures = 0
    stopped = threading.Event()
    token.add_callback(stopped.set)
    try:
        while True:
            token.raise_if_cancelled()
            now = time.monotonic()
            if now >= deadline:
                raise AstraVideoError("等待视频分析结果超过 30 分钟，已停止查询。")
            label = "等待云端排队" if status == "queued" else "云端正在分析视频"
            if failures:
                label = "查询中断，正在重新连接原任务"
            emit("astra_analyzing", 1, 2, 0.52, f"{label} · 已等待 {int(now - start)} 秒")
            stopped.wait(min(deadline - now, 15.0, _POLL_SECONDS * 2 ** failures))
            token.raise_if_cancelled()
            budget = deadline - time.monotonic()
            if budget <= 0:
                continue
            try:
                res = client.get(f"responses/{rid}", timeout=min(20.0, budget))
            except (httpx.TransportError, RuntimeError, OSError) as exc:
                token.raise_if_cancelled()
                failures += 1
                if failures > 4:
                    raise _network_error("查询原视频任务", exc) from None
                continue
            token.raise_if_cancelled()
            if res.status_code in _RETRYABLE_STATUS and failures < 4:
                failures += 1
                continue
            if not res.is_success:
                raise AstraVideoError(f"查询原视频任务失败（HTTP {res.status_code}），没有重新提交。")
            try:
                data = res.json()
            except ValueError:
                raise AstraVideoError("查询视频任务时收到无效响应。") from None
            if not isinstance(data, dict) or data.get("id") != rid:
                raise AstraVideoError("视频任务编号不匹配，未保存本次结果。")
            status = data.get("status")
            if status in ("completed", "failed", "cancelled", "incomplete"):
                return data
            if status not in ("queued", "in_progress"):
                raise AstraVideoError("无法识别视频分析状态，未保存本次结果。")
            failures = 0
    except (GenerationCancelled, AstraVideoError) as exc:
        if not _cancel_background(base_url, api_key, rid):
            detail = "未能确认云端分析已停止，请先核对服务商用量，避免重复提交。"
            if isinstance(exc, AstraVideoError):
                raise AstraVideoError(f"{exc}{detail}") from None
            warnings.append(detail)
        raise


def _cleanup_remote_file(base_url: str, api_key: str, file_id: str) -> bool:
    """Best-effort deletion of the temporary uploaded video file from OpenAI Files API."""
    if not is_valid_remote_file_id(file_id):
        return False
    safe_id = quote(file_id.strip(), safe="")
    headers = {"Authorization": "Bearer " + api_key} if api_key else {}
    try:
        with httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=15.0,
            trust_env=False,
            follow_redirects=False,
        ) as cleanup_client:
            res = cleanup_client.delete(f"files/{safe_id}")
            if res.status_code in (204, 404):
                return True
            if res.status_code != 200:
                return False
            data = res.json()
            return isinstance(data, dict) and data.get("id") == file_id and data.get("deleted") is True
    except Exception:
        return False


def generate_note_from_video_astra(
    *,
    video_path: Path,
    course_name: str,
    settings: Mapping[str, Any],
    api_key: str,
    template: NoteTemplate,
    subject_preset: str = "general",
    user_requirements: str = "",
    confirmed: bool = False,
    consent: Optional[Mapping[str, Any]] = None,
    require_consent_binding: bool = False,
    task_id: Optional[str] = None,
    cancellation: Optional[CancellationToken] = None,
    progress: Optional[Callable[[dict[str, Any]], None]] = None,
    prices: Optional[Mapping[str, Any]] = None,
    max_video_bytes: int = ASTRA_MAX_VIDEO_BYTES,
    upload_timeout: float = 600.0,
    response_timeout: float = 600.0,
) -> AstraVideoNoteResult:
    """Run direct video-to-note generation via GPT-6.3 Astra Files + Responses video_read API."""
    token = cancellation or CancellationToken()
    validated = validate_astra_request(
        settings=settings,
        api_key=api_key,
        video_path=video_path,
        confirmed=confirmed,
        consent=consent,
        require_consent_binding=require_consent_binding,
        max_video_bytes=max_video_bytes,
    )
    base_url = validated["base_url"]
    model = validated["model"]
    resolved_path: Path = validated["path"]
    size_bytes: int = validated["size_bytes"]
    duration: float = validated["duration"]
    mime_type: str = validated["mime_type"]

    prompt = build_astra_video_prompt(
        course_name=course_name,
        template=template,
        subject_preset=subject_preset,
        duration=duration,
        has_audio=validated["has_audio"],
        user_requirements=user_requirements,
    )
    tracker = UsageTracker(task_id=task_id, model=model, prices=prices)

    def emit(event: str, current: int, total: int, ratio: float, detail: str = "") -> None:
        if progress:
            progress({
                "event": event,
                "current": current,
                "total": total,
                "progress": max(0.0, min(1.0, float(ratio))),
                "detail": detail,
            })

    headers = {"Authorization": "Bearer " + api_key} if api_key else {}
    client = httpx.Client(
        base_url=base_url + "/",
        headers=headers,
        timeout=httpx.Timeout(connect=30.0, read=response_timeout, write=upload_timeout, pool=30.0),
        trust_env=False,
        follow_redirects=False,
    )

    def _abort_client() -> None:
        try:
            client.close()
        except Exception:
            pass

    token.add_callback(_abort_client)

    file_id: Optional[str] = None
    remote_deleted: Optional[bool] = None
    started_req: Optional[float] = None
    warnings: list[str] = []
    result: Optional[AstraVideoNoteResult] = None

    try:
        token.raise_if_cancelled()
        emit("astra_uploading", 0, 2, 0.05, f"正在上传授权本地视频（{validated['file_name']}）…")

        reader = _CancellableFileReader(
            resolved_path,
            total_bytes=size_bytes,
            cancellation=token,
            on_bytes=lambda done, tot: emit(
                "astra_uploading",
                0,
                2,
                0.05 + 0.40 * (done / max(tot, 1)),
                f"上传中 {done * 100 // max(tot, 1)}%",
            ),
        )
        try:
            upload_res = client.post(
                "files",
                headers={"Connection": "close"},
                data={"purpose": "user_data"},
                files={"file": (resolved_path.name, reader, mime_type)},
            )
        except GenerationCancelled:
            raise
        except (httpx.HTTPError, RuntimeError, OSError, ValueError) as exc:
            if token.cancelled:
                raise GenerationCancelled("生成已由用户取消") from None
            raise _network_error("上传视频至 Files 接口", exc) from None
        finally:
            reader.close()

        # Read a successful file ID before processing cancellation so cleanup can run.
        if not upload_res.is_success:
            token.raise_if_cancelled()
            raise _translate_astra_http_error(
                upload_res.status_code,
                stage="视频上传（Files API）",
                model=model,
                body=upload_res.text,
                max_video_bytes=max_video_bytes,
            )
        try:
            upload_data = upload_res.json()
            raw_file_id = str(upload_data.get("id") or "").strip() if isinstance(upload_data, Mapping) else ""
        except ValueError:
            raw_file_id = ""
        if not is_valid_remote_file_id(raw_file_id):
            raise AstraVideoError("Files API 返回无效或不安全的 file_id，已中止操作。")
        file_id = raw_file_id

        token.raise_if_cancelled()
        emit("astra_analyzing", 1, 2, 0.52, f"视频分析中 · {model}")

        payload = {
            "model": model,
            "tools": [
                {
                    "type": "video_read",
                    "execution": "server",
                }
            ],
            "input": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_video_reference",
                            "execution": "server",
                            "file_id": file_id,
                        },
                        {
                            "type": "input_text",
                            "text": prompt,
                        },
                    ],
                }
            ],
        }
        background = _use_background(base_url)
        if background:
            payload.update(background=True, store=False)
        started_req = tracker.start_request(image_count=0)
        try:
            resp = client.post("responses", json=payload)
        except (httpx.HTTPError, RuntimeError, OSError, ValueError) as exc:
            if token.cancelled:
                raise GenerationCancelled("生成已由用户取消") from None
            tracker.record_failure(started_at=started_req, prompt=prompt)
            cause = _network_error("提交视频分析请求（Responses）", exc)
            raise AstraVideoError(
                f"视频已上传。{cause}未收到任务结果，未自动重发。请先核对服务商用量，避免重复计费。"
            ) from None

        if not resp.is_success:
            token.raise_if_cancelled()
            tracker.record_failure(started_at=started_req, prompt=prompt)
            raise _translate_astra_http_error(
                resp.status_code,
                stage="视频理解（Responses API）",
                model=model,
                body=resp.text,
                max_video_bytes=max_video_bytes,
            )
        try:
            resp_data = resp.json()
        except ValueError:
            tracker.record_failure(started_at=started_req, prompt=prompt)
            raise AstraVideoError("Responses API 返回非 JSON 响应，请检查当前服务商是否支持官方 OpenAI Responses API。") from None

        try:
            if background and isinstance(resp_data, dict) and resp_data.get("status") in ("queued", "in_progress"):
                resp_data = _poll_response(
                    client, resp_data, base_url=base_url, api_key=api_key, token=token, emit=emit, warnings=warnings,
                )
            token.raise_if_cancelled()
            raw_markdown = extract_responses_text(resp_data)
        except AstraVideoError:
            tracker.record_failure(started_at=started_req, prompt=prompt)
            raise
        usage_payload = {
            "output_text": raw_markdown,
            "usage": resp_data.get("usage") if isinstance(resp_data, Mapping) else None,
        }
        tracker.record_success(usage_payload, prompt, started_at=started_req)

        cleaned_md, chapters_raw = extract_chapters_block(raw_markdown)
        chapters: list[dict[str, Any]] = []
        if chapters_raw:
            chapters, ch_warnings = parse_and_validate_ai_chapters(
                chapters_raw,
                duration=duration,
            )
            warnings.extend(ch_warnings)

        citation_info = validate_video_timeline_citations(cleaned_md, duration=duration)
        final_markdown = citation_info["repaired_markdown"]
        if not citation_info["valid"]:
            warnings.append(citation_info["report"])

        emit("generation_complete", 2, 2, 1.0, "GPT-6.3 Astra 直接视频笔记已生成")
        result = AstraVideoNoteResult(
            task_id=tracker.task_id,
            template_id=template.id,
            model=model,
            report=final_markdown,
            chapters=chapters,
            citation_validation=citation_info,
            usage=tracker.snapshot().to_dict(),
            warnings=warnings,
            complete=True,
            cancelled=False,
            file_id=file_id,
            remote_file_deleted=None,
            media_meta=validated,
        )
    except GenerationCancelled:
        emit("generation_cancelled", 0, 2, 0.0, "已取消 GPT-6.3 Astra 直接视频理解任务")
        result = AstraVideoNoteResult(
            task_id=tracker.task_id,
            template_id=template.id,
            model=model,
            report="",
            warnings=[*warnings, "GPT-6.3 Astra 直接视频理解任务已取消。"],
            usage=tracker.snapshot().to_dict(),
            complete=False,
            cancelled=True,
            file_id=file_id,
            remote_file_deleted=None,
            media_meta=validated,
        )
    except AstraVideoError as exc:
        if file_id:
            remote_deleted = _cleanup_remote_file(base_url, api_key, file_id)
            file_id = None
            if not remote_deleted:
                failure = AstraVideoError(
                    f"{exc}（另：云端临时视频文件自动清理未确认成功，请在服务商控制台核对 Files 存储。）"
                )
                failure.remote_file_deleted = False
                raise failure from None
            exc.remote_file_deleted = True
        raise
    finally:
        try:
            client.close()
        except Exception:
            pass
        if file_id:
            remote_deleted = _cleanup_remote_file(base_url, api_key, file_id)
            if result is not None:
                result.remote_file_deleted = remote_deleted
                if not remote_deleted:
                    result.warnings.append("云端临时视频文件自动清理未确认成功，请在服务商控制台核对 Files 存储。")
    assert result is not None
    return result
