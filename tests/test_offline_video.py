"""Offline tests for the opt-in school MP4 path. No network or user profile."""
from email.message import Message
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from replay_companion import offline_video as video
from replay_companion.engine import Engine
from replay_companion.provider import DEFAULTS, Problem
import smoke

SRC = "https://ylbvod58.cpu.edu.cn:7001//fixture.mp4"
TRACK = video.Track(0, 320, 180, 5.0, True, SRC)


class Reply:
    def __init__(self, payload, start, end, status=206):
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = "video/mp4"
        self.headers["Content-Range"] = f"bytes {start}-{end}/{len(payload)}"
        self.headers["ETag"] = '"test"'
        self.data = payload[start:end+1]
        self.length = len(self.data)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read(self):
        return self.data


class OfflineVideoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.movie = smoke.Smoke().video()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "downloads"
        test = self
        self.requests = []
        self.change = lambda r, start: None

        class Connection:
            def __init__(self, host, port, timeout):
                test.assertEqual((host, port), ("ylbvod58.cpu.edu.cn", 7001))

            def request(self, method, path, headers):
                test.assertEqual(method, "GET")
                test.assertEqual(path, "//fixture.mp4")
                test.assertFalse(headers.keys() - {"Range", "Accept-Encoding", "If-Range"})
                self.start, self.end = map(int, headers["Range"][6:].split("-"))
                if self.start:
                    test.assertEqual(headers["If-Range"], '"test"')
                test.requests.append(self.start)

            def getresponse(self):
                reply = Reply(test.movie, self.start, min(self.end, len(test.movie)-1))
                test.change(reply, self.start)
                return reply

            def close(self):
                pass

        for mock in (patch.object(video.http.client, "HTTPSConnection", Connection),
                     patch.object(video, "BLOCK", 16384)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_slow_range_does_not_block_next_request(self):
        self.movie = self.movie[:8] + bytes(range(251)) * 600
        advanced = threading.Event()

        def delay(reply, start):
            if start == video.BLOCK:
                self.assertTrue(advanced.wait(3))
            if start > video.WORKERS * video.BLOCK:
                advanced.set()

        self.change = delay
        progress = []
        path = self.root / "ranges.mp4"
        with path.open("xb") as stream:
            video._transfer(TRACK, stream, lambda n, total: progress.append(n), lambda: False)
        self.assertEqual(path.read_bytes(), self.movie)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(progress[-1], len(self.movie))

    def test_full_import_with_one_interrupted_range(self):
        failed = set()

        def interrupt(reply, start):
            if start == 16384 and not failed:
                failed.add(start)
                raise TimeoutError()

        self.change = interrupt
        engine = Engine(self.root / "notes", DEFAULTS)
        state = {}
        with patch.object(video, "tracks", return_value=[TRACK]), patch.object(video.time, "sleep"):
            result = video.fetch_and_import(None, "tab", TRACK.key, self.folder, engine,
                                            "测试课", "general", state)
        self.assertEqual(state, {})
        self.assertEqual(self.requests.count(16384), 2)
        self.assertGreater(result["boardCount"], 0)
        self.assertAlmostEqual(result["duration"], 5, delta=.15)
        self.assertTrue(list((engine.root / result["sessionId"]).glob("audio-*.wav")))
        path, = self.folder.glob("*.mp4")
        self.assertEqual(path.read_bytes(), self.movie)
        self.assertTrue(video.verify(path, 5)["audio"])
        with self.assertRaises(Problem):
            video.download(TRACK, self.folder)
        self.assertEqual(path.read_bytes(), self.movie)

    def test_read_only_player_probe(self):
        browser = MagicMock()
        with patch.object(video, "CDPClient") as make:
            client = make.return_value
            client.selected = ("frame", 17)
            client.player.return_value = {"index": 0}
            items = [dict(i=i, w=320, h=180, d=5, src=src)
                     for i, src in enumerate([SRC, "", SRC + "?ticket=x"])]
            client.call.side_effect = [
                {"result": {"value": "https://ylb.cpu.edu.cn"}},
                {"result": {"value": items}},
                {"result": {"value": "https://ylb.cpu.edu.cn.invalid"}}]
            result = video.tracks(browser, "tab")
            self.assertEqual(result, [TRACK])
            self.assertEqual(video.tracks(browser, "external"), [])
            client.player.assert_called_once_with(0, probe=True)
            self.assertEqual(client.close.call_count, 2)
            self.assertEqual(client.call.call_args_list[1].args[1]["contextId"], 17)

    def test_oversize_and_wrong_duration(self):
        with patch.object(video, "LIMIT", 64), self.assertRaises(Problem):
            video.download(TRACK, self.folder)
        other = video.Track(0, 320, 180, 100, True, SRC)
        with self.assertRaisesRegex(Problem, "时长"):
            video.download(other, self.folder)
        self.assertFalse(list(self.folder.iterdir()))

    def test_no_url_or_auth_forwarding(self):
        self.assertNotIn("fixture", repr(TRACK))
        self.assertNotIn("fixture", str(TRACK.public()))
        for src in (SRC+"?ticket=x", SRC+"#x", SRC.replace("https", "http"),
                    SRC.replace("7001", "80"), SRC.replace("ylbvod58", "user@ylbvod58"),
                    SRC.replace("cpu.edu.cn", "cpu.edu.cn.invalid"), "https://127.0.0.1/video.mp4",
                    "blob:https://ylb.cpu.edu.cn/example", SRC.replace(".mp4", ".m3u8")):
            with self.assertRaises(Problem):
                video._path(src)
        with patch.object(video, "tracks", return_value=[TRACK]), self.assertRaises(Problem):
            video.fetch_selected(None, "tab", "stale", self.folder)
        self.assertFalse(self.requests)

    def test_errors_do_not_publish_partial_files(self):
        for change in [
            lambda r, i: setattr(r, "status", 302),
            lambda r, i: setattr(r, "status", 403),
            lambda r, i: setattr(r, "status", 200),
            lambda r, i: r.headers.replace_header("Content-Type", "text/html"),
            lambda r, i: r.headers.replace_header("Content-Range", "bytes 0-2/3"),
            lambda r, i: r.headers.replace_header("ETag", '"changed"') if i else None,
            lambda r, i: setattr(r, "data", b"bad-file" + r.data[8:] if not i else r.data),
        ]:
            self.change = change
            with self.assertRaises(Problem):
                video.download(TRACK, self.folder)
            self.assertFalse(list(self.folder.iterdir()))

    def test_cancel_and_low_space(self):
        with self.assertRaises(Problem):
            video.download(TRACK, self.folder, cancelled=lambda: bool(self.requests))
        with patch.object(video.shutil, "disk_usage") as usage, self.assertRaises(Problem):
            usage.return_value.free = 0
            video.download(TRACK, self.folder)
        self.assertFalse(list(self.folder.iterdir()))

    def test_resolve_tracks_upgrades_from_library_tab(self):
        self.assertEqual(video._parse_vod("https://ylbvod59.cpu.edu.cn:7001/a.mp4"),
                         ("ylbvod59.cpu.edu.cn", 7001, "/a.mp4"))
        browser = MagicMock()
        browser.tabs.return_value = {
            "tabs": [
                {"id": "play1", "title": "云课堂", "rank": 3},
                {"id": "lib", "title": "云课堂", "rank": 1},
            ]
        }
        with patch.object(video, "tracks", side_effect=lambda _b, tid: [TRACK] if tid.startswith("play") else []):
            self.assertEqual(video.resolve_tracks(browser, "lib"), ("play1", [TRACK]))
            browser.tabs.return_value["tabs"].insert(1, {"id": "play2", "title": "云课堂", "rank": 3})
            with self.assertRaisesRegex(Problem, "多个录播页"):
                video.resolve_tracks(browser, "lib")
