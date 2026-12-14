"""Tests for weekly timetable matching."""
from __future__ import annotations

from pathlib import Path
import threading
import tempfile
import unittest

import httpx

from replay_companion.__main__ import make_server
from replay_companion.provider import DEFAULTS, Problem, configure
from replay_companion.schedule import match_schedule_entry, normalize_weekly_schedule, parse_lesson_descriptor


class WeeklyScheduleTests(unittest.TestCase):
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

    def test_http_schedule_match_endpoint(self):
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
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
