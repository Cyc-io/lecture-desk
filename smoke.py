"""Offline integration test. No screen, audio device, external API or real key."""
import json
import io
import av
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import cv2
import httpx
import numpy as np

from replay_companion.__main__ import make_server
from replay_companion.capture import Board, Capture
from replay_companion.engine import read, save
from replay_companion.browser import BrowserCapture, CDPClient, tab_rank
from replay_companion.provider import DEFAULT_BROWSER_URL, INVALID_ENTRIES


class FakeCapture(Capture):
    def audio(self):
        (self.directory / "audio-000000000000.wav").write_bytes(b"RIFF" + bytes(100))
        self.ready[0].set()
        self.stop.wait()

    def video(self):
        image = np.random.default_rng(42).integers(0, 256, (180, 320, 3), dtype=np.uint8)
        board = Board()
        for i in range(3):
            result = board.sample(image, i)
        (self.directory / "board-000000000000.jpg").write_bytes(cv2.imencode(".jpg", result[1])[1].tobytes())
        self.ready[1].set()
        self.stop.wait()


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200 if self.path.endswith("/models") else 404)
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"summary"}]}')

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers.get("Authorization"), body))
        content = json.loads(body)["messages"][0]["content"]
        rejected = isinstance(content, list) and getattr(self.server, "reject", False)
        result = {"choices": [{"message": {"content": "# Result\n\n$x^2$"}}]}
        self.send_response(400 if rejected else 200)
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


