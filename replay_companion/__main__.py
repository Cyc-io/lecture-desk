import argparse
import base64
import ctypes
import json
import re
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from .browser import BrowserManager
from .engine import Engine, read, save
from .presets import PRESETS
from .provider import DEFAULTS, Problem, configure, create_provider, entry_url, validate_endpoint
from .video import import_video
from .windows import list_windows

ROOT = Path(__file__).resolve().parents[1]


def assets():
    modules = ROOT / "node_modules"
    katex = modules / "katex/dist"
    css = (katex / "katex.min.css").read_text("utf8")

    def embed(match):
        font = (katex / "fonts" / match[1]).read_bytes()
        return "src:url(data:font/woff2;base64," + base64.b64encode(font).decode() + ")"

    css = re.sub(r"src:url\(fonts/([\w-]+\.woff2)\)[^}]+", embed, css)
    if "url(fonts/" in css:
        raise RuntimeError("Failed to embed fonts")
    return {
        "/": ("text/html", (ROOT / "web/index.html").read_bytes()),
        "/app.js": ("text/javascript", (ROOT / "web/app.js").read_bytes()),
        "/style.css": ("text/css", (ROOT / "web/style.css").read_bytes()),
        "/math.css": ("text/css", css.encode()),
        "/math.js": ("text/javascript", (katex / "katex.min.js").read_bytes()),
        "/md.js": ("text/javascript", (modules / "markdown-it/dist/browser/markdown-it.umd.min.js").read_bytes()),
    }


def hotkeys(engine, state, shutdown):
    from ctypes import wintypes
    user = ctypes.windll.user32
    msg = wintypes.MSG()
    active = False
    try:
        while not shutdown.wait(.08):
            if bool(engine.capture) != active:
                active = bool(engine.capture)
                if active:
                    state["globalF9"] = bool(user.RegisterHotKey(None, 1, 0x4000, 0x78))
                elif state["globalF9"]:
                    user.UnregisterHotKey(None, 1)
                    state["globalF9"] = False
            while user.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1):
                try:
                    engine.bookmark()
                except (Problem, OSError):
                    pass
    finally:
        user.UnregisterHotKey(None, 1)


