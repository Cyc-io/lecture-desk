"""Pipelined offline lecture processing engine:
Audio-first extraction -> Bounded-queue streaming ASR -> Parallel sparse PPT + OCR ->
Non-destructive content filtering -> Multi-stage caching -> Incremental AI note generation."""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable, Optional
import uuid

from .asr import ASR_MODEL_VERSION, borrow_recognizer, get_shared_recognizer, prepare as prepare_asr, transcribe_chunk
from .astra_video import AstraVideoError, validate_astra_request
from .benchmarks import SpeedHistory
from .content_filter import run_content_filter
from .courseware import build_courseware_pipeline_matcher
from .engine import Engine, course_name, read, save
from .errors import CAMPUS_HINT
from .voice import VOICE_WARNING, quiet_pcm, sparse_speech, useful_text
from .fast_media import (
    RangeFallbackRequired,
    RangeFileIO,
    extract_audio_segments,
    extract_slides_sparse,
    parse_time_ranges,
    probe_media,
)
from .intelligence.chapters import generate_rule_chapters, load_chapters, save_chapters
from .intelligence.generator import CancellationToken
from .media_registry import MediaRegistry
from .ocr import shared_ocr
from .offline_video import (
    Track,
    _parse_vod,
    download as download_cloud_track,
    make_range_fetcher,
    resolve_tracks as resolve_cloud_tracks,
)
from .presets import PRESETS
from .provider import Problem
from .stage_cache import FingerprintIndex, StageCache, compute_media_fingerprint, stage_key

_ORIG_GET_SHARED_RECOGNIZER = get_shared_recognizer


@dataclass(frozen=True)
class ResourcePolicy:
    id: str
    name: str
    net_concurrency: int
    cpu_concurrency: int
    ai_concurrency: int
    asr_threads: int
    video_threads: int
    queue_size: int
    slide_base_interval: float
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "netConcurrency": self.net_concurrency,
            "cpuConcurrency": self.cpu_concurrency,
            "aiConcurrency": self.ai_concurrency,
            "asrThreads": self.asr_threads,
            "videoThreads": self.video_threads,
            "queueSize": self.queue_size,
            "slideBaseInterval": self.slide_base_interval,
            "description": self.description,
        }