class Smoke(unittest.TestCase):
    def video(self):
        buf = io.BytesIO()
        with av.open(buf, "w", format="mp4") as output:
            video = output.add_stream("mpeg4", rate=2)
            video.width, video.height = 320, 180
            audio = output.add_stream("aac", rate=16000)
            audio.layout = "mono"
            image = np.random.default_rng(42).integers(0, 256, (180, 320, 3), dtype=np.uint8)
            for i in range(10):
                output.mux(video.encode(av.VideoFrame.from_ndarray(image, format="rgb24")))
                frame = av.AudioFrame.from_ndarray(np.zeros((1, 8000), dtype=np.int16), layout="mono")
                frame.sample_rate = 16000
                frame.pts = i * 8000
                output.mux(audio.encode(frame))
            output.mux(video.encode())
            output.mux(audio.encode())
        return buf.getvalue()

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    @patch("replay_companion.engine.Capture", FakeCapture)
    @patch("replay_companion.engine.transcribe", return_value=["[0.00s] speech"])
    def test_round_trip(self, local_asr):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        stub.calls = []
        url = self.serve(stub) + "/custom/v1"
        server, engine, state = make_server(home, 0)
        self.addCleanup(engine.stop)
        base = self.serve(server)
        client = httpx.Client(base_url=base, trust_env=False)
        self.addCleanup(client.close)
        self.assertIn("课堂实录", client.get("/").text)
        self.assertIn("data:font/woff2", client.get("/math.css").text)
        self.assertEqual(client.get("/data/config.json").status_code, 404)
        self.assertEqual(client.post("/api/init", json={}).status_code, 403)
        client.headers.update({"Origin": base, "X-Lecture": "1"})

        def api(action, **payload):
            response = client.post("/api/" + action, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn("dummy-secret", response.text)
            return response.json()

        self.assertIn("math", api("init")["presets"])
        settings = dict(baseURL=url, apiKey="dummy-secret", model="summary", vision=False)
        self.assertTrue(api("settings", **settings)["settings"]["hasKey"])
        self.assertEqual(client.post("/api/settings", json={**settings, "baseURL": "file:///tmp"}).status_code, 400)
        with patch("replay_companion.__main__.sys") as platform:
            platform.platform = "win32"
            self.assertTrue(api("start", course="Demo", region=[0, 0, 320, 180], preset="math")["recording"])
        self.assertEqual(len(api("bookmark")["session"]["bookmarks"]), 1)
        self.assertFalse(api("stop")["recording"])
        ref = dict(course="Demo", sessionId=api("courses")[0]["sessionId"])
        note = api("generate", **ref, baseURL=url, model="summary", vision=settings["vision"])
        self.assertEqual(note["report"], "# Result\n\n$x^2$")
        self.assertEqual(api("detail", **ref)["note"], note)
        self.assertEqual(len(stub.calls), 1)
        self.assertTrue(note["frames"][0]["jpegBase64"])
        self.assertNotIn(b"image_url", stub.calls[0][2])
        self.assertEqual(api("models", baseURL=url)["models"], ["summary"])
        settings.update(apiKey="", vision=True)
        api("settings", **settings)
        api("generate", **ref, baseURL=url, model="summary", vision=settings["vision"])
        self.assertIn(b"data:image/jpeg;base64,", stub.calls[1][2])
        stub.reject = True
        fallback = api("generate", **ref, baseURL=url, model="summary", vision=settings["vision"])
        self.assertIn("回退", fallback["warning"])
        self.assertIn(b"image_url", stub.calls[2][2])
        self.assertNotIn(b"image_url", stub.calls[3][2])
        local_asr.assert_called_once()
        for path, auth, body in stub.calls:
            self.assertEqual(path, "/custom/v1/chat/completions")
            self.assertEqual(auth, "Bearer dummy-secret")
            self.assertEqual(json.loads(body)["model"], "summary")
            self.assertIn(b"speech", body)
            self.assertNotIn(b"audio", body)
        api("settings", **{**settings, "apiKey": "", "baseURL": url + "/other"})
        self.assertEqual(read(home / "config.json")["apiKey"], "")
        headers = {"X-Video": json.dumps({"course": "Film", "preset": "general"})}
        self.assertEqual(client.post("/api/file", headers=headers, content=b"bad").status_code, 400)
        for url in ["https://127.0.0.1/test", "http://example.org/", "https://example.org/#ticket"]:
            self.assertEqual(client.post("/api/link", json=dict(course="Film", preset="general", url=url)).status_code, 400)
        movie = self.video()
        response = client.post("/api/file", headers=headers, content=movie)
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()
        self.assertAlmostEqual(item["duration"], 5, delta=.15)
        self.assertGreater(item["boardCount"], 0)
        self.assertTrue(list((home / "notes" / item["sessionId"]).glob("audio-*.wav")))
        with patch("replay_companion.video.http.client.HTTPSConnection") as https, patch(
                "replay_companion.video.getaddrinfo", return_value=[(0,0,0,0,("8.8.8.8",443))]):
            res = https.return_value.getresponse.return_value.__enter__.return_value
            res.status, res.length, res.read.side_effect = 200, len(movie), io.BytesIO(movie).read
            api("link", course="Remote", preset="math", url="https://example.org/sample.mp4")
        self.assertEqual(len(api("courses")), 3)
        self.assertEqual(len(stub.calls), 4)

    def test_migration(self):
        for bad in INVALID_ENTRIES:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                save(path, dict(baseURL="https://example.org/v1", textModel="old", browserUrl=bad,
                                asrApiKey="unused", vlApiKey="unused", apiKey="keep"))
                server, _, _ = make_server(path.parent, 0)
                server.server_close()
                self.assertEqual(read(path), dict(baseURL="https://example.org/v1", model="old",
                                                 vision=False, apiKey="keep", browserUrl=DEFAULT_BROWSER_URL))

    def test_portal_transitions(self):
        from replay_companion.browser import BrowserManager
        browser = BrowserManager(Path("unused"))
        page = "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/"
        with patch.object(browser, "_alive", return_value=True), patch("replay_companion.browser.httpx.get") as get:
            for route, state in [("loadingPage.htm?ticket=private", "loading"), ("home.htm", "home"),
                                 ("replay.htm", None)]:
                get.return_value.json.return_value = [dict(type="page", title="云课堂", url=page + route,
                                                          id="1", webSocketDebuggerUrl="ws://127.0.0.1:123")]
                result = browser.tabs()
                self.assertEqual(result["portal"], state)
                self.assertEqual(len(result["tabs"]), int(state is None))
                self.assertNotIn("private", str(result))

    def test_stalled_callback(self):
        from replay_companion.browser import BrowserManager, STUDENT_HOME
        manager = BrowserManager(Path("unused"))
        page = dict(id="one", url=STUDENT_HOME.split("#")[0] + "#/loadingPage.htm?ticket=private",
                    webSocketDebuggerUrl="ws://127.0.0.1:123")
        with patch("replay_companion.browser.CDPClient") as client, patch(
                "replay_companion.browser.time.monotonic") as now:
            now.return_value = 0
            self.assertEqual(manager._portal([page]), "loading")
            client.assert_not_called()
            now.return_value = 61
            client.return_value.call.side_effect = [{"result": {"value": True}}, {}]
            self.assertEqual(manager._portal([page]), "recovering")
            client.return_value.call.assert_called_with("Page.navigate", {"url": STUDENT_HOME})
            self.assertNotIn("private", str(client.mock_calls))
            self.assertEqual(manager._portal([page]), "stalled")
            client.assert_called_once()
            self.assertEqual(manager._portal([dict(page, url=STUDENT_HOME)]), "home")

    def test_tab_selection(self):
        for url in ["about:blank", "https://skt.cpu.edu.cn/ssoserver/mistake", "https://id.cpu.edu.cn/",
                    "https://ylb.cpu.edu.cn/#/login"]:
            self.assertIsNone(tab_rank(url, ""))
        self.assertGreater(tab_rank("https://skt.cpu.edu.cn/video", "播放"),
                           tab_rank("https://ylb.cpu.edu.cn/", "首页"))

    def test_cdp_frames(self):
        from websockets.sync.server import serve

        def handle(ws):
            for _ in range(2):
                req = json.loads(ws.recv())
                ws.ping()
                ws.send(['{"id":', str(req["id"]), ',"result":{"ok":true}}'])

        with serve(handle, "127.0.0.1", 0) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            client = CDPClient(f"ws://127.0.0.1:{server.socket.getsockname()[1]}/test")
            try:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(2) as pool:
                    self.assertEqual(list(pool.map(client.call, ["A", "B"])), [{"ok": True}] * 2)
            finally:
                client.close()
                server.shutdown()

    def test_multitrack_clock(self):
        from replay_companion.browser import player_rank
        from replay_companion.engine import Engine
        from replay_companion.provider import DEFAULTS
        main = dict(duration=2635.024, currentTime=1376.147, rate=1, muted=False, paused=True,
                    ended=False, ready=4, visible=True, tracked=False)
        slides = dict(main, muted=True, currentTime=1371.96)
        standby = dict(slides, rate=2, duration=2637.05, currentTime=0)
        self.assertIs(max([standby, slides, main], key=player_rank), main)
        with tempfile.TemporaryDirectory() as tmp:
            engine = Engine(Path(tmp), DEFAULTS)
            cap = BrowserCapture(Path(tmp), "fake", speed=2)
            engine.capture = cap
            engine.session = dict(bookmarks=[], requestedSpeed=2)
            cap.observe(dict(main, paused=False))
            with patch.object(cap, "elapsed", return_value=12):
                status = engine.bookmark()
            self.assertEqual(status["videoTime"], 1376.147)
            self.assertEqual(status["elapsed"], 12)
            self.assertEqual(status["session"]["bookmarks"], [12])
            self.assertEqual(status["playbackRate"], 1)
            self.assertIn("实际 1×", status["warning"])
            saved = read(Path(tmp) / "session.json")
            self.assertEqual((saved["requestedSpeed"], saved["speed"], saved["duration"]), (2, 1, 12))
            cap.observe(dict(main, rate=1.5, currentTime=1382, paused=False))
            self.assertEqual(engine.status()["session"]["speed"], 1.5)
            cap.observe(dict(main, paused=True, currentTime=1382))
            self.assertTrue(engine.status()["paused"])
            self.assertEqual(engine.status()["videoTime"], 1382)

    def test_player_follows_manual_rate(self):
        from unittest.mock import MagicMock
        cdp = CDPClient.__new__(CDPClient)
        cdp.pending, cdp.contexts, cdp.session = [], {(None, 42)}, "demo"
        base = dict(index=0, duration=90, currentTime=8, rate=1, muted=False, paused=False,
                    ended=False, ready=4, visible=True, tracked=False)
        tracked = dict(base, tracked=True)
        cdp.call = MagicMock(side_effect=[{"result": {"value": v}} for v in (
            [base], dict(tracked, rate=2), [tracked])])
        self.assertEqual(cdp.player(2)["rate"], 2)
        self.assertEqual(cdp.player(2)["rate"], 1)
        self.assertEqual(cdp.call.call_count, 3)

    def test_reconnect_and_cleanup(self):
        from unittest.mock import MagicMock
        first, second = MagicMock(), MagicMock()
        first.call.side_effect = TimeoutError()
        state = dict(currentTime=1, duration=3, ended=False, paused=False, muted=False, rate=2)
        first.player.return_value = state
        second.player.side_effect = [state, dict(state, ended=True)]
        import base64
        image = cv2.imencode(".jpg", np.zeros((80, 120, 3), np.uint8))[1]
        second.call.return_value = {"data": base64.b64encode(image)}
        with tempfile.TemporaryDirectory() as tmp, patch("replay_companion.browser.CDPClient",
                                                       side_effect=[first, second]):
            cap = BrowserCapture(Path(tmp), "fake")
            cap.video()
            self.assertTrue(cap.ended)
            self.assertIsNone(cap.error)
            for client in (first, second):
                client.enable.assert_called_once()
                client.close.assert_called_once()

    def test_asr_failure(self):
        from replay_companion.engine import Engine
        from replay_companion.provider import DEFAULTS, Problem
        with tempfile.TemporaryDirectory() as tmp, patch("replay_companion.engine.Capture", FakeCapture):
            engine = Engine(Path(tmp), DEFAULTS)
            engine.start("demo", [0, 0, 320, 180])
            sid = engine.stop()["session"]["sessionId"]
            with patch("replay_companion.engine.transcribe", side_effect=Problem("本地转写失败")):
                with self.assertRaisesRegex(Problem, "本地转写失败.*重试"):
                    engine.generate("demo", sid)
            self.assertFalse(engine.generation.locked())
            self.assertIsNone(engine.detail("demo", sid)["note"])

    def test_failed_start_cleanup(self):
        from replay_companion.engine import Engine
        from replay_companion.provider import DEFAULTS, Problem

        class Broken(FakeCapture):
            def video(self):
                raise OSError()

        with tempfile.TemporaryDirectory() as tmp, patch("replay_companion.engine.Capture", Broken):
            engine = Engine(Path(tmp), DEFAULTS)
            with self.assertRaises(Problem):
                engine.start("demo", [0, 0, 320, 180])
            self.assertFalse(engine.status()["recording"])
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_auto_stop(self):
        from replay_companion.engine import Engine
        from replay_companion.provider import DEFAULTS
        ended = threading.Event()
        generated = threading.Event()

        class Player(BrowserCapture):
            audio = FakeCapture.audio

            def video(self):
                self.ready[1].set()
                ended.wait(2)
                self.ended = True
                self.stop.set()

        with tempfile.TemporaryDirectory() as tmp, patch("replay_companion.engine.BrowserCapture", Player):
            engine = Engine(Path(tmp), DEFAULTS)
            with patch.object(engine, "generate", side_effect=lambda *a: generated.set()) as generate:
                session = engine.start_browser("demo", "fake", autoGenerate=True)["session"]
                ended.set()
                self.assertTrue(generated.wait(3))
                self.assertFalse(engine.stop()["recording"])
                generate.assert_called_once_with("demo", session["sessionId"], DEFAULTS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
