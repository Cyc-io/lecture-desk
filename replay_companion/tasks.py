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
from .browser import BrowserManager, PlayerAudioBrowserCapture
from .downloads import DownloadControl, DownloadProgress
from .engine import Engine, NoteConflictProblem, course_name, save
from .health import HealthMonitor
from .intelligence import CancellationToken
from .presets import PRESETS
from .provider import Problem
from .recovery import clean_metadata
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
        self._lock = threading.RLock()
        self._isolated: dict[str, _IsolatedTask] = {}
        self._recent_isolated: list[dict[str, Any]] = []
        self._gen_tasks: dict[str, dict[str, Any]] = {}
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

    def active_session_ids(self) -> set[str]:
        with self._lock:
            return {tid for tid, task in self._isolated.items() if not task.stopped}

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
                auto_config=dict(self.engine.settings) if auto_generate else None,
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
    ) -> dict[str, Any]:
        if self.engine.capture or self.engine.generation.locked():
            raise Problem("正在录制或已有笔记生成任务运行中，请稍后重试")
        task_id = uuid.uuid4().hex
        token = CancellationToken()
        tpl_id = template_id or (config or self.engine.settings).get("noteTemplate", "standard")
        record = {
            "taskId": task_id,
            "sessionId": session_id,
            "course": course,
            "templateId": tpl_id,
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
                    "updatedAt": datetime.now().astimezone().isoformat(),
                })

        def worker() -> None:
            try:
                note = self.engine.generate(
                    course,
                    session_id,
                    config=config,
                    template_id=template_id,
                    chunk_strategy=chunk_strategy,
                    user_requirements=user_requirements,
                    expected_revision=expected_revision,
                    cancellation=token,
                    task_id=task_id,
                    progress_callback=on_progress,
                    force_refresh=force_refresh,
                )
                intel = note.get("intelligence") or {}
                with self._lock:
                    record.update({
                        "status": "cancelled" if intel.get("cancelled") else ("partial" if note.get("partial") else "completed"),
                        "progress": 1.0 if not note.get("partial") else record["progress"],
                        "usage": intel.get("usage"),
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

        threading.Thread(target=worker, daemon=True).start()
        return dict(record)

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
            except Exception:
                with self._download_lock:
                    self._download_state.update({
                        "active": False,
                        "status": "error",
                        "message": "模型下载失败，请检查网络连接",
                        "error": "模型下载失败，请检查网络连接",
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
    # Unified Snapshot & Shutdown
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        base = self.engine.status()
        with self._lock:
            isolated = [self._serialize_isolated(t) for t in self._isolated.values() if not t.stopped]
            recent = list(self._recent_isolated)
            gen_tasks = [dict(item) for item in reversed(list(self._gen_tasks.values()))]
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
            "modelDownload": download,
        }

    def shutdown(self) -> None:
        self.cancel_model_download()
        self.engine.cancel_generation()
        with self._lock:
            ids = list(self._isolated.keys())
        for tid in ids:
            try:
                self.stop_isolated(tid, suppress_missing=True)
            except Exception:
                pass
        try:
            self.engine.stop()
        finally:
            self.engine.power.close()