def make_server(home, port):
    static = assets()
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    old = read(path) if path.exists() else DEFAULTS.copy()
    settings = configure(DEFAULTS, old)
    if settings != old:
        save(path, settings)
    preferences_path = home / "preferences.json"
    try:
        preferences = read(preferences_path)
    except (OSError, ValueError):
        preferences = {"notificationsEnabled": True}
    if not isinstance(preferences, dict):
        preferences = {"notificationsEnabled": True}
    engine = Engine(home / "notes", settings)
    engine.notification.enabled = preferences.get("notificationsEnabled") is not False
    browser = BrowserManager(home / "browser_profile")
    busy = threading.Lock()
    picking = threading.Lock()
    notification_lock = threading.Lock()
    state = {"globalF9": False}

    def check_destination(data):
        for key in ("baseURL", "vision", "model"):
            if data.get(key) != engine.settings[key]:
                raise Problem("模型设置已更改，请刷新后确认发送范围")

    def dispatch(action, data):
        if action in ("start", "browser-start", "settings", "generate", "recovery-notes",
                      "recovery-continue", "recovery-continue-screen", "recovery-abandon",
                      "storage-preview", "storage-clear"):
            if not busy.acquire(False):
                raise Problem("请等待当前任务完成")
            try:
                return run(action, data)
            finally:
                busy.release()
        return run(action, data)

    def run(action, data):
        if action == "init":
            config = engine.settings.copy()
            config.pop("browserUrl", None)
            config["hasKey"] = bool(config.pop("apiKey", ""))
            return dict(settings=config, presets={k: v[0] for k, v in PRESETS.items()})
        if action == "models":
            url, key = validate_endpoint(engine.settings, data)
            ai = create_provider({"baseURL": url, "apiKey": key})
            with ai.client:
                return {"models": ai.list_models()}
        if action == "windows":
            return {"windows": list_windows()}
        if action == "browser-open":
            return browser.open(entry_url(engine.settings["browserUrl"]))
        if action == "browser-tabs":
            return browser.tabs()
        if action == "browser-start":
            if sys.platform != "win32":
                raise Problem("系统环回音频录制需要 Windows")
            if data.get("autoGenerate") is True:
                check_destination(data)
            course = data.get("course") or "课堂实录"
            return engine.start_browser(
                course,
                browser.resolve(data["tabId"]),
                data.get("preset", "math"),
                data.get("speed", 2),
                data.get("autoGenerate") is True,
            )
        if action == "status":
            cursor = data.get("notificationCursor", 0)
            if type(cursor) is not int or cursor < 0:
                raise Problem("通知游标无效")
            return {**engine.status(), **state.copy(),
                    "notificationEvents": engine.notification.since(cursor)}
        if action in ("recovery-continue", "recovery-continue-screen") and sys.platform != "win32":
            raise Problem("系统环回录制需要 Windows")
        if action == "recovery-continue":
            return engine.resume_browser(data["sessionId"], browser.resolve(data["tabId"]))
        if action == "recovery-continue-screen":
            return engine.resume_screen(data["sessionId"], data.get("region"))
        if action == "recovery-notes":
            check_destination(data)
            return engine.recovery_to_notes(data["sessionId"])
        if action == "recovery-abandon":
            return engine.abandon_recovery(data["sessionId"])
        if action == "notifications":
            if type(data.get("enabled")) is not bool:
                raise Problem("通知选项无效")
            preferences = {"notificationsEnabled": data["enabled"]}
            with notification_lock:
                save(preferences_path, preferences)
                engine.notification.enabled = data["enabled"]
            return {"notificationsEnabled": engine.notification.enabled}
        if action == "storage-preview":
            return engine.storage.preview_cleanup()
        if action == "storage-clear":
            if engine.capture or engine.generation.locked() or engine.auto_generating:
                raise Problem("录制或笔记生成期间不能清理缓存")
            try:
                return engine.storage.clear_preview(data.get("token"))
            except ValueError as exc:
                raise Problem(str(exc)) from None
        if action == "courses":
            return engine.courses()
        if action == "detail":
            return engine.detail(data["course"], data["sessionId"])
        if action == "select":
            if sys.platform != "win32" or not picking.acquire(False):
                raise Problem("请在 Windows 上完成当前框选")
            try:
                result = subprocess.run([sys.executable, "-m", "replay_companion.region"],
                                        cwd=ROOT, capture_output=True, timeout=120, check=True)
                return json.loads(result.stdout) if result.stdout else None
            finally:
                picking.release()
        if action == "start":
            if sys.platform != "win32":
                raise Problem("系统环回录制需要 Windows")
            return engine.start(data["course"], data["region"], data["preset"])
        if action == "stop":
            return engine.stop()
        if action == "bookmark":
            return engine.bookmark()
        if action == "settings":
            if engine.capture or engine.auto_generating:
                raise Problem("录制或生成期间不能更改设置")
            updated = configure(engine.settings, data)
            save(path, updated)
            engine.settings = updated
            return run("init", {})
        if action == "generate":
            check_destination(data)
            return engine.generate(data["course"], data["sessionId"])
        raise Problem("未知操作")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, mime="application/json"):
            if mime == "application/json":
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                             "style-src 'self' 'unsafe-inline'; font-src data:; img-src data:; connect-src 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != host or self.path not in static:
                return self.reply(404, {})
            mime, content = static[self.path]
            self.reply(200, content, mime)

        def do_POST(self):
            if (self.headers.get("Host") != host or self.headers.get("Origin") != "http://" + host
                    or self.headers.get("X-Lecture") != "1" or not self.path.startswith("/api/")):
                return self.reply(403, {"error": "请从本机控制台操作"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if self.path in ("/api/file", "/api/link"):
                    if not busy.acquire(False):
                        raise Problem("请等待当前任务完成")
                    try:
                        if engine.status()["recording"] or engine.auto_generating:
                            raise Problem("请先停止录制")
                        state["importing"] = "正在读取视频…"
                        if self.path == "/api/file":
                            self.connection.settimeout(60)
                            meta = json.loads(unquote(self.headers["X-Video"]))
                            result = import_video(engine, meta, state, self.rfile, size)
                        else:
                            if not 0 < size <= 16384:
                                raise Problem("链接长度无效")
                            result = import_video(engine, json.loads(self.rfile.read(size)), state)
                        return self.reply(200, result)
                    finally:
                        state.pop("importing", None)
                        busy.release()
                if not 0 < size <= 32768:
                    raise Problem("请求大小无效")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise Problem("请求格式无效")
                result = dispatch(self.path[5:], data)
            except Problem as exc:
                return self.reply(400, {"error": str(exc)})
            except (KeyError, ValueError, TypeError):
                return self.reply(400, {"error": "参数或数据格式错误"})
            except Exception:
                return self.reply(500, {"error": "操作失败，请检查设备、文件权限或模型服务"})
            self.reply(200, result)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    host = f"127.0.0.1:{server.server_port}"
    return server, engine, state


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--headless", action="store_true", help="do not open browser")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--home", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    server, engine, state = make_server(args.home, args.port)
    shutdown = threading.Event()
    if sys.platform == "win32":
        threading.Thread(target=hotkeys, args=(engine, state, shutdown), daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    print(url, flush=True)
    if not args.headless:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        shutdown.set()
        server.server_close()
        try:
            engine.stop()
        finally:
            engine.power.close()
