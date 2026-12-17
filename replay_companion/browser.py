"""Managed local browser session (persistent profile) and background CDP capture."""
import base64
from contextlib import closing
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import math
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
import wave
from urllib.parse import parse_qs, quote, urlsplit

from websockets.sync.client import connect
from websockets.exceptions import WebSocketException

from .capture import Board, Capture, open_exclusive_media
from .provider import DEFAULT_BROWSER_URL, Problem
from .runtime import resource_root
from .timeline import TimelineTracker, load_timeline


def _load_player_audio_js() -> str:
    direct = Path(__file__).resolve().parent / "player_audio.js"
    if direct.is_file():
        return direct.read_text(encoding="utf-8")
    bundled = resource_root() / "replay_companion" / "player_audio.js"
    return bundled.read_text(encoding="utf-8")


_PLAYER_AUDIO_JS = _load_player_audio_js()

# Public student callback used by the cloud classroom landing page. No user ticket.
CAMPUS_SERVICE = "https://skt.cpu.edu.cn/ssoserver/login/singleSignOnSchool?platform=010,,null"
CAMPUS_SSO_URL = "https://id.cpu.edu.cn/sso/login?service=" + CAMPUS_SERVICE
STUDENT_HOME = "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/home.htm"
FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
PROXY_BYPASS = "*.edu.cn;10.0.0.0/8;172.16.0.0/12;192.168.0.0/16;100.64.0.0/10"


def fake_ip_hijacked(host="ylb.cpu.edu.cn"):
    try:
        addr = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        return ipaddress.ip_address(addr) in FAKE_IP_NET
    except OSError:
        return False

VIDEO_CONTROL_JS = r"""
(() => {
  const key = Symbol.for('lectureDesk.player');
  const session = '__SESSION__';
  const watch = window[key];
  const videos = [...document.querySelectorAll('video')].filter(v => v.currentSrc || v.src || v.srcObject);
  const describe = (v,index) => ({
    index, currentTime:v.currentTime, duration:Number.isFinite(v.duration) ? v.duration : 0,
    rate:v.playbackRate, paused:v.paused, muted:v.muted || !v.volume, ready:v.readyState,
    network:v.networkState, seeking:v.seeking,
    decoded:v.getVideoPlaybackQuality?.().totalVideoFrames ?? v.webkitDecodedFrameCount ?? null,
    visible:!!(v.offsetWidth && v.offsetHeight), ended:v.ended,
    tracked:watch?.session === session && watch.video.deref() === v
  });
  const index = __INDEX__;
  if (index < 0) {
    if (watch?.session === session && watch.ended) return [watch.ended];
    return videos.map(describe);
  }
  const v = videos[index];
  if (!v) return null;
  const resumeTime = __RESUME_TIME__;
  if (!describe(v,index).tracked && !v.ended) {
    if (resumeTime != null && (!v.readyState || !Number.isFinite(v.duration) || resumeTime >= v.duration))
      return null;
    watch?.controller?.abort();
    const controller = new AbortController();
    const state = window[key] = {session, video:new WeakRef(v), controller};
    v.addEventListener('ended', () => {
      state.ended = {...describe(v,index), ended:true, tracked:true};
    }, {once:true, signal:controller.signal});
    const requested = __SPEED__;
    try {
      if (resumeTime != null && Math.abs(v.currentTime - resumeTime) > 0.1)
        v.currentTime = resumeTime;
      if (requested && v.playbackRate !== requested) v.playbackRate = requested;
    } catch {}
    if (v.paused) v.play().catch(() => {});
  }
  return describe(v,index);
})()
"""


def player_rank(video):
    # A lecture may have a slightly longer, silent standby track at position zero.
    active = not video["paused"] and not video["ended"]
    return (video["tracked"] and video["ended"], video["ready"] >= 1,
            not video["muted"] and (active or video["currentTime"] > 0 or video["tracked"]),
            active, video["tracked"], not video["muted"], video["visible"],
            video["currentTime"] > 0, video["duration"])


