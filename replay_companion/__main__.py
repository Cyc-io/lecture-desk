"""Local HTTP console server wiring recording, tasks, AI intelligence, library, security and diagnostics."""
from __future__ import annotations

import argparse
import ctypes
import importlib.metadata
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

from .asr import sensevoice_model_files
from .astra_video import ASTRA_MAX_VIDEO_BYTES, ASTRA_MODEL_ID, ASTRA_REFERENCE_PRICE_NOTE, is_astra_video_model
from .benchmarks import recommend_modes
from .browser import BrowserManager
from .content_filter import load_filter_report, restore_filtered_segment
from .courseware import (
    CORRECTED_TRANSCRIPT_NAME,
    COURSEWARE_MAX_BYTES,
    SUPPORTED_COURSEWARE_EXTENSIONS,
    attach_courseware_to_session,
    load_session_courseware,
    parse_courseware_file,
    remove_session_courseware,
)
from .diagnostics import DiagnosticReportExporter, EnvironmentDoctor
from .diagnostics.report import ReportExportError
from .engine import Engine, NoteConflictProblem, course_name, read, save
from .errors import CAMPUS_HINT
from .errors import friendly_error, friendly_port_error
from .evaluation import (
    EvaluationSessionManager,
    fetch_inclass_evaluations,
    fetch_pending_tasks,
    fetch_wx_course_videos,
    fetch_wx_terms_and_courses,
    fetch_wx_video_detail,
    pick_wx_tracks,
    submit_evaluations,
    submit_inclass_by_dynamic_code,
    submit_inclass_evaluations,
)
from .exporters import (
    export_docx,
    export_markdown_course,
    export_markdown_file,
    export_markdown_session,
    export_pdf,
    export_srt,
    export_transcript_markdown,
    export_transcript_txt,
    export_vtt,
)
from .exporters.common import ExportError
from .fast_media import SUPPORTED_MEDIA_EXTENSIONS, probe_media
from .intelligence import (
    TemplateError,
    TemplateRegistry,
    estimate_course_review,
    generate_course_review,
    generate_rule_chapters,
    load_chapters,
    save_chapters,
    validate_manual_chapters,
)
from .library import Library, LibraryError, NoteConflict, SessionNotFound, UnsafeSessionPath
from .multicam import analyze_cloud_tracks, analyze_local_cameras
from .offline_video import resolve_tracks as resolve_cloud_tracks, tracks as probe_cloud_tracks
from .presets import PRESETS
from .schedule import match_schedule_entry
from .provider import (
    APP_VERSION,
    Problem,
    UsageCompletionAdapter,
    change_profiles,
    load_profiles,
    select_profile,
    create_provider,
    entry_url,
    persistable_settings,
    public_settings,
    resolve_api_key,
    validate_endpoint,
)
from .security import ApiKeyStore, ApiKeyStoreError, get_structured_logger
from .desktop import desktop_window_available, run_desktop_window
from .runtime import default_data_dir, is_frozen, resource_root, runtime_mode
from .slide_deck import (
    DECK_MANIFEST_NAME,
    export_slide_deck_pdf,
    extract_slide_deck,
    render_slide_preview_jpeg,
    update_slide_deck_selection,
)
from .stage_cache import StageCache, compute_media_fingerprint
from .tasks import TaskCoordinator
from .timeline import enrich_transcript_with_timeline, load_timeline
from .updater import UpdateManager, check_for_updates
from .version import GITHUB_RELEASES_URL
from .video import LIMIT as VIDEO_LIMIT, import_video
from .windows import list_windows

ROOT = resource_root()
LARGE_BODY_ACTIONS = frozenset({
    "library/note-save",
    "library/reference-save",
    "generate-resolve-conflict",
    "template-save",
})
DEFAULT_PREFERENCES = {
    "notificationsEnabled": True,
    "theme": "system",
    "onboardingCompleted": False,
    "experimentalMultiCourse": False,
    "resourcePolicy": "balanced",
    "videosDir": "",
    "checkUpdatesOnStartup": True,
    "includePrereleaseUpdates": False,
}


def assets():
    modules = ROOT / "node_modules"
    katex = modules / "katex/dist"
    css = re.sub(r"src:url\(fonts/([\w-]+\.woff2)\)[^}]+", r"src:url(/math-fonts/\1)",
                 (katex / "katex.min.css").read_text("utf8"))
    ico = ROOT / "packaging/assets/lecture-desk.ico"
    favicon = ico.read_bytes() if ico.is_file() else b""
    items = {
        "/": ("text/html", (ROOT / "web/index.html").read_bytes()),
        "/app.js": ("text/javascript", (ROOT / "web/app.js").read_bytes()),
        "/style.css": ("text/css", (ROOT / "web/style.css").read_bytes()),
        "/math.css": ("text/css", css.encode()),
        "/math.js": ("text/javascript", (katex / "katex.min.js").read_bytes()),
        "/md.js": ("text/javascript", (modules / "markdown-it/dist/browser/markdown-it.umd.min.js").read_bytes()),
    }
    for font in (katex / "fonts").glob("*.woff2"):
        items[f"/math-fonts/{font.name}"] = ("font/woff2", font)
    if favicon:
        items["/favicon.ico"] = ("image/x-icon", favicon)
    return items


def _close_logger(logger) -> None:
    if logger is None:
        return
    base = logger.logger if hasattr(logger, "logger") else logger
    for handler in list(getattr(base, "handlers", [])):
        try:
            base.removeHandler(handler)
            handler.close()
        except Exception:
            pass


def _installed_dependencies() -> dict[str, str]:
    packages = (
        "httpx", "numpy", "opencv-python-headless", "mss", "av",
        "sherpa-onnx", "websockets", "python-docx", "Pillow", "PyAudioWPatch",
    )
    resolved: dict[str, str] = {}
    for pkg in packages:
        try:
            resolved[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            resolved[pkg] = "not-installed"
    return resolved


def _sanitize_library_item(item: dict) -> dict:
    cleaned = dict(item)
    cleaned.pop("path", None)
    cleaned.pop("directory", None)
    cleaned.pop("session_path", None)
    return cleaned


def hotkeys(coordinator: TaskCoordinator, state, shutdown):
    from ctypes import wintypes
    user = ctypes.windll.user32
    msg = wintypes.MSG()
    active = False
    try:
        while not shutdown.wait(.08):
            recording = coordinator.has_active_recording()
            if recording != active:
                active = recording
                if active:
                    state["globalF9"] = bool(user.RegisterHotKey(None, 1, 0x4000, 0x78))
                elif state["globalF9"]:
                    user.UnregisterHotKey(None, 1)
                    state["globalF9"] = False
            while user.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1):
                try:
                    if coordinator.engine.capture:
                        coordinator.engine.bookmark()
                    else:
                        active_ids = sorted(coordinator.active_session_ids())
                        if active_ids:
                            coordinator.control_isolated(active_ids[-1], "bookmark")
                except (Problem, OSError):
                    pass
    finally:
        user.UnregisterHotKey(None, 1)


