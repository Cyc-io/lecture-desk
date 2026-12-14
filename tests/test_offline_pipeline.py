"""Lightweight synthetic test suite for offline fast parsing, HTTP Range on-demand IO,
multicam identification, sparse PPT extraction, content filtering, stage caching,
local player Range streaming, resource policies, and storage management.

Strictly uses small local synthetic MP4 fixtures and a local mock HTTP server —
zero real course downloads and zero paid API calls."""
from __future__ import annotations

from fractions import Fraction
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import av
import cv2
import httpx
import numpy as np

from replay_companion.__main__ import make_server
from replay_companion.benchmarks import SpeedHistory, recommend_modes
from replay_companion.content_filter import (
    detect_silence_intervals,
    filter_asr_repetitions,
    load_filter_report,
    restore_filtered_segment,
    run_content_filter,
)
from replay_companion.fast_media import (
    RangeFallbackRequired,
    RangeFileIO,
    extract_audio_segments,
    extract_slides_sparse,
    parse_time_ranges,
    probe_media,
)
from replay_companion.media_registry import MediaRegistry
from replay_companion.multicam import analyze_local_cameras
from replay_companion.offline_pipeline import build_resource_policies, run_offline_pipeline
from replay_companion.provider import Problem
from replay_companion.stage_cache import FingerprintIndex, StageCache, compute_media_fingerprint


