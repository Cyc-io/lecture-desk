"""Offline integration test. No screen, audio device, external API or real key."""
import json
import io
import struct
import av
import tempfile
import threading
import unittest
import wave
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
        path = self.directory / f"audio-{int(self.elapsed() * 1000):012}.wav"
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            output.writeframes(np.zeros(16000, dtype=np.int16).tobytes())
        self.ready[0].set()
        self.stop.wait()

    def video(self):
        image = np.random.default_rng(42).integers(0, 256, (180, 320, 3), dtype=np.uint8)
        board = Board()
        self.restore_board(board)
        for _ in range(3):
            self.sample(board, image)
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
    def setUp(self):
        # Never display synthetic notifications on the developer's desktop.
        toast = patch("replay_companion.notifications.NotificationManager._toast", return_value=False)
        toast.start()
        self.addCleanup(toast.stop)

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
        self.assertIn("/math-fonts/", client.get("/math.css").text)
        font = client.get("/math-fonts/KaTeX_Main-Regular.woff2")
        self.assertTrue(font.content.startswith(b"wOF2"))
        self.assertIn("immutable", font.headers["cache-control"])
        self.assertEqual(client.get("/api/init").headers["cache-control"], "no-store")
        self.assertEqual(client.get("/data/config.json").status_code, 404)
        self.assertEqual(client.post("/api/init", json={}).status_code, 403)
        client.headers.update({"Origin": base, "X-Lecture": "1"})

        def api(action, **payload):
            response = client.post("/api/" + action, json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn("dummy-secret", response.text)
            return response.json()

        self.assertIn("math", api("init")["presets"])
        status = api("status")
        self.assertEqual(status["health"]["state"], "healthy")
        self.assertIn("freeBytes", status["storage"])
        self.assertEqual(status["recoveries"], [])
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
        self.assertIn("# Result\n\n$x^2$", note["report"])
        self.assertIn("intelligence", note)
        self.assertEqual(api("detail", **ref)["note"]["report"], note["report"])
        self.assertGreaterEqual(len(stub.calls), 2)
        self.assertTrue(note["frames"][0]["jpegBase64"])
        self.assertNotIn(b"image_url", stub.calls[0][2])
        self.assertIn(b"speech", stub.calls[0][2])
        self.assertEqual(api("models", baseURL=url)["models"], ["summary"])
        settings.update(apiKey="", vision=True)
        api("settings", **settings)
        calls_before_vision = len(stub.calls)
        api("generate", **ref, baseURL=url, model="summary", vision=settings["vision"], forceRefresh=True)
        self.assertTrue(any(b"data:image/jpeg;base64," in body for _, _, body in stub.calls[calls_before_vision:]))
        stub.reject = True
        calls_before_reject = len(stub.calls)
        fallback = api("generate", **ref, baseURL=url, model="summary", vision=settings["vision"], forceRefresh=True)
        self.assertRegex(fallback["warning"], r"回退|退回")
        self.assertTrue(any(b"image_url" in body for _, _, body in stub.calls[calls_before_reject:]))
        self.assertTrue(any(b"image_url" not in body for _, _, body in stub.calls[calls_before_reject:]))
        local_asr.assert_called_once()
        for path, auth, body in stub.calls:
            self.assertEqual(path, "/custom/v1/chat/completions")
            self.assertEqual(auth, "Bearer dummy-secret")
            self.assertEqual(json.loads(body)["model"], "summary")
            self.assertNotIn(b"audio", body)
        saved_with_key = read(home / "config.json")
        self.assertNotIn("apiKey", saved_with_key)
        self.assertTrue(saved_with_key.get("apiKeyEncrypted"))
        api("settings", **{**settings, "apiKey": "", "baseURL": url + "/other"})
        saved_cleared = read(home / "config.json")
        self.assertEqual(saved_cleared.get("apiKey", ""), "")
        self.assertNotIn("apiKeyEncrypted", saved_cleared)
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

    def test_migration(self):
        for bad in INVALID_ENTRIES:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                save(path, dict(baseURL="https://example.org/v1", textModel="old", browserUrl=bad,
                                asrApiKey="unused", vlApiKey="unused", apiKey="keep"))
                server, _, _ = make_server(path.parent, 0)
                try:
                    migrated = read(path)
                    self.assertEqual(migrated["baseURL"], "https://example.org/v1")
                    self.assertEqual(migrated["model"], "old")
                    self.assertEqual(migrated["vision"], False)
                    self.assertEqual(migrated["browserUrl"], DEFAULT_BROWSER_URL)
                    self.assertNotIn("textModel", migrated)
                    self.assertNotIn("asrApiKey", migrated)
                    self.assertNotIn("vlApiKey", migrated)
                    # Legacy plaintext apiKey is preserved until explicit user migration.
                    self.assertEqual(migrated["apiKey"], "keep")
                    if server.key_store is not None:
                        self.assertTrue(server.key_store.public_status()["needsMigration"])
                        server.key_store.migrate_legacy_config()
                        after = read(path)
                        self.assertNotIn("apiKey", after)
                        self.assertTrue(after["apiKeyEncrypted"])
                        self.assertEqual(server.key_store.read(), "keep")
                finally:
                    server.server_close()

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

    def test_recording_health_ignores_static_slides_and_user_pause(self):
        from replay_companion.health import HealthMonitor

        monitor = HealthMonitor({"video_stall_seconds": 2, "audio_silence_seconds": 2,
                                 "black_screen_seconds": 2, "confirmations": 1})
        sample = dict(source="browser", paused=False, buffering=False, player_state="ready",
                      audio_level=.2, brightness=80)
        for now in range(8):
            result = monitor.update({**sample, "video_time": float(now)}, now=now)
            self.assertEqual(result["state"], "healthy")
        for now in (20, 40, 60):
            result = monitor.update({**sample, "paused": True, "video_time": 7.0,
                                     "audio_level": 0, "brightness": 0}, now=now)
            self.assertEqual(result["state"], "healthy")
        result = monitor.update({**sample, "video_time": 8.0}, now=61)
        self.assertEqual(result["state"], "healthy")

    def test_recording_health_detects_stall_buffering_silence_login_and_black_screen(self):
        from replay_companion.health import HealthMonitor

        base = dict(source="browser", paused=False, player_state="ready", buffering=False,
                    audio_level=.2, brightness=60, video_time=10.0)
        stall = HealthMonitor({"video_stall_seconds": 2, "confirmations": 2})
        for now in range(4):
            result = stall.update(base, now=now)
        self.assertIn("video_stalled", [item["code"] for item in result["alerts"]])

        buffering = HealthMonitor({"network_buffer_seconds": 2, "confirmations": 2})
        for now in range(4):
            result = buffering.update({**base, "buffering": True}, now=now)
        codes = [item["code"] for item in result["alerts"]]
        self.assertIn("network_buffering", codes)
        self.assertNotIn("video_stalled", codes)

        silence = HealthMonitor({"audio_silence_seconds": 2, "confirmations": 2})
        for now in range(4):
            result = silence.update({**base, "video_time": float(now), "audio_level": 0}, now=now)
        self.assertIn("audio_silent", [item["code"] for item in result["alerts"]])

        login = HealthMonitor({"player_missing_seconds": 1, "confirmations": 1})
        login.update({**base, "player_state": "login"}, now=0)
        result = login.update({**base, "player_state": "login"}, now=1)
        self.assertIn("login_expired", [item["code"] for item in result["alerts"]])

        black = HealthMonitor({"black_screen_seconds": 2, "confirmations": 1})
        black.update({**base, "brightness": 0}, now=0)
        result = black.update({**base, "brightness": 0, "video_time": 11}, now=2)
        self.assertIn("black_screen", [item["code"] for item in result["alerts"]])

    def test_storage_preflight_forecast_and_safe_cache_cleanup(self):
        from types import SimpleNamespace
        from replay_companion.storage_monitor import StorageMonitor

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            notes = root / "notes"
            session = notes / ("a" * 32)
            models = root / "models"
            session.mkdir(parents=True)
            models.mkdir()
            audio = session / "audio-000000001000.wav"
            board = session / "board-000000002000.jpg"
            note = session / "note.json"
            audio.write_bytes(b"a" * 100)
            board.write_bytes(b"b" * 50)
            note.write_text("{}", encoding="utf-8")
            (session / "session.json").write_text("{}", encoding="utf-8")
            model = models / "model.onnx"
            partial = models / "partial.part"
            unrelated = models / "keep.json"
            model.write_bytes(b"m" * 200)
            partial.write_bytes(b"p" * 50)
            unrelated.write_bytes(b"k" * 10)
            monitor = StorageMonitor(root, notes, minimum_start_bytes=200,
                                     warning_free_bytes=1000, critical_free_bytes=100)

            with patch("replay_companion.storage_monitor.shutil.disk_usage",
                       return_value=SimpleNamespace(free=199)):
                with self.assertRaises(OSError):
                    monitor.before_start()

            with patch("replay_companion.storage_monitor.shutil.disk_usage",
                       return_value=SimpleNamespace(free=500)), patch(
                           "replay_companion.storage_monitor.time.monotonic", side_effect=[0, 5]):
                first = monitor.snapshot()
                audio.write_bytes(b"a" * 200)
                second = monitor.snapshot()
            self.assertEqual(first["state"], "low")
            self.assertEqual(second["categories"]["audio"], 200)
            self.assertEqual(second["categories"]["screenshots"], 50)
            self.assertEqual(second["writeBytesPerSecond"], 20)
            self.assertEqual(second["estimatedSeconds"], 20)

            preview = monitor.preview_cleanup()
            self.assertEqual(preview["totalBytes"], 250)
            self.assertEqual({item["name"] for item in preview["files"]}, {"model.onnx", "partial.part"})
            with self.assertRaises(ValueError):
                monitor.clear_preview("stale-token")
            self.assertEqual(monitor.clear_preview(preview["token"])["filesRemoved"], 2)
            self.assertTrue(audio.exists())
            self.assertTrue(note.exists())
            self.assertTrue((session / "session.json").exists())
            self.assertTrue(unrelated.exists())
            partial.write_bytes(b"preview")
            preview = monitor.preview_cleanup()
            partial.write_bytes(b"replaced after preview")
            self.assertEqual(monitor.clear_preview(preview["token"])["filesRemoved"], 0)
            self.assertTrue(partial.exists())

    def test_recovery_repairs_wav_and_resumes_browser_from_checkpoint(self):
        from replay_companion.engine import Engine
        from replay_companion.notifications import NotificationManager
        from replay_companion.provider import DEFAULTS
        from replay_companion.recovery import repair_session_wavs, repair_wav, scan_recoveries

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            damaged = root / "damaged.wav"
            with wave.open(str(damaged), "wb") as output:
                output.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                output.writeframes(np.zeros(160, dtype=np.int16).tobytes())
            contents = bytearray(damaged.read_bytes())
            struct.pack_into("<I", contents, 4, len(contents) + 12)
            struct.pack_into("<I", contents, 40, 320 + 12)
            damaged.write_bytes(contents)
            outcome = repair_wav(damaged)
            self.assertTrue(outcome["repaired"])
            with wave.open(str(damaged), "rb") as repaired:
                self.assertEqual((repaired.getnframes(), repaired.getframerate()), (160, 16000))
            unsupported = root / "unsupported.wav"
            unsupported.write_bytes(b"not a wave file" * 5)
            before = unsupported.read_bytes()
            self.assertFalse(repair_wav(unsupported)["frames"])
            self.assertEqual(unsupported.read_bytes(), before)

            notes = root / "notes"
            session_id = "b" * 32
            directory = notes / session_id
            directory.mkdir(parents=True)
            old_audio = directory / "audio-000000001000.wav"
            with wave.open(str(old_audio), "wb") as output:
                output.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                output.writeframes(np.zeros(16000, dtype=np.int16).tobytes())
            old_frame = np.full((100, 160, 3), 45, dtype=np.uint8)
            (directory / "board-000000002000.jpg").write_bytes(cv2.imencode(".jpg", old_frame)[1].tobytes())
            session = dict(course="resume demo", sessionId=session_id, preset="math",
                           createdAt="2026-12-01T10:00:00+08:00", duration=5.0,
                           speed=2, requestedSpeed=2, source="browser", playbackTime=42.5,
                           recordingState="recording", noteCompleted=False, bookmarks=[3.0],
                           browserDebugUrl="ws://localhost/private")
            save(directory / "session.json", session)
            pending = scan_recoveries(notes)
            self.assertEqual([item["sessionId"] for item in pending], [session_id])
            self.assertNotIn("browserDebugUrl", pending[0])
            self.assertEqual(repair_session_wavs(directory)["usable"], [
                next(item for item in repair_session_wavs(directory)["outcomes"]
                     if item["path"] == old_audio)])

            class ResumeCapture(BrowserCapture):
                def audio(self):
                    FakeCapture.audio(self)

                def video(self):
                    self.video_time = self.resume_time
                    self.actual_rate = self.requested_speed
                    self.paused = False
                    self.ready[1].set()
                    self.stop.wait()

            engine = Engine(notes, DEFAULTS, notification_manager=NotificationManager(enabled=False))
            with patch("replay_companion.engine.BrowserCapture", ResumeCapture):
                result = engine.resume_browser(session_id, "ws://localhost/devtools/page/demo")
                self.assertTrue(result["recording"])
                self.assertEqual(engine.capture.resume_time, 42.5)
                self.assertEqual(engine.capture.elapsed_offset, 6.0)
                saved = read(directory / "session.json")
                self.assertEqual(saved["playbackTime"], 42.5)
                self.assertEqual(saved["resumeCount"], 1)
                self.assertNotIn("browserDebugUrl", saved)
                self.assertEqual(len(saved["audioIndex"]), 2)
                self.assertEqual(saved["keyframeIndex"], ["board-000000002000.jpg"])
                engine.stop()
            self.assertEqual(scan_recoveries(notes), [])

    def test_cdp_resume_script_uses_checkpoint_once(self):
        from unittest.mock import MagicMock

        cdp = CDPClient.__new__(CDPClient)
        cdp.pending, cdp.contexts, cdp.session = [], {(None, 42)}, "resume"
        video = dict(index=0, duration=120, currentTime=7, rate=1, muted=False,
                     paused=True, ended=False, ready=4, visible=True, tracked=False)
        cdp.call = MagicMock(side_effect=[
            {"result": {"value": [video]}},
            {"result": {"value": dict(video, currentTime=42.5, tracked=True)}},
        ])
        result = cdp.player(2, resume_time=42.5)
        self.assertEqual(result["currentTime"], 42.5)
        expression = cdp.call.call_args_list[1].args[1]["expression"]
        self.assertIn("const resumeTime = 42.5;", expression)
        self.assertIn("v.currentTime = resumeTime", expression)

    def test_power_refcounts_stop_critical_task_and_release_shared_request(self):
        from replay_companion.engine import Engine
        from replay_companion.notifications import NotificationManager
        from replay_companion.power import PowerManager
        from replay_companion.provider import DEFAULTS
        import time

        class Backend:
            def __init__(self):
                self.starts = self.stops = 0

            def start(self):
                self.starts += 1
                return True

            def stop(self):
                self.stops += 1

        class MutableStorage:
            def __init__(self):
                self.state = "ok"

            def before_start(self):
                return 10 ** 9

            def snapshot(self, elapsed=0):
                return dict(freeBytes=10 ** 9, categories={}, writeBytesPerSecond=0,
                            estimatedSeconds=None, state=self.state, minimumStartBytes=0)

        backend = Backend()
        power = PowerManager(backend)
        with tempfile.TemporaryDirectory() as tmp, patch("replay_companion.engine.Capture", FakeCapture):
            root = Path(tmp)
            first_storage, second_storage = MutableStorage(), MutableStorage()
            first = Engine(root / "notes-a", DEFAULTS, storage_monitor=first_storage,
                           power_manager=power, notification_manager=NotificationManager(enabled=False))
            second = Engine(root / "notes-b", DEFAULTS, storage_monitor=second_storage,
                            power_manager=power, notification_manager=NotificationManager(enabled=False))
            first.start("first", [0, 0, 320, 180])
            second.start("second", [0, 0, 320, 180])
            self.assertEqual(power.references, 2)
            self.assertEqual(backend.starts, 1)
            first_storage.state = "critical"
            deadline = time.monotonic() + 4
            while first.capture is not None and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertIsNone(first.capture)
            self.assertEqual(power.references, 1)
            self.assertEqual(first.status()["health"]["alerts"][0]["code"], "disk_critical")
            self.assertEqual(len(first.status()["recoveries"]), 1)
            self.assertEqual(backend.stops, 0)
            second.stop()
            self.assertEqual(power.references, 0)
            self.assertEqual(backend.stops, 1)
            power.close()
            self.assertEqual(backend.stops, 1)

    def test_frame_counter_cooldown_and_terminal_errors(self):
        from replay_companion.health import HealthMonitor

        monitor = HealthMonitor(dict(frame_freeze_seconds=2, confirmations=2, cooldown_seconds=30))

        def sample(t, frames):
            return monitor.update(dict(source="browser", video_time=t, decoded_frames=frames,
                                       brightness=90, audio_level=.1), now=t)

        for now in range(6):
            self.assertEqual(sample(now, now + 1)["state"], "healthy")
        self.assertFalse(sample(7, 6)["alerts"])
        self.assertEqual(sample(8, 6)["events"][0]["code"], "video_frozen")
        self.assertEqual(sample(9, 7)["events"][0]["kind"], "recovered")
        sample(11, 7)
        result = sample(12, 7)
        self.assertTrue(result["alerts"])
        self.assertFalse(result["events"])
        for error, expected in (("audio_device", "audio_device"), ("screenshot", "screenshot_failed"),
                                ("player_missing", "player_missing"), ("login_expired", "login_expired")):
            monitor.reset()
            state = monitor.update(dict(error_kind=error, terminal_error=True), now=0)
            self.assertEqual(state["alerts"][0]["code"], expected)
            self.assertEqual(state["state"], "error")

    def test_power_backend_requests_system_only(self):
        from unittest.mock import MagicMock
        from replay_companion.power import _WindowsPowerBackend
        api = MagicMock()
        api.PowerCreateRequest.return_value = 821
        with patch("replay_companion.power.sys.platform", "win32"), patch(
                "replay_companion.power.ctypes.WinDLL", return_value=api, create=True):
            backend = _WindowsPowerBackend()
            self.assertTrue(backend.start())
            backend.stop()
            backend.stop()
        api.PowerSetRequest.assert_called_once_with(821, 1)
        api.PowerClearRequest.assert_called_once_with(821, 1)
        api.CloseHandle.assert_called_once_with(821)

    def test_failed_seek_keeps_last_checkpoint_and_captures_no_audio(self):
        from replay_companion.engine import Engine
        from replay_companion.provider import DEFAULTS, Problem

        with tempfile.TemporaryDirectory() as tmp, patch("replay_companion.browser.CDPClient") as client:
            root = Path(tmp) / "notes"
            sid = "e" * 32
            folder = root / sid
            folder.mkdir(parents=True)
            checkpoint = folder / "session.json"
            save(checkpoint, dict(course="demo", sessionId=sid, preset="math", createdAt="2026-01-01",
                                  source="browser", recordingState="recording", playbackTime=40,
                                  duration=10, speed=2, playing=True, bookmarks=[]))
            snapshot = checkpoint.read_bytes()
            with wave.open(str(folder / "audio-000000010000.wav"), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                audio.writeframes(bytes(32000))
            client.return_value.player.return_value = dict(currentTime=0, ready=4)
            engine = Engine(root, DEFAULTS)
            with patch.object(BrowserCapture, "audio") as audio_worker:
                with self.assertRaisesRegex(Problem, "定位"):
                    engine.resume_browser(sid, "fake")
                audio_worker.assert_not_called()
            client.return_value.player.assert_called_once_with(0, resume_time=42)
            self.assertEqual(checkpoint.read_bytes(), snapshot)
            self.assertEqual(engine.power.references, 0)
            self.assertEqual(engine.status()["recoveries"][0]["playbackTime"], 40)

    @patch("replay_companion.engine.Capture", FakeCapture)
    def test_abrupt_process_exit_and_screen_resume(self):
        import subprocess
        import sys
        from replay_companion.engine import Engine
        from replay_companion.notifications import NotificationManager
        from replay_companion.provider import DEFAULTS

        worker = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from smoke import FakeCapture
from replay_companion.engine import Engine
from replay_companion.provider import DEFAULTS
from replay_companion.notifications import NotificationManager
with patch("replay_companion.engine.Capture", FakeCapture):
    engine = Engine(Path(sys.argv[1]), DEFAULTS, notification_manager=NotificationManager(False))
    engine.start("Offline", [0, 0, 320, 180])
    engine.bookmark()
    os._exit(37)
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            child = subprocess.run([sys.executable, "-c", worker, str(root)],
                                   cwd=Path(__file__).resolve().parent, timeout=20)
            self.assertEqual(child.returncode, 37)
            engine = Engine(root, DEFAULTS)
            [item] = engine.status()["recoveries"]
            sid = item["sessionId"]
            original = next((root / sid).glob("audio-*.wav"))
            payload = original.read_bytes()
            try:
                live = engine.resume_screen(sid, [0, 0, 320, 180])
                self.assertTrue(live["recording"])
                self.assertFalse(live["recoveries"])
            finally:
                result = engine.stop()
            self.assertEqual(engine.power.references, 0)
            self.assertEqual(original.read_bytes(), payload)
            self.assertEqual(len(result["session"]["audioIndex"]), 2)
            self.assertEqual(len(result["session"]["keyframeIndex"]), 1)
            self.assertEqual(len(result["session"]["bookmarks"]), 1)
            self.assertFalse(result["recoveries"])

    def test_incomplete_wav_and_last_valid_slide(self):
        from replay_companion.recovery import repair_session_wavs
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "audio-000000004000.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                audio.writeframes(bytes(32000))
            raw = bytearray(path.read_bytes())
            struct.pack_into("<I", raw, 4, 0)
            struct.pack_into("<I", raw, 40, 0)
            path.write_bytes(raw + b"x")
            (folder / "audio-bad.wav").write_bytes(b"bad")
            state = repair_session_wavs(folder)
            self.assertEqual(state["audio_end"], 5)
            self.assertEqual(state["usable"][0]["frames"], 16000)
            self.assertFalse(repair_session_wavs(folder)["usable"][0]["repaired"])
            frame = np.zeros((180, 320, 3), np.uint8)
            frame[30:140, 40:200] = 255
            (folder / "board-000000001000.jpg").write_bytes(cv2.imencode(".jpg", frame)[1].tobytes())
            (folder / "board-000000002000.jpg").write_bytes(b"")
            cap = Capture(folder, [0, 0, 320, 180], 6, 2)
            board = Board()
            cap.restore_board(board)
            self.assertIsNotNone(board.saved)
            for _ in range(5):
                cap.sample(board, frame)
            self.assertEqual(cap.board_count, 2)

    @patch("replay_companion.engine.Capture", FakeCapture)
    def test_recovery_api_after_interruption(self):
        from replay_companion.provider import Problem

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        server, engine, _ = make_server(root, 0)
        self.addCleanup(engine.stop)
        base = self.serve(server)
        client = httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False)
        self.addCleanup(client.close)

        def api(action, expected=200, **body):
            response = client.post("/api/" + action, json=body)
            self.assertEqual(response.status_code, expected, response.text)
            return response.json()

        sid = "1" * 32
        folder = root / "notes" / sid
        folder.mkdir()
        checkpoint = folder / "session.json"
        meta = dict(sessionId=sid, course="demo", source="screen", preset="math", duration=6,
                    createdAt="2026-01-01", bookmarks=[2], recordingState="recording")
        save(checkpoint, meta)
        (folder / "session.tmp").write_bytes(b"{")
        malformed = folder.parent / ("2" * 32)
        malformed.mkdir()
        (malformed / "session.json").write_bytes(b"{")
        self.assertEqual(len(api("courses")), 1)
        self.assertEqual(api("status")["recoveries"][0]["sessionId"], sid)
        self.assertFalse(api("notifications", enabled=False)["notificationsEnabled"])
        self.assertFalse(read(root / "preferences.json")["notificationsEnabled"])
        api("notifications", enabled=True)
        with patch("replay_companion.__main__.sys") as platform:
            platform.platform = "win32"
            live = api("recovery-continue-screen", sessionId=sid, region=[0, 0, 320, 180])
        self.assertFalse(live["recoveries"])
        self.assertGreaterEqual(live["elapsed"], 7)
        api("recovery-abandon", 400, sessionId=sid)
        api("storage-clear", 400, token="invalid")
        stopped = api("stop")
        self.assertEqual(stopped["session"]["bookmarks"], [2])
        events = api("status")["notificationEvents"]
        self.assertEqual(events[-1]["title"], "录制完成")
        self.assertFalse(api("status", notificationCursor=events[-1]["id"])["notificationEvents"])
        save(checkpoint, meta)
        api("recovery-notes", 400, sessionId=sid)
        destination = {key: engine.settings[key] for key in ("baseURL", "model", "vision")}
        with patch.object(engine, "generate", return_value={"report": "ok"}) as generate:
            self.assertEqual(api("recovery-notes", sessionId=sid, **destination)["report"], "ok")
            generate.assert_called_once_with("demo", sid)
        save(checkpoint, meta)
        self.assertTrue(api("recovery-abandon", sessionId=sid)["kept"])
        self.assertTrue(list(folder.glob("audio-*.wav")))
        self.assertFalse(api("status")["recoveries"])
        with self.assertRaises(Problem):
            engine.abandon_recovery(sid)

    def test_notification_falls_back_to_web_and_respects_opt_out(self):
        from replay_companion.notifications import NotificationManager

        manager = NotificationManager(enabled=True)
        with patch.object(manager, "_toast", return_value=False):
            event = manager.emit("录制完成", "离线测试", "success")
        self.assertFalse(event["native"])
        self.assertEqual(manager.since(0), [event])
        manager.enabled = False
        self.assertIsNone(manager.emit("录制完成", "已关闭", "success"))
        self.assertEqual(manager.since(0), [event])


if __name__ == "__main__":
    unittest.main(verbosity=2)
