"""Unified TaskCoordinator for multi-course isolated recording, AI generation, and model downloads."""
from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .asr import import_model_file, prepare as prepare_asr, sensevoice_status
from .astra_video import AstraVideoError
from .benchmarks import SpeedHistory
from .browser import BrowserManager, PlayerAudioBrowserCapture
from .downloads import DownloadControl, DownloadProgress
from .engine import Engine, NoteConflictProblem, course_name, read, save
from .errors import friendly_model_download_error
from .health import HealthMonitor
from .intelligence import CancellationToken
from .media_registry import MediaRegistry
from .ocr import close_shared_ocr
from .offline_video import _parse_vod
from .offline_pipeline import (
    ResourcePolicy,
    build_resource_policies,
    initial_stages,
    run_offline_pipeline,
)
from .presets import PRESETS
from .provider import Problem
from .recovery import clean_metadata
from .stage_cache import FingerprintIndex
from .timeline import save_timeline

MAX_ISOLATED_TASKS = 3


@dataclass
class _IsolatedTask:
    task_id: str
    tab_id: str
    course: str
    preset: str
    capture: PlayerAudioBrowserCapture
    session: dict[str, Any]
    health: HealthMonitor = field(default_factory=HealthMonitor)
    health_state: dict[str, Any] = field(default_factory=lambda: {"state": "healthy", "alerts": []})
    last_checkpoint: float = field(default_factory=time.monotonic)
    lock: threading.RLock = field(default_factory=threading.RLock)
    error: Optional[str] = None
    stopped: bool = False
    auto_config: Optional[dict[str, Any]] = None