def make_server(home, port):
    static = assets()
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    config_path = home / "config.json"
    use_dpapi = os.name == "nt"
    key_store = ApiKeyStore(config_path) if use_dpapi else None

    raw_old = read(config_path) if config_path.exists() else {}
    if not isinstance(raw_old, dict):
        raw_old = {}
    has_encrypted = isinstance(raw_old.get("apiKeyEncrypted"), str) and bool(raw_old.get("apiKeyEncrypted"))
    has_legacy_plain = isinstance(raw_old.get("apiKey"), str) and bool(raw_old.get("apiKey").strip())
    settings = load_profiles(raw_old)

    # Never auto-migrate legacy plaintext API key on startup; only normalize non-key fields.
    # Never write plaintext apiKey when encrypted blob already exists.
    normalized_disk = persistable_settings(settings, keep_legacy_key=(not use_dpapi) or (has_legacy_plain and not has_encrypted))
    if "apiKeyEntries" in raw_old:
        normalized_disk["apiKeyEntries"] = raw_old["apiKeyEntries"]
    if has_encrypted:
        normalized_disk["apiKeyEncrypted"] = raw_old["apiKeyEncrypted"]
        if raw_old.get("apiKeyEndpoint"):
            normalized_disk["apiKeyEndpoint"] = raw_old["apiKeyEndpoint"]
    if not config_path.exists() or normalized_disk != raw_old:
        save(config_path, normalized_disk)
    if use_dpapi:
        # Keep plaintext key out of long-lived in-memory settings dict.
        settings["apiKey"] = ""

    preferences_path = home / "preferences.json"
    try:
        loaded_prefs = read(preferences_path)
        if not isinstance(loaded_prefs, dict):
            loaded_prefs = {}
    except (OSError, ValueError):
        loaded_prefs = {}
    preferences = {**DEFAULT_PREFERENCES, **{k: v for k, v in loaded_prefs.items() if k in DEFAULT_PREFERENCES}}
    preferences["notificationsEnabled"] = preferences.get("notificationsEnabled") is not False

    templates_path = home / "templates.json"
    templates = TemplateRegistry()
    if templates_path.is_file():
        try:
            templates.load(templates_path)
        except TemplateError:
            pass

    log_dir = home / "logs"
    logger_name = f"lecture-desk-{secrets.token_hex(4)}"
    app_logger = get_structured_logger(logger_name, log_dir, rotation="size")

    library = Library(home / "notes")
    update_manager = UpdateManager(home / "updates")
    server_ref: dict[str, Any] = {"server": None}
    state = {"globalF9": False, "libraryReady": False,
             "ocrStatus": {"available": False, "backend": "checking", "language": ""}}

    def warm_local_services():
        try:
            library.scan()
        except Exception:
            state["scanFailed"] = True
        finally:
            state["libraryReady"] = True
        try:
            from .ocr import shared_ocr
            state["ocrStatus"] = shared_ocr().status()
        except Exception:
            state["ocrStatus"] = {"available": False, "backend": "unavailable", "language": ""}

    def key_resolver_fn(cfg: dict) -> str:
        return resolve_api_key(key_store, cfg, endpoint=cfg.get("baseURL"))

    engine = Engine(
        home / "notes",
        settings,
        library=library,
        templates=templates,
        key_resolver=key_resolver_fn if use_dpapi else None,
        logger=app_logger,
    )
    engine.notification.enabled = bool(preferences["notificationsEnabled"])
    if preferences.get("videosDir"):
        try:
            engine.storage.set_videos_root(preferences["videosDir"])
        except Exception:
            pass
    browser = BrowserManager(home / "browser_profile")
    coordinator = TaskCoordinator(engine, browser, home)
    eval_manager = EvaluationSessionManager(home / "eval_capture")
    if preferences.get("resourcePolicy") in ("eco", "balanced", "performance"):
        try:
            coordinator.set_resource_policy(preferences["resourcePolicy"])
        except Exception:
            pass

    busy = threading.Lock()
    eval_busy = threading.Lock()
    picking = threading.Lock()
    prefs_lock = threading.Lock()
    export_lock = threading.Lock()
    export_tokens: dict[str, tuple[Path, str, float]] = {}

    def register_download(path: Path, mime: str) -> str:
        token = secrets.token_urlsafe(24)
        now = time.time()
        with export_lock:
            # Prune expired or excessive tokens
            expired = [k for k, (_, _, ts) in export_tokens.items() if now - ts > 3600]
            for k in expired:
                export_tokens.pop(k, None)
            while len(export_tokens) >= 40:
                export_tokens.pop(next(iter(export_tokens)), None)
            export_tokens[token] = (path.resolve(), mime, now)
        return f"/api/export-download/{token}"

    def current_key_status(endpoint: str | None = None) -> dict:
        target = endpoint or engine.settings["baseURL"]
        if key_store is not None:
            try:
                return key_store.public_status(target)
            except ApiKeyStoreError as exc:
                return {"hasKey": False, "protected": False, "endpointMatches": None,
                        "needsMigration": False, "reason": str(exc)}
        has_k = target == engine.settings["baseURL"] and bool(engine.settings.get("apiKey"))
        return {"hasKey": has_k, "protected": False, "endpointMatches": True if has_k else None,
                "needsMigration": False, "reason": None}

    def check_destination(data, *, temporary=False):
        cfg = engine.settings
        if temporary and "profileId" in data:
            cfg = select_profile(cfg, data["profileId"])
        if temporary and cfg["offlineOnly"]:
            raise Problem("仅本地离线模式不会调用模型，请先选择本次生成方案")
        for key in ("baseURL", "vision", "model"):
            if data.get(key) != cfg[key]:
                raise Problem("模型设置已更改，请刷新后确认发送范围")
        if "astraDirectVideo" in data or data.get("directVideo") is True:
            expected_astra = bool(cfg.get("astraDirectVideo", False))
            if "astraDirectVideo" in data and bool(data.get("astraDirectVideo")) != expected_astra:
                raise Problem("GPT-6.3 Astra 直接视频配置已更改，请刷新后确认发送范围")
            if data.get("directVideo") is True and not expected_astra:
                raise Problem("未启用「GPT-6.3 Astra 直接从视频生成笔记」配置；请在「设置与诊断 → API 模型与密钥安全」中手动开启。")
        return cfg

    def serialize_templates() -> list[dict]:
        return [tpl.to_dict() for tpl in templates.list()]

    def dispatch(action, data):
        if action in (
            "start", "browser-start", "settings", "generate", "recovery-notes",
            "recovery-continue", "recovery-continue-screen", "recovery-abandon",
            "storage-preview", "storage-clear", "key-migrate", "profile-switch", "profile-delete", "generate-start",
        ):
            if not busy.acquire(False):
                raise Problem("请等待当前任务完成")
            try:
                return run(action, data)
            finally:
                busy.release()
        if action in ("eval-submit", "eval-inclass-submit", "eval-inclass-code"):
            if not eval_busy.acquire(False):
                raise Problem("正在提交评教，请稍候")
            try:
                return run(action, data)
            finally:
                eval_busy.release()
        return run(action, data)

    def run(action, data):
        # --------------------------------------------------------------
        # Init, Settings, Security & Preferences
        # --------------------------------------------------------------
        if action == "init":
            ks = current_key_status()
            public = public_settings(engine.settings, ks)
            statuses = {engine.settings["baseURL"]: ks}
            for profile in public["modelProfiles"]:
                url = profile["baseURL"]
                if url not in statuses:
                    statuses[url] = current_key_status(url)
                status = statuses[url]
                profile["hasKey"] = bool(status["hasKey"] and not status["needsMigration"]
                                         and status["endpointMatches"] is True)
            return dict(
                appVersion=APP_VERSION,
                runtimeMode=runtime_mode(),
                releasesUrl=GITHUB_RELEASES_URL,
                settings=public,
                keyStatus=ks,
                presets={k: v[0] for k, v in PRESETS.items()},
                templates=serialize_templates(),
                preferences=dict(preferences),
                modelStatus=coordinator.model_status(verify_hash=False),
                resourcePolicy=coordinator.get_resource_policy(),
                ocrStatus=state["ocrStatus"],
                libraryReady=state["libraryReady"],
                astraVideo={
                    "modelId": ASTRA_MODEL_ID,
                    "maxVideoBytes": ASTRA_MAX_VIDEO_BYTES,
                    "supportedFormats": ["mp4", "webm"],
                    "referencePriceNote": ASTRA_REFERENCE_PRICE_NOTE,
                },
            )

        if action == "update-check":
            include_pre = bool(data.get("includePrerelease", preferences.get("includePrereleaseUpdates", False)))
            res = check_for_updates(current_version=APP_VERSION, include_prerelease=include_pre)
            res["updateStatus"] = update_manager.status()
            return res

        if action == "update-download":
            include_pre = bool(data.get("includePrerelease", preferences.get("includePrereleaseUpdates", False)))
            return update_manager.start_download(include_prerelease=include_pre)

        if action == "update-status":
            return update_manager.status()

        if action == "update-cancel":
            return update_manager.cancel()

        if action == "update-apply":
            def _is_busy() -> bool:
                return (
                    coordinator.has_active_recording()
                    or coordinator.has_active_offline_tasks()
                    or engine.auto_generating
                    or engine.generation.locked()
                )

            def _trigger_shutdown() -> None:
                srv = server_ref.get("server")
                if srv is not None:
                    threading.Thread(target=srv.shutdown, daemon=True).start()

            return update_manager.prepare_and_launch_apply(
                is_busy_fn=_is_busy,
                shutdown_fn=_trigger_shutdown,
            )

        if action in ("settings", "profile-switch", "profile-delete"):
            if (coordinator.has_active_recording() or coordinator.has_active_offline_tasks()
                    or engine.auto_generating or engine.generation.locked()
                    or any(task["status"] == "running" for task in coordinator.list_generation_tasks())):
                raise Problem("录制、离线解析或生成笔记期间不能更改设置")
            updated = change_profiles(engine.settings, action, data)
            if key_store is not None:
                submitted = data.get("apiKey", "").strip() if action == "settings" else ""
                clear = action == "settings" and bool(data.get("clearKey"))
                updated["apiKey"] = ""
                try:
                    key_store.commit(persistable_settings(updated), key=submitted, clear=clear)
                except ApiKeyStoreError as exc:
                    raise Problem(str(exc)) from None
            else:
                save(config_path, persistable_settings(updated, keep_legacy_key=True))
            engine.summary_cache.clear()
            engine.settings = updated
            return run("init", {})

        if action == "key-migrate":
            if key_store is None:
                raise Problem("当前操作系统不支持 Windows DPAPI")
            try:
                res = key_store.migrate_legacy_config(endpoint=engine.settings["baseURL"])
            except ApiKeyStoreError as exc:
                raise Problem(str(exc)) from None
            return {
                "migrated": res.migrated,
                "hasKey": res.has_key,
                "message": res.message,
                "keyStatus": current_key_status(),
            }

        if action == "key-test":
            raw_url = data.get("baseURL") or engine.settings["baseURL"]
            url, _ = validate_endpoint(engine.settings, {"baseURL": raw_url, "apiKey": ""})
            key = resolve_api_key(
                key_store,
                engine.settings,
                endpoint=url,
                override_key=data.get("apiKey", ""),
                clear_key=bool(data.get("clearKey")),
            )
            model = (data.get("model") or engine.settings.get("model") or "").strip()
            ai = create_provider({"baseURL": url, "apiKey": key})
            with ai.client:
                return ai.test_connection(model)

        if action == "models":
            url, _ = validate_endpoint(engine.settings, {"baseURL": data.get("baseURL", ""), "apiKey": ""})
            key = resolve_api_key(
                key_store,
                engine.settings,
                endpoint=url,
                override_key=data.get("apiKey", ""),
                clear_key=bool(data.get("clearKey")),
            )
            ai = create_provider({"baseURL": url, "apiKey": key})
            with ai.client:
                return {"models": ai.list_models()}

        if action == "notifications":
            if type(data.get("enabled")) is not bool:
                raise Problem("通知选项无效")
            with prefs_lock:
                preferences["notificationsEnabled"] = data["enabled"]
                save(preferences_path, preferences)
                engine.notification.enabled = data["enabled"]
            return {"notificationsEnabled": engine.notification.enabled}

        if action == "preferences":
            with prefs_lock:
                if "notificationsEnabled" in data:
                    if type(data["notificationsEnabled"]) is not bool:
                        raise Problem("通知选项无效")
                    preferences["notificationsEnabled"] = data["notificationsEnabled"]
                    engine.notification.enabled = data["notificationsEnabled"]
                if "theme" in data:
                    if data["theme"] not in ("system", "light", "dark"):
                        raise Problem("主题模式无效")
                    preferences["theme"] = data["theme"]
                if "onboardingCompleted" in data:
                    if type(data["onboardingCompleted"]) is not bool:
                        raise Problem("引导状态无效")
                    preferences["onboardingCompleted"] = data["onboardingCompleted"]
                if "experimentalMultiCourse" in data:
                    if type(data["experimentalMultiCourse"]) is not bool:
                        raise Problem("并行开关无效")
                    preferences["experimentalMultiCourse"] = data["experimentalMultiCourse"]
                if "checkUpdatesOnStartup" in data:
                    if type(data["checkUpdatesOnStartup"]) is not bool:
                        raise Problem("自动检查更新选项无效")
                    preferences["checkUpdatesOnStartup"] = data["checkUpdatesOnStartup"]
                if "includePrereleaseUpdates" in data:
                    if type(data["includePrereleaseUpdates"]) is not bool:
                        raise Problem("预发布版本选项无效")
                    preferences["includePrereleaseUpdates"] = data["includePrereleaseUpdates"]
                save(preferences_path, preferences)
            return {"preferences": dict(preferences)}

        # --------------------------------------------------------------
        # Recording, Multi-Course Task Center & Recovery
        # --------------------------------------------------------------
        if action == "status":
            cursor = data.get("notificationCursor", 0)
            if type(cursor) is not int or cursor < 0:
                raise Problem("通知游标无效")
            return {
                **coordinator.snapshot(),
                **state.copy(),
                "notificationEvents": engine.notification.since(cursor),
            }

        if action == "windows":
            return {"windows": list_windows()}

        if action == "browser-open":
            return browser.open(entry_url(engine.settings["browserUrl"]))

        if action == "browser-tabs":
            return browser.tabs()

        if action == "browser-probe":
            tab_id = data.get("tabId")
            if not isinstance(tab_id, str) or not tab_id.strip():
                raise Problem("请先选择需要探测的课程标签页")
            return browser.probe_tab(tab_id.strip())

        if action == "browser-title":
            return {"title": browser.course_title(data.get("tabId"))}

        if action == "browser-start":
            if engine.settings["offlineOnly"]:
                data = {**data, "autoGenerate": False}
            if data.get("autoGenerate") is True:
                check_destination(data)
            template_id = data.get("templateId")
            if template_id:
                templates.get(template_id)
            course = data.get("course") or "课堂实录"
            if data.get("isolated") is True:
                return coordinator.start_isolated_browser(
                    course,
                    data["tabId"],
                    data.get("preset", "math"),
                    data.get("speed", 2),
                    data.get("autoGenerate") is True,
                    template_id=template_id,
                )
            if sys.platform != "win32":
                raise Problem("系统环回音频录制需要 Windows")
            coordinator.assert_single_mode_allowed()
            return engine.start_browser(
                course,
                browser.resolve(data["tabId"]),
                data.get("preset", "math"),
                data.get("speed", 2),
                data.get("autoGenerate") is True,
                template_id=template_id,
            )

        if action == "start":
            if sys.platform != "win32":
                raise Problem("系统环回录制需要 Windows")
            coordinator.assert_single_mode_allowed()
            return engine.start(data["course"], data["region"], data["preset"])

        if action == "stop":
            task_id = data.get("taskId")
            if task_id:
                return coordinator.stop_isolated(task_id)
            return engine.stop()

        if action == "bookmark":
            task_id = data.get("taskId")
            if task_id:
                return coordinator.control_isolated(task_id, "bookmark")
            return engine.bookmark()

        if action == "task-stop":
            return coordinator.stop_isolated(data["taskId"])

        if action == "task-pause":
            return coordinator.control_isolated(data["taskId"], "pause")

        if action == "task-resume":
            return coordinator.control_isolated(data["taskId"], "resume")

        if action == "task-rate":
            return coordinator.control_isolated(data["taskId"], "rate", speed=data.get("speed"))

        if action == "task-bookmark":
            return coordinator.control_isolated(data["taskId"], "bookmark")

        if action == "select":
            if sys.platform != "win32" or not picking.acquire(False):
                raise Problem("请在 Windows 上完成当前框选")
            try:
                cmd = [sys.executable, "--region-picker"] if is_frozen() else [sys.executable, "-m", "replay_companion.region"]
                result = subprocess.run(
                    cmd,
                    cwd=ROOT, capture_output=True, timeout=120, check=True,
                )
                return json.loads(result.stdout) if result.stdout else None
            finally:
                picking.release()

        if action in ("recovery-continue", "recovery-continue-screen"):
            if sys.platform != "win32":
                raise Problem("系统环回录制需要 Windows")
            coordinator.assert_single_mode_allowed()
        if action == "recovery-continue":
            return engine.resume_browser(data["sessionId"], browser.resolve(data["tabId"]))
        if action == "recovery-continue-screen":
            return engine.resume_screen(data["sessionId"], data.get("region"))
        if action == "recovery-notes":
            if engine.settings["offlineOnly"]:
                raise Problem("请先选择模型方案，再恢复并生成笔记")
            check_destination(data)
            return engine.recovery_to_notes(data["sessionId"])
        if action == "recovery-abandon":
            return engine.abandon_recovery(data["sessionId"])

        # --------------------------------------------------------------
        # AI Note Generation, Templates, Cancel, Retry & Conflicts
        # --------------------------------------------------------------
        if action == "generate":
            cfg = check_destination(data, temporary=True)
            is_direct = data.get("directVideo") is True
            return engine.generate(
                data["course"],
                data["sessionId"],
                config=cfg,
                template_id=data.get("templateId"),
                chunk_strategy=data.get("chunkStrategy"),
                user_requirements=data.get("userRequirements"),
                expected_revision=data.get("expectedRevision"),
                force_refresh=bool(data.get("forceRefresh")),
                direct_video=is_direct,
                direct_video_confirmed=data.get("directVideoConfirmed") is True,
                direct_video_consent=data.get("directVideoConsent") if isinstance(data.get("directVideoConsent"), dict) else None,
                require_consent_binding=is_direct,
            )

        if action == "generate-start":
            cfg = check_destination(data, temporary=True)
            is_direct = data.get("directVideo") is True
            return coordinator.start_generation_task(
                data["course"],
                data["sessionId"],
                config=cfg,
                template_id=data.get("templateId"),
                chunk_strategy=data.get("chunkStrategy"),
                user_requirements=data.get("userRequirements"),
                expected_revision=data.get("expectedRevision"),
                force_refresh=bool(data.get("forceRefresh")),
                direct_video=is_direct,
                direct_video_confirmed=data.get("directVideoConfirmed") is True,
                direct_video_consent=data.get("directVideoConsent") if isinstance(data.get("directVideoConsent"), dict) else None,
                require_consent_binding=is_direct,
            )

        if action == "generate-cancel":
            return coordinator.cancel_generation_task(data.get("sessionId"))

        if action == "generate-retry-chunks":
            if engine.settings["offlineOnly"]:
                raise Problem("仅本地离线模式不能重试模型任务")
            chunk_ids = data.get("chunkIds")
            if chunk_ids is not None and (not isinstance(chunk_ids, list) or not all(isinstance(x, str) for x in chunk_ids)):
                raise Problem("分段 ID 列表格式无效")
            return engine.retry_failed_chunks(data["sessionId"], chunk_ids)

        if action == "generate-resolve-conflict":
            return engine.resolve_conflict(
                data["sessionId"],
                data.get("choice", ""),
                merged_markdown=data.get("markdown"),
            )

        if action == "templates":
            return {"templates": serialize_templates()}

        if action == "template-save":
            tid = str(data.get("id", "")).strip()
            name = str(data.get("name", "")).strip()
            instructions = str(data.get("instructions", "")).strip()
            description = str(data.get("description", "")).strip()
            sections = data.get("required_sections") or data.get("requiredSections") or []
            tags = data.get("tags") or ["custom"]
            if not isinstance(sections, list) or not isinstance(tags, list):
                raise Problem("模板栏目和标签必须是数组")
            try:
                existing = next((t for t in templates.list() if t.id == tid), None)
                if existing and not existing.builtin:
                    templates.update_custom(
                        tid, name=name, description=description, instructions=instructions,
                        required_sections=[str(s).strip() for s in sections if str(s).strip()],
                        tags=[str(t).strip() for t in tags if str(t).strip()],
                    )
                else:
                    templates.create_custom(
                        tid, name, instructions, description=description,
                        required_sections=[str(s).strip() for s in sections if str(s).strip()],
                        tags=[str(t).strip() for t in tags if str(t).strip()],
                    )
                templates.save(templates_path)
            except TemplateError as exc:
                raise Problem(str(exc)) from None
            return {"templates": serialize_templates()}

        if action == "template-delete":
            tid = str(data.get("id", "")).strip()
            try:
                templates.remove_custom(tid)
                templates.save(templates_path)
            except TemplateError as exc:
                raise Problem(str(exc)) from None
            return {"templates": serialize_templates()}

        # --------------------------------------------------------------
        # Library, Full-Text Search, Editing, Versions & Exports
        # --------------------------------------------------------------
        if action == "courses":
            return engine.courses()

        if action == "detail":
            return engine.detail(data["course"], data["sessionId"])

        if action == "library/sessions":
            if not data.get("startup") or state.get("scanFailed"):
                library.scan()
            course_filter = data.get("course") or None
            include_deleted = bool(data.get("includeDeleted"))
            items = [_sanitize_library_item(item) for item in library.list_sessions(
                include_deleted=include_deleted, course=course_filter
            )]
            return {"sessions": items}

        if action == "library/session":
            sid = data["sessionId"]
            item = _sanitize_library_item(library.get_session(sid))
            directory = engine.root / sid
            timeline = load_timeline(directory)
            source_type = item.get("source_type", "")
            transcript_raw = item.get("transcript") or []
            item["timeline"] = timeline
            item["transcriptAligned"] = enrich_transcript_with_timeline(transcript_raw, timeline, source_type)
            item["referenceText"] = library.get_reference(sid)
            item["versions"] = library.list_versions(sid)
            item["hasRetryableChunks"] = sid in engine._retry_contexts
            item["media"] = coordinator.media_registry.public_info(sid)
            metadata = read(directory / "session.json")
            for key in ("voiceWarning", "processingMode", "templateId"):
                item[key] = metadata.get(key)
            item["filterReport"] = load_filter_report(directory)
            item["stageCache"] = StageCache(directory).snapshot()
            ocr_file = directory / "ocr.json"
            if ocr_file.is_file():
                try:
                    item["ocrItems"] = read(ocr_file)
                except (OSError, ValueError):
                    item["ocrItems"] = []
            else:
                item["ocrItems"] = []
            raw_boards = []
            if directory.is_dir():
                for bp in sorted(directory.glob("board-*.jpg")):
                    m_b = re.fullmatch(r"board-([0-9]{1,12})\.jpg", bp.name)
                    if m_b:
                        raw_boards.append({
                            "name": bp.name,
                            "timestampMs": int(m_b.group(1)),
                            "url": f"/api/board/{sid}/{bp.name}",
                        })
            item["rawBoards"] = raw_boards
            chapters_data = load_chapters(directory)
            if not chapters_data.get("chapters") and (transcript_raw or item["ocrItems"] or raw_boards):
                auto_ch = generate_rule_chapters(
                    transcript=transcript_raw,
                    ocr_items=item["ocrItems"],
                    frames=raw_boards,
                    note_markdown=((item.get("note") or {}).get("report") or ""),
                    timeline=timeline,
                    source_type=source_type,
                    duration=float(item.get("duration") or 0.0),
                )
                chapters_data = {
                    "chapters": auto_ch,
                    "source": "rules" if auto_ch else "none",
                    "updatedAt": None,
                    "warnings": [],
                }
            item["chapters"] = chapters_data.get("chapters") or []
            item["chaptersMeta"] = {
                "source": chapters_data.get("source") or "none",
                "updatedAt": chapters_data.get("updatedAt"),
                "warnings": chapters_data.get("warnings") or [],
            }
            cw_data = load_session_courseware(directory)
            if cw_data:
                item["courseware"] = {
                    "fileName": cw_data.get("fileName"),
                    "format": cw_data.get("format"),
                    "pageCount": cw_data.get("pageCount"),
                    "scope": cw_data.get("scope", "matched_only"),
                    "matching": cw_data.get("matching"),
                    "asrCorrection": cw_data.get("asrCorrection"),
                    "glossaryCount": len(cw_data.get("glossary") or []),
                    "pagesPreview": [
                        {"pageNumber": p.get("pageNumber"), "title": p.get("title"), "hasNotes": bool(p.get("notes"))}
                        for p in (cw_data.get("pages") or [])[:40]
                    ],
                }
            else:
                item["courseware"] = None
            deck_file = directory / DECK_MANIFEST_NAME
            if deck_file.is_file():
                try:
                    deck_meta = read(deck_file)
                    item["slideDeckSummary"] = {
                        "keptCount": deck_meta.get("keptCount", 0),
                        "activeCount": deck_meta.get("activeCount", 0),
                        "autoCrop": bool(deck_meta.get("autoCrop", False)),
                    }
                except Exception:
                    item["slideDeckSummary"] = None
            else:
                item["slideDeckSummary"] = None
            conflict = engine.get_conflict(sid)
            if conflict:
                item["conflict"] = {
                    "expectedRevision": conflict["expectedRevision"],
                    "currentRevision": conflict["currentRevision"],
                    "currentMarkdown": conflict["currentMarkdown"],
                    "generatedMarkdown": conflict["generatedMarkdown"],
                }
            return item

        if action == "library/metadata":
            sid = data["sessionId"]
            allowed = ("course", "semester", "teacher", "week", "section", "tags", "favorite")
            changes = {k: data[k] for k in allowed if k in data}
            if not changes:
                raise Problem("请至少提供一个需要更新的元数据字段")
            if "course" in changes:
                changes["course"] = course_name(changes["course"])
                if sid in engine._active_session_ids() or (engine._active_gen and engine._active_gen["sessionId"] == sid):
                    raise Problem("该课程正在录制、解析或生成笔记，请在任务结束后改名")
            updated = library.update_metadata(sid, **changes)
            if "course" in changes:
                coordinator.sync_course_name(sid, updated["course"])
            return _sanitize_library_item(updated)

        if action == "library/search":
            query = str(data.get("query") or "")
            hits = library.search(
                query,
                course=data.get("course") or None,
                start=data.get("start") or None,
                end=data.get("end") or None,
                tags=data.get("tags") or None,
                session_id=data.get("sessionId") or None,
                fields=data.get("fields") or None,
                limit=int(data.get("limit") or 50),
                include_deleted=bool(data.get("includeDeleted")),
            )
            return {"hits": hits, "total": len(hits)}

        if action == "library/note-save":
            sid = data["sessionId"]
            markdown = data.get("markdown")
            expected_rev = data.get("expectedRevision")
            if not isinstance(markdown, str):
                raise Problem("笔记内容必须是字符串")
            if not isinstance(expected_rev, str) or not expected_rev:
                raise Problem("缺少笔记版本校验码（expectedRevision）")
            saved = library.save_note(sid, markdown, expected_revision=expected_rev)
            return saved

        if action == "library/reference-save":
            sid = data["sessionId"]
            text = data.get("text", "")
            return library.save_reference(sid, text)

        if action == "library/versions":
            sid = data["sessionId"]
            return {"versions": library.list_versions(sid)}

        if action == "library/version":
            sid = data["sessionId"]
            ver = int(data["version"])
            return library.get_version(sid, ver)

        if action == "library/version-restore":
            sid = data["sessionId"]
            ver = int(data["version"])
            expected_rev = data.get("expectedRevision")
            if not isinstance(expected_rev, str) or not expected_rev:
                raise Problem("缺少当前版本校验码（expectedRevision）")
            return library.restore_version(sid, ver, expected_revision=expected_rev)

        if action == "library/delete":
            sid = data["sessionId"]
            if sid in engine._active_session_ids() or (engine._active_gen and engine._active_gen["sessionId"] == sid):
                raise Problem("正在录制或生成笔记的课程不能删除")
            return _sanitize_library_item(library.soft_delete(sid))

        if action == "library/trash":
            items = [_sanitize_library_item(item) for item in library.list_trash()]
            return {"sessions": items}

        if action == "library/trash-restore":
            return _sanitize_library_item(library.restore_session(data["sessionId"]))

        if action == "library/trash-purge":
            sid = data["sessionId"]
            if sid in engine._active_session_ids():
                raise Problem("活动录制中的课程不能彻底删除")
            if data.get("confirmed") is not True:
                raise Problem("永久删除需要明确二次确认（confirmed=true）")
            library.purge_session(sid, confirmed=True)
            return {"purged": True, "sessionId": sid}

        if action == "library/scan":
            return library.scan()

        if action == "library/rebuild":
            return library.rebuild_index()

        if action == "library/export":
            fmt = str(data.get("format", "")).strip().lower()
            exports_dir = home / "exports"
            exports_dir.mkdir(parents=True, exist_ok=True)
            time_axis = str(data.get("timeAxis") or "auto").strip().lower()
            if fmt == "markdown_session":
                zip_bundle = data.get("zip", True) is not False
                if not zip_bundle and data.get("singleFile") is True:
                    out = export_markdown_file(
                        library, data["sessionId"], exports_dir,
                        include_front_matter=data.get("includeFrontMatter", True) is not False,
                    )
                    return {
                        "format": fmt,
                        "fileName": out.name,
                        "downloadUrl": register_download(out, "text/markdown"),
                        "isDirectory": False,
                    }
                out = export_markdown_session(
                    library, data["sessionId"], exports_dir,
                    include_front_matter=data.get("includeFrontMatter", True) is not False,
                    zip_bundle=zip_bundle,
                )
                download_url = register_download(out, "application/zip") if zip_bundle else None
                return {"format": fmt, "fileName": out.name, "downloadUrl": download_url, "isDirectory": not zip_bundle}
            if fmt == "markdown_course":
                zip_bundle = data.get("zip", True) is not False
                out = export_markdown_course(
                    library, data["course"], exports_dir,
                    include_front_matter=data.get("includeFrontMatter", True) is not False,
                    zip_bundle=zip_bundle,
                )
                download_url = register_download(out, "application/zip") if zip_bundle else None
                return {"format": fmt, "fileName": out.name, "downloadUrl": download_url, "isDirectory": not zip_bundle}
            if fmt == "srt":
                out, meta = export_srt(library, data["sessionId"], exports_dir, time_axis=time_axis)
                return {
                    "format": fmt,
                    "fileName": out.name,
                    "downloadUrl": register_download(out, "application/x-subrip"),
                    "meta": meta,
                }
            if fmt == "vtt":
                out, meta = export_vtt(library, data["sessionId"], exports_dir, time_axis=time_axis)
                return {
                    "format": fmt,
                    "fileName": out.name,
                    "downloadUrl": register_download(out, "text/vtt"),
                    "meta": meta,
                }
            if fmt == "transcript_txt":
                out, meta = export_transcript_txt(library, data["sessionId"], exports_dir, time_axis=time_axis)
                return {
                    "format": fmt,
                    "fileName": out.name,
                    "downloadUrl": register_download(out, "text/plain"),
                    "meta": meta,
                }
            if fmt == "transcript_md":
                out, meta = export_transcript_markdown(library, data["sessionId"], exports_dir, time_axis=time_axis)
                return {
                    "format": fmt,
                    "fileName": out.name,
                    "downloadUrl": register_download(out, "text/markdown"),
                    "meta": meta,
                }
            if fmt == "docx":
                out = export_docx(library, data["sessionId"], exports_dir)
                mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                return {"format": fmt, "fileName": out.name, "downloadUrl": register_download(out, mime)}
            if fmt == "pdf":
                out = export_pdf(library, data["sessionId"], exports_dir)
                return {"format": fmt, "fileName": out.name, "downloadUrl": register_download(out, "application/pdf")}
            if fmt == "slides_pdf":
                out, meta = export_slide_deck_pdf(
                    library,
                    data["sessionId"],
                    exports_dir,
                    include_notes=bool(data.get("includeNotes", False)),
                    auto_crop=(bool(data["autoCrop"]) if "autoCrop" in data and data["autoCrop"] is not None else None),
                    max_long_edge=int(data.get("maxLongEdge") or 1600),
                    jpeg_quality=int(data.get("jpegQuality") or 85),
                )
                return {
                    "format": fmt,
                    "fileName": out.name,
                    "downloadUrl": register_download(out, "application/pdf"),
                    "meta": meta,
                }
            raise Problem("不支持的导出格式（支持 markdown_session / markdown_course / srt / vtt / transcript_txt / transcript_md / docx / pdf / slides_pdf）")

        if action == "session/slide-deck":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            if not (directory / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            deck = extract_slide_deck(
                directory,
                auto_crop=bool(data.get("autoCrop", False)),
                rebuild=bool(data.get("rebuild", False)),
                max_long_edge=int(data.get("maxLongEdge") or 1600),
                jpeg_quality=int(data.get("jpegQuality") or 85),
            )
            enriched_slides = [
                {**s, "previewUrl": f"/api/slide-preview/{sid}/{s['id']}"}
                for s in (deck.get("slides") or [])
            ]
            return {**deck, "slides": enriched_slides}

        if action == "session/slide-deck-update":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            if not (directory / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            deck = update_slide_deck_selection(
                directory,
                removed_ids=data.get("removedIds") if isinstance(data.get("removedIds"), list) else None,
                restore_all=bool(data.get("restoreAll", False)),
            )
            enriched_slides = [
                {**s, "previewUrl": f"/api/slide-preview/{sid}/{s['id']}"}
                for s in (deck.get("slides") or [])
            ]
            return {**deck, "slides": enriched_slides}

        if action == "session/courseware-info":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            if not (directory / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            cw = load_session_courseware(directory)
            corr_file = directory / CORRECTED_TRANSCRIPT_NAME
            corr = read(corr_file) if corr_file.is_file() else None
            return {"courseware": cw, "correctedTranscript": corr}

        if action == "session/courseware-attach":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            if not (directory / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            fp = str(data.get("filePath") or "").strip()
            if not fp:
                raise Problem("请提供参考课件文件路径")
            cw = attach_courseware_to_session(
                directory,
                fp,
                original_name=str(data.get("fileName") or "").strip() or None,
                scope=str(data.get("scope") or "matched_only"),
                copy_source=True,
            )
            try:
                library.scan()
            except Exception:
                pass
            return {"attached": True, "sessionId": sid, "courseware": cw}

        if action == "session/courseware-remove":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            if not (directory / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            removed = remove_session_courseware(directory)
            return {"removed": removed, "sessionId": sid}

        if action == "library/review-estimate":
            sids = data.get("sessionIds")
            if not isinstance(sids, list):
                raise Problem("请提供要合并的课次 ID 列表（sessionIds）")
            return estimate_course_review(
                library,
                engine.root,
                sids,
                model=str(engine.settings.get("model") or ""),
                prices=engine.settings.get("notePrices"),
                user_requirements=str(data.get("userRequirements") or ""),
                force_refresh=bool(data.get("forceRefresh", False)),
            )

        if action == "library/review-generate":
            sids = data.get("sessionIds")
            if not isinstance(sids, list):
                raise Problem("请提供要合并的课次 ID 列表（sessionIds）")
            offline_only = bool(data.get("offlineOnly", False))
            cfg = dict(engine.settings)
            if not offline_only and not engine.has_ai_credentials(cfg):
                offline_only = True
            if offline_only:
                return generate_course_review(
                    library,
                    engine.root,
                    sids,
                    offline_only=True,
                    user_requirements=str(data.get("userRequirements") or ""),
                    force_refresh=bool(data.get("forceRefresh", False)),
                    update_existing_review_id=data.get("updateExistingReviewId"),
                )
            check_destination(data)
            api_key = key_resolver_fn(cfg)
            ai = create_provider({**cfg, "apiKey": api_key})
            with ai.client:
                adapter = UsageCompletionAdapter(ai)
                return generate_course_review(
                    library,
                    engine.root,
                    sids,
                    client=adapter,
                    model=str(cfg.get("model") or ""),
                    prices=cfg.get("notePrices"),
                    user_requirements=str(data.get("userRequirements") or ""),
                    offline_only=False,
                    force_refresh=bool(data.get("forceRefresh", False)),
                    update_existing_review_id=data.get("updateExistingReviewId"),
                )

        # --------------------------------------------------------------
        # Local Models, Storage & Environment Diagnostics
        # --------------------------------------------------------------
        if action == "models-local":
            return coordinator.model_status(verify_hash=bool(data.get("verify")))

        if action == "model-download-start":
            return coordinator.start_model_download(replace_existing=bool(data.get("replaceExisting")))

        if action == "model-download-pause":
            return coordinator.pause_model_download()

        if action == "model-download-resume":
            return coordinator.resume_model_download()

        if action == "model-download-cancel":
            return coordinator.cancel_model_download()

        if action == "model-import":
            return coordinator.import_offline_model(
                str(data.get("name") or ""),
                str(data.get("sourcePath") or ""),
                replace_existing=bool(data.get("replaceExisting")),
            )

        # --------------------------------------------------------------
        # Offline Fast Parsing, Multi-Cam, Local Player & Storage Mgmt
        # --------------------------------------------------------------
        if action == "offline-tracks":
            tab_id = str(data.get("tabId") or "").strip()
            if not tab_id:
                raise Problem("请先选择云课堂课程标签页")
            try:
                tab_id, found = resolve_cloud_tracks(browser, tab_id)
            except Problem as exc:
                rec = recommend_modes(
                    coordinator.speed_history,
                    supports_offline=False,
                    offline_reason=str(exc),
                )
                return {
                    "supported": False,
                    "reason": str(exc),
                    "tracks": [],
                    "multicam": {"tracks": [], "recommendedAudio": None, "recommendedSlide": None, "notes": [str(exc)]},
                    "recommendation": rec,
                }
            if not found:
                reason = CAMPUS_HINT + "当前课程页未检测到已验证的授权 MP4 媒体流（可能是受保护流、非 MP4 或播放器尚未加载），请使用「实时后台挂课」"
                rec = recommend_modes(
                    coordinator.speed_history,
                    supports_offline=False,
                    offline_reason=reason,
                )
                return {
                    "supported": False,
                    "reason": reason,
                    "tracks": [],
                    "multicam": {"tracks": [], "recommendedAudio": None, "recommendedSlide": None, "notes": [reason]},
                    "recommendation": rec,
                }
            mc = analyze_cloud_tracks(found)
            primary = next((t for t in found if t.primary), found[0])
            rec = recommend_modes(
                coordinator.speed_history,
                duration=primary.duration,
                has_audio=True,
                has_video=True,
                supports_offline=True,
            )
            return {
                "supported": True,
                "tabId": tab_id,
                "reason": "",
                "tracks": mc["tracks"],
                "multicam": mc,
                "recommendation": rec,
            }

        if action == "schedule-match":
            rules = engine.settings.get("weeklySchedule") or []
            return match_schedule_entry(
                rules,
                text=str(data.get("text") or ""),
                weekday=data.get("weekday"),
                section=str(data.get("section") or ""),
                time_hhmm=str(data.get("time") or ""),
                timestamp_ms=data.get("timestampMs"),
            )

        if action == "offline-probe-local":
            raw_paths = data.get("paths") or ([] if not data.get("path") else [data.get("path")])
            if not isinstance(raw_paths, list) or not raw_paths or len(raw_paths) > 20:
                raise Problem("请提供 1 到 20 个本地音视频文件路径")
            resolved_paths = []
            probed_infos = []
            for rp in raw_paths:
                p = Path(str(rp).strip()).expanduser()
                if not p.is_file() or p.is_symlink():
                    raise Problem(f"无效的本地音视频文件：{p.name}")
                resolved = p.resolve()
                probed_infos.append(probe_media(resolved))
                resolved_paths.append(resolved)
            mc = analyze_local_cameras(resolved_paths)
            primary_track = mc["tracks"][0]
            fp = compute_media_fingerprint(resolved_paths[0])
            dups = coordinator.fingerprints.find(fp, engine.root)
            total_size = sum(p.stat().st_size for p in resolved_paths)
            any_video = any(info.get("hasVideo") for info in probed_infos)
            any_audio = any(info.get("hasAudio") for info in probed_infos)
            rec = recommend_modes(
                coordinator.speed_history,
                duration=primary_track["duration"],
                size_bytes=total_size,
                has_audio=any_audio,
                has_video=any_video,
                supports_offline=True,
            )
            est = engine.storage.estimate_task_bytes(
                mode=str(data.get("mode") or "fast_text"),
                duration=primary_track["duration"],
                file_size=total_size,
                keep_video=False,
            )
            per_file_info = []
            for p_resolved, p_info in zip(resolved_paths, probed_infos):
                per_file_info.append({
                    "fileName": p_resolved.name,
                    "sizeBytes": p_resolved.stat().st_size,
                    "fingerprint": compute_media_fingerprint(p_resolved),
                    "containerFormat": p_info.get("containerFormat") or "",
                    "hasVideo": bool(p_info.get("hasVideo")),
                    "hasAudio": bool(p_info.get("hasAudio")),
                    "duration": float(p_info.get("duration") or 0.0),
                })
            return {
                "multicam": mc,
                "media": probed_infos,
                "files": per_file_info,
                "mediaType": "video" if any_video else "audio",
                "fingerprint": fp,
                "duplicates": dups,
                "recommendation": rec,
                "capacityEstimate": est,
            }

        if action == "recommend-mode":
            return recommend_modes(
                coordinator.speed_history,
                duration=float(data.get("duration") or 0.0),
                size_bytes=int(data.get("sizeBytes") or 0),
                has_audio=data.get("hasAudio", True) is not False,
                has_video=data.get("hasVideo", True) is not False,
                supports_offline=data.get("supportsOffline", True) is not False,
                offline_reason=str(data.get("offlineReason") or ""),
                confirmed_playback_speed=(
                    float(data["confirmedSpeed"]) if data.get("confirmedSpeed") else None
                ),
            )

        if action == "offline-enqueue":
            mode = str(data.get("mode") or "fast_text")
            will_call_ai = mode in ("fast_text", "full_multimedia") and data.get("skipNote") is not True
            is_direct = data.get("directVideo") is True
            if is_direct or (will_call_ai and data.get("baseURL")):
                check_destination(data)
            payload = {**data, "requireConsentBinding": True} if is_direct else data
            return coordinator.enqueue_offline_task(payload)

        if action == "offline-batch":
            items = data.get("items")
            if not isinstance(items, list) or not items or len(items) > 20:
                raise Problem("批量任务列表无效（1 到 20 项）")
            created = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                mode = str(item.get("mode") or "fast_text")
                is_direct = item.get("directVideo") is True
                if is_direct or (mode in ("fast_text", "full_multimedia") and item.get("skipNote") is not True and item.get("baseURL")):
                    check_destination(item)
                payload = {**item, "requireConsentBinding": True} if is_direct else item
                created.append(coordinator.enqueue_offline_task(payload))
            return {"tasks": created, "count": len(created)}

        if action == "offline-task-pause":
            return coordinator.pause_offline_task(str(data.get("taskId") or ""))

        if action == "offline-task-resume":
            return coordinator.resume_offline_task(str(data.get("taskId") or ""))

        if action == "offline-task-cancel":
            return coordinator.cancel_offline_task(str(data.get("taskId") or ""))

        if action == "offline-task-retry":
            tid = str(data.get("taskId") or "")
            if coordinator.is_offline_task_direct_video(tid) or data.get("directVideo") is True:
                if data.get("baseURL") or data.get("directVideoConfirmed") is True:
                    check_destination(data)
                return coordinator.retry_offline_task(
                    tid,
                    direct_video_confirmed=data.get("directVideoConfirmed") is True,
                    direct_video_consent=data.get("directVideoConsent") if isinstance(data.get("directVideoConsent"), dict) else None,
                )
            return coordinator.retry_offline_task(tid)

        if action == "offline-task-delete":
            return coordinator.delete_offline_task(str(data.get("taskId") or ""))

        if action == "offline-task-clear-completed":
            return coordinator.clear_completed_offline_tasks()

        if action == "offline-reprocess":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            s_path = engine.root / sid / "session.json"
            if not s_path.is_file():
                raise Problem("未找到目标课程")
            old_meta = read(s_path)
            payload = {
                **data,
                "sessionId": sid,
                "course": data.get("course") or old_meta.get("course") or "离线课程",
                "preset": data.get("preset") or old_meta.get("preset") or "general",
                "sourceKind": "reprocess",
            }
            mode = str(payload.get("mode") or old_meta.get("processingMode") or "fast_text")
            payload["mode"] = mode
            is_direct = payload.get("directVideo") is True
            if is_direct or (mode in ("fast_text", "full_multimedia") and payload.get("skipNote") is not True and payload.get("baseURL")):
                check_destination(payload)
            if is_direct:
                payload["requireConsentBinding"] = True
            return coordinator.enqueue_offline_task(payload)

        if action == "resource-policy":
            if any(k in data for k in ("policyId", "netConcurrency", "cpuConcurrency", "aiConcurrency")):
                res = coordinator.set_resource_policy(
                    data.get("policyId"),
                    net_concurrency=data.get("netConcurrency"),
                    cpu_concurrency=data.get("cpuConcurrency"),
                    ai_concurrency=data.get("aiConcurrency"),
                )
                if data.get("policyId") in ("eco", "balanced", "performance"):
                    with prefs_lock:
                        preferences["resourcePolicy"] = data["policyId"]
                        save(preferences_path, preferences)
                return res
            return coordinator.get_resource_policy()

        if action == "session/media-link":
            sid = str(data.get("sessionId") or "")
            file_path = str(data.get("filePath") or "").strip()
            if not file_path:
                raise Problem("请输入本地音视频文件完整路径")
            if not (engine.root / sid / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            return coordinator.media_registry.relink(sid, file_path)

        if action == "session/chapters-save":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            s_path = directory / "session.json"
            if not s_path.is_file():
                raise Problem("未找到对应课程会话")
            meta = read(s_path)
            duration = float(meta.get("duration") or 0.0)
            validated = validate_manual_chapters(data.get("chapters"), duration=duration)
            saved = save_chapters(directory, validated, source="manual", duration=duration)
            return saved

        if action == "session/chapters-auto":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            directory = engine.root / sid
            if not (directory / "session.json").is_file():
                raise Problem("未找到对应课程会话")
            sess = library.get_session(sid)
            timeline = load_timeline(directory)
            ocr_file = directory / "ocr.json"
            ocr_items = read(ocr_file) if ocr_file.is_file() else []
            raw_boards = [
                {"timestampMs": int(bp.stem.split("-")[1]), "name": bp.name}
                for bp in sorted(directory.glob("board-*.jpg"))
                if len(bp.stem.split("-")) >= 2 and bp.stem.split("-")[1].isdigit()
            ]
            duration = float(sess.get("duration") or 0.0)
            chapters = generate_rule_chapters(
                transcript=sess.get("transcript") or [],
                ocr_items=ocr_items if isinstance(ocr_items, list) else [],
                frames=raw_boards,
                note_markdown=((sess.get("note") or {}).get("report") or ""),
                timeline=timeline,
                source_type=str(sess.get("source_type") or ""),
                duration=duration,
            )
            return save_chapters(directory, chapters, source="rules", duration=duration)

        if action == "session/media-position":
            return coordinator.media_registry.save_position(
                str(data.get("sessionId") or ""),
                float(data.get("positionSec") or 0.0),
            )

        if action == "session/media-delete-downloaded":
            if coordinator.is_busy_for_cleanup():
                raise Problem("任务运行期间不能删除视频文件")
            return coordinator.media_registry.delete_downloaded_video(
                str(data.get("sessionId") or ""),
                confirmed=data.get("confirmed") is True,
            )

        if action == "session/filter-report":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            return {"filterReport": load_filter_report(engine.root / sid)}

        if action == "session/filter-restore":
            sid = str(data.get("sessionId") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", sid):
                raise Problem("课程会话 ID 无效")
            res = restore_filtered_segment(
                engine.root / sid,
                data.get("segmentId"),
                restore_all=bool(data.get("restoreAll")),
            )
            try:
                library.scan()
            except Exception:
                pass
            return res

        if action == "storage-detail":
            return engine.storage.detailed_snapshot(coordinator.media_registry)

        if action == "storage-estimate":
            return engine.storage.estimate_task_bytes(
                mode=str(data.get("mode") or "fast_text"),
                duration=float(data.get("duration") or 0.0),
                file_size=int(data.get("fileSize") or 0),
                keep_video=data.get("keepVideo", True) is not False,
            )

        if action == "storage-clean-all":
            if coordinator.is_busy_for_cleanup():
                raise Problem("任务运行期间不能清理缓存")
            return engine.storage.clean_all_caches(active_session_ids=coordinator.active_session_ids())

        if action == "storage-clean-temp":
            if coordinator.is_busy_for_cleanup():
                raise Problem("任务运行期间不能清理临时文件")
            return engine.storage.clean_temp_files(active_session_ids=coordinator.active_session_ids())

        if action == "storage-clean-cache":
            if coordinator.is_busy_for_cleanup():
                raise Problem("任务运行期间不能清理缓存")
            sid = data.get("sessionId") or None
            if sid is not None and not re.fullmatch(r"[a-f0-9]{32}", str(sid)):
                raise Problem("课程会话 ID 无效")
            return engine.storage.clean_regenerable_cache(
                sid,
                clean_audio=data.get("cleanAudio", True) is not False,
                clean_slides=bool(data.get("cleanSlides", False)),
                active_session_ids=coordinator.active_session_ids(),
            )

        if action == "storage-set-dir":
            if coordinator.is_busy_for_cleanup():
                raise Problem("任务运行期间不能更改保存目录")
            new_dir = str(data.get("videosDir") or "").strip()
            if not new_dir:
                target = engine.storage.set_videos_root(home / "videos")
            else:
                try:
                    target = engine.storage.set_videos_root(new_dir)
                except (OSError, ValueError) as exc:
                    raise Problem(f"无法使用该保存目录：{exc}") from None
            coordinator.media_registry.videos_dir = target
            with prefs_lock:
                preferences["videosDir"] = str(target)
                save(preferences_path, preferences)
            return engine.storage.detailed_snapshot(coordinator.media_registry)

        if action == "storage-preview":
            return engine.storage.preview_cleanup()

        if action == "storage-clear":
            if coordinator.is_busy_for_cleanup():
                raise Problem("录制、笔记生成或模型下载期间不能清理缓存")
            try:
                return engine.storage.clear_preview(data.get("token"))
            except ValueError as exc:
                raise Problem(str(exc)) from None

        if action == "diagnostics":
            doctor = EnvironmentDoctor(
                project_root=ROOT,
                data_dir=home,
                cache_dir=home / "models",
                model_files=sensevoice_model_files(home / "models/sensevoice"),
                app_version=APP_VERSION,
                include_hardware=True,
            )
            report = doctor.run()
            # Scrub local paths from UI display payload as well
            from .security.logging import sanitize_data
            return sanitize_data(report)

        if action == "diagnostics-export":
            doctor = EnvironmentDoctor(
                project_root=ROOT,
                data_dir=home,
                cache_dir=home / "models",
                model_files=sensevoice_model_files(home / "models/sensevoice"),
                app_version=APP_VERSION,
                include_hardware=True,
            )
            env_report = doctor.run()
            diag_dir = home / "diagnostics"
            diag_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dest = diag_dir / f"lecture-desk-diagnostics-{stamp}.zip"
            try:
                archive = DiagnosticReportExporter().export(
                    dest,
                    app_version=APP_VERSION,
                    environment=env_report,
                    dependencies=_installed_dependencies(),
                    diagnostics={"overall": env_report["overall"], "findings": env_report["findings"]},
                    log_dir=log_dir,
                )
            except ReportExportError as exc:
                raise Problem(str(exc)) from None
            return {
                "fileName": archive.name,
                "sizeBytes": archive.stat().st_size,
                "downloadUrl": register_download(archive, "application/zip"),
            }

        # --------------------------------------------------------------
        # Terminal Teaching Evaluation (WeChat Mini Program Integration)
        # --------------------------------------------------------------
        if action == "eval-state":
            return eval_manager.public_state()

        if action == "eval-capture-start":
            return eval_manager.start_wechat_capture()

        if action == "eval-capture-stop":
            return eval_manager.stop_wechat_capture()

        if action == "eval-preview":
            return eval_manager.load_from_capture_file()

        if action == "eval-tasks":
            token, user_id, _ = eval_manager.resolve_credentials(
                data.get("token", ""), data.get("userId", ""), ""
            )
            res = fetch_pending_tasks(token, user_id)
            with eval_manager.lock:
                eval_manager.activity_id = res.get("activityId", "")
                eval_manager.tasks = res.get("tasks", [])
                eval_manager.source = res.get("source", "live")
            return eval_manager.public_state()

        if action == "eval-submit":
            token, user_id, user_name = eval_manager.resolve_credentials(
                data.get("token", ""), data.get("userId", ""), data.get("userName", "")
            )
            activity_id = str(data.get("activityId") or eval_manager.activity_id or "").strip()
            return submit_evaluations(
                token,
                user_id,
                user_name,
                activity_id,
                data.get("taskIds", []),
                comment=data.get("comment", ""),
                prefer_mid_score=data.get("midScore") is True,
            )

        if action == "eval-inclass-tasks":
            token, profile = eval_manager.resolve_profile()
            res = fetch_inclass_evaluations(token, profile["userId"])
            with eval_manager.lock:
                eval_manager.inclass_open = res["open"]
                eval_manager.inclass_total = res["total"]
            return eval_manager.public_state()

        if action == "eval-inclass-submit":
            token, profile = eval_manager.resolve_profile()
            selected_ids = set(str(x) for x in (data.get("eventIds") or []))
            with eval_manager.lock:
                events = [ev for ev in eval_manager.inclass_open if ev.get("id") in selected_ids]
            return submit_inclass_evaluations(
                token,
                profile,
                events,
                stars=int(data.get("stars") or 5),
                comment=data.get("comment", ""),
                select_good_tags=data.get("selectGoodTags", True) is not False,
            )

        if action == "eval-inclass-code":
            token, profile = eval_manager.resolve_profile()
            return submit_inclass_by_dynamic_code(
                token,
                profile,
                str(data.get("dynamicCode") or ""),
                stars=int(data.get("stars") or 5),
                comment=data.get("comment", ""),
                select_good_tags=data.get("selectGoodTags", True) is not False,
            )

        if action == "eval-inclass-auto-start":
            return eval_manager.start_inclass_auto(
                interval_sec=int(data.get("intervalSec") or 60),
                stars=int(data.get("stars") or 5),
                comment=data.get("comment", ""),
                select_good_tags=data.get("selectGoodTags", True) is not False,
            )

        if action == "eval-inclass-auto-stop":
            return eval_manager.stop_inclass_auto()

        if action == "wx-courses":
            token, profile = eval_manager.resolve_profile()
            return fetch_wx_terms_and_courses(
                token,
                profile["userId"],
                open_id=profile.get("openId", ""),
                school_year=str(data.get("schoolYear") or ""),
                term=str(data.get("term") or ""),
            )

        if action == "wx-videos":
            token, profile = eval_manager.resolve_profile()
            weeks = data.get("weeks") if isinstance(data.get("weeks"), list) else []
            videos = fetch_wx_course_videos(
                token,
                profile["userId"],
                str(data.get("classId") or ""),
                str(data.get("schoolYear") or ""),
                str(data.get("term") or ""),
                weeks=[str(w) for w in weeks],
            )
            return {"videos": videos}

        if action == "wx-video-tracks":
            token, profile = eval_manager.resolve_profile()
            return fetch_wx_video_detail(
                token,
                profile["userId"],
                str(data.get("videoId") or ""),
            )

        if action == "wx-videos-enqueue":
            items = data.get("videos")
            if not isinstance(items, list) or not items or len(items) > 20:
                raise Problem("请选择 1 到 20 节课程回放视频")
            mode = str(data.get("mode") or "fast_text")
            will_call_ai = mode in ("fast_text", "full_multimedia") and data.get("skipNote") is not True
            if will_call_ai and data.get("baseURL"):
                check_destination(data)
            token, profile = eval_manager.resolve_profile()
            camera_mode = str(data.get("cameraMode") or "auto")
            custom_name = str(data.get("course") or "").strip()
            common_opts = {
                k: v for k, v in data.items()
                if k not in {"videos", "cameraMode", "course", "tabId"}
            }
            created = []
            for entry in items:
                vid = str(entry.get("videoId") or entry.get("id") or "") if isinstance(entry, dict) else str(entry or "")
                detail = fetch_wx_video_detail(token, profile["userId"], vid)
                audio_key, slide_key = pick_wx_tracks(detail["tracks"], camera_mode)
                week_tag = f"第{detail['week']}周 " if detail.get("week") else ""
                lesson_title = f"{detail['courseName']} · {week_tag}{detail['videoInfoName']}".strip(" ·")
                if len(items) == 1 and custom_name:
                    course_title = custom_name
                else:
                    course_title = lesson_title
                created.append(coordinator.enqueue_offline_task({
                    **common_opts,
                    "course": course_name(course_title[:90] or "云课堂回放"),
                    "sourceKind": "cloud",
                    "directCloudTracks": detail["tracks"],
                    "audioTrackKey": audio_key,
                    "slideTrackKey": slide_key,
                }))
            return {"tasks": created, "count": len(created)}

        raise Problem("未知操作")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, mime="application/json", extra_headers=None):
            if mime == "application/json":
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            content_type = mime if mime.startswith(("font/", "application/zip", "application/pdf", "application/vnd.")) else mime + "; charset=utf-8"
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, max-age=31536000, immutable" if mime == "font/woff2" else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self'; "
                "style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src data: 'self'; media-src 'self'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            )
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _serve_registered_media(self, sid: str, *, head_only: bool = False):
            resolved = coordinator.media_registry.resolve_media(sid)
            if resolved is None:
                return self.reply(404, {"error": "本地音视频未关联或已被移动/删除"})
            path, media_mime, _ = resolved
            try:
                total = path.stat().st_size
            except OSError:
                return self.reply(404, {"error": "无法访问已登记的音视频文件"})
            range_hdr = self.headers.get("Range")
            start, end = 0, total - 1
            status = 200
            if range_hdr:
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_hdr.strip())
                if not m or (not m.group(1) and not m.group(2)):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else total - 1
                else:
                    suffix_len = int(m.group(2))
                    start = max(0, total - suffix_len)
                    end = total - 1
                if start >= total or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, total - 1)
                status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", media_mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.end_headers()
            if head_only or length == 0:
                return
            try:
                with path.open("rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(256 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

        def do_HEAD(self):
            if self.headers.get("Host") != host:
                return self.reply(404, {})
            if self.path.startswith("/api/media/"):
                sid = self.path.removeprefix("/api/media/").split("?", 1)[0]
                return self._serve_registered_media(sid, head_only=True)
            self.send_response(404)
            self.end_headers()

        def do_GET(self):
            if self.headers.get("Host") != host:
                return self.reply(404, {})
            if self.path.startswith("/api/media/"):
                sid = self.path.removeprefix("/api/media/").split("?", 1)[0]
                return self._serve_registered_media(sid, head_only=False)
            if self.path.startswith("/api/slide-preview/"):
                rest = self.path.removeprefix("/api/slide-preview/").split("?", 1)[0]
                parts = rest.split("/")
                if len(parts) != 2 or not re.fullmatch(r"[a-f0-9]{32}", parts[0]) or not re.fullmatch(r"slide-[0-9]{1,6}-[0-9]{1,16}", parts[1]):
                    return self.reply(404, {"error": "无效的课件预览路径"})
                base = (engine.root / parts[0]).resolve()
                if not base.is_dir():
                    return self.reply(404, {"error": "课程不存在"})
                try:
                    jpeg = render_slide_preview_jpeg(base, parts[1])
                    return self.reply(200, jpeg, "image/jpeg")
                except ExportError as exc:
                    return self.reply(404, {"error": str(exc)})
            if self.path.startswith("/api/board/"):
                rest = self.path.removeprefix("/api/board/").split("?", 1)[0]
                parts = rest.split("/")
                if len(parts) != 2 or not re.fullmatch(r"[a-f0-9]{32}", parts[0]) or not re.fullmatch(r"board-[0-9]{1,12}\.jpg", parts[1]):
                    return self.reply(404, {"error": "无效的板书图片路径"})
                base = (engine.root / parts[0]).resolve()
                target = (base / parts[1])
                try:
                    if target.is_symlink():
                        return self.reply(404, {"error": "图片不可用"})
                    resolved = target.resolve(strict=True)
                    if not resolved.is_relative_to(base) or not resolved.is_file():
                        return self.reply(404, {"error": "图片不存在"})
                    return self.reply(200, resolved.read_bytes(), "image/jpeg")
                except OSError:
                    return self.reply(404, {"error": "无法读取图片"})
            if self.path.startswith("/api/export-download/"):
                token = self.path.removeprefix("/api/export-download/")
                with export_lock:
                    entry = export_tokens.get(token)
                if not entry:
                    return self.reply(404, {"error": "下载链接已失效，请重新导出"})
                file_path, mime, _ = entry
                allowed_roots = ((home / "exports").resolve(), (home / "diagnostics").resolve())
                try:
                    resolved = file_path.resolve(strict=True)
                    if not resolved.is_file() or not any(resolved.is_relative_to(r) for r in allowed_roots):
                        return self.reply(404, {"error": "导出文件不可用"})
                    payload = resolved.read_bytes()
                except OSError:
                    return self.reply(404, {"error": "无法读取导出文件"})
                encoded_name = quote(resolved.name, safe="")
                ascii_fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", resolved.name).strip("._") or ("export" + resolved.suffix)
                if not ascii_fallback.endswith(resolved.suffix):
                    ascii_fallback += resolved.suffix
                return self.reply(
                    200,
                    payload,
                    mime,
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded_name}'
                    },
                )
            if self.path not in static:
                return self.reply(404, {})
            mime, content = static[self.path]
            if mime == "font/woff2":
                content = content.read_bytes()
            self.reply(200, content, mime)

        def do_POST(self):
            raw_rfile = self.rfile
            try:
                header_size = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                header_size = 0
            if (self.headers.get("Host") != host or self.headers.get("Origin") != "http://" + host
                    or self.headers.get("X-Lecture") != "1" or not self.path.startswith("/api/")):
                # Drain small unread request bodies before 403 so Windows TCP does not RST the client.
                if 0 < header_size <= 65536:
                    try:
                        raw_rfile.read(header_size)
                    except OSError:
                        pass
                return self.reply(403, {"error": "请从本机控制台操作"})
            bytes_read = 0

            class _CountingReader:
                def read(self, n: int = -1) -> bytes:
                    nonlocal bytes_read
                    data = raw_rfile.read(n)
                    if data:
                        bytes_read += len(data)
                    return data

            counted_rfile = _CountingReader()
            size = 0

            def _drain_small_unread() -> None:
                remaining = size - bytes_read
                if 0 < remaining <= 4 * 1024 * 1024:
                    try:
                        while remaining > 0:
                            chunk = raw_rfile.read(min(65536, remaining))
                            if not chunk:
                                break
                            remaining -= len(chunk)
                    except OSError:
                        pass

            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path == "/api/courseware-upload":
                    if not 0 < size <= COURSEWARE_MAX_BYTES:
                        raise Problem("参考课件文件不能为空且需不超过 64 MiB")
                    self.connection.settimeout(60)
                    meta = json.loads(unquote(self.headers.get("X-Courseware", "{}")))
                    if not isinstance(meta, dict):
                        raise Problem("课件上传参数格式错误")
                    raw_fname = str(meta.get("fileName") or "").strip()
                    ext = Path(raw_fname).suffix.lower() if raw_fname else ""
                    if ext not in SUPPORTED_COURSEWARE_EXTENSIONS:
                        raise Problem("参考课件暂支持 PDF、PPTX、TXT、Markdown（.md）格式")
                    staging_dir = home / "courseware_staging"
                    staging_dir.mkdir(parents=True, exist_ok=True)
                    import uuid as _uuid
                    dest = staging_dir / f"cw-{_uuid.uuid4().hex[:16]}{ext}"
                    part = dest.with_suffix(dest.suffix + ".part")
                    try:
                        written = 0
                        with part.open("xb") as out:
                            while written < size:
                                chunk = counted_rfile.read(min(1024 * 1024, size - written))
                                if not chunk:
                                    raise Problem("课件上传中断")
                                out.write(chunk)
                                written += len(chunk)
                        part.rename(dest)
                    finally:
                        part.unlink(missing_ok=True)
                    target_sid = str(meta.get("sessionId") or "").strip()
                    scope = str(meta.get("scope") or "matched_only")
                    if target_sid:
                        if not re.fullmatch(r"[a-f0-9]{32}", target_sid) or not (engine.root / target_sid / "session.json").is_file():
                            dest.unlink(missing_ok=True)
                            raise Problem("未找到目标课程会话")
                        try:
                            cw = attach_courseware_to_session(
                                engine.root / target_sid,
                                dest,
                                original_name=raw_fname or dest.name,
                                scope=scope,
                                copy_source=True,
                            )
                        finally:
                            dest.unlink(missing_ok=True)
                        try:
                            library.scan()
                        except Exception:
                            pass
                        return self.reply(200, {"attached": True, "sessionId": target_sid, "courseware": cw})
                    try:
                        parsed = parse_courseware_file(dest, original_name=raw_fname or dest.name)
                    except Exception:
                        dest.unlink(missing_ok=True)
                        raise
                    return self.reply(200, {
                        "staged": True,
                        "filePath": str(dest),
                        "fileName": parsed["fileName"],
                        "format": parsed["format"],
                        "pageCount": parsed["pageCount"],
                        "glossaryCount": len(parsed.get("glossary") or []),
                        "scope": scope,
                    })
                if self.path == "/api/offline-upload":
                    if not 0 < size <= VIDEO_LIMIT:
                        raise Problem("请选择非空且不超过 8 GiB 的音视频文件")
                    self.connection.settimeout(120)
                    meta = json.loads(unquote(self.headers.get("X-Video", "{}")))
                    if not isinstance(meta, dict):
                        raise Problem("媒体参数格式错误")
                    mode = str(meta.get("mode") or "fast_text")
                    is_direct = meta.get("directVideo") is True
                    if is_direct or (mode in ("fast_text", "full_multimedia") and meta.get("skipNote") is not True and meta.get("baseURL")):
                        check_destination(meta)
                    raw_fname = str(meta.get("fileName") or "").strip()
                    if is_direct:
                        if engine.settings.get("astraDirectVideo") is not True:
                            raise Problem("未启用「GPT-6.3 Astra 直接从视频生成笔记」配置；请在「设置与诊断 → API 模型与密钥安全」中手动开启。")
                        if meta.get("directVideoConfirmed") is not True:
                            raise Problem("未确认本次任务的本地视频上传授权，已拒绝上传（本地视频未离开本机）。")
                        if mode == "assets_only":
                            raise Problem("「仅保存素材模式」不会调用外部模型；如需直接视频理解请切换非纯素材模式。")
                        raw_ranges = meta.get("timeRanges")
                        if (isinstance(raw_ranges, str) and raw_ranges.strip()) or (isinstance(raw_ranges, list) and len(raw_ranges) > 0):
                            raise Problem("GPT-6.3 Astra 直接视频理解会上传完整本地视频文件，暂不支持「自定义处理时间段」裁剪；请清空时间段后再确认。")
                        cur_model = str(engine.settings.get("model") or "").strip()
                        if not is_astra_video_model(cur_model):
                            raise Problem(f"当前模型（{cur_model or '未配置'}）不支持 GPT-6.3 Astra 直接视频理解，请将模型设置为 {ASTRA_MODEL_ID} 后重试。")
                        if size > ASTRA_MAX_VIDEO_BYTES:
                            raise Problem(f"本地视频文件大小（{size / (1024 * 1024):.1f} MB）超过 GPT-6.3 Astra 官方单文件直传上限（512 MB）。")
                        consent_in = meta.get("directVideoConsent")
                        if not isinstance(consent_in, dict):
                            raise Problem("缺少与实际文件和目标地址绑定的逐任务上传授权凭据，已拒绝上传。")
                        if str(consent_in.get("baseURL") or "").strip().rstrip("/") != str(engine.settings.get("baseURL") or "").strip().rstrip("/") or str(consent_in.get("model") or "").strip() != cur_model:
                            raise Problem("上传授权绑定的目标 API 地址或模型与当前配置不一致，已拒绝上传。")
                        try:
                            if int(consent_in.get("sizeBytes")) != size:
                                raise Problem("上传文件大小与确认授权时不一致，已拒绝上传。")
                        except (TypeError, ValueError):
                            raise Problem("上传授权中的文件大小无效，已拒绝上传。") from None
                        if raw_fname and str(consent_in.get("fileName") or "").strip() and str(consent_in.get("fileName")).strip() != raw_fname:
                            raise Problem("上传文件名与确认授权时不一致，已拒绝上传。")
                    videos_dir = engine.storage.videos_root
                    videos_dir.mkdir(parents=True, exist_ok=True)
                    import uuid as _uuid
                    ext = Path(raw_fname).suffix.lower() if raw_fname else ".mp4"
                    if ext not in SUPPORTED_MEDIA_EXTENSIONS:
                        ext = ".media"
                    dest = videos_dir / f"import-{_uuid.uuid4().hex[:16]}{ext}"
                    part = dest.with_suffix(dest.suffix + ".part")
                    try:
                        written = 0
                        with part.open("xb") as out:
                            while written < size:
                                chunk = counted_rfile.read(min(1024 * 1024, size - written))
                                if not chunk:
                                    raise Problem("媒体上传中断")
                                out.write(chunk)
                                written += len(chunk)
                        part.rename(dest)
                        try:
                            probed = probe_media(dest)
                        except Problem:
                            dest.unlink(missing_ok=True)
                            raise
                        if ext == ".media":
                            fmt_ext = "." + str(probed.get("containerFormat") or "mp4").lower()
                            if fmt_ext in SUPPORTED_MEDIA_EXTENSIONS:
                                renamed = dest.with_suffix(fmt_ext)
                                dest.rename(renamed)
                                dest = renamed
                    finally:
                        part.unlink(missing_ok=True)
                    task_payload = {
                        **meta,
                        "sourceKind": "local",
                        "filePath": str(dest),
                    }
                    if is_direct:
                        bound_consent = dict(meta.get("directVideoConsent") or {})
                        bound_consent["fingerprint"] = compute_media_fingerprint(dest)
                        bound_consent["sizeBytes"] = dest.stat().st_size
                        bound_consent["allowRenamedCopy"] = True
                        task_payload["directVideoConsent"] = bound_consent
                        task_payload["requireConsentBinding"] = True
                    try:
                        task = coordinator.enqueue_offline_task(task_payload)
                    except BaseException:
                        dest.unlink(missing_ok=True)
                        raise
                    return self.reply(200, task)
                if self.path in ("/api/file", "/api/link"):
                    if not busy.acquire(False):
                        raise Problem("请等待当前任务完成")
                    try:
                        if coordinator.has_active_recording() or engine.auto_generating:
                            raise Problem("请先停止录制")
                        state["importing"] = "正在读取视频…"
                        if self.path == "/api/file":
                            self.connection.settimeout(60)
                            meta = json.loads(unquote(self.headers["X-Video"]))
                            result = import_video(engine, meta, state, counted_rfile, size)
                        else:
                            if not 0 < size <= 16384:
                                raise Problem("链接长度无效")
                            result = import_video(engine, json.loads(counted_rfile.read(size)), state)
                        try:
                            library.scan()
                        except Exception:
                            pass
                        return self.reply(200, result)
                    finally:
                        state.pop("importing", None)
                        busy.release()
                action = self.path[5:]
                max_size = 4 * 1024 * 1024 if action in LARGE_BODY_ACTIONS else 65536
                if not 0 < size <= max_size:
                    raise Problem("请求大小无效")
                raw_body = counted_rfile.read(size)
                data = json.loads(raw_body)
                if not isinstance(data, dict):
                    raise Problem("请求格式无效")
                result = dispatch(action, data)
            except NoteConflictProblem as conflict:
                return self.reply(409, {
                    "error": str(conflict),
                    "code": "note_conflict",
                    "sessionId": conflict.session_id,
                    "expectedRevision": conflict.expected_revision,
                    "currentRevision": conflict.current_revision,
                    "currentMarkdown": conflict.current_markdown,
                    "generatedMarkdown": conflict.generated_markdown,
                })
            except NoteConflict as conflict:
                return self.reply(409, {
                    "error": str(conflict),
                    "code": "note_conflict",
                    "expectedRevision": conflict.expected_revision,
                    "currentRevision": conflict.current_revision,
                })
            except SessionNotFound as exc:
                return self.reply(404, {"error": str(exc)})
            except (Problem, ExportError, UnsafeSessionPath, LibraryError) as exc:
                _drain_small_unread()
                return self.reply(400, {"error": str(exc)})
            except (KeyError, ValueError, TypeError):
                _drain_small_unread()
                return self.reply(400, {"error": "参数或数据格式错误"})
            except Exception as exc:
                _drain_small_unread()
                from .security.logging import sanitize_text
                msg = sanitize_text(friendly_error(exc, context="操作"))
                return self.reply(500, {"error": msg})
            self.reply(200, result)

    warmup = threading.Thread(target=warm_local_services, name="lecture-warmup", daemon=True)

    class LectureServer(ThreadingHTTPServer):
        allow_reuse_address = False

        def server_bind(self):
            if sys.platform == "win32" and hasattr(self.socket, "setsockopt"):
                import socket
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

        def server_close(self):
            if warmup.is_alive():
                warmup.join()
            try:
                update_manager.cancel()
            except Exception:
                pass
            try:
                eval_manager.close()
            except Exception:
                pass
            try:
                coordinator.shutdown()
            except Exception:
                pass
            try:
                super().server_close()
            finally:
                _close_logger(app_logger)

    try:
        server = LectureServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise Problem(friendly_port_error(port, exc)) from None
    server.coordinator = coordinator
    server.library = library
    server.key_store = key_store
    server.update_manager = update_manager
    server_ref["server"] = server
    host = f"127.0.0.1:{server.server_port}"
    warmup.start()
    return server, engine, state


def _smoke_boot_check(home: Path) -> int:
    """Self-test offline boot, static assets, and core API endpoints without opening a browser."""
    import urllib.request

    server, _, _ = make_server(home, 0)
    host = f"127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for path in ("/", "/app.js", "/style.css", "/math.css", "/md.js", "/math.js", "/math-fonts/KaTeX_Main-Regular.woff2"):
            req = urllib.request.Request(f"http://{host}{path}", headers={"Host": host})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status != 200 or not resp.read():
                    raise RuntimeError(f"Static asset check failed: {path}")
        for action in ("init", "diagnostics", "storage-detail"):
            req = urllib.request.Request(
                f"http://{host}/api/{action}",
                data=b"{}",
                headers={
                    "Host": host,
                    "Origin": f"http://{host}",
                    "X-Lecture": "1",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                if resp.status != 200 or not isinstance(payload, dict):
                    raise RuntimeError(f"API check failed: {action}")
        print(f"SMOKE_BOOT_OK v{APP_VERSION} ({runtime_mode()})", flush=True)
        return 0
    finally:
        server.shutdown()
        server.server_close()


def _configure_utf8_stdio() -> None:
    """Use UTF-8 console output with replacement so non-UTF-8 Windows locales never crash on Chinese logs."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="LectureDesk", description="Lecture Desk 本地优先课堂实录工作台")
    parser.add_argument("--headless", action="store_true", help="do not open window or browser")
    parser.add_argument("--browser", action="store_true", help="open in system browser instead of desktop window")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--home", type=Path, default=None)
    parser.add_argument("--version", action="store_true", help="print version and exit")
    parser.add_argument("--region-picker", action="store_true", help="internal screen region picker")
    parser.add_argument("--smoke-boot", action="store_true", help="run offline boot self-check and exit")
    args = parser.parse_args(argv)

    if args.version:
        print(f"Lecture Desk v{APP_VERSION} ({runtime_mode()})", flush=True)
        return 0
    if args.region_picker:
        from .region import run_region_picker
        return run_region_picker()

    home = (args.home.expanduser().resolve() if args.home else default_data_dir())
    if args.smoke_boot:
        return _smoke_boot_check(home)

    try:
        server, engine, state = make_server(home, args.port)
    except Problem as exc:
        print(str(exc), file=sys.stderr, flush=True)
        return 1

    shutdown = threading.Event()
    active_window: list[object | None] = [None]
    if sys.platform == "win32":
        threading.Thread(target=hotkeys, args=(server.coordinator, state, shutdown), daemon=True).start()

    def _request_stop(*_args):
        shutdown.set()
        win = active_window[0]
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _request_stop)
            except (ValueError, OSError):
                pass

    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Lecture Desk v{APP_VERSION} ({runtime_mode()})", flush=True)
    print(f"数据目录: {home}", flush=True)
    print(url, flush=True)
    try:
        if not args.headless and not args.browser and desktop_window_available():
            server_thread = threading.Thread(target=server.serve_forever, name="http-console", daemon=True)
            server_thread.start()
            launched = run_desktop_window(
                url,
                title=f"拾课 v{APP_VERSION}",
                icon_path=ROOT / "packaging/assets/lecture-desk.ico",
                storage_dir=home / "webview_profile",
                on_window_created=lambda w: active_window.__setitem__(0, w),
            )
            if not launched:
                webbrowser.open(url)
                while server_thread.is_alive() and not shutdown.is_set():
                    server_thread.join(timeout=0.5)
        else:
            if not args.headless:
                webbrowser.open(url)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown.set()
        try:
            server.shutdown()
        except Exception:
            pass
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