def portal_state(url):
    u = urlsplit(url)
    if u.scheme != "https":
        return None
    if u.netloc.lower() == "id.cpu.edu.cn" and u.path == "/sso/login":
        return "login" if parse_qs(u.query).get("service") == [CAMPUS_SERVICE] else None
    if u.netloc.lower() not in ("ylb.cpu.edu.cn", "skt.cpu.edu.cn"):
        return None
    if u.path.rstrip("/").lower() == "/ssoserver/mistake":
        return "mistake"
    route = (u.fragment.split("?", 1)[0] or u.path).rstrip("/").lower()
    page = route.rsplit("/", 1)[-1]
    if page in ("loadingpage.htm", "loadingpage.html"):
        return "loading"
    if page == "teachervideoresource.htm":
        return "library"
    if page == "home.htm":
        return "home"
    return None


def tab_rank(url, title):
    u = urlsplit(url)
    if portal_state(url) in ("home", "loading"):
        return None
    route = (u.path + "#" + u.fragment.partition("?")[0]).lower()
    if (u.scheme not in ("http", "https") or not u.hostname or u.hostname == "id.cpu.edu.cn"
            or (not title.strip() and not u.path.strip("/") and not u.fragment)
            or re.search(r"(^|[/#])(login|signin|mistake|sso|ssoserver|auth)([/#?.]|$)", route)
            or re.search(r"登录|统一身份认证|认证失败|sign in|log in|about:blank", title, re.I)):
        return None
    # The library may host an inline player. Prefer a separate playback tab when present.
    if portal_state(url) == "library":
        return 1
    campus = u.hostname in ("ylb.cpu.edu.cn", "skt.cpu.edu.cn")
    playback = re.search(r"play|replay|video|record|回放|播放|录播", route + title, re.I)
    return (2 if campus else 0) + bool(playback)


def find_browser():
    candidates = []
    if sys.platform == "win32":
        for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            if not root:
                continue
            base = Path(root)
            candidates.extend([
                base / "Microsoft/Edge/Application/msedge.exe",
                base / "Google/Chrome/Application/chrome.exe",
            ])
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            candidates.append(Path("/usr/bin") / name)
    for path in candidates:
        if path.exists():
            return str(path)
    raise Problem("未检测到 Microsoft Edge 或 Google Chrome，请先安装后重试")


def _debug_request(port, path, *, method="GET", timeout=3):
    """Local Chromium control only. Never use a proxy or follow redirects."""
    if not 0 < int(port) < 65536:
        raise OSError("本机浏览器端口无效")
    conn = HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request(method, path)
        with conn.getresponse() as response:
            if response.status != 200:
                raise OSError("本机浏览器请求失败")
            return response.read()
    except HTTPException as exc:
        raise OSError("无法连接本机浏览器") from exc
    finally:
        conn.close()


