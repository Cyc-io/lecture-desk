"""Regression checks for the local-only video processing path."""
import json
import tempfile
import unittest
from pathlib import Path

from replay_companion.intelligence.chapters import _extract_slide_title, load_chapters
from replay_companion.multicam import analyze_cloud_tracks
from replay_companion.offline_video import Track
from replay_companion.provider import Problem
from replay_companion.tasks import TaskCoordinator


class LocalVideoTests(unittest.TestCase):
    def test_retired_options_rejected_before_enqueue(self):
        for params in ({"directVideo": True, "directVideoConfirmed": True},
                       {"timeRanges": "00:01-03:00"}):
            with self.assertRaises(Problem):
                TaskCoordinator.enqueue_offline_task(None, params)
        html = (Path(__file__).parents[1] / "web/index.html").read_text("utf8")
        for key in ("offTimeRanges", "genAstraVideoBox", "setAstraDirectVideo", "offUseAstraVideo"):
            self.assertNotIn(key, html)
        self.assertIn("readerPptx", html)

    def test_three_views(self):
        tracks = [Track(i, 1280, 720, 60, i == 0, str(i), is_slides=i == 2)
                  for i in range(3)]
        self.assertEqual(analyze_cloud_tracks(tracks)["recommendedSlide"], tracks[2].key)

    def test_noise_only_filtered_for_generated_chapters(self):
        noise = "引入生以是 00m0"
        self.assertEqual(_extract_slide_title(noise + "\n获取当前日期和时间"), "获取当前日期和时间")
        with tempfile.TemporaryDirectory() as tmp:
            for source in ("manual", "rules"):
                data = {"source": source, "chapters": [{"title": noise}]}
                (Path(tmp) / "chapters.json").write_text(json.dumps(data), "utf8")
                self.assertEqual(load_chapters(Path(tmp))["chapters"][0]["title"],
                                 noise if source == "manual" else "课程片段 1")