class TaskCoordinator:
    """Coordinates single-course WASAPI, experimental multi-course isolated tasks,
    background AI generation tasks, and resumable model downloads without crosstalk."""

    def __init__(self, engine: Engine, browser: BrowserManager, home: Path) -> None:
        self.engine = engine
        self.browser = browser
        self.home = Path(home)
        self.models_dir = self.home / "models" / "sensevoice"
        self.videos_dir = self.home / "videos"
        self.media_registry = MediaRegistry(self.home)
        self.fingerprints = FingerprintIndex(self.home)
        self.speed_history = SpeedHistory(self.home)
        self._policies = build_resource_policies()
        self._policy_id = "balanced"
        self._custom_limits: dict[str, Optional[int]] = {"net": None, "cpu": None, "ai": None}
        self._net_sem = threading.Semaphore(self._policies["balanced"].net_concurrency)
        self._cpu_sem = threading.Semaphore(self._policies["balanced"].cpu_concurrency)
        self._ai_sem = threading.Semaphore(self._policies["balanced"].ai_concurrency)
        self._queue_path = self.home / "offline_queue.json"
        self._offline_tasks: dict[str, dict[str, Any]] = {}
        self._offline_controls: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._isolated: dict[str, _IsolatedTask] = {}
        self._recent_isolated: list[dict[str, Any]] = []
        self._worker_threads: set[threading.Thread] = set()
        self._gen_tasks: dict[str, dict[str, Any]] = {}
        self._gen_tokens: dict[str, CancellationToken] = {}
        self._gen_tokens_by_session: dict[str, CancellationToken] = {}
        self._download_lock = threading.RLock()
        self._download_control: Optional[DownloadControl] = None
        self._download_thread: Optional[threading.Thread] = None
        self._download_state: dict[str, Any] = {
            "active": False,
            "status": "idle",
            "fileName": "",
            "bytesReceived": 0,
            "totalBytes": None,
            "percent": 0.0,
            "speedBps": 0.0,
            "etaSeconds": None,
            "attempt": 0,
            "sourceHost": "",
            "message": "",
            "error": None,
        }
        self.engine.active_sessions_provider = self.active_session_ids
        self.engine.media_resolver = self.media_registry.resolve_file
        self._load_persisted_queue()

    def _spawn_worker(self, target: Any) -> threading.Thread:
        """Start a tracked daemon worker thread so shutdown can join cleanly."""
        def runner() -> None:
            try:
                target()
            finally:
                with self._lock:
                    self._worker_threads.discard(thread)

        thread = threading.Thread(target=runner, daemon=True)
        with self._lock:
            self._worker_threads.add(thread)
        thread.start()
        return thread

    def active_session_ids(self) -> set[str]:
        with self._lock:
            ids = {tid for tid, task in self._isolated.items() if not task.stopped}
            for ot in self._offline_tasks.values():
                if ot.get("status") in ("queued", "running", "paused") and ot.get("sessionId"):
                    ids.add(ot["sessionId"])
            return ids

    def has_active_offline_tasks(self) -> bool:
        with self._lock:
            return any(t.get("status") in ("queued", "running", "paused") for t in self._offline_tasks.values())

    def has_isolated_tasks(self) -> bool:
        with self._lock:
            return any(not t.stopped for t in self._isolated.values())

    def has_active_recording(self) -> bool:
        return bool(self.engine.capture) or self.has_isolated_tasks()

    def is_download_active(self) -> bool:
        with self._download_lock:
            return bool(self._download_state["active"])

    def is_busy_for_cleanup(self) -> bool:
        return (
            self.has_active_recording()
            or self.has_active_offline_tasks()
            or self.engine.generation.locked()
            or self.engine.auto_generating
            or self.is_download_active()
        )

    def assert_single_mode_allowed(self) -> None:
        if self.has_isolated_tasks():
            raise Problem("当前正在运行实验性多课独立音轨录制，请先停止所有独立录课任务后再切换单课系统环回模式（防止混音串音）")

    # ------------------------------------------------------------------
    # Experimental Isolated Multi-Course Browser Recording
    # ------------------------------------------------------------------

    def start_isolated_browser(
        self,
        course: str,
        tab_id: str,
        preset: str = "math",
        speed: float = 2,
        auto_generate: bool = False,
        *,
        template_id=None,
        capture_factory=None,
    ) -> dict[str, Any]:
        course = course_name(course)
        if not isinstance(preset, str) or preset not in PRESETS:
            raise Problem("未知学科预设")
        if type(speed) not in (int, float) or speed not in (0, 1, 1.5, 2):
            raise Problem("无效倍速")
        try:
            self.engine.storage.before_start()
        except OSError as exc:
            raise Problem(str(exc)) from None

        ws_url = self.browser.resolve(tab_id)
        with self._lock:
            if self.engine.capture:
                raise Problem("当前正在进行单课系统环回录制，不能与多课独立音轨模式同时运行")
            active = [t for t in self._isolated.values() if not t.stopped]
            if len(active) >= MAX_ISOLATED_TASKS:
                raise Problem(f"实验性并行录制已达上限（最多同时 {MAX_ISOLATED_TASKS} 门课），请先停止其中一门")
            if any(t.tab_id == tab_id for t in active):
                raise Problem("该标签页已在录制中，请勿重复添加同一门课")

            sid = uuid.uuid4().hex
            directory = self.engine.root / sid
            directory.mkdir()
            factory = capture_factory or PlayerAudioBrowserCapture
            capture = factory(directory, ws_url, speed)
            capture.initialized = False
            capture.preserve_on_failed_start = False
            session = {
                "course": course,
                "sessionId": sid,
                "preset": preset,
                "createdAt": datetime.now().astimezone().isoformat(),
                "startedAt": datetime.now().astimezone().isoformat(),
                "bookmarks": [],
                "resumeCount": 0,
                "source": "browser",
                "audioIsolation": "player_capture_stream",
                "templateId": template_id,
                "requestedSpeed": speed or None,
                "recordingState": "recording",
            }
            task = _IsolatedTask(
                task_id=sid,
                tab_id=tab_id,
                course=course,
                preset=preset,
                capture=capture,
                session=session,
                auto_config=dict(self.engine.settings, noteTemplate=template_id or self.engine.settings.get("noteTemplate", "standard")) if auto_generate else None,
            )
            self._isolated[sid] = task

        try:
            save(directory / "session.json", dict(session, duration=0))
            for thread in capture.threads:
                thread.start()
            if not all(event.wait(12) for event in capture.ready) or capture.error:
                raise Problem(capture.error or "独立音轨启动超时；未回退到系统环回，请检查播放器或切回单课模式")
            with task.lock:
                task.session["speed"] = capture.actual_rate
                power_ok = self.engine.power.acquire()
                capture.power_lease = True
                if not power_ok and os.name == "nt":
                    task.session["powerWarning"] = "系统防休眠请求不可用"
                self._persist_isolated(task, "recording")
                capture.initialized = True
                task.last_checkpoint = time.monotonic()
            threading.Thread(target=self._watch_isolated, args=(task,), daemon=True).start()
            self.engine._log("info", "isolated_recording_started", task_id=sid, details={
                "concurrency": len(self.active_session_ids()),
            })
            return self._serialize_isolated(task)
        except Exception:
            self.stop_isolated(sid, suppress_missing=True)
            raise

    def _persist_isolated(self, task: _IsolatedTask, state: str = "recording") -> None:
        task.session = clean_metadata(task.session)
        cap = task.capture
        task.session["speed"] = cap.actual_rate
        task.session["playbackTime"] = cap.video_time
        task.session["playing"] = not (cap.paused or cap.buffering)
        points = cap.timeline.snapshot()
        if points:
            save_timeline(cap.directory, points)
            task.session["hasTimeline"] = True
        task.session.update(
            duration=cap.elapsed(),
            boardCount=cap.board_count,
            recordingState=state,
            checkpointAt=datetime.now().astimezone().isoformat(),
            audioIndex=sorted(p.name for p in cap.directory.glob("audio-*.wav")),
            keyframeIndex=sorted(p.name for p in cap.directory.glob("board-*.jpg")),
        )
        save(cap.directory / "session.json", task.session)

    def _watch_isolated(self, task: _IsolatedTask) -> None:
        cap = task.capture
        while not cap.stop.wait(1):
            pending_notes: list[tuple[str, str, str]] = []
            with task.lock:
                if task.stopped:
                    return
                try:
                    storage_state = self.engine.storage.snapshot(cap.elapsed())
                    sample = dict(
                        source="browser",
                        paused=cap.paused,
                        video_time=cap.video_time,
                        buffering=cap.buffering,
                        player_state=cap.player_state,
                        decoded_frames=getattr(cap, "decoded_frames", None),
                        frame_age=time.monotonic() - cap.last_frame_at if cap.last_frame_at else 0,
                        audio_level=cap.level,
                        brightness=cap.last_frame_brightness,
                        error_kind=cap.error_kind,
                        disk_state=storage_state["state"],
                        terminal_error=bool(cap.stop.is_set() and cap.error),
                    )
                    res = task.health.update(sample)
                    task.health_state = {"state": res["state"], "alerts": res["alerts"]}
                    for event in res["events"]:
                        if event["kind"] == "alert":
                            pending_notes.append((f"录课提醒 · {task.course}", event["message"], event["severity"]))
                        elif event["kind"] == "recovered":
                            pending_notes.append((f"状态恢复 · {task.course}", event["message"], "info"))
                    if storage_state["state"] == "critical":
                        cap.error = "磁盘空间不足，独立录课已安全停止"
                        cap.error_kind = "disk_critical"
                        cap.stop.set()
                        break
                    if time.monotonic() - task.last_checkpoint >= 15:
                        self._persist_isolated(task, "recording")
                        task.last_checkpoint = time.monotonic()
                except Exception:
                    cap.error = "独立录课健康监控异常，已安全停止"
                    cap.error_kind = "monitor_failure"
                    cap.stop.set()
                    break
            if pending_notes:
                self.engine._emit_notifications(pending_notes)
        self.stop_isolated(task.task_id, suppress_missing=True)

    def stop_isolated(self, task_id: str, *, suppress_missing: bool = False) -> Optional[dict[str, Any]]:
        with self._lock:
            task = self._isolated.get(task_id)
            if not task:
                if suppress_missing:
                    return None
                raise Problem("未找到指定的录制任务")
        pending_notes: list[tuple[str, str, str]] = []
        should_autogen = False
        autogen_args = None
        rescan = False
        with task.lock:
            if task.stopped:
                return self._serialize_isolated(task)
            cap = task.capture
            try:
                cap.cancel()
                for thread in cap.threads:
                    if thread.ident is not None:
                        thread.join(5)
                # Fallback close if CDP hung
                if any(t.is_alive() for t in cap.threads) and cap.client:
                    try:
                        cap.client.close()
                    except Exception:
                        pass
                    for thread in cap.threads:
                        if thread.ident is not None:
                            thread.join(3)
            finally:
                if cap.power_lease:
                    self.engine.power.release()
                    cap.power_lease = False
            task.error = cap.error
            try:
                if cap.initialized:
                    self._persist_isolated(task, "recording" if cap.error else "stopped")
                    rescan = True
                else:
                    for pattern in ("audio-*.wav", "board-*.jpg", "session.tmp", "session.json", "timeline.json", "timeline.tmp"):
                        for p in cap.directory.glob(pattern):
                            p.unlink(missing_ok=True)
                    try:
                        cap.directory.rmdir()
                    except OSError:
                        pass
            finally:
                task.stopped = True
            if cap.initialized:
                if cap.error:
                    pending_notes.append(("独立录课异常停止", f"《{task.course}》{cap.error}", "error"))
                else:
                    pending_notes.append(("录制完成", f"《{task.course}》独立音轨录制已保存", "success"))
                if task.auto_config and cap.ended and not cap.error:
                    should_autogen = True
                    autogen_args = (task.course, task.task_id, task.auto_config)
            summary = self._serialize_isolated(task)
        with self._lock:
            self._isolated.pop(task_id, None)
            if cap.initialized:
                self._recent_isolated.insert(0, summary)
                self._recent_isolated = self._recent_isolated[:10]
        if pending_notes:
            self.engine._emit_notifications(pending_notes)
        if rescan:
            try:
                self.engine.library.scan()
            except Exception:
                pass
        if should_autogen and autogen_args:
            self.start_generation_task(autogen_args[0], autogen_args[1], config=autogen_args[2])
        return summary

    def control_isolated(self, task_id: str, action: str, *, speed: Optional[float] = None) -> dict[str, Any]:
        with self._lock:
            task = self._isolated.get(task_id)
        if not task or task.stopped:
            raise Problem("录制任务不存在或已停止")
        with task.lock:
            if action == "pause":
                task.capture.request_pause()
            elif action == "resume":
                task.capture.request_resume()
            elif action == "rate":
                task.capture.request_rate(speed)
                task.session["requestedSpeed"] = speed
            elif action == "bookmark":
                task.session["bookmarks"].append(task.capture.elapsed())
                self._persist_isolated(task, "recording")
            else:
                raise Problem("未知的任务控制操作")
            return self._serialize_isolated(task)

    @staticmethod
    def _serialize_isolated(task: _IsolatedTask) -> dict[str, Any]:
        cap = task.capture
        return {
            "taskId": task.task_id,
            "sessionId": task.task_id,
            "tabId": task.tab_id,
            "course": task.course,
            "preset": task.preset,
            "mode": "isolated_browser",
            "isolated": True,
            "recording": not task.stopped,
            "elapsed": cap.elapsed() if not task.stopped else task.session.get("duration", 0),
            "volume": cap.level if not task.stopped else 0,
            "boardCount": cap.board_count,
            "bookmarks": list(task.session.get("bookmarks") or []),
            "playbackRate": cap.actual_rate,
            "requestedSpeed": cap.requested_speed,
            "paused": cap.paused,
            "videoTime": cap.video_time,
            "videoDuration": cap.video_duration,
            "warning": cap.warning,
            "error": task.error,
            "health": task.health_state,
            "createdAt": task.session.get("createdAt"),
        }

    # ------------------------------------------------------------------
    # Async Background AI Note Generation Tasks
    # ------------------------------------------------------------------

    def start_generation_task(
        self,
        course: str,
        session_id: str,
        *,
        config: Optional[dict[str, Any]] = None,
        template_id: Optional[str] = None,
        chunk_strategy: Optional[str] = None,
        user_requirements: Optional[str] = None,
        expected_revision: Optional[str] = None,
        force_refresh: bool = False,
        direct_video: bool = False,
        direct_video_confirmed: bool = False,
        direct_video_consent: Optional[dict[str, Any]] = None,
        require_consent_binding: bool = False,
    ) -> dict[str, Any]:
        if self.engine.capture or self.engine.generation.locked():
            raise Problem("正在录制或已有笔记生成任务运行中，请稍后重试")
        effective_cfg = dict(config or self.engine.settings)
        if effective_cfg.get("offlineOnly"):
            raise Problem("仅本地离线模式不会调用模型")
        if direct_video:
            if effective_cfg.get("astraDirectVideo") is not True:
                raise Problem("未启用「GPT-6.3 Astra 直接从视频生成笔记」配置；请在「设置与诊断 → API 模型与密钥安全」中手动开启。")
            if direct_video_confirmed is not True:
                raise Problem("未确认本次任务的本地视频上传授权，已拒绝上传（本地视频未离开本机）。")
            if require_consent_binding and not isinstance(direct_video_consent, dict):
                raise Problem("缺少与实际文件和目标地址绑定的逐任务上传授权凭据，已拒绝上传（本地视频未离开本机）。")
        task_id = uuid.uuid4().hex
        token = CancellationToken()
        tpl_id = template_id or effective_cfg.get("noteTemplate", "standard")
        record = {
            "taskId": task_id,
            "sessionId": session_id,
            "course": course,
            "templateId": tpl_id,
            "directVideo": bool(direct_video),
            "status": "running",
            "event": "queued",
            "current": 0,
            "total": 0,
            "progress": 0.0,
            "usage": None,
            "error": None,
            "conflict": None,
            "startedAt": datetime.now().astimezone().isoformat(),
            "updatedAt": datetime.now().astimezone().isoformat(),
        }
        with self._lock:
            self._gen_tasks[task_id] = record
            self._gen_tokens[task_id] = token
            self._gen_tokens_by_session[session_id] = token
            # Keep last 20 entries
            if len(self._gen_tasks) > 20:
                oldest = next(iter(self._gen_tasks))
                if self._gen_tasks[oldest]["status"] != "running":
                    self._gen_tasks.pop(oldest, None)

        def on_progress(event: dict[str, Any]) -> None:
            with self._lock:
                record.update({
                    "event": event.get("event", ""),
                    "current": event.get("current", 0),
                    "total": event.get("total", 0),
                    "progress": event.get("progress", 0.0),
                    "detail": event.get("detail", "") if direct_video else "",
                    "updatedAt": datetime.now().astimezone().isoformat(),
                })

        def worker() -> None:
            try:
                note = self.engine.generate(
                    course,
                    session_id,
                    config=effective_cfg,
                    template_id=template_id,
                    chunk_strategy=chunk_strategy,
                    user_requirements=user_requirements,
                    expected_revision=expected_revision,
                    cancellation=token,
                    task_id=task_id,
                    progress_callback=on_progress,
                    force_refresh=force_refresh,
                    direct_video=direct_video,
                    direct_video_confirmed=direct_video_confirmed,
                    direct_video_consent=direct_video_consent,
                    require_consent_binding=require_consent_binding,
                )
                intel = note.get("intelligence") or {}
                with self._lock:
                    record.update({
                        "status": "cancelled" if intel.get("cancelled") else ("partial" if note.get("partial") else "completed"),
                        "progress": 1.0 if not note.get("partial") else record["progress"],
                        "usage": intel.get("usage"),
                        "remoteDeleted": intel.get("direct_video", {}).get("remote_file_deleted"),
                        "warning": note.get("warning", ""),
                        "revision": note.get("revision"),
                        "version": note.get("version"),
                        "updatedAt": datetime.now().astimezone().isoformat(),
                    })
            except NoteConflictProblem as conflict:
                with self._lock:
                    record.update({
                        "status": "conflict",
                        "error": str(conflict),
                        "conflict": {
                            "sessionId": conflict.session_id,
                            "expectedRevision": conflict.expected_revision,
                            "currentRevision": conflict.current_revision,
                            "currentMarkdown": conflict.current_markdown,
                            "generatedMarkdown": conflict.generated_markdown,
                        },
                        "updatedAt": datetime.now().astimezone().isoformat(),
                    })
            except Problem as exc:
                with self._lock:
                    if isinstance(exc, AstraVideoError):
                        record["remoteDeleted"] = exc.remote_file_deleted
                    record.update({
                        "status": "failed",
                        "error": str(exc),
                        "updatedAt": datetime.now().astimezone().isoformat(),
                    })
            except Exception:
                with self._lock:
                    record.update({
                        "status": "failed",
                        "error": "生成笔记时发生意外错误，请检查网络、模型服务和日志",
                        "updatedAt": datetime.now().astimezone().isoformat(),
                    })
            finally:
                with self._lock:
                    self._gen_tokens.pop(task_id, None)
                    if self._gen_tokens_by_session.get(session_id) is token:
                        self._gen_tokens_by_session.pop(session_id, None)

        self._spawn_worker(worker)
        return dict(record)

    def cancel_generation_task(self, session_id: Optional[str] = None) -> dict[str, Any]:
        """Cancel an active or just-queued generation task cleanly without startup race."""
        cancelled_any = False
        matched_task_id = None
        matched_sid = session_id
        with self._lock:
            if session_id:
                tok = self._gen_tokens_by_session.get(session_id)
                if tok is not None:
                    tok.cancel()
                    cancelled_any = True
            else:
                for tid, tok in list(self._gen_tokens.items()):
                    tok.cancel()
                    cancelled_any = True
                    matched_task_id = tid
                    rec = self._gen_tasks.get(tid)
                    if rec:
                        matched_sid = rec.get("sessionId")
        try:
            res = self.engine.cancel_generation(session_id)
            return res
        except Problem:
            if cancelled_any:
                return {"cancelled": True, "taskId": matched_task_id, "sessionId": matched_sid}
            raise

    def list_generation_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in reversed(list(self._gen_tasks.values()))]

    # ------------------------------------------------------------------
    # Resumable Local Model Download Manager
    # ------------------------------------------------------------------

    def model_status(self, *, verify_hash: bool = False) -> dict[str, Any]:
        catalog = sensevoice_status(self.models_dir, verify_hash=verify_hash)
        with self._download_lock:
            download = dict(self._download_state)
        return {"catalog": catalog, "download": download}

    def start_model_download(self, *, replace_existing: bool = False) -> dict[str, Any]:
        with self._download_lock:
            if self._download_state["active"]:
                raise Problem("中文语音模型正在下载中")
            control = DownloadControl()
            self._download_control = control
            self._download_state = {
                "active": True,
                "status": "downloading",
                "fileName": "",
                "bytesReceived": 0,
                "totalBytes": None,
                "percent": 0.0,
                "speedBps": 0.0,
                "etaSeconds": None,
                "attempt": 1,
                "sourceHost": "",
                "message": "正在准备下载 SenseVoice 中文语音模型…",
                "error": None,
            }

        def on_detailed(ev: DownloadProgress) -> None:
            with self._download_lock:
                self._download_state.update({
                    "status": "paused" if not control._resume.is_set() else ev.status,
                    "fileName": ev.name,
                    "bytesReceived": ev.bytes_received,
                    "totalBytes": ev.total_bytes,
                    "percent": round(ev.percent, 1) if ev.percent is not None else None,
                    "speedBps": round(ev.speed_bps, 1) if ev.speed_bps is not None else 0.0,
                    "etaSeconds": round(ev.eta_seconds, 1) if ev.eta_seconds is not None else None,
                    "attempt": ev.attempt,
                    "sourceHost": ev.source_host,
                })

        def on_text(text: str) -> None:
            with self._download_lock:
                self._download_state["message"] = text

        def worker() -> None:
            try:
                prepare_asr(
                    self.models_dir,
                    on_text,
                    control=control,
                    replace_existing=replace_existing,
                    detailed_progress=on_detailed,
                )
                with self._download_lock:
                    self._download_state.update({
                        "active": False,
                        "status": "completed",
                        "percent": 100.0,
                        "message": "SenseVoice 中文语音模型已就绪并通过 SHA-256 校验",
                        "error": None,
                    })
                self.engine._emit_notifications([("模型下载完成", "SenseVoice 中文语音模型校验通过，可离线转写", "success")])
            except Problem as exc:
                cancelled = control._cancelled.is_set()
                with self._download_lock:
                    self._download_state.update({
                        "active": False,
                        "status": "cancelled" if cancelled else "error",
                        "message": str(exc),
                        "error": None if cancelled else str(exc),
                    })
            except Exception as exc:
                msg = friendly_model_download_error(exc)
                with self._download_lock:
                    self._download_state.update({
                        "active": False,
                        "status": "error",
                        "message": msg,
                        "error": msg,
                    })
            finally:
                with self._download_lock:
                    self._download_control = None

        thread = threading.Thread(target=worker, daemon=True)
        self._download_thread = thread
        thread.start()
        return self.model_status()

    def pause_model_download(self) -> dict[str, Any]:
        with self._download_lock:
            if not self._download_control or not self._download_state["active"]:
                raise Problem("当前没有正在进行的模型下载")
            self._download_control.pause()
            self._download_state["status"] = "paused"
            self._download_state["message"] = "已暂停下载（可在分块边界恢复）"
        return self.model_status()

    def resume_model_download(self) -> dict[str, Any]:
        with self._download_lock:
            if not self._download_control or not self._download_state["active"]:
                raise Problem("当前没有已暂停的模型下载")
            self._download_control.resume()
            self._download_state["status"] = "downloading"
            self._download_state["message"] = "正在恢复模型下载…"
        return self.model_status()

    def cancel_model_download(self) -> dict[str, Any]:
        with self._download_lock:
            if not self._download_control or not self._download_state["active"]:
                return self.model_status()
            self._download_control.cancel()
            self._download_state["message"] = "正在取消下载并保留断点…"
        return self.model_status()

    def import_offline_model(self, name: str, source_path: str, *, replace_existing: bool = False) -> dict[str, Any]:
        if self.is_download_active():
            raise Problem("正在下载模型，请先取消后再导入离线文件")
        if not isinstance(source_path, str) or not source_path.strip():
            raise Problem("请提供有效的本地模型文件路径")
        path = Path(source_path.strip()).expanduser()
        if not path.is_file():
            raise Problem("指定的离线模型文件不存在")
        result = import_model_file(self.models_dir, name, path, replace_existing=replace_existing)
        return {"imported": result, **self.model_status(verify_hash=True)}

    # ------------------------------------------------------------------
    # Offline Processing Task Queue & Resource Policy
    # ------------------------------------------------------------------

    def _effective_policy(self) -> ResourcePolicy:
        base = self._policies.get(self._policy_id, self._policies["balanced"])
        return ResourcePolicy(
            id=base.id,
            name=base.name,
            net_concurrency=self._custom_limits["net"] or base.net_concurrency,
            cpu_concurrency=self._custom_limits["cpu"] or base.cpu_concurrency,
            ai_concurrency=self._custom_limits["ai"] or base.ai_concurrency,
            asr_threads=base.asr_threads,
            video_threads=base.video_threads,
            queue_size=base.queue_size,
            slide_base_interval=base.slide_base_interval,
            description=base.description,
        )

    def get_resource_policy(self) -> dict[str, Any]:
        with self._lock:
            eff = self._effective_policy()
            return {
                "active": eff.to_dict(),
                "policies": {k: v.to_dict() for k, v in self._policies.items()},
                "customLimits": dict(self._custom_limits),
            }

    def set_resource_policy(
        self,
        policy_id: Optional[str] = None,
        *,
        net_concurrency: Optional[int] = None,
        cpu_concurrency: Optional[int] = None,
        ai_concurrency: Optional[int] = None,
    ) -> dict[str, Any]:
        with self._lock:
            if policy_id is not None:
                if policy_id not in self._policies:
                    raise Problem("资源策略无效（可选 eco / balanced / performance）")
                self._policy_id = policy_id
                if net_concurrency is None and cpu_concurrency is None and ai_concurrency is None:
                    self._custom_limits = {"net": None, "cpu": None, "ai": None}
            for key, val in (("net", net_concurrency), ("cpu", cpu_concurrency), ("ai", ai_concurrency)):
                if val is not None:
                    ival = int(val)
                    if not 1 <= ival <= 6:
                        raise Problem("并发数必须在 1 到 6 之间")
                    self._custom_limits[key] = ival
            eff = self._effective_policy()
            self._net_sem = threading.Semaphore(eff.net_concurrency)
            self._cpu_sem = threading.Semaphore(eff.cpu_concurrency)
            self._ai_sem = threading.Semaphore(eff.ai_concurrency)
        return self.get_resource_policy()

    def _load_persisted_queue(self) -> None:
        if not self._queue_path.is_file():
            return
        try:
            raw = read(self._queue_path)
            if not isinstance(raw, list):
                return
            for item in raw[-30:]:
                if not isinstance(item, dict) or not item.get("taskId"):
                    continue
                if isinstance(item.get("params"), dict):
                    for transient_key in ("directVideoConfirmed", "directVideoConsent", "requireConsentBinding"):
                        item["params"].pop(transient_key, None)
                if item.get("status") in ("queued", "running", "paused"):
                    item["status"] = "interrupted"
                    item["error"] = "上次运行异常退出，点击「重试」可从最近完成阶段继续"
                self._offline_tasks[item["taskId"]] = item
        except (OSError, ValueError):
            pass

    def _persist_queue(self) -> None:
        secret_keys = {
            "apikey", "api_key", "key", "authorization", "cookie", "token", "secret",
            "directvideoconfirmed", "directvideoconsent", "requireconsentbinding",
        }
        with self._lock:
            items = []
            for item in list(self._offline_tasks.values())[-30:]:
                entry = dict(item)
                if isinstance(entry.get("params"), dict):
                    entry["params"] = {
                        k: v for k, v in entry["params"].items()
                        if str(k).lower() not in secret_keys
                    }
                items.append(entry)
        try:
            save(self._queue_path, items)
        except OSError:
            pass

    def _public_offline_task(self, task: dict[str, Any]) -> dict[str, Any]:
        pub = {k: v for k, v in task.items() if k != "params"}
        params = task.get("params") or {}
        res = task.get("result") or {}
        pub["sourceKind"] = params.get("sourceKind", "local")
        pub["mode"] = params.get("mode", "fast_text")
        pub["directVideo"] = bool(params.get("directVideo"))
        pub["mediaType"] = res.get("mediaType") or params.get("mediaType")
        pub["offlineMode"] = bool(res.get("offlineMode"))
        pub["templateId"] = params.get("templateId")
        pub["timeRanges"] = params.get("timeRanges")
        pub["keepVideo"] = params.get("keepVideo", True)
        for meta_key in ("week", "section"):
            if params.get(meta_key):
                pub[meta_key] = params[meta_key]
        return pub

    def sync_course_name(self, session_id: str, course: str) -> None:
        """Keep retries from restoring a stale course title."""
        with self._lock:
            for task in (*self._offline_tasks.values(), *self._gen_tasks.values()):
                if task.get("sessionId") == session_id:
                    task["course"] = course
                    for key in ("params", "result"):
                        if isinstance(task.get(key), dict) and "course" in task[key]:
                            task[key]["course"] = course
        self._persist_queue()

    def list_offline_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public_offline_task(t) for t in reversed(list(self._offline_tasks.values()))]

    def enqueue_offline_task(
        self,
        params: dict[str, Any],
        *,
        asr_fn=None,
        ocr_fn=None,
        note_fn=None,
    ) -> dict[str, Any]:
        mode = str(params.get("mode") or "fast_text")
        source_kind = str(params.get("sourceKind") or "local")
        direct_video = params.get("directVideo") is True
        if direct_video:
            if self.engine.settings.get("astraDirectVideo") is not True:
                raise Problem("未启用「GPT-6.3 Astra 直接从视频生成笔记」配置；请在「设置与诊断 → API 模型与密钥安全」中手动开启。")
            if params.get("directVideoConfirmed") is not True:
                raise Problem("未确认本次任务的本地视频上传授权，已拒绝上传（本地视频未离开本机）。")
            if params.get("requireConsentBinding") and not isinstance(params.get("directVideoConsent"), dict):
                raise Problem("缺少与实际文件和目标地址绑定的逐任务上传授权凭据，已拒绝上传（本地视频未离开本机）。")
            if source_kind == "cloud":
                raise Problem("GPT-6.3 Astra 直接视频理解仅支持已授权的本地视频文件（MP4/WebM）。")
            if mode == "assets_only":
                raise Problem("「仅保存素材模式」不会调用外部模型；如需直接视频理解请切换非纯素材模式。")
            raw_ranges = params.get("timeRanges")
            if (isinstance(raw_ranges, str) and raw_ranges.strip()) or (isinstance(raw_ranges, list) and len(raw_ranges) > 0):
                raise Problem("GPT-6.3 Astra 直接视频理解会上传完整本地视频文件，暂不支持「自定义处理时间段」裁剪；请清空时间段后再确认，或改用原有本地离线解析模式。")
        if source_kind == "cloud" and "directCloudTracks" in params:
            direct_tracks = params.get("directCloudTracks")
            if not isinstance(direct_tracks, list) or not direct_tracks:
                raise Problem("缺少有效的云课堂回放视频轨道")
            for item in direct_tracks:
                if not isinstance(item, dict) or not item.get("url"):
                    raise Problem("云课堂回放视频轨道缺少地址")
                _parse_vod(str(item["url"]))
        course = course_name(params.get("course") or "离线课程")
        task_id = uuid.uuid4().hex
        sid = params.get("sessionId") if (isinstance(params.get("sessionId"), str) and len(params.get("sessionId")) == 32) else uuid.uuid4().hex
        with self._lock:
            for existing in self._offline_tasks.values():
                if existing.get("sessionId") == sid and existing.get("status") in ("queued", "running", "paused"):
                    raise Problem("该课程已有正在进行的离线解析任务，请等待完成或取消后再重试")
        stored_params = {
            k: v for k, v in params.items()
            if str(k).lower() not in {"apikey", "api_key", "key", "authorization", "cookie", "token"}
        }
        cfg = self.engine.settings
        stored_params["profileBinding"] = [cfg.get(k) for k in ("activeProfileId", "baseURL", "model", "vision")]
        if cfg.get("offlineOnly"):
            stored_params["skipNote"] = True
            stored_params["offlineOnly"] = True
        stored_params.update({"course": course, "mode": mode, "sourceKind": source_kind, "sessionId": sid})
        if direct_video:
            stored_params["confirmedBaseURL"] = str(self.engine.settings.get("baseURL") or "").strip().rstrip("/")
            stored_params["confirmedModel"] = str(self.engine.settings.get("model") or "").strip()

        assets_opts = stored_params.get("assets") or {}
        want_slides = (mode == "full_multimedia") or (mode == "assets_only" and bool(assets_opts.get("slides", True)))
        want_ocr = (mode == "full_multimedia" and stored_params.get("enableOcr", True) is not False) or (
            mode == "assets_only" and bool(assets_opts.get("ocr", False)) and want_slides
        )
        want_note = mode in ("fast_text", "full_multimedia") and stored_params.get("skipNote") is not True

        record = {
            "taskId": task_id,
            "sessionId": sid,
            "course": course,
            "mode": mode,
            "sourceKind": source_kind,
            "status": "queued",
            "progress": 0.0,
            "stages": initial_stages(
                mode,
                need_download=(source_kind == "cloud"),
                need_slides=want_slides,
                need_ocr=want_ocr,
                need_note=want_note,
                direct_video=direct_video,
            ),
            "download": {"bytesDone": 0, "bytesTotal": 0, "speedBps": 0.0, "etaSeconds": None},
            "result": None,
            "error": None,
            "fallbackRealtimeSuggested": False,
            "params": stored_params,
            "createdAt": datetime.now().astimezone().isoformat(),
            "updatedAt": datetime.now().astimezone().isoformat(),
        }
        cancel_ev = threading.Event()
        pause_ev = threading.Event()
        pause_ev.set()

        with self._lock:
            self._offline_tasks[task_id] = record
            self._offline_controls[task_id] = {"cancel": cancel_ev, "pause": pause_ev}
            if len(self._offline_tasks) > 30:
                oldest = next(iter(self._offline_tasks))
                if self._offline_tasks[oldest]["status"] not in ("queued", "running", "paused"):
                    self._offline_tasks.pop(oldest, None)
                    self._offline_controls.pop(oldest, None)
        self._persist_queue()
        self._launch_offline_worker(task_id, asr_fn=asr_fn, ocr_fn=ocr_fn, note_fn=note_fn)
        return self._public_offline_task(record)

    def _launch_offline_worker(self, task_id: str, *, asr_fn=None, ocr_fn=None, note_fn=None) -> None:
        with self._lock:
            record = self._offline_tasks[task_id]
            ctrl = self._offline_controls[task_id]
            policy = self._effective_policy()
            net_sem, cpu_sem, ai_sem = self._net_sem, self._cpu_sem, self._ai_sem

        def on_stage(key: str, status: str, pct: float, detail: str) -> None:
            with self._lock:
                for st in record["stages"]:
                    if st["key"] == key:
                        st["status"] = status
                        st["progress"] = round(float(pct), 1)
                        st["detail"] = detail
                        break
                active_stages = [s for s in record["stages"] if s["status"] != "skipped"]
                if active_stages:
                    record["progress"] = round(sum(s["progress"] for s in active_stages) / len(active_stages), 1)
                record["updatedAt"] = datetime.now().astimezone().isoformat()

        def on_dl_stats(stats: dict[str, Any]) -> None:
            with self._lock:
                record["download"] = dict(stats)
                record["updatedAt"] = datetime.now().astimezone().isoformat()

        def worker() -> None:
            with self._lock:
                record["status"] = "running"
                record["error"] = None
                record["fallbackRealtimeSuggested"] = False
                record["updatedAt"] = datetime.now().astimezone().isoformat()
            self._persist_queue()
            try:
                result = run_offline_pipeline(
                    engine=self.engine,
                    media_registry=self.media_registry,
                    fingerprints=self.fingerprints,
                    speed_history=self.speed_history,
                    models_dir=self.models_dir,
                    videos_dir=self.engine.storage.videos_root,
                    params=dict(record["params"]),
                    policy=policy,
                    on_stage=on_stage,
                    on_download_stats=on_dl_stats,
                    cancel_check=ctrl["cancel"].is_set,
                    cancel_event=ctrl["cancel"],
                    pause_event=ctrl["pause"],
                    browser=self.browser,
                    asr_fn=asr_fn,
                    ocr_fn=ocr_fn,
                    note_fn=note_fn,
                    net_semaphore=net_sem,
                    cpu_semaphore=cpu_sem,
                    ai_semaphore=ai_sem,
                )
                with self._lock:
                    record["status"] = "completed"
                    record["progress"] = 100.0
                    record["result"] = result
                    record["updatedAt"] = datetime.now().astimezone().isoformat()
                self.engine._emit_notifications([
                    ("离线解析完成", f"《{record['course']}》已处理完毕", "success")
                ])
            except Problem as exc:
                msg = str(exc)
                cancelled = ctrl["cancel"].is_set()
                is_direct_video = bool(record.get("params", {}).get("directVideo"))
                suggest_rt = (not is_direct_video) and any(k in msg for k in ("实时后台挂课", "录制模式", "HTTP", "MP4", "未发现"))
                with self._lock:
                    record["status"] = "cancelled" if cancelled else "failed"
                    if isinstance(exc, AstraVideoError):
                        record["result"] = {"remoteDeleted": exc.remote_file_deleted}
                    record["error"] = msg
                    record["fallbackRealtimeSuggested"] = bool(suggest_rt and not cancelled)
                    for st in record["stages"]:
                        if st["status"] == "running":
                            st["status"] = "failed" if not cancelled else "pending"
                    record["updatedAt"] = datetime.now().astimezone().isoformat()
            except Exception:
                with self._lock:
                    record["status"] = "failed"
                    record["error"] = "离线处理发生意外错误，请检查文件完整性、磁盘空间或模型配置"
                    for st in record["stages"]:
                        if st["status"] == "running":
                            st["status"] = "failed"
                    record["updatedAt"] = datetime.now().astimezone().isoformat()
            finally:
                self._persist_queue()

        self._spawn_worker(worker)

    def pause_offline_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._offline_tasks.get(task_id)
            ctrl = self._offline_controls.get(task_id)
            if not record or not ctrl or record["status"] not in ("queued", "running"):
                raise Problem("任务当前不可暂停")
            ctrl["pause"].clear()
            record["status"] = "paused"
            record["updatedAt"] = datetime.now().astimezone().isoformat()
            return self._public_offline_task(record)

    def resume_offline_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._offline_tasks.get(task_id)
            ctrl = self._offline_controls.get(task_id)
            if not record or not ctrl or record["status"] != "paused":
                raise Problem("任务未处于暂停状态")
            ctrl["pause"].set()
            record["status"] = "running"
            record["updatedAt"] = datetime.now().astimezone().isoformat()
            return self._public_offline_task(record)

    def cancel_offline_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._offline_tasks.get(task_id)
            ctrl = self._offline_controls.get(task_id)
            if not record:
                raise Problem("未找到指定的离线任务")
            if ctrl:
                ctrl["cancel"].set()
                ctrl["pause"].set()
            if record["status"] in ("queued", "running", "paused"):
                record["status"] = "cancelled"
                record["error"] = "用户已取消任务"
                record["updatedAt"] = datetime.now().astimezone().isoformat()
            return self._public_offline_task(record)

    def delete_offline_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._offline_tasks.get(task_id)
            if not record:
                raise Problem("未找到指定的离线任务")
            if record["status"] in ("queued", "running", "paused"):
                raise Problem("任务正在进行中，请先取消后再删除")
            self._offline_tasks.pop(task_id, None)
            self._offline_controls.pop(task_id, None)
        self._persist_queue()
        return {"deleted": task_id}

    def clear_completed_offline_tasks(self) -> dict[str, Any]:
        with self._lock:
            removed_ids = [
                tid for tid, rec in self._offline_tasks.items()
                if rec.get("status") == "completed"
            ]
            for tid in removed_ids:
                self._offline_tasks.pop(tid, None)
                self._offline_controls.pop(tid, None)
        self._persist_queue()
        return {"removed": len(removed_ids)}

    def is_offline_task_direct_video(self, task_id: str) -> bool:
        with self._lock:
            record = self._offline_tasks.get(task_id)
            return bool(record and isinstance(record.get("params"), dict) and record["params"].get("directVideo") is True)

    def retry_offline_task(
        self,
        task_id: str,
        *,
        asr_fn=None,
        ocr_fn=None,
        note_fn=None,
        direct_video_confirmed: bool = False,
        direct_video_consent: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            record = self._offline_tasks.get(task_id)
            if not record:
                raise Problem("未找到指定的离线任务")
            if record["status"] in ("queued", "running", "paused"):
                raise Problem("任务正在运行中，无需重试")
            params = record.get("params") or {}
            if params.get("directVideo") is True:
                if self.engine.settings.get("astraDirectVideo") is not True:
                    raise Problem("未启用「GPT-6.3 Astra 直接从视频生成笔记」配置，无法重试直传任务。")
                if direct_video_confirmed is not True or not isinstance(direct_video_consent, dict):
                    raise Problem("GPT-6.3 Astra 直接视频任务不允许免确认断点重试；请在工作台或阅读器重新逐任务确认上传范围与目标地址。")
                cur_url = str(self.engine.settings.get("baseURL") or "").strip().rstrip("/")
                cur_model = str(self.engine.settings.get("model") or "").strip()
                if str(direct_video_consent.get("baseURL") or "").strip().rstrip("/") != cur_url or str(direct_video_consent.get("model") or "").strip() != cur_model:
                    raise Problem("重试确认的上传目的地或模型与当前配置不一致，请刷新后重新确认。")
                params["directVideoConfirmed"] = True
                params["directVideoConsent"] = dict(direct_video_consent)
                params["requireConsentBinding"] = True
                params["confirmedBaseURL"] = cur_url
                params["confirmedModel"] = cur_model
            cancel_ev = threading.Event()
            pause_ev = threading.Event()
            pause_ev.set()
            self._offline_controls[task_id] = {"cancel": cancel_ev, "pause": pause_ev}
            record["status"] = "queued"
            record["error"] = None
            record.pop("result", None)
            for st in record["stages"]:
                if st["status"] == "failed":
                    st["status"] = "pending"
                    st["progress"] = 0
            record["updatedAt"] = datetime.now().astimezone().isoformat()
        self._launch_offline_worker(task_id, asr_fn=asr_fn, ocr_fn=ocr_fn, note_fn=note_fn)
        return self._public_offline_task(record)

    # ------------------------------------------------------------------
    # Unified Snapshot & Shutdown
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        base = self.engine.status()
        with self._lock:
            isolated = [self._serialize_isolated(t) for t in self._isolated.values() if not t.stopped]
            recent = list(self._recent_isolated)
            gen_tasks = [dict(item) for item in reversed(list(self._gen_tasks.values()))]
            offline_tasks = [self._public_offline_task(t) for t in reversed(list(self._offline_tasks.values()))]
            policy = self._effective_policy().to_dict()
        with self._download_lock:
            download = dict(self._download_state)
        mode = "single" if base["recording"] else ("isolated_multi" if isolated else "idle")
        return {
            **base,
            "taskMode": mode,
            "isolatedTasks": isolated,
            "recentIsolatedTasks": recent,
            "maxIsolatedTasks": MAX_ISOLATED_TASKS,
            "generationTasks": gen_tasks,
            "offlineTasks": offline_tasks,
            "resourcePolicy": policy,
            "modelDownload": download,
        }

    def shutdown(self) -> None:
        with self._lock:
            for tid, ctrl in list(self._offline_controls.items()):
                ctrl["cancel"].set()
                ctrl["pause"].set()
            for tok in list(self._gen_tokens.values()):
                tok.cancel()
            workers = list(self._worker_threads)
        with self._download_lock:
            dl_thread = self._download_thread
        self.cancel_model_download()
        self.engine.cancel_generation()
        with self._lock:
            ids = list(self._isolated.keys())
        for tid in ids:
            try:
                self.stop_isolated(tid, suppress_missing=True)
            except Exception:
                pass
        current = threading.current_thread()
        for worker in workers:
            if worker is not current and worker.is_alive():
                worker.join(timeout=5.0)
        if dl_thread is not None and dl_thread is not current and dl_thread.is_alive():
            dl_thread.join(timeout=5.0)
        try:
            close_shared_ocr()
        except Exception:
            pass
        try:
            self.engine.stop()
        finally:
            self.engine.power.close()