class BrowserManager:
    def __init__(self, profile_dir: Path):
        self.profile_dir = profile_dir.resolve()
        self.lock = threading.Lock()
        self.port = None
        self.proc = None
        self.loading_since = {}
        self.retried = set()
        self.proxy_cache = (float("-inf"), "")
        self._proxy_lock = threading.Lock()
        self._proxy_worker = None

    def prepare_school_page(self, ws_url):
        """Restore a minimized school window before waiting for DOM or media readiness."""
        with closing(CDPClient(ws_url, timeout=3)) as client:
            try:
                window = client.call("Browser.getWindowForTarget")
                if window["bounds"]["windowState"] == "minimized":
                    client.call("Browser.setWindowBounds", {
                        "windowId": window["windowId"], "bounds": {"windowState": "normal"},
                    })
                if not client.call("Runtime.evaluate", {
                    "expression": "document.hidden", "returnByValue": True,
                })["result"].get("value"):
                    return
            except (CommandFailed, KeyError):
                pass
            client.call("Page.bringToFront")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if client.call("Runtime.evaluate", {
                    "expression": "document.visibilityState", "returnByValue": True,
                })["result"].get("value") == "visible":
                    return
                time.sleep(0.08)
            raise Problem("学校页面仍处于隐藏状态，请展开学校窗口后再同步。")

    def _refresh_proxy_hint(self):
        # A slow resolver must never hold the browser lock or spawn overlapping probes.
        with self._proxy_lock:
            if time.monotonic() - self.proxy_cache[0] < 5:
                return
            if self._proxy_worker is not None and self._proxy_worker.is_alive():
                return
            self._proxy_worker = threading.Thread(target=self._probe_proxy, daemon=True)
            self._proxy_worker.start()

    def _probe_proxy(self):
        try:
            hint = ("检测到虚拟网卡的 DNS 地址。如果连接被重置，请暂时关闭代理软件（如 FlClash）的"
                    "虚拟网卡 / TUN 和系统代理，保留学校 VPN，再关闭拾课专用浏览器并重新登录。") if fake_ip_hijacked() else ""
        except (ValueError, IndexError):
            hint = ""
        self.proxy_cache = (time.monotonic(), hint)

    def _alive(self):
        # Chromium writes both a port and a per-instance browser ID for port 0.
        try:
            port, path = (self.profile_dir / "DevToolsActivePort").read_text("utf8").splitlines()[:2]
            info = json.loads(_debug_request(port, "/json/version", timeout=1))
            if path.startswith("/devtools/browser/") and urlsplit(info["webSocketDebuggerUrl"]).path == path:
                self.port = int(port)
                return True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.port = None
        return False

    def _portal(self, pages, focus=False):
        now = time.monotonic()
        live = {item["id"] for item in pages}
        self.retried.intersection_update(live)
        candidates = {}
        waiting = {}
        for item in pages:
            state = "unreachable" if item.get("campusError") else portal_state(item.get("url", ""))
            if not state:
                continue
            tab = item["id"]
            candidates.setdefault(state, item)
            if state == "loading":
                waiting[tab] = self.loading_since.get(tab, now)
            else:
                self.retried.discard(tab)
        self.loading_since = waiting
        if not candidates:
            return None
        state = next(key for key in ("library", "home", "login", "loading", "mistake", "unreachable")
                     if key in candidates)
        if state in ("unreachable", "mistake"):
            return state
        item = candidates[state]
        tab = item["id"]
        # Retry only the stalled callback. Never reload a ticket or replace a login form.
        retry = (state == "loading" and tab not in self.retried
                 and now - waiting[tab] >= 15 and len(waiting) == 1)
        if not focus and not retry:
            return "stalled" if state == "loading" and tab in self.retried else state
        if retry:
            self.retried.add(tab)
        try:
            client = CDPClient(item["webSocketDebuggerUrl"])
            try:
                if retry:
                    # Check again immediately before navigating, without reading the ticket.
                    check = client.call("Runtime.evaluate", dict(expression=(
                        "location.origin === 'https://ylb.cpu.edu.cn' && "
                        "location.pathname === '/TeachingCenterStudentWeb/index.html' && "
                        "/^#\\/loadingPage\\.html?(?:[?]|$)/i.test(location.hash) && "
                        "document.readyState !== 'loading' && performance.now() >= 15000 && "
                        "!document.querySelector('input[type=password],video')"), returnByValue=True))
                    if check["result"].get("value") is True:
                        result = client.call("Page.navigate", {"url": STUDENT_HOME})
                        if result.get("errorText"):
                            raise Problem("学生首页打开失败，请检查校园网络")
                        state = "recovering"
                    else:
                        self.retried.discard(tab)
                if focus:
                    client.call("Page.bringToFront")
            finally:
                client.close()
        except (OSError, WebSocketException, KeyError, Problem):
            raise Problem("云课堂窗口正在切换或无法连接，请检查专用浏览器") from None
        return state

    @staticmethod
    def _campus_error(item):
        # Edge reports the requested URL even for chrome-error://chromewebdata/.
        # Only check ambiguous browser error titles. Never read login form contents.
        url = urlsplit(item.get("url", ""))
        if url.hostname not in ("id.cpu.edu.cn", "ylb.cpu.edu.cn", "skt.cpu.edu.cn"):
            return False
        if (item.get("title") or "").lower() not in (url.hostname, "无法访问此页面", "无法访问此网站"):
            return False
        try:
            client = CDPClient(item["webSocketDebuggerUrl"], timeout=1)
            try:
                frame = client.call("Page.getFrameTree")["frameTree"]["frame"]
                return bool(frame.get("unreachableUrl") or frame.get("url", "").startswith("chrome-error:"))
            finally:
                client.close()
        except (OSError, WebSocketException, KeyError, ValueError, Problem):
            return False

    def _pages(self):
        items = json.loads(_debug_request(self.port, "/json/list"))
        pages = [item for item in items if item.get("type") == "page" and item.get("webSocketDebuggerUrl")]
        for item in pages:
            if self._campus_error(item):
                item.update(url="", campusError=True)
        return pages

    def open(self, url="", *, focus_existing=True):
        self._refresh_proxy_hint()
        url = (url or "").strip()
        if url:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise Problem("请输入有效的 http:// 或 https:// 课程网址")
        with self.lock:
            if not self._alive():
                exe = find_browser()
                self.profile_dir.mkdir(parents=True, exist_ok=True)
                cmd = [
                    exe,
                    "--remote-debugging-port=0",
                    "--remote-debugging-address=127.0.0.1",
                    "--disable-features=CalculateNativeWinOcclusion",
                    f"--user-data-dir={self.profile_dir}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                    f"--proxy-bypass-list={PROXY_BYPASS}",
                ]
                if url:
                    cmd.append(url)
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    if self._alive():
                        break
                    if self.proc.poll() is not None:
                        time.sleep(.5)
                        break
                    time.sleep(0.25)
                if not self._alive():
                    raise Problem("专用浏览器配置被占用或调试端口不可用，请关闭使用 data/browser_profile 的窗口后重试（无需删除登录数据）")
            elif url:
                try:
                    if url in (CAMPUS_SSO_URL, DEFAULT_BROWSER_URL):
                        pages = self._pages()
                        state = self._portal(pages)
                        # A valid session can synchronise without stealing keyboard focus.
                        if not focus_existing and state in ("home", "library"):
                            return self._tabs_unlocked()
                        if state in ("home", "library", "login", "loading", "recovering"):
                            self._portal(pages, focus=True)
                            return self._tabs_unlocked()
                    _debug_request(self.port, "/json/new?" + quote(url, safe=""), method="PUT")
                except (OSError, ValueError, KeyError):
                    raise Problem("无法新建标签页，请重新打开专用浏览器") from None
            return self._tabs_unlocked()

    def _tabs_unlocked(self, selected=None):
        try:
            pages = self._pages()
            tabs = []
            for item in pages:
                title = item.get("title") or ""
                if item.get("url", "").rstrip("/") == DEFAULT_BROWSER_URL.rstrip("/"):
                    continue
                rank = tab_rank(item.get("url", ""), title)
                if rank is None:
                    continue
                if selected is not None and item["id"] == selected:
                    return item["webSocketDebuggerUrl"]
                tabs.append(dict(id=item["id"], title=title[:100] or "课程页面", rank=rank))
            if selected is None:
                portal = self._portal(pages)
                return dict(running=True, tabs=sorted(tabs, key=lambda t: -t["rank"]),
                            portal=portal, proxyHint=self.proxy_cache[1])
        except (OSError, ValueError, KeyError):
            raise Problem("无法读取浏览器标签页，请重新打开云课堂") from None
        raise Problem("课程页已关闭或需要重新登录，请重新选课")

    def tabs(self):
        self._refresh_proxy_hint()
        with self.lock:
            result = (self._tabs_unlocked() if self._alive()
                      else dict(running=False, tabs=[], portal=None, proxyHint=self.proxy_cache[1]))
        return result

    def resolve(self, tab_id):
        with self.lock:
            if not tab_id or not self._alive():
                raise Problem("请先打开云课堂并选择录播页")
            return self._tabs_unlocked(tab_id)

    def course_title(self, tab_id):
        client = CDPClient(self.resolve(tab_id), timeout=2)
        try:
            script = """(() => {
              for (const sel of ['.course-title', '.course-name', '.courseTitle', '.courseName',
                                 '[data-course-title]', '.lesson-title', '.video-title', 'main h1', 'h1']) {
                const node = document.querySelector(sel);
                const title = node?.getAttribute('data-course-title') || node?.innerText?.trim();
                if (title && title.length <= 120) return title;
              }
              return '';
            })()"""
            result = client.call("Runtime.evaluate", dict(expression=script, returnByValue=True))
            return result.get("result", {}).get("value") or ""
        finally:
            client.close()

    def probe_tab(self, tab_id):
        """Read-only probe for video playback state and captureStream() support."""
        ws_url = self.resolve(tab_id)
        client = CDPClient(ws_url, timeout=5)
        try:
            client.enable()
            val = client.player(0, probe=True)
            if not val or not client.selected:
                return dict(hasVideo=False, isolatedSupported=False, busy=False)
            sid, ctx = client.selected
            script = _PLAYER_AUDIO_JS.replace("__ARGS__", json.dumps(
                {"op": "probe", "id": "", "index": val["index"]}, separators=(",", ":")
            ), 1)
            res = client.call("Runtime.evaluate", dict(expression=script, contextId=ctx,
                                                       returnByValue=True), sid)
            info = res.get("result", {}).get("value")
            if isinstance(info, dict):
                return info
            return dict(hasVideo=True, isolatedSupported=False, busy=False,
                        currentTime=val.get("currentTime", 0), duration=val.get("duration", 0),
                        rate=val.get("rate", 1), paused=bool(val.get("paused")), muted=bool(val.get("muted")))
        except (OSError, WebSocketException, KeyError, ValueError, Problem):
            raise Problem("探测课程播放器失败，请确认标签页未关闭且未最小化") from None
        finally:
            client.close()


