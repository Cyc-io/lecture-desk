"""Local download library and removal of legacy routes."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx

from replay_companion.__main__ import make_server
from replay_companion.engine import save
from tests.test_offline_pipeline import make_synthetic_mp4


class VideoLibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.server, self.engine, _ = make_server(self.home, 0)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        url = f"http://127.0.0.1:{self.server.server_port}"
        self.http = httpx.Client(base_url=url, headers={"Origin": url, "X-Lecture": "1"}, trust_env=False)
        self.addCleanup(self.http.close)
        self.registry = self.server.coordinator.media_registry
        self.folder = self.engine.storage.videos_root
        self.folder.mkdir(exist_ok=True, parents=True)

    def videos(self):
        response = self.http.post("/api/downloaded-videos", json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(str(self.home.name), response.text)
        return response.json()["videos"]

    def test_removed_routes_and_campus_login(self):
        for action in ("eval-state", "eval-capture-start", "eval-submit", "eval-inclass-auto-start",
                       "wx-courses", "wx-videos", "wx-videos-enqueue"):
            response = self.http.post("/api/" + action, json={})
            self.assertEqual(response.status_code, 400)
            self.assertIn("未知操作", response.text)
        with patch("replay_companion.__main__.BrowserManager.open", return_value={"tabs": []}) as opened:
            response = self.http.post("/api/campus-login", json={"url": "https://invalid.example"})
            self.assertEqual(response.status_code, 200)
            opened.assert_called_once_with("https://ylb.cpu.edu.cn/", focus_existing=False)
            response = self.http.post("/api/campus-sso", json={"url": "https://invalid.example"})
            self.assertEqual(response.status_code, 200)
            opened.assert_called_with(
                "https://id.cpu.edu.cn/sso/login?service=https://skt.cpu.edu.cn/ssoserver/login/singleSignOnSchool?platform=010,,null"
            )

    def test_grouped_sessions_extra_track_and_streaming(self):
        main = make_synthetic_mp4(self.folder / "example.mp4", duration=2.0, fps=4)
        other = self.folder / "board.mp4"
        other.write_bytes(main.read_bytes())
        for n in ("a", "b"):
            sid = n * 32
            dest = self.engine.root / sid
            dest.mkdir(parents=True)
            save(dest / "session.json", {"course": "课程" + n, "lessonTitle": "第六节", "duration": 2})
            self.registry.register(sid, main, source_kind="downloaded", extra_tracks={"slide": str(other)})
        rows = self.videos()
        self.assertEqual(len(rows), 2)
        self.assertEqual({v["role"] for v in rows}, {"main", "slide"})
        for video in rows:
            self.assertEqual(len(video["sessions"]), 2)
            self.assertEqual(video["sessions"][0]["lesson"], "第六节")
            url = video["streamUrl"]
            self.assertEqual(self.http.head(url).status_code, 200)
            res = self.http.get(url, headers={"Range": "bytes=8-35"})
            self.assertEqual(res.status_code, 206)
            self.assertEqual(res.content, main.read_bytes()[8:36])
        main.unlink()
        self.assertEqual(len(self.videos()), 1)
        self.assertEqual(self.http.get("/api/media/downloads/unknown").status_code, 404)

    def test_batch_delete_protects_replaced_and_imported_files(self):
        files = [self.folder / ("lecture-" + key * 24 + ".mp4") for key in "abcd"]
        make_synthetic_mp4(files[0], duration=2.0, fps=4)
        for path in files[1:]:
            path.write_bytes(files[0].read_bytes())
        ids = [row["id"] for row in self.videos()]
        endpoint = "/api/downloaded-videos-delete"
        self.assertEqual(self.http.post(endpoint, json={"videoIds": ids}).status_code, 400)
        self.registry.register("c" * 32, files[2], source_kind="imported")
        files[3].write_bytes(b"replacement")
        result = self.http.post(endpoint, json={"videoIds": ids + ids, "confirmed": True}).json()
        self.assertEqual(len(result["deleted"]), 2)
        self.assertEqual(len(result["failed"]), 2)
        self.assertEqual([path.exists() for path in files], [False, False, True, True])

    def test_only_finished_managed_files_and_known_ids(self):
        movie = make_synthetic_mp4(self.folder / ("lecture-" + "c" * 24 + ".mp4"), duration=2.0, fps=4)
        self.registry.register("c" * 32, movie, source_kind="imported")
        (self.folder / "other.mp4").write_bytes(movie.read_bytes())
        (self.folder / ("lecture-" + "a" * 24 + ".part")).touch()
        self.assertEqual(self.videos(), [])
        legacy = self.folder / ("lecture-" + "f" * 24 + ".mp4")
        legacy.write_bytes(movie.read_bytes())
        row, = self.videos()
        self.assertEqual(row["fileName"], legacy.name)
        self.assertEqual(row["sessions"], [])
        self.assertIsNone(self.registry.download_path(str(movie)))
        if sys.platform == "win32":
            with patch("replay_companion.__main__.subprocess.Popen") as launch:
                self.assertEqual(self.http.post("/api/reveal-video", json={"videoId": str(movie)}).status_code, 400)
                launch.assert_not_called()
                self.assertEqual(self.http.post("/api/reveal-video", json={"videoId": row["id"]}).status_code, 200)
                self.assertEqual(launch.call_args.args[0][-1], str(legacy))
            with patch("replay_companion.__main__.os.startfile") as start:
                self.assertEqual(self.http.post("/api/open-video-folder", json={}).status_code, 200)
                start.assert_called_once_with(str(self.folder))
        legacy.unlink()
        self.assertEqual(self.http.get(row["streamUrl"]).status_code, 404)