def make_synthetic_mp4(
    path: Path,
    *,
    duration: float = 10.0,
    fps: int = 5,
    width: int = 320,
    height: int = 180,
    include_audio: bool = True,
    audio_pattern: str = "tone",  # "tone" | "speech_and_silence" | "silent"
    video_pattern: str = "slides",  # "slides" | "noisy_cam" | "black_then_slide"
    slide_change_every: float = 10.0,
    faststart: bool = True,
) -> Path:
    """Fast local synthetic MP4 generator (<=1s per fixture)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    opts = {"movflags": "+faststart"} if faststart else {}
    with av.open(str(path), "w", format="mp4", options=opts) as container:
        v_stream = container.add_stream("mpeg4", rate=fps)
        v_stream.width = width
        v_stream.height = height
        v_stream.pix_fmt = "yuv420p"
        v_stream.bit_rate = 350_000

        a_stream = None
        if include_audio:
            a_stream = container.add_stream("aac", rate=16000)
            a_stream.layout = "mono"

        total_frames = max(1, int(round(duration * fps)))
        rng = np.random.default_rng(42)

        for i in range(total_frames):
            t = i / fps
            if video_pattern == "black_then_slide" and t < 4.5:
                img = np.zeros((height, width, 3), dtype=np.uint8)
            elif video_pattern == "noisy_cam":
                # Simulated moving instructor camera (high variance, constantly changing)
                img = rng.integers(30, 210, size=(height, width, 3), dtype=np.uint8)
            else:
                slide_idx = int(t // max(1.0, slide_change_every)) + 1
                img = np.full((height, width, 3), 245, dtype=np.uint8)
                cv2.rectangle(img, (12, 12), (width - 12, 42), (30, 80, 140), -1)
                cv2.putText(img, f"SLIDE {slide_idx}", (22, 34), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
                for row in range(3):
                    y = 70 + row * 28
                    cv2.putText(img, f"Topic {slide_idx}.{row + 1} Key Concept", (20, y),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.48, (25, 25, 25), 1)
                # Distinctive geometric marker per slide
                cv2.circle(img, (width - 45, 70 + (slide_idx * 23) % max(30, height - 90)), 14, (20, 110, 90), -1)

            frame = av.VideoFrame.from_ndarray(img, format="bgr24")
            frame.pts = i
            frame.time_base = Fraction(1, fps)
            for pkt in v_stream.encode(frame):
                container.mux(pkt)

        if a_stream is not None:
            sr = 16000
            chunk_n = 1024
            total_samples = int(round(duration * sr))
            for pos in range(0, total_samples, chunk_n):
                n = min(chunk_n, total_samples - pos)
                t0 = pos / sr
                tt = (np.arange(n, dtype=np.float32) + pos) / sr
                if audio_pattern == "silent":
                    sig = np.zeros(n, dtype=np.float32)
                elif audio_pattern == "speech_and_silence":
                    # 0-9s pre-class silence, 9-13s speech, 13-17s short 4s pause (MUST NOT skip),
                    # 17-21s speech, 21-30s trailing silence
                    if (9.0 <= t0 < 13.0) or (17.0 <= t0 < 21.0):
                        sig = 0.35 * np.sin(2 * np.pi * 440.0 * tt)
                    else:
                        sig = np.zeros(n, dtype=np.float32)
                else:
                    sig = 0.28 * np.sin(2 * np.pi * (380.0 + 40.0 * int(t0 // 3)) * tt)
                pcm = (sig * 32767.0).astype("<i2").reshape(1, -1)
                aframe = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
                aframe.sample_rate = sr
                aframe.pts = pos
                aframe.time_base = Fraction(1, sr)
                for pkt in a_stream.encode(aframe):
                    container.mux(pkt)
            for pkt in a_stream.encode(None):
                container.mux(pkt)

        for pkt in v_stream.encode(None):
            container.mux(pkt)
    return path


class _MockRangeServer:
    """Local HTTP server supporting HTTP 206 Range or intentionally ignoring Range (200)."""

    def __init__(self, payload: bytes, *, ignore_range: bool = False, etag: str = '"synth-v1"') -> None:
        self.payload = payload
        self.ignore_range = ignore_range
        self.etag = etag
        self.requests: list[tuple[str, str | None]] = []
        outer = self

        class _H(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                rng = self.headers.get("Range")
                outer.requests.append((self.path, rng))
                if outer.ignore_range or not rng:
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(outer.payload)))
                    self.end_headers()
                    # Only send a tiny header if client stops early
                    try:
                        self.wfile.write(outer.payload[:65536])
                    except OSError:
                        pass
                    return
                m = re.fullmatch(r"bytes=(\d+)-(\d+)", rng)
                if not m:
                    self.send_response(416)
                    self.end_headers()
                    return
                a, b = int(m.group(1)), min(int(m.group(2)), len(outer.payload) - 1)
                chunk = outer.payload[a:b + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("ETag", outer.etag)
                self.send_header("Content-Range", f"bytes {a}-{b}/{len(outer.payload)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def make_fetcher(self):
        def fetch(first: int, last: int, identity):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            try:
                conn.request("GET", "/course.mp4", headers={"Range": f"bytes={first}-{last}"})
                res = conn.getresponse()
                if res.status != 206:
                    res.close()
                    raise Problem(f"服务器忽略 Range（HTTP {res.status}），已立即停止读取")
                m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", res.getheader("Content-Range", ""))
                if not m:
                    raise Problem("缺少 Content-Range")
                total = int(m.group(3))
                tag = res.getheader("ETag", "")
                data = res.read()
                return data, (total, tag)
            finally:
                conn.close()
        return fetch


class OfflinePipelineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="测试离线解析_")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_voice_warning_survives_task_session_and_reader(self):
        from replay_companion.voice import VOICE_WARNING
        server, engine, _ = make_server(self.root / "home", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False) as client:
                for name, audio, mode in (("无音轨", False, "fast_text"), ("静音", True, "full_multimedia")):
                    path = make_synthetic_mp4(self.root / (name + ".mp4"), duration=4, fps=4,
                                              include_audio=audio, audio_pattern="silent")
                    task = server.coordinator.enqueue_offline_task(
                        {"course": name, "filePath": str(path), "mode": mode, "enableOcr": False},
                        asr_fn=lambda *args: self.fail("静音不应转写"),
                        note_fn=lambda *args, **kw: self.fail("空材料不应调用模型"))
                    for _ in range(150):
                        item = next(t for t in server.coordinator.list_offline_tasks() if t["taskId"] == task["taskId"])
                        if item["status"] in ("completed", "failed"):
                            break
                        time.sleep(.1)
                    self.assertEqual(item["status"], "completed", item)
                    sid = task["sessionId"]
                    self.assertEqual(item["result"]["voiceWarning"], VOICE_WARNING)
                    meta = json.loads((engine.root / sid / "session.json").read_text("utf-8-sig"))
                    self.assertEqual(meta["voiceWarning"], VOICE_WARNING)
                    detail = client.post("/api/library/session", json={"sessionId": sid}).json()
                    self.assertEqual(detail.get("voiceWarning"), VOICE_WARNING, detail)
                    self.assertEqual(detail["processingMode"], mode)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_1_audio_independent_decode_and_time_ranges_and_chinese_path(self):
        mp4 = make_synthetic_mp4(self.root / "药理学_中文目录" / "第1讲_10秒.mp4", duration=10.0)
        info = probe_media(mp4)
        self.assertTrue(info["hasAudio"])
        self.assertTrue(info["hasVideo"])
        self.assertTrue(info["faststart"])
        self.assertAlmostEqual(info["duration"], 10.0, delta=0.8)

        # Custom multi-range processing preserving original video timestamps
        ranges = parse_time_ranges("00:00:02 - 00:00:05, 00:00:07 - 00:00:09", duration=info["duration"])
        self.assertEqual(len(ranges), 2)
        out = self.root / "audio_out"
        chunks_seen = []
        res = extract_audio_segments(
            mp4,
            out,
            time_ranges=ranges,
            on_chunk_ready=lambda p, s0, s1: chunks_seen.append((p.name, round(s0, 1), round(s1, 1))),
        )
        self.assertTrue(res.has_audio)
        self.assertEqual(len(res.files), 2)
        self.assertEqual(len(chunks_seen), 2)
        # Verify WAV filename timestamps preserve original video clock (~2000ms and ~7000ms)
        stamps = [int(p.stem.split("-")[1]) / 1000.0 for p in res.files]
        self.assertGreaterEqual(stamps[0], 1.8)
        self.assertLessEqual(stamps[0], 2.5)
        self.assertGreaterEqual(stamps[1], 6.8)
        self.assertLessEqual(stamps[1], 7.5)

    def test_2_sparse_ppt_60s_true_decode_reduction_and_black_screen(self):
        # 60s simulated PPT video flipping every 12s -> 5 distinct slides at 5fps = 300 total frames
        mp4 = make_synthetic_mp4(
            self.root / "ppt_60s.mp4",
            duration=60.0,
            fps=5,
            include_audio=False,
            video_pattern="slides",
            slide_change_every=12.0,
        )
        out = self.root / "slides_60s"
        s_res = extract_slides_sparse(mp4, out, base_interval=3.0, min_interval=2.0, max_interval=8.0)
        self.assertGreaterEqual(len(s_res.files), 4)
        self.assertLess(s_res.decoded_frames, s_res.estimated_total_frames * 0.5)

        # Black screen detection without false-flagging static PPT
        mp4_blk = make_synthetic_mp4(
            self.root / "black_then_slide.mp4",
            duration=10.0,
            fps=5,
            include_audio=False,
            video_pattern="black_then_slide",
        )
        blk_res = extract_slides_sparse(mp4_blk, self.root / "slides_blk", base_interval=1.0, min_interval=1.0)
        self.assertGreaterEqual(len(blk_res.files), 1)
        self.assertGreaterEqual(len(blk_res.skipped_blank_ranges), 1)

    def test_3_audio_less_video_and_corrupted_truncated_files(self):
        no_audio = make_synthetic_mp4(self.root / "no_audio.mp4", duration=6.0, include_audio=False)
        info = probe_media(no_audio)
        self.assertFalse(info["hasAudio"])
        self.assertTrue(info["hasVideo"])
        a_res = extract_audio_segments(no_audio, self.root / "no_audio_out")
        self.assertFalse(a_res.has_audio)
        self.assertEqual(a_res.files, [])

        # Corrupted / truncated files must fail cleanly
        corrupt = self.root / "corrupt.mp4"
        corrupt.write_bytes(b"NOT_AN_MP4_HEADER_1234567890")
        with self.assertRaises(Problem):
            probe_media(corrupt)

        truncated = self.root / "truncated.mp4"
        truncated.write_bytes(no_audio.read_bytes()[:256])
        with self.assertRaises(Problem):
            probe_media(truncated)

    def test_4_multicam_smart_identification_and_offset_alignment(self):
        # Cam 1: Audio + constantly noisy camera (NOT PPT)
        cam1 = make_synthetic_mp4(
            self.root / "cam1_teacher.mp4",
            duration=12.0,
            fps=4,
            include_audio=True,
            audio_pattern="tone",
            video_pattern="noisy_cam",
        )
        # Cam 2: Silent + clean PPT slides
        cam2 = make_synthetic_mp4(
            self.root / "cam2_slides.mp4",
            duration=12.0,
            fps=4,
            include_audio=False,
            video_pattern="slides",
            slide_change_every=6.0,
        )
        analysis = analyze_local_cameras([cam1, cam2])
        self.assertEqual(len(analysis["tracks"]), 2)
        self.assertEqual(analysis["recommendedAudio"], "local-1")
        self.assertEqual(analysis["recommendedSlide"], "local-2")

        # Offset alignment shifts board timestamp cleanly
        s_res = extract_slides_sparse(cam2, self.root / "cam2_offset", base_interval=2.0, slide_offset_sec=2.5)
        self.assertTrue(len(s_res.files) >= 1)
        self.assertGreaterEqual(s_res.files[0]["originalTime"], 2.4)

    def test_5_content_filter_vad_pause_protection_and_restore(self):
        # 30s audio: 0-9s pre-class silence, 9-13s speech, 13-17s normal 4s teacher pause,
        # 17-21s speech, 21-30s post-class silence
        mp4 = make_synthetic_mp4(
            self.root / "speech_30s.mp4",
            duration=30.0,
            fps=2,
            include_audio=True,
            audio_pattern="speech_and_silence",
        )
        sdir = self.root / "filter_sess"
        a_res = extract_audio_segments(mp4, sdir)
        silences = detect_silence_intervals(a_res.files, total_duration=30.0)
        kinds = [s["kind"] for s in silences]
        self.assertIn("pre_class_waiting", kinds)
        self.assertIn("post_class_silence", kinds)
        # Normal 4s pause (13-17s) MUST NOT be flagged!
        for seg in silences:
            self.assertFalse(12.5 <= seg["start"] <= 14.0 and seg["end"] <= 18.0)

        # ASR repetition loop detection & restoration
        raw_lines = [
            "[9.20s] 下面我们开始讲解药代动力学",
            "[10.50s] 谢谢大家",
            "[11.50s] 谢谢大家",
            "[12.50s] 谢谢大家",
            "[13.50s] 谢谢大家",
            "[18.00s] 消除半衰期与表观分布容积有关",
        ]
        kept, report = run_content_filter(sdir, a_res.files, raw_lines, total_duration=30.0, enabled=True)
        self.assertEqual(len(kept), 3)
        (sdir / "transcript.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
        rep_seg = next(s for s in report["segments"] if s["kind"] == "asr_repetition")
        restored = restore_filtered_segment(sdir, rep_seg["id"])
        self.assertEqual(restored["restored"], 1)
        tr_after = json.loads((sdir / "transcript.json").read_text("utf-8"))
        self.assertEqual(len(tr_after), 6)

    def test_6_mock_http_range_ondemand_and_range_ignored_stop(self):
        mp4 = make_synthetic_mp4(
            self.root / "range_sample.mp4",
            duration=20.0,
            fps=5,
            width=480,
            height=270,
            include_audio=True,
            faststart=True,
        )
        payload = mp4.read_bytes()

        # Case A: Server supports HTTP 206 Range -> on-demand slice extraction
        with _MockRangeServer(payload, ignore_range=False) as srv:
            rio = RangeFileIO(srv.make_fetcher(), block_size=32 * 1024)
            res = extract_audio_segments(rio, self.root / "range_audio", time_ranges=[(2.0, 6.0)])
            self.assertTrue(res.has_audio)
            self.assertEqual(len(res.files), 1)
            self.assertGreater(res.bytes_downloaded, 0)
            self.assertLess(res.bytes_downloaded, len(payload))
            self.assertLess(res.transfer_ratio, 0.95)

        # Case B: Server ignores Range (returns HTTP 200) -> immediately stops without downloading full file
        with _MockRangeServer(payload, ignore_range=True) as srv:
            with self.assertRaises(RangeFallbackRequired):
                RangeFileIO(srv.make_fetcher(), block_size=32 * 1024)
            self.assertEqual(len(srv.requests), 1)

    def test_7_honest_recommender_and_long_course_timeline_simulation(self):
        hist = SpeedHistory(self.root / "hist_home")
        # Without history -> MUST NOT fabricate time estimates
        r0 = recommend_modes(hist, duration=5400.0, size_bytes=800_000_000, supports_offline=True)
        fast0 = next(m for m in r0["modes"] if m["id"] == "fast_text")
        self.assertIsNone(fast0["estimatedSeconds"])
        self.assertEqual(fast0["estimateLabel"], "暂无法估算")
        self.assertFalse(fast0["hasHistoricalData"])

        # After recording real samples -> estimates dynamically from actual history
        hist.record_stage("audio", 30.0, 0.3)
        hist.record_stage("asr", 30.0, 3.0)
        hist.record_stage("slides", 30.0, 1.0)
        r1 = recommend_modes(hist, duration=5400.0, supports_offline=True, confirmed_playback_speed=2.0)
        fast1 = next(m for m in r1["modes"] if m["id"] == "fast_text")
        rt1 = next(m for m in r1["modes"] if m["id"] == "realtime_recording")
        self.assertIsNotNone(fast1["estimatedSeconds"])
        self.assertTrue(fast1["hasHistoricalData"])
        self.assertEqual(rt1["estimatedSeconds"], 2700.0)

        # Long-course multi-range parsing boundary test (90-min course without generating 90-min video)
        long_ranges = parse_time_ranges("00:10:00 - 00:35:00, 01:00:00 - 01:25:00", duration=5400.0)
        self.assertEqual(long_ranges, [(600.0, 2100.0), (3600.0, 5100.0)])

    def test_8_pipeline_cache_reuse_cost_control_and_http_player_storage_end_to_end(self):
        home = self.root / "app_home"
        mp4 = make_synthetic_mp4(self.root / "药化_完整测试.mp4", duration=10.0, fps=4, slide_change_every=4.0)

        server, engine, _ = make_server(home, 0)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{server.server_port}"
        headers = {"Origin": base, "X-Lecture": "1"}

        asr_calls = []
        ocr_calls = []
        note_calls = []

        def fake_asr(wav_p, s0, s1):
            asr_calls.append(wav_p.name)
            return [f"[{s0 + 1.0:.2f}s] 苯二氮卓类药物作用于 GABA-A 受体。"]

        def fake_ocr(jpg_p):
            ocr_calls.append(jpg_p.name)
            return "Slide OCR: GABA-A Receptor Mechanism"

        def fake_note(course, sid, cfg, template_id="standard"):
            note_calls.append((sid, template_id, cfg.get("model")))
            return engine.library.save_generated_note(
                sid,
                f"# {course}\n\n- 关键机制 [00:01]\n- 模板：{template_id}",
                expected_revision=engine.library.note_state(sid)["revision"],
                frames=[],
                transcript=["[1.00s] 苯二氮卓类药物作用于 GABA-A 受体。"],
                warning="",
                intelligence={"template_id": template_id},
            )

        try:
            with httpx.Client(base_url=base, headers=headers, timeout=20.0, trust_env=False) as client:
                # 1. Verify assets_only mode NEVER calls AI note generation (cost control!)
                task1 = server.coordinator.enqueue_offline_task(
                    {
                        "course": "药理学第8周",
                        "mode": "assets_only",
                        "sourceKind": "local",
                        "filePath": str(mp4),
                        "assets": {"audio": True, "transcript": True, "slides": True, "ocr": True},
                    },
                    asr_fn=fake_asr,
                    ocr_fn=fake_ocr,
                    note_fn=fake_note,
                )
                sid = task1["sessionId"]
                for _ in range(80):
                    st = client.post("/api/status", json={}).json()
                    ot = next((x for x in st["offlineTasks"] if x["taskId"] == task1["taskId"]), None)
                    if ot and ot["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.1)
                self.assertEqual(ot["status"], "completed", ot)
                self.assertEqual(len(note_calls), 0)  # ZERO paid API calls in assets_only!
                self.assertGreaterEqual(len(asr_calls), 1)
                self.assertGreaterEqual(len(ocr_calls), 1)

                # 2. Reprocess same session with full_multimedia + template A -> reuses audio/ASR/slides/OCR!
                asr_before, ocr_before = len(asr_calls), len(ocr_calls)
                task2 = server.coordinator.enqueue_offline_task(
                    {
                        "sessionId": sid,
                        "course": "药理学第8周",
                        "mode": "full_multimedia",
                        "sourceKind": "reprocess",
                        "templateId": "standard",
                    },
                    asr_fn=fake_asr,
                    ocr_fn=fake_ocr,
                    note_fn=fake_note,
                )
                for _ in range(80):
                    st = client.post("/api/status", json={}).json()
                    ot2 = next((x for x in st["offlineTasks"] if x["taskId"] == task2["taskId"]), None)
                    if ot2 and ot2["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.1)
                self.assertEqual(ot2["status"], "completed", ot2)
                self.assertEqual(len(asr_calls), asr_before)  # ASR cache HIT!
                self.assertEqual(len(ocr_calls), ocr_before)  # OCR cache HIT!
                self.assertEqual(len(note_calls), 1)

                # 3. Change template -> ONLY note stage reruns; ASR & OCR still cached!
                task3 = server.coordinator.enqueue_offline_task(
                    {
                        "sessionId": sid,
                        "course": "药理学第8周",
                        "mode": "full_multimedia",
                        "sourceKind": "reprocess",
                        "templateId": "exam",
                    },
                    asr_fn=fake_asr,
                    ocr_fn=fake_ocr,
                    note_fn=fake_note,
                )
                for _ in range(80):
                    st = client.post("/api/status", json={}).json()
                    ot3 = next((x for x in st["offlineTasks"] if x["taskId"] == task3["taskId"]), None)
                    if ot3 and ot3["status"] in ("completed", "failed"):
                        break
                    time.sleep(0.1)
                self.assertEqual(ot3["status"], "completed", ot3)
                self.assertEqual(len(asr_calls), asr_before)
                self.assertEqual(len(ocr_calls), ocr_before)
                self.assertEqual(len(note_calls), 2)

                # 4. Duplicate detection and retries must use the renamed course.
                new_name = "药理学 · 第八讲"
                renamed = client.post("/api/library/metadata", json={"sessionId": sid, "course": new_name})
                self.assertEqual(renamed.status_code, 200, renamed.text)
                self.assertEqual(server.coordinator._offline_tasks[task1["taskId"]]["params"]["course"], new_name)
                tasks = server.coordinator.list_offline_tasks()
                self.assertTrue(all(t["course"] == new_name for t in tasks if t["sessionId"] == sid))
                probe_res = client.post("/api/offline-probe-local", json={"path": str(mp4)}).json()
                self.assertTrue(any(d["sessionId"] == sid and d["course"] == new_name for d in probe_res["duplicates"]))

                # 5. Local Media Player HTTP 206 Range streaming & security allowlist
                r_range = client.get(f"/api/media/{sid}", headers={"Range": "bytes=0-1023"})
                self.assertEqual(r_range.status_code, 206)
                self.assertEqual(len(r_range.content), 1024)
                self.assertEqual(r_range.content[4:8], b"ftyp")
                self.assertIn("bytes 0-1023/", r_range.headers.get("Content-Range", ""))

                # Unregistered / traversal paths MUST be rejected (404)
                self.assertEqual(client.get("/api/media/00000000000000000000000000000000").status_code, 404)
                self.assertEqual(client.get("/api/media/../../Windows/win.ini").status_code, 404)

                # Playback position save & restore
                pos_res = client.post("/api/session/media-position", json={"sessionId": sid, "positionSec": 6.5}).json()
                self.assertEqual(pos_res["lastPositionSec"], 6.5)

                # 6. Resource Policy actually switches concurrency
                pol_eco = client.post("/api/resource-policy", json={"policyId": "eco"}).json()
                self.assertEqual(pol_eco["active"]["netConcurrency"], 1)
                self.assertEqual(pol_eco["active"]["cpuConcurrency"], 1)
                pol_custom = client.post("/api/resource-policy", json={"netConcurrency": 3, "cpuConcurrency": 2}).json()
                self.assertEqual(pol_custom["active"]["netConcurrency"], 3)

                # 7. Storage 8-category breakdown, protection of original imported video, & cache cleanup
                st_detail = client.post("/api/storage-detail", json={}).json()
                for cat_key in (
                    "originalVideos", "downloadedVideos", "audioCache", "slideImages",
                    "ocrTranscripts", "aiNotes", "localModels", "tempFiles",
                ):
                    self.assertIn(cat_key, st_detail["categories"])
                self.assertGreater(st_detail["categories"]["originalVideos"], 0)
                self.assertGreater(st_detail["categories"]["audioCache"], 0)

                # Original imported video CANNOT be deleted via delete-downloaded endpoint!
                del_orig = client.post("/api/session/media-delete-downloaded", json={"sessionId": sid, "confirmed": True})
                self.assertEqual(del_orig.status_code, 400)
                self.assertTrue(mp4.is_file())

                # Cleaning regenerable audio cache preserves notes!
                clean_res = client.post("/api/storage-clean-cache", json={"sessionId": sid, "cleanAudio": True}).json()
                self.assertGreater(clean_res["bytesFreed"], 0)
                sess_after = client.post("/api/library/session", json={"sessionId": sid}).json()
                self.assertIn("关键机制", sess_after["note"]["report"])

                # 8. Simulated video move/delete: notes still readable + relink works!
                moved = self.root / "moved_course.mp4"
                mp4.rename(moved)
                sess_missing = client.post("/api/library/session", json={"sessionId": sid}).json()
                self.assertTrue(sess_missing["media"]["missing"])
                self.assertIn("关键机制", sess_missing["note"]["report"])
                self.assertEqual(client.get(f"/api/media/{sid}").status_code, 404)

                relink_res = client.post("/api/session/media-link", json={"sessionId": sid, "filePath": str(moved)}).json()
                self.assertTrue(relink_res["available"])
                self.assertEqual(client.get(f"/api/media/{sid}", headers={"Range": "bytes=0-63"}).status_code, 206)

                # 9. Disk insufficient capacity check
                with patch.object(engine.storage, "free_bytes", return_value=10 * 1024 * 1024):
                    est = client.post("/api/storage-estimate", json={"mode": "full_multimedia", "duration": 3600, "fileSize": 500_000_000}).json()
                    self.assertFalse(est["sufficient"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
