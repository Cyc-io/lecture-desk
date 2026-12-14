"""End-to-end integration tests for unified Lecture Desk backend."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import cv2
import httpx
import numpy as np

from replay_companion.__main__ import make_server
from replay_companion.browser import PlayerAudioBrowserCapture
from replay_companion.capture import Board, Capture
from replay_companion.engine import read, save
from replay_companion.timeline import (
    TimelineTracker,
    enrich_frames_with_timeline,
    enrich_transcript_with_timeline,
    map_recorded_to_video,
)


class _DummyCapture(Capture):
    def audio(self):
        (self.directory / "audio-000000000000.wav").write_bytes(b"RIFF" + bytes(100))
        self.ready[0].set()
        self.stop.wait()

    def video(self):
        image = np.random.default_rng(7).integers(0, 256, (180, 320, 3), dtype=np.uint8)
        board = Board()
        result = None
        for i in range(4):
            result = board.sample(image, i)
        if result:
            (self.directory / "board-000000000000.jpg").write_bytes(cv2.imencode(".jpg", result[1])[1].tobytes())
        self.ready[1].set()
        self.stop.wait()


class _FakeIsolatedCapture(PlayerAudioBrowserCapture):
    def audio(self):
        self.ready[0].set()
        self.stop.wait()

    def video(self):
        self.actual_rate = self.requested_speed or 2
        self.paused = False
        self.video_time = 10.0
        self.video_duration = 120.0
        self.observe({
            "currentTime": 10.0,
            "duration": 120.0,
            "rate": self.actual_rate,
            "paused": False,
            "muted": False,
            "ready": 4,
            "network": 1,
            "decoded": 100,
        })
        self.ready[0].set()
        self.ready[1].set()
        while not self.stop.wait(0.05):
            try:
                cmd, arg = self._commands.get_nowait()
                if cmd == "pause":
                    self.paused = True
                elif cmd == "resume":
                    self.paused = False
                elif cmd == "rate":
                    self.actual_rate = arg
            except Exception:
                pass


class _FailIsolatedCapture(PlayerAudioBrowserCapture):
    def audio(self):
        self.ready[0].set()
        self.stop.wait()

    def video(self):
        self.error = "此播放器未提供可独立采集的音轨，请改用单课系统录音（未回退到系统环回，请切回单课模式）"
        self.error_kind = "audio_device"
        self.stop.set()


class _AIStubHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.endswith("/models"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "demo-chat"}, {"id": "demo-vision"}]}).encode("utf-8"))
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        req = json.loads(body)
        self.server.calls.append(req)
        prompt = req["messages"][0]["content"]
        if isinstance(prompt, list):
            prompt = prompt[0]["text"]
        if getattr(self.server, "delay", 0):
            time.sleep(self.server.delay)
        if getattr(self.server, "fail_once_token", None) and self.server.fail_once_token in prompt:
            self.server.fail_once_token = None
            self.send_response(502)
            self.end_headers()
            self.wfile.write(b'{"error":"temporary"}')
            return
        # Echo a valid citation if present in material
        import re
        match = re.search(r"\[(课堂|PPT|用户打点|课件|OCR)\s+[^\]]+?·\s*[^\]]+\]", prompt)
        cite = match.group(0) if match else ""
        content = f"## 核心总结\n\n重点概念 $E=mc^2$。{cite}"
        payload = {
            "choices": [{"message": {"content": content}}],
            "usage": {
                "prompt_tokens": 120,
                "completion_tokens": 45,
                "prompt_tokens_details": {"cached_tokens": 20},
            },
        }
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))


class UnifiedIntegrationTests(unittest.TestCase):
    def _serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def _make_client(self, home: Path):
        server, engine, state = make_server(home, 0)
        base = self._serve(server)
        client = httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False, timeout=60)
        self.addCleanup(client.close)
        return server, engine, client

    def test_timeline_speed_pause_and_seek_mapping(self):
        tracker = TimelineTracker()
        tracker.record(0.0, 100.0, 2.0, False)
        tracker.record(10.0, 120.0, 2.0, False)
        tracker.record(15.0, 130.0, 2.0, True)   # paused at 15s (video 130s)
        tracker.record(25.0, 130.0, 1.5, False)  # resumed at 25s at 1.5x
        tracker.record(35.0, 145.0, 1.5, False)
        points = tracker.snapshot()
        self.assertAlmostEqual(map_recorded_to_video(points, 5.0), 110.0, delta=0.1)
        self.assertAlmostEqual(map_recorded_to_video(points, 20.0), 130.0, delta=0.1)
        self.assertAlmostEqual(map_recorded_to_video(points, 31.0), 139.0, delta=0.1)

        enriched = enrich_transcript_with_timeline(["[5.00s] 倍速讲解内容", "[20.00s] 暂停期间"], points, "browser")
        self.assertEqual(enriched[0]["original_video_time"], 110.0)
        self.assertEqual(enriched[1]["original_video_time"], 130.0)
        frames = enrich_frames_with_timeline([{"timestampMs": 31000, "jpegBase64": "AA=="}], points, "browser")
        self.assertEqual(frames[0]["original_video_time"], 139.0)

    def test_security_dpapi_templates_intelligence_library_exports_and_diagnostics_chinese_path(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name) / "中文 数据目录 课程"
        stub = ThreadingHTTPServer(("127.0.0.1", 0), _AIStubHandler)
        stub.calls = []
        ai_url = self._serve(stub) + "/v1"

        server, engine, client = self._make_client(home)

        def api(action, expected=200, **payload):
            r = client.post("/api/" + action, json=payload)
            self.assertEqual(r.status_code, expected, r.text)
            self.assertNotIn("super-secret-key", r.text)
            return r.json()

        # 1. Init & Preferences & Onboarding
        init_data = api("init")
        self.assertIn("templates", init_data)
        self.assertEqual({tpl["id"] for tpl in init_data["templates"]},
                         {"standard", "detailed", "cram", "cornell", "pharmacy", "math", "coding"})
        self.assertFalse(init_data["preferences"]["onboardingCompleted"])
        prefs = api("preferences", theme="dark", onboardingCompleted=True, experimentalMultiCourse=True)
        self.assertEqual(prefs["preferences"]["theme"], "dark")
        self.assertTrue(prefs["preferences"]["onboardingCompleted"])

        # 2. Save settings with DPAPI + model prices + test connection
        settings_res = api(
            "settings",
            baseURL=ai_url,
            apiKey="super-secret-key",
            model="demo-chat",
            vision=False,
            noteTemplate="pharmacy",
            noteRequirements="突出作用机制",
            notePrices={"demo-chat": {"input_per_million": 2.0, "output_per_million": 6.0, "currency": "CNY"}},
        )
        self.assertTrue(settings_res["settings"]["hasKey"])
        if os.name == "nt":
            self.assertTrue(settings_res["keyStatus"]["protected"])
            on_disk = read(home / "config.json")
            self.assertNotIn("apiKey", on_disk)
            self.assertTrue(on_disk.get("apiKeyEncrypted"))

        test_res = api("key-test", baseURL=ai_url, model="demo-chat")
        self.assertTrue(test_res["ok"])
        self.assertTrue(test_res["modelAvailable"])

        # 3. Custom template CRUD persisted to templates.json
        tpls = api("template-save", id="lab-note", name="实验笔记", instructions="记录实验条件和误差",
                   description="实验课专用", requiredSections=["目的", "步骤", "误差"])
        self.assertTrue(any(t["id"] == "lab-note" for t in tpls["templates"]))
        self.assertTrue((home / "templates.json").is_file())
        tpls_after = api("template-delete", id="lab-note")
        self.assertFalse(any(t["id"] == "lab-note" for t in tpls_after["templates"]))

        # 4. Seed a realistic session with Chinese course name and run AI generation
        sid = "a" * 32
        sdir = home / "notes" / sid
        sdir.mkdir(parents=True)
        save(sdir / "session.json", {
            "sessionId": sid, "course": "药物化学与分析", "preset": "biomed",
            "createdAt": "2026-12-12T09:00:00+08:00", "duration": 180.0,
            "source": "browser", "bookmarks": [12.0], "recordingState": "stopped",
        })
        save(sdir / "transcript.json", [
            "[12.00s] 这个消除半衰期公式是考试必考重点。",
            "[25.00s] 历史背景部分大家了解即可，不考。",
        ])
        img = np.full((180, 320, 3), 180, dtype=np.uint8)
        cv2.putText(img, "Slide 1", (20, 90), cv2.FONT_HERSHEY_SIMPLEX, 1, (20, 20, 20), 2)
        (sdir / "board-0000012000.jpg").write_bytes(cv2.imencode(".jpg", img)[1].tobytes())
        api("library/scan")

        # Save reference text (slides/supplement) and confirm searchable
        api("library/reference-save", sessionId=sid, text="补充课件：苯二氮卓类构效关系")
        search_ref = api("library/search", query="构效关系")
        self.assertEqual(len(search_ref["hits"]), 1)
        self.assertEqual(search_ref["hits"][0]["field"], "ocr")

        # Generate note with real provider usage + cost + emphasis + citations
        gen = api("generate", course="药物化学与分析", sessionId=sid, baseURL=ai_url, model="demo-chat", vision=False)
        self.assertIn("E=mc^2", gen["report"])
        intel = gen["intelligence"]
        self.assertEqual(intel["template_id"], "pharmacy")
        self.assertEqual(intel["usage"]["usage_source"], "provider")
        self.assertEqual(intel["usage"]["currency"], "CNY")
        self.assertGreater(intel["usage"]["cost"], 0)
        self.assertTrue(intel["emphasis"]["explicit_emphasis"])
        self.assertTrue(intel["emphasis"]["explicit_exclusion"])

        # 5. Library session detail (no internal paths leaked), metadata, long note edit, 409 conflict & version restore
        detail = api("library/session", sessionId=sid)
        self.assertNotIn("path", detail)
        self.assertNotIn("directory", detail)
        self.assertEqual(detail["referenceText"], "补充课件：苯二氮卓类构效关系")

        for invalid in (" ", "a/b", "https://example.org", "token=example", "课" * 101):
            api("library/metadata", expected=400, sessionId=sid, course=invalid)
        meta = api("library/metadata", sessionId=sid, course="药化复习", teacher="李教授", semester="2026秋",
                   week="第6周", section="3-4节", tags=["期末重点", "药化"], favorite=True)
        self.assertEqual(meta["course"], "药化复习")
        self.assertEqual(api("library/session", sessionId=sid)["course"], "药化复习")
        self.assertEqual(meta["teacher"], "李教授")
        self.assertTrue(meta["favorite"])

        # Long note (> 100 KB) editing & optimistic locking
        long_markdown = gen["report"] + "\n\n" + ("这是一段用于测试长篇笔记保存与中文搜索的详细推导内容。\n" * 2000)
        self.assertGreater(len(long_markdown.encode("utf-8")), 100_000)
        saved_edit = api("library/note-save", sessionId=sid, markdown=long_markdown, expectedRevision=gen["revision"])
        self.assertEqual(saved_edit["version"], 2)
        # Stale revision triggers 409
        api("library/note-save", expected=409, sessionId=sid, markdown="冲突编辑", expectedRevision=gen["revision"])

        # Search Chinese continuous substring inside long note
        hits = api("library/search", query="详细推导", tags=["药化"])
        self.assertEqual(len(hits["hits"]), 1)

        # Version list & restore
        versions = api("library/versions", sessionId=sid)["versions"]
        self.assertEqual(len(versions), 2)
        restored = api("library/version-restore", sessionId=sid, version=1, expectedRevision=saved_edit["revision"])
        self.assertEqual(restored["version"], 3)

        # 6. Multi-format exports & secure download endpoint
        md_exp = api("library/export", format="markdown_session", sessionId=sid, zip=True)
        self.assertTrue(md_exp["downloadUrl"])
        dl_md = client.get(md_exp["downloadUrl"])
        self.assertEqual(dl_md.status_code, 200)
        self.assertTrue(dl_md.content[:2] == b"PK")

        course_exp = api("library/export", format="markdown_course", course="药化复习", zip=True)
        self.assertEqual(client.get(course_exp["downloadUrl"]).status_code, 200)

        docx_exp = api("library/export", format="docx", sessionId=sid)
        dl_docx = client.get(docx_exp["downloadUrl"])
        self.assertEqual(dl_docx.status_code, 200)
        self.assertTrue(dl_docx.content[:2] == b"PK")

        # 7. Soft delete, trash, restore, purge confirmation guard
        api("library/delete", sessionId=sid)
        self.assertEqual(len(api("library/trash")["sessions"]), 1)
        api("library/trash-purge", expected=400, sessionId=sid, confirmed=False)
        api("library/trash-restore", sessionId=sid)
        self.assertEqual(len(api("library/trash")["sessions"]), 0)

        # 8. Diagnostics & sanitized ZIP export
        diag = api("diagnostics")
        self.assertIn(diag["overall"], ("PASS", "WARNING", "ERROR"))
        diag_exp = api("diagnostics-export")
        dl_diag = client.get(diag_exp["downloadUrl"])
        self.assertEqual(dl_diag.status_code, 200)
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
            tf.write(dl_diag.content)
            zip_path = Path(tf.name)
        try:
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                self.assertIn("report.json", names)
                all_text = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in names)
                self.assertNotIn("super-secret-key", all_text)
                self.assertNotIn("苯二氮卓类", all_text)
                self.assertNotIn("消除半衰期", all_text)
        finally:
            zip_path.unlink(missing_ok=True)

    def test_multi_course_isolated_coordinator_crosstalk_guards_and_fail_closed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        server, engine, client = self._make_client(home)
        coord = server.coordinator

        with patch.object(coord.browser, "resolve", side_effect=lambda tid: f"ws://127.0.0.1:9999/devtools/page/{tid}"):
            # Fail-closed when player audio isolation fails: never falls back to WASAPI
            with self.assertRaisesRegex(Exception, "未回退到系统环回"):
                coord.start_isolated_browser("物理课", "tab-bad", capture_factory=_FailIsolatedCapture)
            self.assertFalse(coord.has_active_recording())

            # Start 2 concurrent isolated tasks on different tabs
            t1 = coord.start_isolated_browser("高数", "tab-1", speed=2, capture_factory=_FakeIsolatedCapture)
            t2 = coord.start_isolated_browser("线性代数", "tab-2", speed=1.5, capture_factory=_FakeIsolatedCapture)
            self.assertEqual(len(coord.active_session_ids()), 2)

            # Duplicate tab rejected
            with self.assertRaisesRegex(Exception, "重复添加"):
                coord.start_isolated_browser("重复课", "tab-1", capture_factory=_FakeIsolatedCapture)

            # Single-course WASAPI mode strictly blocked while isolated tasks run (zero crosstalk)
            with self.assertRaisesRegex(Exception, "防止混音串音"):
                coord.assert_single_mode_allowed()

            # Active isolated sessions are NOT shown as crash recoveries
            snap = coord.snapshot()
            self.assertEqual(snap["taskMode"], "isolated_multi")
            self.assertEqual(len(snap["isolatedTasks"]), 2)
            self.assertEqual(snap["recoveries"], [])

            # Controls: bookmark, pause, resume, rate
            bm = coord.control_isolated(t1["taskId"], "bookmark")
            self.assertEqual(len(bm["bookmarks"]), 1)
            coord.control_isolated(t1["taskId"], "pause")
            coord.control_isolated(t1["taskId"], "resume")
            coord.control_isolated(t1["taskId"], "rate", speed=1.5)

            # Active recording cannot be deleted
            r = client.post("/api/library/delete", json={"sessionId": t1["sessionId"]})
            self.assertEqual(r.status_code, 400)

            # Stop both tasks cleanly & release shared PowerManager
            coord.stop_isolated(t1["taskId"])
            coord.stop_isolated(t2["taskId"])
            self.assertFalse(coord.has_active_recording())
            self.assertEqual(engine.power.references, 0)

    def test_generation_conflict_and_failed_chunk_retry_flow(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        stub = ThreadingHTTPServer(("127.0.0.1", 0), _AIStubHandler)
        stub.calls = []
        stub.delay = 0.4
        ai_url = self._serve(stub) + "/v1"

        server, engine, client = self._make_client(home)
        client.post("/api/settings", json=dict(baseURL=ai_url, apiKey="k1", model="demo-chat", vision=False))
        sid = "b" * 32
        sdir = home / "notes" / sid
        sdir.mkdir(parents=True)
        save(sdir / "session.json", {
            "sessionId": sid, "course": "数据结构", "preset": "coding",
            "createdAt": "2026-12-12T10:00:00+08:00", "duration": 60.0,
            "source": "browser", "bookmarks": [], "recordingState": "stopped",
        })
        save(sdir / "transcript.json", ["[5.00s] 红黑树的旋转操作是重点。"])
        save(sdir / "note.json", {"report": "原始笔记内容", "transcript": ["[5.00s] 红黑树的旋转操作是重点。"], "frames": []})
        client.post("/api/library/scan", json={})
        initial_rev = server.library.note_state(sid)["revision"]

        # Start generation in background thread, manually edit while AI is running -> 409 conflict!
        res_holder = {}
        def run_gen():
            res_holder["r"] = client.post("/api/generate", json=dict(
                course="数据结构", sessionId=sid, baseURL=ai_url, model="demo-chat", vision=False,
                expectedRevision=initial_rev,
            ))
        t = threading.Thread(target=run_gen)
        t.start()
        time.sleep(0.15)
        edit_r = client.post("/api/library/note-save", json=dict(
            sessionId=sid, markdown="用户手动修改的宝贵笔记", expectedRevision=initial_rev,
        ))
        self.assertEqual(edit_r.status_code, 200)
        t.join(10)
        self.assertEqual(res_holder["r"].status_code, 409)
        body = res_holder["r"].json()
        self.assertEqual(body["code"], "note_conflict")
        self.assertIn("用户手动修改的宝贵笔记", body["currentMarkdown"])
        self.assertIn("E=mc^2", body["generatedMarkdown"])
        # User's manual edit was NOT overwritten!
        self.assertEqual(server.library.note_state(sid)["markdown"], "用户手动修改的宝贵笔记")
        # Resolve conflict by choosing merged text
        resolved = client.post("/api/generate-resolve-conflict", json=dict(
            sessionId=sid, choice="save_merged", markdown="手动 + AI 合并版本",
        ))
        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(server.library.note_state(sid)["markdown"], "手动 + AI 合并版本")


if __name__ == "__main__":
    unittest.main(verbosity=2)