def build_resource_policies() -> dict[str, ResourcePolicy]:
    cores = max(1, os.cpu_count() or 2)
    return {
        "eco": ResourcePolicy(
            id="eco",
            name="节能模式",
            net_concurrency=1,
            cpu_concurrency=1,
            ai_concurrency=1,
            asr_threads=min(2, cores),
            video_threads=1,
            queue_size=3,
            slide_base_interval=5.0,
            description="低 CPU 与内存占用，适合轻薄本和后台运行",
        ),
        "balanced": ResourcePolicy(
            id="balanced",
            name="均衡模式",
            net_concurrency=2,
            cpu_concurrency=min(2, max(1, cores // 2)),
            ai_concurrency=2,
            asr_threads=min(4, max(1, cores // 2)),
            video_threads=2,
            queue_size=6,
            slide_base_interval=3.0,
            description="默认推荐：兼顾解析速度与日常使用流畅度",
        ),
        "performance": ResourcePolicy(
            id="performance",
            name="性能模式",
            net_concurrency=3,
            cpu_concurrency=min(3, max(2, cores // 2)),
            ai_concurrency=3,
            asr_threads=min(6, cores),
            video_threads=min(4, cores),
            queue_size=8,
            slide_base_interval=2.0,
            description="充分调度多核与网络并发，适合批量集中处理多门课",
        ),
    }


VALID_MODES = ("fast_text", "full_multimedia", "assets_only")
_TRANSCRIPT_SORT_KEY = lambda line: float(line[1:line.index("s]")]) if line.startswith("[") and "s]" in line else 1e12


def initial_stages(
    mode: str,
    *,
    need_download: bool,
    need_slides: bool,
    need_ocr: bool,
    need_note: bool,
    direct_video: bool = False,
) -> list[dict[str, Any]]:
    if direct_video:
        return [
            {"key": "probe", "label": "媒体检测", "status": "pending", "progress": 0, "detail": ""},
            {"key": "download", "label": "获取媒体", "status": "skipped", "progress": 100, "detail": "本地视频直传"},
            {"key": "audio", "label": "音频提取", "status": "skipped", "progress": 100, "detail": "直传视频理解已跳过"},
            {"key": "asr", "label": "本地转写", "status": "skipped", "progress": 100, "detail": "直传视频理解已跳过"},
            {"key": "slides", "label": "PPT 分析", "status": "skipped", "progress": 100, "detail": "直传视频理解已跳过"},
            {"key": "ocr", "label": "本地 OCR", "status": "skipped", "progress": 100, "detail": "直传视频理解已跳过"},
            {"key": "align", "label": "内容整理", "status": "skipped", "progress": 100, "detail": "直传视频理解已跳过"},
            {"key": "note", "label": "GPT-6.3 Astra 视频理解", "status": "pending", "progress": 0, "detail": ""},
        ]
    stages = [
        {"key": "probe", "label": "媒体检测", "status": "pending", "progress": 0, "detail": ""},
        {"key": "download", "label": "获取媒体", "status": "pending" if need_download else "skipped", "progress": 0 if need_download else 100, "detail": ""},
        {"key": "audio", "label": "音频提取", "status": "pending", "progress": 0, "detail": ""},
        {"key": "asr", "label": "本地转写", "status": "pending", "progress": 0, "detail": ""},
        {"key": "slides", "label": "PPT 分析", "status": "pending" if need_slides else "skipped", "progress": 0 if need_slides else 100, "detail": ""},
        {"key": "ocr", "label": "本地 OCR", "status": "pending" if need_ocr else "skipped", "progress": 0 if need_ocr else 100, "detail": ""},
        {"key": "align", "label": "内容整理", "status": "pending", "progress": 0, "detail": ""},
        {"key": "note", "label": "生成复习笔记", "status": "pending" if need_note else "skipped", "progress": 0 if need_note else 100, "detail": ""},
    ]
    return stages


def run_offline_pipeline(
    *,
    engine: Engine,
    media_registry: MediaRegistry,
    fingerprints: FingerprintIndex,
    speed_history: SpeedHistory,
    models_dir: Path,
    videos_dir: Path,
    params: dict[str, Any],
    policy: ResourcePolicy,
    on_stage: Callable[[str, str, float, str], None],
    on_download_stats: Optional[Callable[[dict[str, Any]], None]] = None,
    cancel_check: Callable[[], bool] = lambda: False,
    cancel_event: Optional[threading.Event] = None,
    pause_event: Optional[threading.Event] = None,
    browser=None,
    asr_fn: Optional[Callable[..., list[str]]] = None,
    ocr_fn: Optional[Callable[[Path], str]] = None,
    note_fn: Optional[Callable[..., dict[str, Any]]] = None,
    courseware_matcher: Optional[Callable[[Path, list[str], dict[str, Any]], dict[str, Any]]] = None,
    net_semaphore: Optional[threading.Semaphore] = None,
    cpu_semaphore: Optional[threading.Semaphore] = None,
    ai_semaphore: Optional[threading.Semaphore] = None,
) -> dict[str, Any]:
    """Execute one offline processing task end-to-end with pipelining, caching, and honest progress."""
    mode = str(params.get("mode") or "fast_text")
    if mode not in VALID_MODES:
        raise Problem("不支持的处理模式（可选 fast_text / full_multimedia / assets_only）")

    course = course_name(params.get("course") or "离线课程")
    preset = str(params.get("preset") or "general")
    if preset not in PRESETS:
        raise Problem("未知学科预设")

    assets_opts = params.get("assets") or {}
    keep_video = bool(params.get("keepVideo", True))
    want_audio = True if mode != "assets_only" else bool(assets_opts.get("audio", True))
    want_transcript = True if mode != "assets_only" else bool(assets_opts.get("transcript", True))
    want_slides = (mode == "full_multimedia") or (mode == "assets_only" and bool(assets_opts.get("slides", True)))
    want_ocr = (mode == "full_multimedia" and params.get("enableOcr", True) is not False) or (
        mode == "assets_only" and bool(assets_opts.get("ocr", False)) and want_slides
    )
    want_note = mode in ("fast_text", "full_multimedia") and params.get("skipNote") is not True
    settings = dict(engine.settings)
    binding = params.get("profileBinding")
    if want_note and binding and binding != [settings.get(k) for k in ("activeProfileId", "baseURL", "model", "vision")]:
        raise Problem("模型方案已变更，请重新确认发送范围后再提交任务")
    offline_mode = bool(settings.get("offlineOnly") or params.get("offlineOnly"))
    if offline_mode:
        want_note = False
    enable_filter = params.get("enableFilter", True) is not False
    slide_offset_sec = float(params.get("slideOffsetSec") or 0.0)
    base_interval = float(params.get("slideInterval") or policy.slide_base_interval)
    diff_threshold = float(params.get("slideDiffThreshold") or 0.02)
    ocr_lang = str(params.get("ocrLang") or "zh-Hans")
    template_id = params.get("templateId") or settings.get("noteTemplate", "standard")
    chunk_strategy = params.get("chunkStrategy") or settings.get("chunkStrategy", "hybrid")
    user_requirements = params.get("userRequirements")
    use_vision = bool(params.get("vision", False)) if mode == "full_multimedia" else False

    source_kind = str(params.get("sourceKind") or "local")  # "local" | "cloud" | "reprocess"
    direct_video = params.get("directVideo") is True
    direct_video_confirmed = params.get("directVideoConfirmed") is True
    direct_video_consent = params.get("directVideoConsent") if isinstance(params.get("directVideoConsent"), dict) else None
    require_consent_binding = bool(params.get("requireConsentBinding"))
    if direct_video:
        if source_kind == "cloud":
            raise Problem("GPT-6.3 Astra 直接视频理解仅支持已授权的本地视频文件（MP4/WebM），请先选择本地视频。")
        if mode == "assets_only":
            raise Problem("「仅保存素材模式」不会调用外部模型；如需 GPT-6.3 Astra 直接视频理解，请切换非纯素材模式。")
        if offline_mode or settings.get("astraDirectVideo") is not True:
            raise Problem("未启用「GPT-6.3 Astra 直接从视频生成笔记」配置；请在「设置与诊断 → API 模型与密钥安全」中手动开启。")
        if not direct_video_confirmed:
            raise Problem("未确认本次任务的本地视频上传授权，已拒绝上传（本地视频未离开本机）。")
        raw_ranges = params.get("timeRanges")
        if (isinstance(raw_ranges, str) and raw_ranges.strip()) or (isinstance(raw_ranges, list) and len(raw_ranges) > 0):
            raise Problem("GPT-6.3 Astra 直接视频理解会上传完整本地视频文件，暂不支持「自定义处理时间段」裁剪；请清空时间段后再确认，或改用原有本地离线解析模式。")
    existing_sid = params.get("sessionId")
    sid = existing_sid if (isinstance(existing_sid, str) and len(existing_sid) == 32) else uuid.uuid4().hex
    session_dir = engine.root / sid
    session_dir.mkdir(parents=True, exist_ok=True)
    cache = StageCache(session_dir)

    audio_media_path: Optional[Path] = None
    slide_media_path: Optional[Path] = None
    ondemand_range_io: Optional[RangeFileIO] = None
    ondemand_close: Optional[Callable[[], None]] = None
    ondemand_metrics: dict[str, Any] = {}
    cloud_audio_track = None
    cloud_slide_track = None

    def _acquire(sem: Optional[threading.Semaphore]):
        class _Ctx:
            def __enter__(self):
                if sem is not None:
                    sem.acquire()
            def __exit__(self, *exc):
                if sem is not None:
                    sem.release()
        return _Ctx()

    # ------------------------------------------------------------------
    # STAGE 1 & 2: Media Probe & Acquisition (Cloud or Local)
    # ------------------------------------------------------------------
    on_stage("probe", "running", 10, "正在检测媒体信息…")
    try:
        if source_kind == "cloud":
            direct_tracks = params.get("directCloudTracks")
            if isinstance(direct_tracks, list) and direct_tracks:
                found = []
                for idx, item in enumerate(direct_tracks):
                    if not isinstance(item, dict) or not item.get("url"):
                        continue
                    url = str(item["url"])
                    _parse_vod(url)
                    has_audio = item.get("hasAudio")
                    found.append(Track(
                        index=idx,
                        width=int(item.get("width") or 0),
                        height=int(item.get("height") or 0),
                        duration=float(item.get("duration") or 0),
                        primary=bool(item.get("primary")),
                        _src=url,
                        muted=(has_audio is False),
                        paused=False,
                        has_audio_hint=has_audio if isinstance(has_audio, bool) else None,
                        ready_state=4,
                    ))
                if not found:
                    raise Problem("未找到有效的已验证云课堂 MP4 视频源")
            else:
                tab_id = str(params.get("tabId") or "").strip()
                if browser is None or (not tab_id and not browser.tabs().get("tabs")):
                    raise Problem("缺少云课堂标签页信息，请重新选择课程或切换实时后台挂课")
                tab_id, found = resolve_cloud_tracks(browser, tab_id)
                if not found:
                    raise Problem(CAMPUS_HINT + "当前课程页未发现可离线解析的授权 MP4（请确认已在专用浏览器点进具体录播播放页，而非停留在课程列表页），或使用「实时后台挂课」模式")
            audio_sel = str(params.get("audioTrackKey") or "auto")
            slide_sel = str(params.get("slideTrackKey") or "auto")

            def pick(sel: str, fallback_primary: bool):
                if sel and sel != "auto":
                    for t in found:
                        if t.key == sel:
                            return t
                if fallback_primary:
                    return next((t for t in found if t.primary), found[0])
                return found[0]

            cloud_audio_track = pick(audio_sel, True)
            cloud_slide_track = pick(slide_sel, True) if want_slides else None
            on_stage("probe", "done", 100, f"检测到 {len(found)} 路云课堂 MP4")

            # Decide whether on-demand Range audio reading can avoid downloading full video
            can_try_ondemand = (
                mode == "fast_text"
                and not keep_video
                and not want_slides
                and cloud_audio_track is not None
            )
            dl_started = time.monotonic()

            def report_dl(done: int, total: int) -> None:
                elapsed = max(0.05, time.monotonic() - dl_started)
                bps = done / elapsed
                eta = (total - done) / bps if (bps > 0 and total > done) else 0.0
                pct = min(100.0, done / max(total, 1) * 100.0)
                on_stage("download", "running", pct, f"{done / 1e6:.1f}/{total / 1e6:.1f} MB")
                if on_download_stats:
                    on_download_stats({
                        "bytesDone": done,
                        "bytesTotal": total,
                        "speedBps": round(bps, 1),
                        "etaSeconds": round(eta, 1),
                    })

            if can_try_ondemand:
                on_stage("download", "running", 5, "尝试按需 HTTP Range 读取音频轨…")
                try:
                    with _acquire(net_semaphore):
                        fetcher, closer = make_range_fetcher(cloud_audio_track, cancelled=cancel_check)
                        ondemand_range_io = RangeFileIO(fetcher, cancelled=cancel_check)
                        ondemand_close = closer
                    on_stage("download", "done", 100, "已启用 HTTP Range 按需音频读取")
                except RangeFallbackRequired as exc:
                    if ondemand_close:
                        ondemand_close()
                    ondemand_range_io = None
                    ondemand_close = None
                    ondemand_metrics["fallbackReason"] = str(exc)

            if ondemand_range_io is None:
                on_stage("download", "running", 1, "正在分段下载所选机位 MP4…")
                videos_dir.mkdir(parents=True, exist_ok=True)
                with _acquire(net_semaphore):
                    audio_media_path = download_cloud_track(
                        cloud_audio_track,
                        videos_dir,
                        progress=report_dl,
                        cancelled=cancel_check,
                        reuse_existing=True,
                    )
                    if want_slides and cloud_slide_track is not None:
                        if cloud_slide_track.key == cloud_audio_track.key:
                            slide_media_path = audio_media_path
                        else:
                            slide_media_path = download_cloud_track(
                                cloud_slide_track,
                                videos_dir,
                                progress=report_dl,
                                cancelled=cancel_check,
                                reuse_existing=True,
                            )
                dl_wall = time.monotonic() - dl_started
                if audio_media_path and audio_media_path.is_file():
                    speed_history.record_download(audio_media_path.stat().st_size, dl_wall)
                on_stage("download", "done", 100, "媒体下载校验完成")

        elif source_kind == "reprocess":
            resolved = media_registry.resolve_file(sid)
            audio_media_path = resolved
            slide_media_path = resolved
            on_stage("probe", "done", 100, "已定位原课程本地素材")
            on_stage("download", "skipped", 100, "复用本地素材")
        else:
            raw_audio_path = params.get("audioFilePath") or params.get("filePath")
            raw_slide_path = params.get("slideFilePath") or raw_audio_path
            if not raw_audio_path:
                raise Problem("缺少本地音视频文件路径")
            audio_media_path = Path(raw_audio_path).resolve(strict=True)
            slide_media_path = Path(raw_slide_path).resolve(strict=True) if (want_slides and raw_slide_path) else None
            on_stage("probe", "running", 50, "正在检测本地音视频媒体流…")
            on_stage("download", "skipped", 100, "本地文件直读（不修改原始文件）")

        media_info: dict[str, Any] = {}
        fingerprint = ""
        if audio_media_path is not None and audio_media_path.is_file():
            media_info = probe_media(audio_media_path)
            fingerprint = compute_media_fingerprint(audio_media_path)
            is_audio_only = media_info.get("mediaType") == "audio" or not media_info.get("hasVideo", True)
            if is_audio_only:
                want_slides = False
                want_ocr = False
                use_vision = False
                slide_media_path = None
            media_registry.register(
                sid,
                audio_media_path,
                source_kind="downloaded" if source_kind == "cloud" else "imported",
                fingerprint=fingerprint,
                extra_tracks={"slide": str(slide_media_path)} if (slide_media_path and slide_media_path != audio_media_path) else None,
            )
            fingerprints.register(fingerprint, sid, course, mode=mode)
        elif ondemand_range_io is not None:
            media_info = probe_media(ondemand_range_io)
            fingerprint = f"cloud-{cloud_audio_track.key}" if cloud_audio_track else sid
        else:
            # Reprocessing a session whose original video was deleted: reuse cached session.json metadata
            s_path = session_dir / "session.json"
            if s_path.is_file():
                old_s = read(s_path)
                media_info = {
                    "duration": old_s.get("duration", 0),
                    "hasAudio": old_s.get("hasAudio", True),
                    "hasVideo": old_s.get("hasVideo", old_s.get("mediaType") != "audio"),
                    "mediaType": old_s.get("mediaType", "video"),
                    "containerFormat": old_s.get("mediaFormat", ""),
                }
                if media_info["mediaType"] == "audio" or not media_info["hasVideo"]:
                    want_slides = False
                    want_ocr = False
                    use_vision = False
                fingerprint = old_s.get("mediaFingerprint") or sid
            else:
                raise Problem("未找到可处理的本地媒体或已有缓存素材")

        media_type = media_info.get("mediaType") or ("video" if media_info.get("hasVideo", True) else "audio")
        probe_label = f"{'纯音频' if media_type == 'audio' else '视频'} ({media_info.get('containerFormat') or 'media'}) · 时长 {media_info.get('duration', 0):.1f}s"
        on_stage("probe", "done", 100, probe_label)
        duration = float(media_info.get("duration") or 0.0)
        parsed_ranges = parse_time_ranges(params.get("timeRanges"), duration if duration > 0 else None)

        no_track = media_info.get("hasAudio") is False
        if no_track:
            want_audio = want_transcript = False

        info_key = stage_key(fp=fingerprint, duration=duration)
        cache.mark_done("media_info", info_key, media_info)

        # Persist initial session.json early so session is visible & recoverable
        session_json_path = session_dir / "session.json"
        if session_json_path.is_file():
            session_meta = read(session_json_path)
        else:
            default_source = "offline_cloud" if source_kind == "cloud" else ("audio" if media_type == "audio" else "mp4")
            session_meta = {
                "course": course,
                "sessionId": sid,
                "preset": preset,
                "createdAt": datetime.now().astimezone().isoformat(),
                "bookmarks": [],
                "speed": 1,
                "source": default_source,
            }
        session_meta.update({
            "course": course,
            "preset": preset,
            "duration": round(duration, 2),
            "mediaType": media_type,
            "mediaFormat": media_info.get("containerFormat") or "",
            "hasVideo": bool(media_info.get("hasVideo", media_type != "audio")),
            "hasAudio": bool(media_info.get("hasAudio", True)),
            "voiceWarning": VOICE_WARNING if no_track else "",
            "silentAudio": no_track,
            "processingMode": mode,
            "templateId": template_id,
            "mediaFingerprint": fingerprint,
            "timeRanges": [{"start": a, "end": b} for a, b in parsed_ranges],
            "slideOffsetSec": slide_offset_sec,
            "recordingState": "processing",
        })
        for meta_key in ("semester", "week", "section"):
            val = str(params.get(meta_key) or "").strip()
            if val:
                session_meta[meta_key] = val[:80]
        if params.get("referenceCourseware") or params.get("coursewarePath"):
            session_meta["referenceCourseware"] = {
                "status": "reserved_phase2",
                "hint": str(params.get("referenceCourseware") or params.get("coursewarePath") or ""),
            }
        save(session_json_path, session_meta)

        if direct_video:
            # Strict direct video understanding: never fake with local ASR transcript or extracted frames.
            skip_detail = "GPT-6.3 Astra 直接视频理解模式（未使用本地逐字稿或抽帧替代）"
            for st_key in ("audio", "asr", "slides", "ocr", "align"):
                on_stage(st_key, "skipped", 100, skip_detail)

            def _reset_session_stopped() -> None:
                try:
                    cur_meta = read(session_json_path) if session_json_path.is_file() else dict(session_meta)
                    if cur_meta.get("recordingState") == "processing":
                        cur_meta["recordingState"] = "stopped"
                        save(session_json_path, cur_meta)
                except Exception:
                    pass

            try:
                gen_cfg = {**settings, "vision": False}
                confirmed_url = str(params.get("confirmedBaseURL") or "").strip().rstrip("/")
                confirmed_model = str(params.get("confirmedModel") or "").strip()
                if confirmed_url and confirmed_url != str(gen_cfg.get("baseURL") or "").strip().rstrip("/"):
                    raise Problem("API Base URL 已在任务入队后发生变化，与授权目的地不一致，已拒绝上传。")
                if confirmed_model and confirmed_model != str(gen_cfg.get("model") or "").strip():
                    raise Problem("模型设置已在任务入队后发生变化，与授权模型不一致，已拒绝上传。")

                api_key = engine._resolve_key(gen_cfg)
                validate_astra_request(
                    settings=gen_cfg,
                    api_key=api_key,
                    video_path=audio_media_path,
                    confirmed=direct_video_confirmed,
                    consent=direct_video_consent,
                    require_consent_binding=require_consent_binding,
                )

                token = CancellationToken()
                watcher_stop = threading.Event()

                def _watch_cancel() -> None:
                    while not watcher_stop.is_set():
                        if cancel_check() or (cancel_event is not None and cancel_event.is_set()):
                            token.cancel()
                            return
                        if cancel_event is not None:
                            if cancel_event.wait(0.1):
                                token.cancel()
                                return
                        else:
                            watcher_stop.wait(0.1)

                watcher = threading.Thread(target=_watch_cancel, daemon=True)
                watcher.start()
                try:
                    on_stage("note", "running", 5, "正在通过 GPT-6.3 Astra 直接分析本地视频…")
                    with _acquire(ai_semaphore):
                        if note_fn is not None:
                            note_result = note_fn(
                                course,
                                sid,
                                gen_cfg,
                                template_id=template_id,
                                direct_video=True,
                                direct_video_confirmed=True,
                                video_path=audio_media_path,
                            )
                        else:
                            note_result = engine.generate(
                                course,
                                sid,
                                config=gen_cfg,
                                template_id=template_id,
                                user_requirements=user_requirements,
                                force_refresh=bool(params.get("forceRefresh")),
                                direct_video=True,
                                direct_video_confirmed=True,
                                direct_video_consent=direct_video_consent,
                                require_consent_binding=require_consent_binding,
                                video_path=audio_media_path,
                                cancellation=token,
                                progress_callback=lambda ev: on_stage(
                                    "note",
                                    "running",
                                    min(99.0, float(ev.get("progress") or 0.0) * 100.0),
                                    str(ev.get("detail") or ev.get("event") or "GPT-6.3 Astra 分析中…"),
                                ),
                            )
                finally:
                    watcher_stop.set()
                    watcher.join(timeout=1.0)

                if isinstance(note_result, dict) and note_result.get("cancelled"):
                    _reset_session_stopped()
                    error = AstraVideoError(note_result.get("warning") or "任务已取消")
                    intel = note_result.get("intelligence") or {}
                    error.remote_file_deleted = intel.get("direct_video", {}).get("remote_file_deleted")
                    raise error
            except BaseException:
                _reset_session_stopped()
                raise

            intelligence = note_result.get("intelligence") if isinstance(note_result, dict) else None
            intelligence = intelligence or {}
            on_stage("note", "done", 100, "视频分析完成")
            final_chapters = load_chapters(session_dir).get("chapters") or []
            return {
                "sessionId": sid,
                "course": course,
                "mode": mode,
                "directVideo": True,
                "remoteDeleted": intelligence.get("direct_video", {}).get("remote_file_deleted"),
                "usage": intelligence.get("usage"),
                "mediaType": media_type,
                "mediaFormat": media_info.get("containerFormat") or "",
                "duration": round(duration, 2),
                "boardCount": 0,
                "transcriptCount": 0,
                "ocrCount": 0,
                "chaptersCount": len(final_chapters),
                "offlineMode": False,
                "perfMetrics": {},
                "onDemandRange": {},
                "filterSummary": {"enabled": False, "segmentsCount": 0, "filteredDurationSec": 0},
                "voiceWarning": session_meta["voiceWarning"],
                "noteGenerated": note_result is not None,
            }

        # ------------------------------------------------------------------
        # STAGE 3..6: Pipelined Audio->ASR and Parallel Sparse Slides->OCR
        # ------------------------------------------------------------------
        audio_key = stage_key(fp=fingerprint, ranges=parsed_ranges, audio_src=str(audio_media_path.name if audio_media_path else "range"))
        asr_key = stage_key(audio_key=audio_key, model=ASR_MODEL_VERSION, ranges=parsed_ranges)
        slide_fp = compute_media_fingerprint(slide_media_path) if (slide_media_path and slide_media_path.is_file()) else fingerprint
        slides_key = stage_key(
            fp=slide_fp, ranges=parsed_ranges, base_interval=base_interval,
            diff_threshold=diff_threshold, slide_offset_sec=slide_offset_sec,
        )
        ocr_backend_ver = "custom-ocr" if ocr_fn is not None else shared_ocr().engine_version
        ocr_key = stage_key(slides_key=slides_key, backend=ocr_backend_ver, ocr_lang=ocr_lang)

        existing_wavs = sorted(session_dir.glob("audio-*.wav"))
        audio_cached = cache.is_valid("audio", audio_key, required_files=existing_wavs if existing_wavs else None) and bool(existing_wavs)
        tr_path = session_dir / "transcript.json"
        asr_cached = cache.is_valid("asr", asr_key, required_files=[tr_path])

        existing_boards = sorted(session_dir.glob("board-*.jpg"))
        slides_entry = cache.get("slides") or {}
        slides_zero_ok = isinstance(slides_entry.get("meta"), dict) and slides_entry["meta"].get("count") == 0
        slides_cached = cache.is_valid("slides", slides_key) and (bool(existing_boards) or slides_zero_ok or not want_slides)
        ocr_path = session_dir / "ocr.json"
        ocr_cached = cache.is_valid("ocr", ocr_key, required_files=[ocr_path])

        transcript_lines: list[str] = read(tr_path) if (asr_cached and tr_path.is_file()) else []
        ocr_items: list[dict[str, Any]] = read(ocr_path) if (ocr_cached and ocr_path.is_file()) else []
        blank_ranges: list[dict[str, Any]] = []
        dup_slides_skipped = 0
        perf_metrics: dict[str, Any] = {}

        quiet_files = set()
        if no_track:
            transcript_lines = []
            on_stage("audio", "skipped", 100, "媒体无音轨")
            on_stage("asr", "skipped", 100, "媒体无音轨")
        elif not want_audio:
            on_stage("audio", "skipped", 100, "按素材选择跳过")
            on_stage("asr", "skipped", 100, "按素材选择跳过")
        elif audio_cached and asr_cached:
            on_stage("audio", "done", 100, "命中音频缓存")
            on_stage("asr", "done", 100, f"命中转写缓存（{len(transcript_lines)} 条）")

        if not want_slides:
            skip_msg = "纯音频文件自动跳过抽帧与 OCR" if media_type == "audio" else "极速/素材设置已跳过"
            on_stage("slides", "skipped", 100, skip_msg)
            on_stage("ocr", "skipped", 100, skip_msg)
        elif slides_cached and (not want_ocr or ocr_cached):
            on_stage("slides", "done", 100, f"命中 PPT 缓存（{len(existing_boards)} 张）")
            if want_ocr:
                on_stage("ocr", "done", 100, f"命中 OCR 缓存（{len(ocr_items)} 页）")

        errors: list[BaseException] = []
        err_lock = threading.Lock()

        def record_err(exc: BaseException) -> None:
            with err_lock:
                errors.append(exc)

        def any_cancelled() -> bool:
            return cancel_check() or bool(errors)

        with _acquire(cpu_semaphore):
            workers: list[threading.Thread] = []

            # --- Branch A: Audio Extraction -> Bounded Queue -> Streaming ASR ---
            if want_audio and not (audio_cached and (not want_transcript or asr_cached)):
                asr_q: queue.Queue = queue.Queue(maxsize=policy.queue_size)
                extracted_wavs: list[Path] = list(existing_wavs) if audio_cached else []
                asr_lines_out: list[str] = []
                asr_done_chunks = 0
                asr_started_at = [0.0]

                def asr_consumer() -> None:
                    nonlocal asr_done_chunks
                    if not want_transcript or asr_cached:
                        while True:
                            item = asr_q.get()
                            if item is None:
                                break
                        return
                    try:
                        recognizer = None
                        worker_threads = (
                            policy.asr_threads
                            if policy.cpu_concurrency <= 1
                            else max(1, min(policy.asr_threads, max(2, (os.cpu_count() or 2) // max(1, policy.cpu_concurrency))))
                        )
                        asr_started_at[0] = time.monotonic()
                        with ExitStack() as rec_stack:
                            while True:
                                item = asr_q.get()
                                if item is None:
                                    break
                                if any_cancelled():
                                    continue
                                wav_p, seg_s, seg_e = item
                                if quiet_pcm(wav_p):
                                    quiet_files.add(wav_p)
                                    continue
                                if asr_fn is None and recognizer is None:
                                    on_stage("asr", "running", 2, "正在校验/复用本地 SenseVoice 模型…")
                                    prepare_asr(models_dir, lambda m: on_stage("asr", "running", 5, m))
                                    if get_shared_recognizer is _ORIG_GET_SHARED_RECOGNIZER:
                                        recognizer = rec_stack.enter_context(borrow_recognizer(models_dir, num_threads=worker_threads))
                                    else:
                                        recognizer = get_shared_recognizer(models_dir, num_threads=policy.asr_threads)
                                if asr_fn is not None:
                                    seg_lines = asr_fn(wav_p, seg_s, seg_e)
                                else:
                                    seg_lines = transcribe_chunk(
                                        wav_p,
                                        models_dir,
                                        recognizer=recognizer,
                                        cancel_check=any_cancelled,
                                        pause_event=pause_event,
                                        offset_sec=seg_s,
                                    )
                                asr_lines_out.extend(seg_lines)
                                asr_done_chunks += 1
                                pct = min(99.0, (seg_e / max(duration, 1.0)) * 100.0) if duration > 0 else min(95.0, asr_done_chunks * 20.0)
                                on_stage("asr", "running", pct, f"已完成第 {asr_done_chunks} 段 · {len(asr_lines_out)} 条")
                        asr_wall = max(0.01, time.monotonic() - (asr_started_at[0] or time.monotonic()))
                        perf_metrics["asrWallSec"] = round(asr_wall, 3)
                        if duration > 0 and asr_done_chunks > 0:
                            speed_history.record_stage("asr", duration, asr_wall)
                        on_stage("asr", "done", 100, f"转写完成（{len(asr_lines_out)} 条）")
                    except BaseException as exc:
                        record_err(exc)

                def audio_producer() -> None:
                    nonlocal duration
                    try:
                        if audio_cached:
                            on_stage("audio", "done", 100, f"复用缓存音频（{len(existing_wavs)} 段）")
                            for idx_w, wp in enumerate(existing_wavs):
                                parts = wp.stem.split("-")
                                offset = int(parts[1]) / 1000.0 if len(parts) >= 2 and parts[1].isdigit() else 0.0
                                asr_q.put((wp, offset, offset + 60.0))
                            return
                        # Clean stale WAVs in session before re-extracting
                        for old_w in session_dir.glob("audio-*.wav"):
                            old_w.unlink(missing_ok=True)
                        on_stage("audio", "running", 2, "正在独立解码音频轨（16kHz 单声道）…")
                        src_obj = ondemand_range_io if ondemand_range_io is not None else audio_media_path
                        if src_obj is None:
                            raise Problem("缺少音频来源")
                        try:
                            a_res = extract_audio_segments(
                                src_obj,
                                session_dir,
                                time_ranges=parsed_ranges or None,
                                on_chunk_ready=lambda wp, s0, s1: asr_q.put((wp, s0, s1)),
                                progress=lambda pct, msg: on_stage("audio", "running", pct, msg),
                                cancel_check=any_cancelled,
                                pause_event=pause_event,
                            )
                        except RangeFallbackRequired as exc:
                            # Clean fallback to full validated download if Range failed mid-extraction
                            if source_kind != "cloud" or cloud_audio_track is None:
                                raise
                            ondemand_metrics["fallbackReason"] = str(exc)
                            for old_w in session_dir.glob("audio-*.wav"):
                                old_w.unlink(missing_ok=True)
                            with _acquire(net_semaphore):
                                fallback_path = download_cloud_track(
                                    cloud_audio_track, videos_dir, cancelled=any_cancelled, reuse_existing=True
                                )
                            media_registry.register(sid, fallback_path, source_kind="downloaded")
                            a_res = extract_audio_segments(
                                fallback_path,
                                session_dir,
                                time_ranges=parsed_ranges or None,
                                on_chunk_ready=lambda wp, s0, s1: asr_q.put((wp, s0, s1)),
                                progress=lambda pct, msg: on_stage("audio", "running", pct, msg),
                                cancel_check=any_cancelled,
                                pause_event=pause_event,
                            )
                        extracted_wavs[:] = a_res.files
                        if a_res.duration > duration:
                            duration = a_res.duration
                        perf_metrics["audioWallSec"] = a_res.wall_seconds
                        if a_res.bytes_downloaded is not None:
                            ondemand_metrics.update({
                                "usedRangeOnDemand": True,
                                "bytesDownloaded": a_res.bytes_downloaded,
                                "totalSize": a_res.total_size,
                                "transferRatio": a_res.transfer_ratio,
                            })
                        if a_res.processed_seconds > 0 and a_res.wall_seconds > 0:
                            speed_history.record_stage("audio", a_res.processed_seconds, a_res.wall_seconds)
                        cache.mark_done("audio", audio_key, {
                            "files": [p.name for p in a_res.files],
                            "processedSeconds": a_res.processed_seconds,
                            "wallSeconds": a_res.wall_seconds,
                        })
                        on_stage("audio", "done", 100, f"音频提取完成（{len(a_res.files)} 段）")
                    except BaseException as exc:
                        record_err(exc)
                    finally:
                        asr_q.put(None)

                t_audio = threading.Thread(target=audio_producer, daemon=True)
                t_asr = threading.Thread(target=asr_consumer, daemon=True)
                workers.extend([t_audio, t_asr])
                t_audio.start()
                t_asr.start()
            else:
                extracted_wavs = list(existing_wavs)
                asr_lines_out = list(transcript_lines)

            # --- Branch B: Sparse PPT Keyframe Extraction -> Bounded Queue -> Local OCR ---
            ocr_out: list[dict[str, Any]] = list(ocr_items)
            if want_slides and not (slides_cached and (not want_ocr or ocr_cached)):
                ocr_q: queue.Queue = queue.Queue(maxsize=policy.queue_size)
                ocr_out = []

                def ocr_consumer() -> None:
                    if not want_ocr or ocr_cached:
                        while True:
                            item = ocr_q.get()
                            if item is None:
                                break
                        return
                    try:
                        ocr_start = time.monotonic()
                        engine_ocr = None if ocr_fn is not None else shared_ocr()
                        count_done = 0
                        while True:
                            item = ocr_q.get()
                            if item is None:
                                break
                            if any_cancelled():
                                continue
                            jpg_p, ts_sec = item
                            text = ocr_fn(jpg_p) if ocr_fn is not None else engine_ocr.recognize_file(jpg_p)
                            count_done += 1
                            ocr_out.append({
                                "file": jpg_p.name,
                                "timestamp": round(ts_sec, 2),
                                "timestampMs": int(round(ts_sec * 1000)),
                                "text": text,
                            })
                            on_stage("ocr", "running", min(95.0, count_done * 15.0), f"已识别 {count_done} 张 PPT")
                        ocr_wall = max(0.01, time.monotonic() - ocr_start)
                        perf_metrics["ocrWallSec"] = round(ocr_wall, 3)
                        if duration > 0 and count_done > 0:
                            speed_history.record_stage("ocr", duration, ocr_wall)
                        save(ocr_path, ocr_out)
                        cache.mark_done("ocr", ocr_key, {"count": len(ocr_out), "backend": ocr_backend_ver})
                        on_stage("ocr", "done", 100, f"OCR 完成（{len(ocr_out)} 页）")
                    except BaseException as exc:
                        record_err(exc)

                def slide_producer() -> None:
                    nonlocal dup_slides_skipped
                    try:
                        if slides_cached:
                            on_stage("slides", "done", 100, f"复用 PPT 缓存（{len(existing_boards)} 张）")
                            for bp in existing_boards:
                                parts = bp.stem.split("-")
                                ts = int(parts[1]) / 1000.0 if len(parts) >= 2 and parts[1].isdigit() else 0.0
                                ocr_q.put((bp, ts))
                            return
                        if slide_media_path is None or not slide_media_path.is_file():
                            on_stage("slides", "skipped", 100, "无视频画面文件")
                            return
                        for old_b in session_dir.glob("board-*.jpg"):
                            old_b.unlink(missing_ok=True)
                        on_stage("slides", "running", 2, "正在稀疏关键帧扫描 PPT…")
                        s_res = extract_slides_sparse(
                            slide_media_path,
                            session_dir,
                            time_ranges=parsed_ranges or None,
                            base_interval=base_interval,
                            diff_threshold=diff_threshold,
                            slide_offset_sec=slide_offset_sec,
                            on_slide_ready=lambda jp, ts: ocr_q.put((jp, ts)),
                            progress=lambda pct, msg: on_stage("slides", "running", pct, msg),
                            cancel_check=any_cancelled,
                            pause_event=pause_event,
                            thread_count=policy.video_threads,
                        )
                        blank_ranges.extend(s_res.skipped_blank_ranges)
                        dup_slides_skipped = s_res.skipped_duplicate_count
                        perf_metrics.update({
                            "slidesWallSec": s_res.wall_seconds,
                            "decodedFrames": s_res.decoded_frames,
                            "estimatedTotalFrames": s_res.estimated_total_frames,
                            "sampledPoints": s_res.sampled_points,
                            "slidesExtracted": len(s_res.files),
                        })
                        if duration > 0 and s_res.wall_seconds > 0:
                            speed_history.record_stage("slides", duration, s_res.wall_seconds)
                        cache.mark_done("slides", slides_key, {
                            "count": len(s_res.files),
                            "decodedFrames": s_res.decoded_frames,
                            "estimatedTotalFrames": s_res.estimated_total_frames,
                        })
                        on_stage("slides", "done", 100, f"提取 {len(s_res.files)} 张（仅解码 {s_res.decoded_frames} 帧）")
                    except BaseException as exc:
                        record_err(exc)
                    finally:
                        ocr_q.put(None)

                t_slides = threading.Thread(target=slide_producer, daemon=True)
                t_ocr = threading.Thread(target=ocr_consumer, daemon=True)
                workers.extend([t_slides, t_ocr])
                t_slides.start()
                t_ocr.start()

            for t in workers:
                t.join()

        if errors:
            raise errors[0]
        if cancel_check():
            raise Problem("任务已取消")

        if want_audio and want_transcript and not asr_cached:
            asr_lines_out.sort(key=_TRANSCRIPT_SORT_KEY)
            transcript_lines = asr_lines_out
            save(tr_path, transcript_lines)
            cache.mark_done("asr", asr_key, {"lines": len(transcript_lines), "model": ASR_MODEL_VERSION})

        # ------------------------------------------------------------------
        # STAGE 7: Alignment & Non-Destructive Smart Filtering
        # ------------------------------------------------------------------
        on_stage("align", "running", 30, "正在执行课堂内容过滤与音画时间对齐…")
        filtered_transcript, filter_report = run_content_filter(
            session_dir,
            sorted(session_dir.glob("audio-*.wav")),
            transcript_lines,
            blank_ranges=blank_ranges,
            duplicate_slide_count=dup_slides_skipped,
            total_duration=duration,
            enabled=enable_filter,
        )
        if filtered_transcript != transcript_lines and want_transcript:
            save(tr_path, filtered_transcript)
        transcript_lines = filtered_transcript
        seconds = sum(end - start for start, end in parsed_ranges) if parsed_ranges else duration
        quiet = want_audio and all(path in quiet_files or quiet_pcm(path) for path in extracted_wavs)
        sparse = want_audio and want_transcript and sparse_speech(transcript_lines, seconds)
        session_meta["voiceWarning"] = VOICE_WARNING if no_track or quiet or sparse else ""
        session_meta["silentAudio"] = bool(no_track or quiet)
        if session_meta["voiceWarning"]:
            save(session_json_path, session_meta)
            on_stage("asr", "skipped" if no_track else "done", 100, VOICE_WARNING)

        # Write OCR text into reference.txt (preserving user manual edits if OCR empty)
        ocr_text_blocks = [
            f"[{int(item['timestamp'] // 60):02d}:{int(item['timestamp'] % 60):02d}] {item['text']}"
            for item in ocr_out
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        if ocr_text_blocks:
            ref_path = session_dir / "reference.txt"
            ref_path.write_text("\n\n".join(ocr_text_blocks) + "\n", encoding="utf-8")

        # Reference courseware matching & non-destructive terminology ASR correction
        courseware_match: Optional[dict[str, Any]] = None
        active_matcher = courseware_matcher or build_courseware_pipeline_matcher()
        if active_matcher is not None:
            courseware_match = active_matcher(session_dir, transcript_lines, params)
        if courseware_match is None and isinstance(params.get("referenceText"), str) and params["referenceText"].strip():
            ref_path = session_dir / "reference.txt"
            if not ref_path.is_file():
                ref_path.write_text(params["referenceText"].strip() + "\n", encoding="utf-8")

        # Always generate local rule-based chapters before AI stage so offline/no-key mode & retries have chapters
        board_count = len(list(session_dir.glob("board-*.jpg")))
        raw_board_frames = [
            {"timestampMs": int(p.stem.split("-")[1]), "name": p.name}
            for p in sorted(session_dir.glob("board-*.jpg"))
            if len(p.stem.split("-")) >= 2 and p.stem.split("-")[1].isdigit()
        ]
        existing_chapters = load_chapters(session_dir)
        chapters_list = existing_chapters.get("chapters") or []
        if existing_chapters.get("source") != "manual":
            chapters_list = generate_rule_chapters(
                transcript=transcript_lines,
                ocr_items=ocr_out,
                frames=raw_board_frames,
                source_type=str(session_meta.get("source") or ("audio" if media_type == "audio" else "mp4")),
                duration=duration,
            )
            save_chapters(session_dir, chapters_list, source="rules", duration=duration)

        align_key = stage_key(asr_key=asr_key, ocr_key=ocr_key, filter_enabled=enable_filter, slide_offset_sec=slide_offset_sec)
        cache.mark_done("alignment", align_key, {
            "transcriptCount": len(transcript_lines),
            "boardCount": board_count,
            "ocrCount": len(ocr_text_blocks),
            "chaptersCount": len(chapters_list),
            "filteredSegments": len(filter_report.get("segments") or []),
        })

        # If user chose not to keep downloaded cloud video (after processing), remove only downloaded copy
        if source_kind == "cloud" and not keep_video and audio_media_path and audio_media_path.is_file():
            if audio_media_path.is_relative_to(videos_dir.resolve()):
                try:
                    media_registry.delete_downloaded_video(sid, confirmed=True)
                except Exception:
                    pass

        session_meta.update({
            "duration": round(duration, 2),
            "boardCount": board_count,
            "ocrCount": len(ocr_text_blocks),
            "chaptersCount": len(chapters_list),
            "recordingState": "stopped",
            "perfMetrics": perf_metrics,
            "onDemandRange": ondemand_metrics,
            "updatedAt": datetime.now().astimezone().isoformat(),
        })
        if offline_mode:
            session_meta["offlineOnly"] = True
        if courseware_match is not None:
            session_meta["coursewareMatch"] = courseware_match
        save(session_json_path, session_meta)
        try:
            engine.library.scan()
        except Exception:
            pass
        on_stage("align", "done", 100, f"逐字稿 {len(transcript_lines)} 条 · 章节 {len(chapters_list)} 个 · PPT {board_count} 张")

        # ------------------------------------------------------------------
        # STAGE 8: Incremental AI Note Generation (graceful offline fallback when no API key)
        # ------------------------------------------------------------------
        note_result = None
        gen_cfg = {**settings, "vision": use_vision}
        if not want_note:
            on_stage("note", "skipped", 100, "仅保存素材模式（未调用付费模型）")
        elif (session_meta["voiceWarning"]
              and (quiet or no_track or not any(useful_text(line) for line in transcript_lines))
              and not (use_vision and board_count) and not courseware_match
              and not (session_dir / "reference.txt").is_file()):
            offline_mode = True
            on_stage("note", "skipped", 100, "没有可用的课堂材料，已跳过模型调用")
        elif note_fn is None and not engine.has_ai_credentials(gen_cfg):
            offline_mode = True
            session_meta["offlineOnly"] = True
            save(session_json_path, session_meta)
            try:
                engine.library.scan()
            except Exception:
                pass
            on_stage("note", "skipped", 100, "未配置 API Key，已按纯本地离线模式保存逐字稿与基础章节")
        else:
            note_cache_key = stage_key(
                align_key=align_key, prompt_version=2,
                model=settings.get("model"),
                base_url=settings.get("baseURL"),
                template_id=template_id,
                chunk_strategy=chunk_strategy,
                user_requirements=user_requirements or "",
                vision=use_vision,
            )
            note_path = session_dir / "note.json"
            if not params.get("forceRefresh") and cache.is_valid("note", note_cache_key, required_files=[note_path]):
                note_result = read(note_path)
                on_stage("note", "done", 100, "命中笔记缓存（未重复消耗 API）")
            else:
                on_stage("note", "running", 5, "正在调用模型生成结构化复习笔记…")
                with _acquire(ai_semaphore):
                    if note_fn is not None:
                        note_result = note_fn(course, sid, gen_cfg, template_id=template_id)
                    else:
                        note_result = engine.generate(
                            course,
                            sid,
                            config=gen_cfg,
                            template_id=template_id,
                            chunk_strategy=chunk_strategy,
                            user_requirements=user_requirements,
                            force_refresh=bool(params.get("forceRefresh")),
                            progress_callback=lambda ev: on_stage(
                                "note",
                                "running",
                                min(99.0, float(ev.get("progress") or 0.0) * 100.0),
                                f"{ev.get('event', '生成中')} ({ev.get('current', 0)}/{ev.get('total', 0)})",
                            ),
                        )
                cache.mark_done("note", note_cache_key, {
                    "templateId": template_id,
                    "model": settings.get("model"),
                })
                on_stage("note", "done", 100, "复习笔记已生成")

        # Auto-clean transient temp files and, for long videos (>= 30 min) or explicit opt-in,
        # clean large regenerable intermediate PCM audio-*.wav once transcript.json is safely saved.
        cleaned_temp_bytes = 0
        for tmp_p in list(session_dir.glob("*.tmp")) + list(session_dir.glob("*.part")):
            if tmp_p.is_file() and not tmp_p.is_symlink():
                try:
                    cleaned_temp_bytes += tmp_p.stat().st_size
                    tmp_p.unlink()
                except OSError:
                    pass
        should_clean_audio = (
            mode != "assets_only"
            and want_transcript
            and tr_path.is_file()
            and (bool(params.get("autoCleanAudioCache")) or duration >= 1800.0)
            and audio_media_path is not None
            and audio_media_path.is_file()
        )
        if should_clean_audio:
            for wav_p in list(session_dir.glob("audio-*.wav")):
                if wav_p.is_file() and not wav_p.is_symlink():
                    try:
                        cleaned_temp_bytes += wav_p.stat().st_size
                        wav_p.unlink()
                    except OSError:
                        pass
        if cleaned_temp_bytes > 0:
            perf_metrics["autoCleanedBytes"] = cleaned_temp_bytes

        final_chapters = load_chapters(session_dir).get("chapters") or chapters_list
        return {
            "sessionId": sid,
            "course": course,
            "mode": mode,
            "mediaType": media_type,
            "mediaFormat": media_info.get("containerFormat") or "",
            "duration": round(duration, 2),
            "boardCount": board_count,
            "transcriptCount": len(transcript_lines),
            "ocrCount": len(ocr_text_blocks),
            "chaptersCount": len(final_chapters),
            "offlineMode": offline_mode,
            "perfMetrics": perf_metrics,
            "onDemandRange": ondemand_metrics,
            "filterSummary": {
                "enabled": filter_report.get("enabled", False),
                "segmentsCount": len(filter_report.get("segments") or []),
                "filteredDurationSec": filter_report.get("filteredDurationSec", 0),
            },
            "voiceWarning": session_meta["voiceWarning"],
            "noteGenerated": note_result is not None,
        }
    finally:
        if ondemand_close is not None:
            ondemand_close()