class CommandFailed(Problem):
    pass


class CDPClient:
    """One command at a time. websockets handles fragmentation, ping/pong and close."""
    def __init__(self, ws_url, timeout=5):
        u = urlsplit(ws_url)
        if u.scheme != "ws" or u.hostname != "127.0.0.1" or not u.port:
            raise Problem("无效的本机浏览器调试地址")
        self.timeout = timeout
        self.lock = threading.Lock()
        self.session = uuid.uuid4().hex
        self.seq = 0
        self.contexts = set()
        self.pending = []
        self.selected = None
        self.sock = connect(ws_url, proxy=None, open_timeout=timeout, close_timeout=1,
                            ping_interval=10, ping_timeout=5, max_size=32 << 20, compression=None)

    def event(self, msg):
        method, params, sid = msg.get("method"), msg.get("params", {}), msg.get("sessionId")
        if method == "Runtime.executionContextCreated":
            ctx = params["context"]
            if ctx.get("auxData", {}).get("isDefault"):
                self.contexts.add((sid, ctx["id"]))
        elif method == "Runtime.executionContextDestroyed":
            self.contexts.discard((sid, params["executionContextId"]))
        elif method in ("Runtime.executionContextsCleared", "Target.detachedFromTarget"):
            if method == "Target.detachedFromTarget":
                sid = params["sessionId"]
                if sid in self.pending:
                    self.pending.remove(sid)
            self.contexts = {pair for pair in self.contexts if pair[0] != sid}
        elif method == "Target.attachedToTarget" and params["targetInfo"]["type"] == "iframe":
            self.pending.append(params["sessionId"])

    def call(self, method, params=None, sid=None):
        with self.lock:
            self.seq += 1
            req = dict(id=self.seq, method=method, params=params or {})
            if sid:
                req["sessionId"] = sid
            self.sock.send(json.dumps(req))
            deadline = time.monotonic() + self.timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError()
                msg = json.loads(self.sock.recv(timeout=left))
                if msg.get("id") == self.seq:
                    if "error" in msg:
                        raise CommandFailed("浏览器命令失败：" + method)
                    return msg.get("result", {})
                self.event(msg)

    def enable(self, sid=None):
        self.call("Target.setAutoAttach", dict(autoAttach=True, waitForDebuggerOnStart=False,
                                               flatten=True), sid)
        self.call("Runtime.enable", sid=sid)

    def player(self, speed, probe=False, *, resume_time=None):
        while self.pending:
            try:
                self.enable(self.pending.pop())
            except Problem:
                continue  # Frame navigated away.

        def evaluate(pair, index=-1):
            sid, context = pair
            script = VIDEO_CONTROL_JS.replace("__SPEED__", str(speed)).replace("__INDEX__", str(index))
            script = script.replace("__SESSION__", self.session)
            script = script.replace("__RESUME_TIME__", json.dumps(resume_time))
            result = self.call("Runtime.evaluate", dict(expression=script, contextId=context,
                                                        userGesture=True, returnByValue=True), sid)
            return result["result"].get("value")

        players = []
        for pair in list(self.contexts):
            try:
                for video in evaluate(pair) or []:
                    players.append((pair, video))
            except Problem:
                self.contexts.discard(pair)
        if players:
            pair, video = max(players, key=lambda p: player_rank(p[1]))
            self.selected = pair
            if probe or video["tracked"] or video["ended"]:
                return video
            return evaluate(pair, video["index"])

    def login_state(self):
        for sid, context in list(self.contexts):
            try:
                result = self.call("Runtime.evaluate", dict(
                    expression="Boolean(document.querySelector('input[type=password],form[action*=login]'))",
                    contextId=context, returnByValue=True), sid)
                if result.get("result", {}).get("value") is True:
                    return True
            except Problem:
                self.contexts.discard((sid, context))
        return False

    def close(self):
        self.sock.close()


