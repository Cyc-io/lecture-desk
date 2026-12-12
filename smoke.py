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
from replay_companion.engine import read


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

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers.get("Authorization"), body))
        if self.path.endswith("/audio/transcriptions"):
            result = {"text": "speech"}
        else:
            text = "board" if json.loads(body)["model"] == "vision" else "# Result\n\n$x^2$"
            result = {"choices": [{"message": {"content": text}}]}
        self.send_response(200)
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
    def test_round_trip(self):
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
        settings = dict(baseURL=url, apiKey="dummy-secret", asrModel="speech-1",
                        vlModel="vision", textModel="summary")
        self.assertTrue(api("settings", **settings)["settings"]["hasKey"])
        self.assertEqual(client.post("/api/settings", json={**settings, "baseURL": "file:///tmp"}).status_code, 400)
        with patch("replay_companion.__main__.sys") as platform:
            platform.platform = "win32"
            self.assertTrue(api("start", course="Demo", region=[0, 0, 320, 180], preset="math")["recording"])
        self.assertEqual(len(api("bookmark")["session"]["bookmarks"]), 1)
        self.assertFalse(api("stop")["recording"])
        ref = dict(course="Demo", sessionId=api("courses")[0]["sessionId"])
        note = api("generate", **ref, baseURL=url)
        self.assertEqual(note["report"], "# Result\n\n$x^2$")
        self.assertEqual(api("detail", **ref)["note"], note)
        self.assertEqual([call[0] for call in stub.calls], ["/custom/v1/audio/transcriptions",
                         "/custom/v1/chat/completions", "/custom/v1/chat/completions"])
        for _, auth, _ in stub.calls:
            self.assertEqual(auth, "Bearer dummy-secret")
        self.assertIn(b"speech-1", stub.calls[0][2])
        self.assertIn(b"data:image/jpeg;base64,", stub.calls[1][2])
        self.assertIn(b"summary", stub.calls[2][2])
        self.assertIn(b"speech", stub.calls[2][2])
        self.assertIn(b"board", stub.calls[2][2])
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
        self.assertEqual(len(stub.calls), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
