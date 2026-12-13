"""Comprehensive Phase 1 unit & edge-case tests:
1. Audio/video real stream probing (MP4/MP3/WAV/M4A/AAC/FLAC/OGG), pure-audio auto-skip,
   Chinese/space paths, original-file preservation, time-range slicing, no-API-key offline mode,
   and stage-cache reuse across retry after failure.
2. Standard SRT / WebVTT / TXT / timestamped Markdown transcript exports, punctuation/word-safe
   splitting, strict monotonic non-overlapping times, original vs. recorded timeline distinction,
   estimated alignment marking, and Markdown LaTeX `$` / `$$` + ZIP bundle optimization.
3. Auto-chapters: zero-extra-API extraction, strict JSON / bounds / out-of-order / duplicate /
   over-segmentation validation & graceful fallback, offline rule-based chapters, and manual editing API.

Strictly uses local synthetic media fixtures (<= 15s) and local mock HTTP/LLM stubs.
"""
from __future__ import annotations

import http.client
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.parse
import wave
import zipfile

import av
import numpy as np

from replay_companion.__main__ import make_server
from replay_companion.benchmarks import SpeedHistory
from replay_companion.engine import Engine, read, save
from replay_companion.exporters import (
    build_subtitle_cues,
    export_markdown_file,
    export_markdown_session,
    export_srt,
    export_transcript_markdown,
    export_transcript_txt,
    export_vtt,
    normalize_latex_delimiters,
    split_text_for_subtitles,
)
from replay_companion.exporters.common import ExportError
from replay_companion.fast_media import extract_audio_segments, probe_media
from replay_companion.intelligence import (
    NoteGenerator,
    extract_chapters_block,
    from_engine_payload,
    generate_rule_chapters,
    load_chapters,
    parse_and_validate_ai_chapters,
    validate_manual_chapters,
)
from replay_companion.library import Library
from replay_companion.media_registry import MediaRegistry
from replay_companion.offline_pipeline import build_resource_policies, run_offline_pipeline
from replay_companion.provider import DEFAULTS, Problem
from replay_companion.stage_cache import FingerprintIndex
from replay_companion.timeline import save_timeline
from tests.test_offline_pipeline import make_synthetic_mp4