class BrowserCapture(Capture):
    def __init__(self, directory, ws_url, speed=2, elapsed_offset=0, board_count=0, resume_time=None):
        super().__init__(directory, [0, 0, 1280, 720], elapsed_offset, board_count)
        self.ws_url, self.requested_speed = ws_url, speed
        try:
            resume_time = float(resume_time)
        except (TypeError, ValueError, OverflowError):
            resume_time = None
        self.resume_time = (resume_time if resume_time is not None and math.isfinite(resume_time)
                            and resume_time >= 0 else None)
        self.actual_rate = None
        self.paused = True
        self.session_id = uuid.uuid4().hex
        self.video_time = self.video_duration = 0
        self.ended = False
        self.warning = ""
        self.client = None
        self.ready_state = 0
        self.buffering = False
        self.player_state = "missing"
        self.isolated = False
        self.timeline = TimelineTracker(load_timeline(directory) if elapsed_offset > 0 else None)

    def observe(self, val):
        self.decoded_frames = val.get("decoded")
        self.video_time = val["currentTime"]
        self.video_duration = val["duration"]
        self.actual_rate = val["rate"]
        self.paused = val["paused"]
        self.ready_state = val.get("ready", 0)
        self.buffering = not self.paused and self.ready_state <= 2 and val.get("network") == 2
        self.player_state = "ready"
        self.timeline.record(self.elapsed(), self.video_time, self.actual_rate, self.paused)
        if self.paused:
            self.warning = "主视频已暂停，录制计时仍在继续"
        elif val["muted"]:
            self.warning = "主视频已静音，请检查课程页音量"
        elif self.requested_speed and self.actual_rate != self.requested_speed:
            self.warning = f"目标 {self.requested_speed:g}×，播放器实际 {self.actual_rate:g}×，进度跟随主视频"
        else:
            self.warning = ""

    def cancel(self):
        self.stop.set()
        client = self.client
        if client:
            client.close()

    def video(self):
        import cv2
        import numpy as np

        board = Board()
        self.restore_board(board)
        failures = 0
        missing = time.monotonic()
        while not self.stop.is_set():
            try:
                taking_shot = False
                self.client = cdp = CDPClient(self.ws_url)
                if self.stop.is_set():
                    return
                cdp.session = self.session_id
                cdp.enable()
                while not self.stop.is_set():
                    val = cdp.player(self.requested_speed, resume_time=self.resume_time)
                    if not val:
                        self.player_state = "login" if cdp.login_state() else "missing"
                        if time.monotonic() - missing > 7:
                            self.error_kind = "login_expired" if self.player_state == "login" else "player_missing"
                            raise Problem("课程页登录可能已失效，请重新登录并选择课程页" if self.player_state == "login"
                                          else "未发现课程播放器，请检查标签页并重新选择课程页")
                        self.stop.wait(.4)
                        continue
                    if self.resume_time is not None:
                        if val.get("seeking") or val.get("ready", 0) < 2:
                            if time.monotonic() - missing > 8:
                                raise Problem("课程定位超时，请重新选择原课程页面")
                            self.stop.wait(.1)
                            continue
                        if abs(val["currentTime"] - self.resume_time) > 1.5:
                            raise Problem("未能定位到断点，请确认课程页面和播放进度后重试")
                    missing = time.monotonic()
                    self.observe(val)
                    self.resume_time = None
                    if val["ended"]:
                        if not self.ready[1].is_set():
                            raise Problem("视频已结束，请从头播放后再挂课")
                        self.ended = True
                        self.stop.set()
                        return
                    taking_shot = True
                    shot = cdp.call("Page.captureScreenshot", {"format": "jpeg", "quality": 90})
                    raw = base64.b64decode(shot["data"])
                    frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        raise ValueError()
                    self.sample(board, frame)
                    taking_shot = False
                    failures = 0
                    self.ready[1].set()
                    self.stop.wait(1 / max(1, min(4, self.actual_rate)))
            except (OSError, WebSocketException, ValueError, KeyError, cv2.error, Problem) as exc:
                if self.stop.is_set():
                    return
                failures += 1
                if failures >= 3 or (isinstance(exc, Problem) and not isinstance(exc, CommandFailed)):
                    self.error = str(exc) if isinstance(exc, Problem) else "课程页连接或截图失败，请恢复窗口并检查存储空间"
                    if self.error_kind is None:
                        self.error_kind = "screenshot" if taking_shot else "player_missing"
                    self.stop.set()
                    return
                self.warning = "正在重新连接课程页，请不要最小化窗口"
                self.stop.wait(.4)
            finally:
                client, self.client = self.client, None
                if client:
                    client.close()


