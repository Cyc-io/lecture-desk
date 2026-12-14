"""Tests for weekly timetable matching and DOM-only cloud catalog batch queueing."""
from __future__ import annotations

from http.server import ThreadingHTTPServer
from pathlib import Path
import threading
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx

from replay_companion.__main__ import make_server
from replay_companion.cloud_catalog import read_cloud_catalog, resolve_lesson_tracks
from replay_companion.offline_video import Track
from replay_companion.provider import DEFAULTS, Problem, configure
from replay_companion.schedule import match_schedule_entry, normalize_weekly_schedule, parse_lesson_descriptor


class _FakeBrowser:
    def __init__(self, pages):
        self.lock = threading.Lock()
        self.port = 9222
        self._pages_list = list(pages)
        self.closed_tabs = []

    def _alive(self):
        return True

    def _pages(self):
        return [dict(p) for p in self._pages_list]


class ScheduleAndCatalogTests(unittest.TestCase):
    def test_parse_lesson_descriptor_and_weekly_matching(self):
        parsed = parse_lesson_descriptor("【第14周】 2026-12-02 星期三 第6节次")
        self.assertEqual(parsed["week"], "第14周")
        self.assertEqual(parsed["date"], "2026-12-02")
        self.assertEqual(parsed["weekday"], 3)
        self.assertEqual(parsed["weekdayLabel"], "星期三")
        self.assertEqual(parsed["section"], "第6节次")

        rules = normalize_weekly_schedule([
            {"weekday": 3, "section": "第5-6节", "startTime": "14:00", "endTime": "15:40", "course": "药理学", "templateId": "pharmacy"},
            {"weekday": 1, "section": "第1-2节", "startTime": "08:00", "endTime": "09:40", "course": "高等数学（一）", "templateId": "math"},
        ])
        self.assertEqual(len(rules), 2)

        hit_card = match_schedule_entry(rules, text="【第14周】 2026-12-02 星期三 第6节次")
        self.assertTrue(hit_card["matched"])
        self.assertEqual(hit_card["course"], "药理学")
        self.assertEqual(hit_card["templateId"], "pharmacy")
        self.assertEqual(hit_card["section"], "第6节次")

        hit_file = match_schedule_entry(rules, text="D:\\录播\\2026-12-02_13-50-00_merged.mp4")
        self.assertTrue(hit_file["matched"])
        self.assertEqual(hit_file["course"], "药理学")
        self.assertEqual(hit_file["time"], "13:50")

        miss = match_schedule_entry(rules, text="2026-12-03_10-00-00.mp4")
        self.assertFalse(miss["matched"])
        self.assertEqual(miss["course"], "")

        with self.assertRaises(ValueError):
            normalize_weekly_schedule([{"weekday": 9, "course": "坏数据", "section": "1"}])
        with self.assertRaises(ValueError):
            normalize_weekly_schedule([{"weekday": 1, "course": "坏时间", "startTime": "10:00", "endTime": "09:00"}])

        cfg = configure(DEFAULTS, {**DEFAULTS, "weeklySchedule": rules})
        self.assertEqual(len(cfg["weeklySchedule"]), 2)
        with self.assertRaises(Problem):
            configure(DEFAULTS, {**DEFAULTS, "weeklySchedule": [{"weekday": 1, "course": ""}]})

    def test_read_cloud_catalog_and_resolve_lesson_tracks_new_tab_and_same_tab(self):
        browser = _FakeBrowser([
            {
                "id": "tab-list",
                "type": "page",
                "url": "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/teacherVideoResource.htm",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-list",
            }
        ])

        class _FakeClient:
            def __init__(self, ws_url):
                self.ws_url = ws_url

            def close(self):
                pass

            def call(self, method, params=None):
                expr = (params or {}).get("expression", "")
                if "lessons" in expr and "courses" in expr:
                    return {
                        "result": {
                            "value": {
                                "hash": "#/teacherVideoResource.htm",
                                "semester": "2026-2027第一学期",
                                "selectedCourse": "形势与政策",
                                "courses": ["形势与政策", "高等代数"],
                                "lessons": [
                                    {"index": 0, "title": "【第14周】 2026-12-02 星期三 第6节次", "room": "E507", "classes": "生统26205701班"},
                                ],
                            }
                        }
                    }
                if "_CLICK_LESSON" in expr or "interestItem" in expr:
                    # Simulate opening a new videoDetail tab
                    browser._pages_list.append({
                        "id": "tab-play",
                        "type": "page",
                        "url": "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/fullpage/videoDetail.htm?id=abc",
                        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/tab-play",
                    })
                    return {"result": {"value": True}}
                return {"result": {"value": True}}

        cat = read_cloud_catalog(browser, tab_id="tab-list", client_factory=_FakeClient)
        self.assertEqual(cat["semester"], "2026-2027第一学期")
        self.assertEqual(cat["courses"], ["形势与政策", "高等代数"])
        self.assertEqual(cat["lessons"][0]["week"], "第14周")
        self.assertEqual(cat["lessons"][0]["section"], "第6节次")

        sample_track = Track(0, 1280, 720, 12.0, True, "https://ylbvod59.cpu.edu.cn:7001/a.mp4")
        closed = []
        play_id, found = resolve_lesson_tracks(
            browser,
            "tab-list",
            "形势与政策",
            "【第14周】 2026-12-02 星期三 第6节次",
            "E507",
            client_factory=_FakeClient,
            tracks_fn=lambda _b, tid: [sample_track] if tid == "tab-play" else [],
            close_tab_fn=lambda _b, tid: closed.append(tid),
        )
        self.assertEqual(play_id, "tab-play")
        self.assertEqual(len(found), 1)
        self.assertEqual(closed, ["tab-play"])

    def test_http_schedule_match_and_cloud_batch_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            server, engine, _state = make_server(home, 0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            headers = {"Origin": base, "X-Lecture": "1"}
            try:
                with httpx.Client(base_url=base, headers=headers, timeout=15.0, trust_env=False) as client:
                    save_res = client.post("/api/settings", json={
                        "baseURL": DEFAULTS["baseURL"],
                        "model": DEFAULTS["model"],
                        "weeklySchedule": [
                            {"weekday": 3, "section": "第5-6节", "course": "药理学", "templateId": "pharmacy"},
                        ],
                    })
                    self.assertEqual(save_res.status_code, 200, save_res.text)
                    self.assertEqual(len(save_res.json()["settings"]["weeklySchedule"]), 1)

                    match_res = client.post("/api/schedule-match", json={
                        "text": "【第14周】 2026-12-02 星期三 第6节次",
                    })
                    self.assertEqual(match_res.status_code, 200)
                    self.assertTrue(match_res.json()["matched"])
                    self.assertEqual(match_res.json()["course"], "药理学")

                    fake_cat = {
                        "tabId": "tab-list",
                        "semester": "2026-2027第一学期",
                        "selectedCourse": "形势与政策",
                        "courses": ["形势与政策"],
                        "lessons": [
                            {"index": 0, "title": "【第14周】 2026-12-02 星期三 第6节次", "room": "E507", "week": "第14周", "section": "第6节次"},
                        ],
                    }
                    with patch("replay_companion.__main__.read_cloud_catalog", return_value=fake_cat):
                        cat_res = client.post("/api/cloud-catalog", json={"tabId": "tab-list"})
                        self.assertEqual(cat_res.status_code, 200)
                        self.assertEqual(cat_res.json()["selectedCourse"], "形势与政策")

                    # Enqueue empty lessons fails cleanly with 400
                    bad_batch = client.post("/api/cloud-batch-enqueue", json={"course": "形势与政策", "lessons": []})
                    self.assertEqual(bad_batch.status_code, 400)

                    # Enqueue valid batch -> persists task metadata with week & section
                    batch_res = client.post("/api/cloud-batch-enqueue", json={
                        "tabId": "tab-list",
                        "course": "形势与政策",
                        "semester": "2026-2027第一学期",
                        "mode": "assets_only",
                        "lessons": fake_cat["lessons"],
                    })
                    self.assertEqual(batch_res.status_code, 200, batch_res.text)
                    tasks = batch_res.json()["tasks"]
                    self.assertEqual(len(tasks), 1)
                    self.assertEqual(tasks[0]["week"], "第14周")
                    self.assertEqual(tasks[0]["section"], "第6节次")
                    time.sleep(0.1)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