def make_synthetic_audio(path: Path, fmt: str, *, duration: float = 10.0, sample_rate: int = 16000) -> Path:
    """Create a small local synthetic audio file in WAV/MP3/M4A/AAC/FLAC/OGG using PyAV/wave."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    total_samples = int(round(duration * sample_rate))
    t = np.arange(total_samples, dtype=np.float32) / sample_rate
    # Modulated audible tone with brief pauses
    sig = 0.28 * np.sin(2.0 * np.pi * 440.0 * t)
    pcm = (sig * 32767.0).astype("<i2")

    fmt_l = fmt.lower().lstrip(".")
    if fmt_l == "wav":
        with wave.open(str(path), "wb") as wf:
            wf.setparams((1, 2, sample_rate, 0, "NONE", "NONE"))
            wf.writeframes(pcm.tobytes())
        return path

    mux_map = {
        "mp3": ("mp3", "libmp3lame", 44100),
        "m4a": ("ipod", "aac", 44100),
        "aac": ("adts", "aac", 44100),
        "flac": ("flac", "flac", 16000),
        "ogg": ("ogg", "libopus", 48000),
    }
    mux_fmt, codec, sr = mux_map[fmt_l]
    n_total = int(round(duration * sr))
    tt = np.arange(n_total, dtype=np.float32) / sr
    samples_pcm = (0.28 * np.sin(2.0 * np.pi * 440.0 * tt) * 32767.0).astype("<i2")

    with av.open(str(path), "w", format=mux_fmt) as container:
        stream = container.add_stream(codec, rate=sr)
        stream.layout = "mono"
        resampler = av.AudioResampler(format=stream.codec_context.format.name, layout="mono", rate=sr)
        chunk = 1024
        pts = 0
        for pos in range(0, n_total, chunk):
            part = samples_pcm[pos:pos + chunk].reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(part, format="s16", layout="mono")
            frame.sample_rate = sr
            frame.pts = pos
            for rframe in resampler.resample(frame):
                rframe.pts = pts
                pts += rframe.samples
                for pkt in stream.encode(rframe):
                    container.mux(pkt)
        for rframe in resampler.resample(None):
            rframe.pts = pts
            pts += rframe.samples
            for pkt in stream.encode(rframe):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)
    return path


class _MockClient:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls = 0

    def complete(self, model: str, prompt: str, images=()):
        self.calls += 1
        text = self.responses[min(self.calls - 1, len(self.responses) - 1)]
        return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 100, "completion_tokens": 60}}


class Phase1AudioAndPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_probe_all_audio_formats_and_chinese_space_paths_and_real_stream_detection(self):
        base = self.root / "中文 课程资料" / "第 01 讲 药理学"
        for ext in ("mp3", "wav", "m4a", "aac", "flac", "ogg"):
            p = make_synthetic_audio(base / f"录音 片段.{ext}", ext, duration=6.0)
            info = probe_media(p)
            self.assertEqual(info["mediaType"], "audio", f"expected audio for {ext}: {info}")
            self.assertTrue(info["hasAudio"], f"expected hasAudio for {ext}")
            self.assertFalse(info["hasVideo"], f"expected hasVideo=False for {ext}")
            self.assertGreater(info["duration"], 4.0, f"expected duration for {ext}: {info}")

            # Verify PyAV audio extraction works on each format & supports time range
            out_dir = self.root / f"out_{ext}"
            a_res = extract_audio_segments(p, out_dir, time_ranges=[(1.0, 4.0)])
            self.assertTrue(a_res.has_audio)
            self.assertTrue(a_res.files)
            self.assertGreater(a_res.processed_seconds, 1.5)
            self.assertLess(a_res.processed_seconds, 4.8)

        # Real stream detection must NOT rely on extension:
        # 1) MP3 file renamed to .mp4 must be detected as pure audio (mp3)
        disguised_audio = base / "假装视频.mp4"
        make_synthetic_audio(disguised_audio, "mp3", duration=5.0)
        info_disguised = probe_media(disguised_audio)
        self.assertEqual(info_disguised["mediaType"], "audio")
        self.assertFalse(info_disguised["hasVideo"])
        self.assertTrue(info_disguised["hasAudio"])
        self.assertEqual(info_disguised["containerFormat"], "mp3")

        # 2) Plain text disguised as .mp3 must be rejected cleanly
        fake_mp3 = base / "not_audio.mp3"
        fake_mp3.write_text("this is plain text not an audio stream", encoding="utf-8")
        with self.assertRaises(Problem):
            probe_media(fake_mp3)

    def test_pure_audio_pipeline_skips_slides_ocr_preserves_original_and_supports_offline_no_key_mode(self):
        home = self.root / "data"
        audio_file = make_synthetic_audio(self.root / "原始 音频" / "药理学 录音.mp3", "mp3", duration=10.0)
        orig_sha = hashlib.sha256(audio_file.read_bytes()).hexdigest()

        # No API key configured (default DashScope with empty apiKey)
        engine = Engine(home / "notes", dict(DEFAULTS))
        registry = MediaRegistry(home)
        fps = FingerprintIndex(home)
        speed = SpeedHistory(home)
        policy = build_resource_policies()["balanced"]

        stages_seen: dict[str, tuple[str, str]] = {}
        ocr_called = [0]
        courseware_called = [0]

        def fake_asr(wav_path: Path, s0: float, s1: float) -> list[str]:
            return [
                f"[{s0:.2f}s] 上节课回顾了青霉素的作用机制。",
                f"[{s0 + 4.5:.2f}s] 接下来我们讲药物代谢动力学的基本概念。",
            ]

        def fake_ocr(_jpg: Path) -> str:
            ocr_called[0] += 1
            return "SHOULD NOT RUN"

        def fake_courseware(sdir: Path, lines: list[str], params: dict) -> dict:
            courseware_called[0] += 1
            return {"matched": True, "hook": "phase2_ready", "lines": len(lines)}

        res = run_offline_pipeline(
            engine=engine,
            media_registry=registry,
            fingerprints=fps,
            speed_history=speed,
            models_dir=home / "models" / "sensevoice",
            videos_dir=home / "videos",
            params={
                "sourceKind": "local",
                "filePath": str(audio_file),
                "course": "药理学纯音频离线课",
                "mode": "full_multimedia",  # Even if user selects full_multimedia, pure audio MUST skip slides & OCR!
                "enableFilter": False,
            },
            policy=policy,
            on_stage=lambda k, st, pct, detail: stages_seen.__setitem__(k, (st, detail)),
            asr_fn=fake_asr,
            ocr_fn=fake_ocr,
            courseware_matcher=fake_courseware,
        )

        # Pure audio skipped slides & OCR, invoked courseware hook, and degraded cleanly in no-key offline mode
        self.assertEqual(res["mediaType"], "audio")
        self.assertTrue(res["offlineMode"])
        self.assertFalse(res["noteGenerated"])
        self.assertEqual(res["boardCount"], 0)
        self.assertGreaterEqual(res["transcriptCount"], 2)
        self.assertGreaterEqual(res["chaptersCount"], 1)
        self.assertEqual(ocr_called[0], 0)
        self.assertEqual(courseware_called[0], 1)
        self.assertEqual(stages_seen["slides"][0], "skipped")
        self.assertEqual(stages_seen["ocr"][0], "skipped")
        self.assertEqual(stages_seen["note"][0], "skipped")

        # Original user file MUST remain completely untouched
        self.assertTrue(audio_file.is_file())
        self.assertEqual(hashlib.sha256(audio_file.read_bytes()).hexdigest(), orig_sha)

        # Saved cleanly to library and ready for offline SRT/VTT/TXT/MD export & chapters
        lib = Library(home / "notes")
        lib.scan()
        sid = res["sessionId"]
        exports_dir = self.root / "exports"
        srt_path, srt_meta = export_srt(lib, sid, exports_dir)
        vtt_path, _ = export_vtt(lib, sid, exports_dir)
        self.assertIn("00:00:00,000 -->", srt_path.read_text(encoding="utf-8"))
        self.assertTrue(vtt_path.read_text(encoding="utf-8").startswith("WEBVTT"))
        self.assertEqual(srt_meta["timeAxisUsed"], "original_media")

        ch_data = load_chapters(home / "notes" / sid)
        self.assertGreaterEqual(len(ch_data["chapters"]), 1)

    def test_retry_reuses_asr_and_slide_caches_after_ai_failure(self):
        home = self.root / "retry_data"
        mp4 = make_synthetic_mp4(self.root / "retry_course.mp4", duration=10.0, slide_change_every=5.0)

        engine = Engine(home / "notes", dict(DEFAULTS, baseURL="http://127.0.0.1:9999/v1"))
        registry = MediaRegistry(home)
        fps = FingerprintIndex(home)
        speed = SpeedHistory(home)
        policy = build_resource_policies()["balanced"]

        counters = {"asr": 0, "ocr": 0, "note": 0}

        def fake_asr(wav_path: Path, s0: float, s1: float) -> list[str]:
            counters["asr"] += 1
            return [f"[{s0:.2f}s] 课程内容片段 {counters['asr']}。"]

        def fake_ocr(_jpg: Path) -> str:
            counters["ocr"] += 1
            return f"第 {counters['ocr']} 页 PPT 标题"

        def flaky_note(course: str, sid: str, cfg: dict, template_id: str = "standard"):
            counters["note"] += 1
            if counters["note"] == 1:
                raise Problem("模拟网络断开：AI 接口连接超时")
            note_payload = {
                "report": "## 复习笔记\n\n已成功重试生成。",
                "transcript": [f"[0.00s] 课程内容片段 1。"],
                "frames": [],
                "warning": "",
            }
            save(home / "notes" / sid / "note.json", note_payload)
            return note_payload

        sid = "a1b2c3d4" + "0" * 24
        params = {
            "sessionId": sid,
            "sourceKind": "local",
            "filePath": str(mp4),
            "course": "缓存复用测试课",
            "mode": "full_multimedia",
            "enableFilter": False,
        }

        # Attempt 1: ASR + Slides + OCR succeed and cache; AI note fails
        with self.assertRaises(Problem):
            run_offline_pipeline(
                engine=engine,
                media_registry=registry,
                fingerprints=fps,
                speed_history=speed,
                models_dir=home / "models" / "sensevoice",
                videos_dir=home / "videos",
                params=params,
                policy=policy,
                on_stage=lambda *a: None,
                asr_fn=fake_asr,
                ocr_fn=fake_ocr,
                note_fn=flaky_note,
            )

        asr_after_first = counters["asr"]
        ocr_after_first = counters["ocr"]
        self.assertGreaterEqual(asr_after_first, 1)
        self.assertGreaterEqual(ocr_after_first, 1)

        # Attempt 2 (retry): MUST hit audio, ASR, slides, and OCR caches without re-running them!
        with patch("replay_companion.offline_pipeline.extract_audio_segments", side_effect=AssertionError("audio cache missed")), \
             patch("replay_companion.offline_pipeline.extract_slides_sparse", side_effect=AssertionError("slides cache missed")):
            res2 = run_offline_pipeline(
                engine=engine,
                media_registry=registry,
                fingerprints=fps,
                speed_history=speed,
                models_dir=home / "models" / "sensevoice",
                videos_dir=home / "videos",
                params=params,
                policy=policy,
                on_stage=lambda *a: None,
                asr_fn=fake_asr,
                ocr_fn=fake_ocr,
                note_fn=flaky_note,
            )

        self.assertTrue(res2["noteGenerated"])
        self.assertEqual(counters["asr"], asr_after_first)
        self.assertEqual(counters["ocr"], ocr_after_first)
        self.assertEqual(counters["note"], 2)


class Phase1SubtitlesAndMarkdownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.notes = self.root / "notes"
        self.out = self.root / "exports"

    def _make_session(self, sid: str, *, source: str, transcript: list, duration: float = 120.0,
                      timeline: list | None = None, report: str = "") -> Library:
        sdir = self.notes / sid
        sdir.mkdir(parents=True, exist_ok=True)
        save(sdir / "session.json", {
            "course": "药物化学与分析",
            "sessionId": sid,
            "createdAt": "2026-10-01T10:00:00+08:00",
            "duration": duration,
            "source": source,
            "preset": "general",
        })
        save(sdir / "transcript.json", transcript)
        if report:
            save(sdir / "note.json", {"report": report, "transcript": transcript, "frames": [], "warning": ""})
        if timeline:
            save_timeline(sdir, timeline)
        lib = Library(self.notes)
        lib.scan()
        return lib

    def test_subtitle_splitting_preserves_numbers_terms_and_english_words(self):
        long_text = (
            "今天我们来分析青霉素 penicillin G 在 pH 7.4 缓冲液中的水解速率，"
            "实验测得浓度为 0.5 mg/mL 时半衰期约为 3.14 小时，注意 Dr. Smith 的经典公式 IC50 = 12.5 nM！"
        )
        pieces = split_text_for_subtitles(long_text, max_units=24.0)
        self.assertGreaterEqual(len(pieces), 2)
        joined = " ".join(pieces)
        for token in ("penicillin", "pH 7.4", "0.5 mg/mL", "3.14", "Dr. Smith", "IC50", "12.5"):
            self.assertIn(token, joined)
            # Ensure none of these tokens were split across cue boundaries
            self.assertTrue(any(token in p for p in pieces), f"token {token!r} was split across {pieces}")

    def test_srt_vtt_txt_md_specs_monotonic_and_dual_timeline_and_estimated_flag(self):
        sid = "11112222" + "0" * 24
        # Simulate 2x browser recording where recorded_time = 10s corresponds to original_video_time = 20s
        lib = self._make_session(
            sid,
            source="browser",
            duration=120.0,
            transcript=[
                "[0.00s] 上节课回顾一下核心概念。今天重点讲解β-内酰胺类抗生素的构效关系，以及它们在临床治疗中的耐药机制和联合用药原则。",
                "[10.00s] 第二部分讨论头孢菌素分类，注意第三代药物的抗菌谱变化。",
                "[9.50s] 乱序边界条目测试，必须严格校验不重叠且无负时间。",
            ],
            timeline=[
                {"recordedTime": 0.0, "videoTime": 0.0, "rate": 2.0, "paused": False},
                {"recordedTime": 20.0, "videoTime": 40.0, "rate": 2.0, "paused": False},
            ],
        )

        # 1) Original video time axis (mapped via timeline.json)
        cues_orig, meta_orig = build_subtitle_cues(lib.get_session(sid), time_axis="original")
        self.assertEqual(meta_orig["timeAxisUsed"], "original_video")
        self.assertFalse(meta_orig["axisEstimated"])
        self.assertGreaterEqual(len(cues_orig), 3)
        # Verify strict non-negative, monotonic, non-overlapping invariant
        for i, cue in enumerate(cues_orig):
            self.assertGreaterEqual(cue.start, 0.0)
            self.assertGreater(cue.end, cue.start)
            if i > 0:
                self.assertGreaterEqual(cue.start, cues_orig[i - 1].end)
        # Recorded 10.0s mapped at 2x -> original ~20.0s
        self.assertTrue(any(abs(c.start - 20.0) <= 0.5 for c in cues_orig))

        # 2) Recorded clock time axis
        cues_rec, meta_rec = build_subtitle_cues(lib.get_session(sid), time_axis="recorded")
        self.assertEqual(meta_rec["timeAxisUsed"], "recorded")
        self.assertTrue(any(abs(c.start - 10.0) <= 0.5 for c in cues_rec))

        # 3) Standard SRT format check
        srt_path, _ = export_srt(lib, sid, self.out, time_axis="original")
        srt_text = srt_path.read_text(encoding="utf-8")
        self.assertRegex(srt_text, r"1\n\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}\n")

        # 4) Standard WebVTT format check
        vtt_path, _ = export_vtt(lib, sid, self.out, time_axis="original")
        vtt_text = vtt_path.read_text(encoding="utf-8")
        self.assertTrue(vtt_text.startswith("WEBVTT\nNOTE "))
        self.assertRegex(vtt_text, r"\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}")

        # 5) TXT plain text & Timestamped Markdown transcript
        txt_path, _ = export_transcript_txt(lib, sid, self.out)
        txt_text = txt_path.read_text(encoding="utf-8")
        self.assertNotIn("-->", txt_text)
        self.assertIn("头孢菌素", txt_text)

        md_tr_path, _ = export_transcript_markdown(lib, sid, self.out, time_axis="original")
        md_tr_text = md_tr_path.read_text(encoding="utf-8")
        self.assertIn("原视频", md_tr_text)
        self.assertIn("录制", md_tr_text)  # Shows recorded clock alongside original video time when distinct

        # 6) Missing timeline & missing timestamps -> MUST explicitly mark estimated alignment!
        sid_est = "33334444" + "0" * 24
        lib_est = self._make_session(
            sid_est,
            source="screen",
            duration=60.0,
            transcript=["没有时间戳的第一段讲解内容。", "没有时间戳的第二段讲解内容。"],
        )
        _, meta_est = build_subtitle_cues(lib_est.get_session(sid_est), time_axis="original")
        self.assertTrue(meta_est["estimatedAlignment"])
        self.assertTrue(meta_est["axisEstimated"])
        self.assertEqual(meta_est["timeAxisUsed"], "estimated_uniform")

    def test_markdown_latex_normalization_and_standalone_vs_zip(self):
        raw_md = (
            r"行内公式 \( E = mc^2 \) 与 $ \alpha + \beta $，价格 \$100 保留。" + "\n\n"
            r"\[" + "\n"
            r"\int_0^1 x^2 \, dx = \frac{1}{3}" + "\n"
            r"\]" + "\n\n"
            "```python\n"
            r"# code block must stay untouched: \( x \) and \[ y \]" + "\n"
            "```\n"
            r"行内代码 `\( a + b \)` 不被修改。" + "\n"
        )
        norm = normalize_latex_delimiters(raw_md)
        self.assertIn("$E = mc^2$ 与 $\\alpha + \\beta$", norm)
        self.assertIn(r"\$100", norm)
        self.assertIn("$$\n\\int_0^1 x^2 \\, dx = \\frac{1}{3}\n$$", norm)
        self.assertIn(r"# code block must stay untouched: \( x \) and \[ y \]", norm)
        self.assertIn(r"`\( a + b \)`", norm)

        sid = "55556666" + "0" * 24
        lib = self._make_session(sid, source="mp4", duration=90.0, transcript=["[5.00s] 推导公式。"], report=raw_md)
        md_file = export_markdown_file(lib, sid, self.out, include_front_matter=True)
        self.assertEqual(md_file.suffix, ".md")
        content = md_file.read_text(encoding="utf-8")
        self.assertIn("$E = mc^2$", content)
        self.assertIn("$$\n\\int_0^1", content)

        zip_file = export_markdown_session(lib, sid, self.out, zip_bundle=True)
        self.assertTrue(zipfile.is_zipfile(zip_file))


class Phase1ChaptersTests(unittest.TestCase):
    def test_ai_chapter_piggyback_extraction_and_strict_validation_and_degradation(self):
        # 1) Valid embedded lecture-chapters block extracted with zero extra API calls
        report_with_chapters = (
            "## 药物分类\n\n核心内容 [课堂 0:05 · transcript:t1]。\n\n"
            "```lecture-chapters\n"
            '[{"start": "00:00", "title": "上节课回顾", "heading": "药物分类"}, '
            '{"start": "03:25", "title": "药物分类概述", "heading": "药物分类"}]\n'
            "```\n"
        )
        clean_md, raw_json = extract_chapters_block(report_with_chapters)
        self.assertNotIn("lecture-chapters", clean_md)
        self.assertIsNotNone(raw_json)
        chapters, warns = parse_and_validate_ai_chapters(raw_json or "", duration=600.0)
        self.assertEqual(len(chapters), 2)
        self.assertEqual(chapters[0]["startTime"], 0.0)
        self.assertEqual(chapters[1]["startTime"], 205.0)
        self.assertEqual(chapters[1]["title"], "药物分类概述")
        self.assertEqual(warns, [])

        # 2) Malformed JSON -> graceful degradation (returns empty + warning, no crash)
        bad_ch, bad_warns = parse_and_validate_ai_chapters("{not valid json [", duration=300.0)
        self.assertEqual(bad_ch, [])
        self.assertTrue(bad_warns)

        # 3) Illegal timestamps (negative, out of bounds > duration, out-of-order, duplicate, over-segmented)
        noisy_json = json.dumps([
            {"start": "-00:10", "title": "负时间非法"},
            {"start": "00:00", "title": "课程导入"},
            {"start": "00:02", "title": "过度分段过近"},
            {"start": "04:00", "title": "核心机制"},
            {"start": "02:00", "title": "乱序倒退时间"},
            {"start": "06:00", "title": "核心机制"},  # duplicate title
            {"start": "99:59", "title": "超出视频时长"},
        ], ensure_ascii=False)
        ch_clean, ch_warns = parse_and_validate_ai_chapters(noisy_json, duration=600.0, min_gap_sec=20.0)
        self.assertTrue(ch_warns)
        # Either filtered cleanly to valid monotonic chapters or degraded cleanly if majority invalid
        for idx, item in enumerate(ch_clean):
            self.assertGreaterEqual(item["startTime"], 0.0)
            self.assertLessEqual(item["startTime"], 600.0)
            if idx > 0:
                self.assertGreater(item["startTime"], ch_clean[idx - 1]["startTime"])

        # 4) End-to-end NoteGenerator piggyback: zero extra LLM calls beyond normal chunk + final merge
        material = from_engine_payload(
            "药理学",
            transcript=[
                {"id": "transcript:t1", "text": "上节课回顾青霉素结构。", "recorded_time": 0.0, "original_video_time": 0.0},
                {"id": "transcript:t2", "text": "接下来讲药物分类概述。", "recorded_time": 120.0, "original_video_time": 120.0},
            ],
        )
        material = material.from_dict({**material.to_dict(), "metadata": {"duration": 300.0}})
        client = _MockClient([
            "分段摘要 [课堂 0:00 · transcript:t1]",
            "## 药物分类概述\n\n正文总结 [课堂 0:00 · transcript:t1]。\n\n"
            "```lecture-chapters\n"
            '[{"start": "00:00", "title": "上节课回顾"}, {"start": "02:00", "title": "药物分类概述"}]\n'
            "```",
        ])
        gen = NoteGenerator(client, "mock-model")
        res = gen.generate(material)
        self.assertEqual(client.calls, 2)  # 1 chunk + 1 final merge; ZERO extra calls for chapters!
        self.assertNotIn("lecture-chapters", res.report)
        self.assertEqual(len(res.chapters), 2)
        self.assertEqual(res.chapters[1]["startTime"], 120.0)

    def test_offline_rule_chapters_and_manual_validation(self):
        # Offline rule-based chapters from PPT OCR + transcript cues on original timeline
        chapters = generate_rule_chapters(
            transcript=[
                "[0.00s] 上节课回顾了受体理论。",
                "[120.00s] 接下来我们讲药物吸收与分布。",
                "[300.00s] 最后总结一下重点内容。",
            ],
            ocr_items=[
                {"timestamp": 0.0, "text": "1/20\n上节课回顾"},
                {"timestamp": 125.0, "text": "药物吸收与分布\n口服吸收影响因素"},
                {"timestamp": 305.0, "text": "本节总结"},
            ],
            source_type="mp4",
            duration=420.0,
        )
        self.assertGreaterEqual(len(chapters), 3)
        self.assertTrue(all(c["source"] == "rules" for c in chapters))
        for i in range(1, len(chapters)):
            self.assertGreater(chapters[i]["startTime"], chapters[i - 1]["startTime"])

        # Manual chapter validation accepts valid edits and rejects invalid ones
        manual = validate_manual_chapters(
            [{"startTime": "03:25", "title": "药物分类概述"}, {"startTime": "00:00", "title": "上节课回顾"}],
            duration=600.0,
        )
        self.assertEqual([c["startTime"] for c in manual], [0.0, 205.0])
        self.assertEqual(manual[0]["source"], "manual")

        with self.assertRaises(Problem):
            validate_manual_chapters([{"startTime": "15:00", "title": "越界"}], duration=600.0)
        with self.assertRaises(Problem):
            validate_manual_chapters([{"startTime": "-5", "title": "负时间"}], duration=600.0)
        with self.assertRaises(Problem):
            validate_manual_chapters([{"startTime": "00:10", "title": ""}], duration=600.0)


class Phase1HttpIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server, self.engine, _ = make_server(self.root / "data", 0)
        self.addCleanup(self.server.server_close)
        self.host = f"127.0.0.1:{self.server.server_port}"
        import threading
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)

    def _post(self, path: str, body: dict | bytes, extra_headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        headers = {
            "Host": self.host,
            "Origin": f"http://{self.host}",
            "X-Lecture": "1",
        }
        if isinstance(body, dict):
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        else:
            payload = body
        if extra_headers:
            headers.update(extra_headers)
        conn.request("POST", path, body=payload, headers=headers)
        res = conn.getresponse()
        raw = res.read()
        conn.close()
        return res.status, json.loads(raw.decode("utf-8"))

    def _get(self, path: str, extra_headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        headers = {"Host": self.host}
        if extra_headers:
            headers.update(extra_headers)
        conn.request("GET", path, headers=headers)
        res = conn.getresponse()
        data = res.read()
        hdrs = dict(res.getheaders())
        conn.close()
        return res.status, hdrs, data

    def test_upload_audio_range_stream_exports_and_chapter_api(self):
        mp3_path = make_synthetic_audio(self.root / "测试 音频.mp3", "mp3", duration=6.0)
        mp3_bytes = mp3_path.read_bytes()

        # Patch ASR inside offline_pipeline so HTTP upload runs fast offline without model weights
        fake_asr_lines = lambda wav_p, s0, s1: [
            f"[{s0:.2f}s] 第一段测试语音内容。",
            f"[{s0 + 3.0:.2f}s] 接下来讲第二段测试语音内容。",
        ]
        with patch("replay_companion.offline_pipeline.transcribe_chunk", side_effect=lambda *a, **kw: fake_asr_lines(a[0], kw.get("offset_sec", 0.0), kw.get("offset_sec", 0.0) + 5.0)), \
             patch("replay_companion.offline_pipeline.prepare_asr", return_value=[]), \
             patch("replay_companion.offline_pipeline.get_shared_recognizer", return_value=object()):
            meta_hdr = urllib.parse.quote(json.dumps({
                "course": "纯音频 HTTP 集成测试",
                "mode": "fast_text",
                "fileName": "测试 音频.mp3",
                "enableFilter": False,
            }, ensure_ascii=False))
            code, task = self._post("/api/offline-upload", mp3_bytes, {"X-Video": meta_hdr})
            self.assertEqual(code, 200, task)
            sid = task["sessionId"]

            # Wait for task completion (no-key offline mode should complete cleanly!)
            deadline = time.monotonic() + 10.0
            final_task = None
            while time.monotonic() < deadline:
                _, st = self._post("/api/status", {})
                found = [t for t in st.get("offlineTasks", []) if t["taskId"] == task["taskId"]]
                if found and found[0]["status"] in ("completed", "failed"):
                    final_task = found[0]
                    break
                time.sleep(0.1)
            self.assertIsNotNone(final_task)
            self.assertEqual(final_task["status"], "completed", final_task)
            self.assertEqual(final_task["mediaType"], "audio")
            self.assertTrue(final_task["offlineMode"])

        # Verify Range media streaming serves audio/mpeg
        st_code, hdrs, chunk = self._get(f"/api/media/{sid}", {"Range": "bytes=0-127"})
        self.assertEqual(st_code, 206)
        self.assertEqual(hdrs.get("Content-Type"), "audio/mpeg")
        self.assertEqual(len(chunk), 128)

        # Verify library/session returns mediaType=audio and auto chapters
        code, detail = self._post("/api/library/session", {"sessionId": sid})
        self.assertEqual(code, 200)
        self.assertEqual(detail["media"]["mediaType"], "audio")
        self.assertGreaterEqual(len(detail["chapters"]), 1)

        # Verify manual chapter save & reload
        code, saved_ch = self._post("/api/session/chapters-save", {
            "sessionId": sid,
            "chapters": [
                {"startTime": "00:00", "title": "开场导学"},
                {"startTime": "00:03", "title": "核心要点"},
            ],
        })
        self.assertEqual(code, 200, saved_ch)
        self.assertEqual(saved_ch["source"], "manual")
        self.assertEqual(len(saved_ch["chapters"]), 2)

        # Verify invalid chapter rejected with HTTP 400
        code_bad, _ = self._post("/api/session/chapters-save", {
            "sessionId": sid,
            "chapters": [{"startTime": "59:59", "title": "越界章节"}],
        })
        self.assertEqual(code_bad, 400)

        # Verify SRT, WebVTT, TXT, and Markdown transcript exports via HTTP API
        for fmt, ext in (("srt", ".srt"), ("vtt", ".vtt"), ("transcript_txt", ".txt"), ("transcript_md", ".md")):
            code, exp = self._post("/api/library/export", {"format": fmt, "sessionId": sid})
            self.assertEqual(code, 200, exp)
            self.assertTrue(exp["fileName"].endswith(ext))
            dl_code, _, dl_bytes = self._get(exp["downloadUrl"])
            self.assertEqual(dl_code, 200)
            self.assertTrue(len(dl_bytes.decode("utf-8").strip()) > 0)

        # Verify standalone singleFile Markdown export
        code, exp_md = self._post("/api/library/export", {
            "format": "markdown_session",
            "sessionId": sid,
            "zip": False,
            "singleFile": True,
        })
        self.assertEqual(code, 200, exp_md)
        self.assertTrue(exp_md["fileName"].endswith(".md"))
        dl_code, _, _ = self._get(exp_md["downloadUrl"])
        self.assertEqual(dl_code, 200)


if __name__ == "__main__":
    unittest.main()
