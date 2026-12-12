"""Managed local browser session (persistent profile) and background CDP capture."""
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import cv2
import httpx
import numpy as np

from .capture import Board, Capture
from .provider import Problem

VIDEO_CONTROL_JS = r"""
(() => {
  const speed = __SPEED__;
  const collect = (doc, list) => {
    try {
      for (const v of doc.querySelectorAll('video')) list.push(v);
      for (const f of doc.querySelectorAll('iframe')) {
        try {
          if (f.contentDocument) collect(f.contentDocument, list);
        } catch {}
      }
    } catch {}
  };
  const videos = [];
  collect(document, videos);
  if (!videos.length) {
    return {found: false, currentTime: 0, duration: 0, ended: false, paused: true, title: document.title || ''};
  }
  let primary = videos[0];
  let bestDur = Number.isFinite(primary.duration) ? primary.duration : 0;
  for (const v of videos) {
    const d = Number.isFinite(v.duration) ? v.duration : 0;
    if (d > bestDur) { primary = v; bestDur = d; }
    try {
      if (Math.abs((v.playbackRate || 1) - speed) > 0.05) v.playbackRate = speed;
      if (v.paused && !v.ended && v.readyState >= 2) {
        const p = v.play();
        if (p && p.catch) p.catch(() => {});
      }
    } catch {}
  }
  const dur = Number.isFinite(primary.duration) ? primary.duration : 0;
  const cur = Number.isFinite(primary.currentTime) ? primary.currentTime : 0;
  const ended = Boolean(primary.ended || (dur > 10 && cur >= dur - 1.0 && primary.paused));
  return {
    found: true,
    count: videos.length,
    currentTime: Math.round(cur * 10) / 10,
    duration: Math.round(dur * 10) / 10,
    ended,
    paused: Boolean(primary.paused),
    title: document.title || '',
  };
})()
"""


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


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BrowserManager:
    """Launch and track a local Edge/Chrome instance with a persistent user profile."""
    def __init__(self, profile_dir: Path):
        self.profile_dir = profile_dir
        self.port = None
        self.proc = None
        self.lock = threading.Lock()

    def _alive(self):
        if not self.port:
            return False
        try:
            r = httpx.get(f"http://127.0.0.1:{self.port}/json/version", timeout=1.5, trust_env=False)
            return r.is_success
        except Exception:
            return False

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
                self.port = _free_port()
                cmd = [
                    exe,
                    f"--remote-debugging-port={self.port}",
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
                    time.sleep(0.25)
                if not self._alive():
                    raise Problem("浏览器启动超时，请先关闭旧的调试浏览器窗口后重试")
            elif url:
                try:
                    httpx.put(f"http://127.0.0.1:{self.port}/json/new?{url}", timeout=3, trust_env=False)
                except Exception:
                    pass
            return {"port": self.port, "tabs": self._tabs_unlocked()}

    def _tabs_unlocked(self):
        if not self._alive():
            return []
        try:
            r = httpx.get(f"http://127.0.0.1:{self.port}/json/list", timeout=3, trust_env=False)
            if not r.is_success:
                return []
            tabs = []
            for item in r.json():
                if item.get("type") != "page":
                    continue
                ws = item.get("webSocketDebuggerUrl")
                url = item.get("url", "")
                if not ws or url.startswith(("devtools://", "chrome-extension://", "edge://")):
                    continue
                tabs.append({
                    "id": item.get("id", ""),
                    "title": (item.get("title") or url or "未命名标签页")[:120],
                    "url": url[:300],
                    "wsUrl": ws,
                })
            return tabs
        except Exception:
            return []

    def tabs(self):
        with self.lock:
            return {"running": self._alive(), "tabs": self._tabs_unlocked()}


class CDPClient:
    """Minimal RFC 6455 WebSocket client for localhost Chrome DevTools Protocol."""
    def __init__(self, ws_url: str, timeout=15.0):
        parsed = urlsplit(ws_url)
        if parsed.scheme != "ws" or parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
            raise Problem("无效的本机浏览器调试地址")
        self.sock = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = bytearray()
        self._id = 0
        key = base64.b64encode(os.urandom(16)).decode()
        path = parsed.path + ("?" + parsed.query if parsed.query else "")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        header = self._read_until(b"\r\n\r\n")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        if b" 101 " not in header.split(b"\r\n", 1)[0] or expected.encode() not in header:
            self.close()
            raise Problem("连接浏览器标签页失败，请刷新标签页后重试")

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise OSError("websocket closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _read_until(self, marker):
        while True:
            idx = self._buf.find(marker)
            if idx != -1:
                end = idx + len(marker)
                out = bytes(self._buf[:end])
                del self._buf[:end]
                return out
            chunk = self.sock.recv(4096)
            if not chunk:
                raise OSError("handshake closed")
            self._buf.extend(chunk)

    def _send_frame(self, payload: bytes, opcode=0x1):
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self):
        fragments = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = b1 & 0x80
            opcode = b1 & 0x0F
            masked = b2 & 0x80
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            data = self._read_exact(length)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                raise OSError("websocket closed by peer")
            if opcode == 0x9:
                self._send_frame(data, opcode=0xA)
                continue
            if opcode == 0xA:
                continue
            fragments.append(data)
            if fin:
                return b"".join(fragments).decode("utf-8")

    def call(self, method: str, params=None):
        self._id += 1
        req_id = self._id
        self._send_frame(json.dumps({"id": req_id, "method": method, "params": params or {}}).encode("utf-8"))
        while True:
            msg = json.loads(self._recv_message())
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise Problem("浏览器页面执行失败：" + str(msg["error"].get("message", "")))
                return msg.get("result", {})

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class BrowserCapture(Capture):
    """Capture tab frames via CDP in background + WASAPI loopback audio."""
    def __init__(self, directory, ws_url, speed=2, on_ended=None):
        super().__init__(directory, [0, 0, 1280, 720])
        self.ws_url = ws_url
        self.speed = speed
        self.on_ended = on_ended
        self.video_time = 0.0
        self.video_duration = 0.0
        self.ended = False

    def video(self):
        cdp = CDPClient(self.ws_url, timeout=15.0)
        board = Board()
        script = VIDEO_CONTROL_JS.replace("__SPEED__", str(self.speed))
        try:
            self.ready[1].set()
            while not self.stop.is_set():
                try:
                    eval_res = cdp.call("Runtime.evaluate", {"expression": script, "returnByValue": True})
                    val = (eval_res.get("result") or {}).get("value") or {}
                    if val.get("found"):
                        self.video_time = float(val.get("currentTime") or 0)
                        self.video_duration = float(val.get("duration") or 0)
                        if val.get("ended"):
                            self.ended = True
                            self.stop.set()
                            if self.on_ended:
                                threading.Thread(target=self.on_ended, daemon=True).start()
                            break
                    shot = cdp.call("Page.captureScreenshot", {"format": "jpeg", "quality": 90})
                    raw = base64.b64decode(shot["data"])
                    frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is not None:
                        result = board.sample(frame, self.elapsed())
                        if result:
                            stamp, best = result
                            path = self.directory / f"board-{int(stamp * 1000):012}.jpg"
                            path.write_bytes(cv2.imencode(".jpg", best, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes())
                            self.board_count += 1
                except Problem as exc:
                    self.error = str(exc)
                    self.stop.set()
                    break
                except Exception:
                    self.error = "浏览器标签页连接已断开，请确认课程页面未被关闭"
                    self.stop.set()
                    break
                self.stop.wait(1.0)
        finally:
            cdp.close()
