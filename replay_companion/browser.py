"""Managed local browser session (persistent profile) and background CDP capture."""
import base64
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import quote, urlsplit

from websockets.sync.client import connect
from websockets.exceptions import WebSocketException

import cv2
import httpx
import numpy as np

from .capture import Board, Capture
from .provider import DEFAULT_BROWSER_URL, Problem

STUDENT_HOME = "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/home.htm"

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
    if u.hostname not in ("ylb.cpu.edu.cn", "skt.cpu.edu.cn"):
        return None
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


class BrowserManager:
    def __init__(self, profile_dir: Path):
        self.profile_dir = profile_dir.resolve()
        self.lock = threading.Lock()
        self.port = None
        self.proc = None
        self.loading_since = {}
        self.retried = set()

    def _alive(self):
        # Chromium writes both a port and a per-instance browser ID for port 0.
        try:
            port, path = (self.profile_dir / "DevToolsActivePort").read_text("utf8").splitlines()[:2]
            base = f"http://127.0.0.1:{int(port)}"
            info = httpx.get(base + "/json/version", timeout=1, trust_env=False).json()
            if path.startswith("/devtools/browser/") and urlsplit(info["webSocketDebuggerUrl"]).path == path:
                self.port = int(port)
                return True
        except (OSError, ValueError, KeyError, TypeError, httpx.HTTPError):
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
            state = portal_state(item.get("url", ""))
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
        state = next(key for key in ("library", "home", "loading") if key in candidates)
        item = candidates[state]
        tab = item["id"]
        # Retry only the stalled callback. Never reload a ticket or replace a login form.
        retry = (state == "loading" and tab not in self.retried
                 and now - waiting[tab] >= 60 and len(waiting) == 1)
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
                        "document.readyState === 'complete' && performance.now() >= 60000 && "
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

    def _pages(self):
        res = httpx.get(f"http://127.0.0.1:{self.port}/json/list", timeout=3, trust_env=False)
        res.raise_for_status()
        return [item for item in res.json() if item.get("type") == "page" and item.get("webSocketDebuggerUrl")]

    def open(self, url=""):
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
                    if url == DEFAULT_BROWSER_URL and self._portal(self._pages(), focus=True):
                        return self._tabs_unlocked()
                    httpx.put(f"http://127.0.0.1:{self.port}/json/new?{quote(url, safe='')}",
                              timeout=3, trust_env=False).raise_for_status()
                except httpx.HTTPError:
                    raise Problem("无法新建标签页，请重新打开专用浏览器") from None
            return self._tabs_unlocked()

    def _tabs_unlocked(self, selected=None):
        try:
            pages = self._pages()
            tabs = []
            for item in pages:
                title = item.get("title") or ""
                rank = tab_rank(item.get("url", ""), title)
                if rank is None:
                    continue
                if selected is not None and item["id"] == selected:
                    return item["webSocketDebuggerUrl"]
                tabs.append(dict(id=item["id"], title=title[:100] or "课程页面", rank=rank))
            if selected is None:
                portal = self._portal(pages)
                return dict(running=True, tabs=sorted(tabs, key=lambda t: -t["rank"]), portal=portal)
        except (httpx.HTTPError, ValueError, KeyError):
            raise Problem("无法读取浏览器标签页，请重新打开云课堂") from None
        raise Problem("课程页已关闭或需要重新登录，请重新选课")

    def tabs(self):
        with self.lock:
            return self._tabs_unlocked() if self._alive() else dict(running=False, tabs=[], portal=None)

    def resolve(self, tab_id):
        with self.lock:
            if not tab_id or not self._alive():
                raise Problem("请先打开云课堂并选择录播页")
            return self._tabs_unlocked(tab_id)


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

    def observe(self, val):
        self.decoded_frames = val.get("decoded")
        self.video_time = val["currentTime"]
        self.video_duration = val["duration"]
        self.actual_rate = val["rate"]
        self.paused = val["paused"]
        self.ready_state = val.get("ready", 0)
        self.buffering = not self.paused and self.ready_state <= 2 and val.get("network") == 2
        self.player_state = "ready"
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