class PlayerAudioBrowserCapture(BrowserCapture):
    """Experimental per-player isolated audio+video capture using captureStream().

    Never falls back to WASAPI system loopback so parallel tasks cannot mix audio.
    """

    def __init__(self, directory, ws_url, speed=2, elapsed_offset=0, board_count=0, resume_time=None):
        super().__init__(directory, ws_url, speed, elapsed_offset, board_count, resume_time)
        self.isolated = True
        self._commands: queue.Queue = queue.Queue()

    def cancel(self):
        # Signal loop to exit cleanly so player_audio.js op="close" releases AudioContext.
        self.stop.set()

    def request_pause(self):
        self._commands.put(("pause", None))

    def request_resume(self):
        self._commands.put(("resume", None))

    def request_rate(self, speed):
        if type(speed) not in (int, float) or speed not in (1, 1.5, 2):
            raise Problem("无效倍速（支持 1×、1.5×、2×）")
        self.requested_speed = speed
        self._commands.put(("rate", speed))

    def audio(self):
        # Audio PCM is pulled directly from the player tab via CDP in video().
        # Never open WASAPI system loopback here.
        while not self.stop.is_set() and not self.ready[0].is_set():
            self.stop.wait(0.1)
        self.stop.wait()

    @staticmethod
    def _eval_player_audio(cdp, pair, args):
        sid, context = pair
        expression = _PLAYER_AUDIO_JS.replace("__ARGS__", json.dumps(args, separators=(",", ":")), 1)
        response = cdp.call("Runtime.evaluate", dict(
            expression=expression, contextId=context, userGesture=True, returnByValue=True
        ), sid)
        if "exceptionDetails" in response:
            raise Problem("播放器独立采集脚本执行失败，请切回单课模式")
        value = response.get("result", {}).get("value")
        if not isinstance(value, dict):
            raise Problem("播放器独立采集返回无效响应，请切回单课模式")
        if value.get("error"):
            raise Problem(str(value["error"]) + "（未回退到系统环回，请切回单课模式）")
        return value

    def video(self):
        import cv2
        import numpy as np

        board = Board()
        self.restore_board(board)
        wav_file = None
        wav_raw = None
        wav_frames = 0
        wav_rate = 16000
        selected_pair = None
        started_audio = False
        try:
            self.client = cdp = CDPClient(self.ws_url)
            if self.stop.is_set():
                return
            cdp.session = self.session_id
            cdp.enable()
            missing = time.monotonic()
            val = None
            while not self.stop.is_set():
                val = cdp.player(self.requested_speed, probe=True, resume_time=self.resume_time)
                if val and cdp.selected:
                    break
                self.player_state = "login" if cdp.login_state() else "missing"
                if time.monotonic() - missing > 7:
                    self.error_kind = "login_expired" if self.player_state == "login" else "player_missing"
                    raise Problem("课程页登录可能已失效，请重新登录并选择课程页" if self.player_state == "login"
                                  else "未发现课程播放器，请检查标签页并重新选择课程页")
                self.stop.wait(0.4)
            if self.stop.is_set() or not val or not cdp.selected:
                return
            if val.get("ended"):
                raise Problem("视频已结束，请从头播放后再挂课")
            selected_pair = cdp.selected
            index = val["index"]
            self._eval_player_audio(cdp, selected_pair, {
                "op": "reserve", "id": self.session_id, "index": index,
                "speed": self.requested_speed or val.get("rate") or 1,
            })
            res = self._eval_player_audio(cdp, selected_pair, {
                "op": "start", "id": self.session_id, "index": index,
                "speed": self.requested_speed or val.get("rate") or 1,
            })
            started_audio = True
            sample_rate = int(res.get("sampleRate") or 16000)
            if sample_rate <= 0:
                raise Problem("播放器独立音轨采样率无效，请切回单课模式")
            wav_rate = sample_rate
            self.ready[0].set()
            last_shot = 0.0
            limit_frames = min(wav_rate * 120, 10_000_000)

            def flush_chunks(chunks):
                nonlocal wav_file, wav_raw, wav_frames
                if not chunks:
                    self.level = 0
                    return
                pcm_parts = [base64.b64decode(item, validate=True) for item in chunks]
                pcm_bytes = b"".join(pcm_parts)
                if not pcm_bytes:
                    return
                samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float64)
                if samples.size:
                    self.level = round(min(1.0, float(np.sqrt(np.mean(samples ** 2))) / 8192.0), 3)
                    self.last_audio_at = time.monotonic()
                if wav_file is None or wav_frames >= limit_frames:
                    if wav_file is not None:
                        wav_file.close()
                        wav_raw.close()
                        wav_file = wav_raw = None
                        wav_frames = 0
                    start = max(self.elapsed_offset, self.elapsed() - len(samples) / wav_rate)
                    _, wav_raw = open_exclusive_media(self.directory, "audio", int(start * 1000), ".wav")
                    wav_file = wave.open(wav_raw, "wb")
                    wav_file.setparams((1, 2, wav_rate, 0, "NONE", "NONE"))
                wav_file.writeframes(pcm_bytes)
                wav_frames += len(samples)

            self.observe(res)
            flush_chunks(res.get("chunks") or [])
            while not self.stop.is_set():
                op = "pull"
                speed_arg = None
                try:
                    cmd, arg = self._commands.get_nowait()
                    op, speed_arg = cmd, arg
                except queue.Empty:
                    pass
                payload = {"op": op, "id": self.session_id}
                if speed_arg is not None:
                    payload["speed"] = speed_arg
                res = self._eval_player_audio(cdp, selected_pair, payload)
                self.observe(res)
                flush_chunks(res.get("chunks") or [])
                if res.get("ended"):
                    if not self.ready[1].is_set():
                        raise Problem("视频已结束，请从头播放后再挂课")
                    self.ended = True
                    self.stop.set()
                    return
                now = time.monotonic()
                shot_interval = 1.0 / max(1.0, min(4.0, float(self.actual_rate or 1.0)))
                if now - last_shot >= shot_interval:
                    shot = cdp.call("Page.captureScreenshot", {"format": "jpeg", "quality": 90})
                    raw = base64.b64decode(shot["data"])
                    frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        raise ValueError("screenshot decode failed")
                    self.sample(board, frame)
                    last_shot = now
                    self.ready[1].set()
                self.stop.wait(0.25)
        except (OSError, WebSocketException, ValueError, KeyError, cv2.error, Problem) as exc:
            if not self.stop.is_set():
                self.error = str(exc) if isinstance(exc, Problem) else "独立音轨采集或截图失败，请切回单课模式后重试"
                if self.error_kind is None:
                    self.error_kind = "audio_device"
                self.stop.set()
        finally:
            if wav_file is not None:
                try:
                    wav_file.close()
                except Exception:
                    pass
            if wav_raw is not None:
                try:
                    wav_raw.close()
                except Exception:
                    pass
            client, self.client = self.client, None
            if client:
                if started_audio and selected_pair:
                    try:
                        self._eval_player_audio(client, selected_pair, {"op": "close", "id": self.session_id})
                    except Exception:
                        pass
                try:
                    client.close()
                except Exception:
                    pass
