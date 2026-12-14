"""Release-candidate verification tests: version consistency, safe updater, runtime paths,
task failure isolation, queue redaction, real local ASR/OCR inference, and resource stress test."""
from __future__ import annotations

import ctypes
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import replay_companion
from replay_companion import runtime
from replay_companion.__main__ import make_server
from replay_companion.asr import transcribe
from replay_companion.browser import BrowserManager
from replay_companion.engine import Engine
from replay_companion.library import Library
from replay_companion.ocr import SlideOcrEngine
from replay_companion.offline_pipeline import build_resource_policies, run_offline_pipeline
from replay_companion.provider import DEFAULTS, Problem
from replay_companion.slide_deck import export_slide_deck_pdf, extract_slide_deck
from replay_companion.tasks import TaskCoordinator
from replay_companion.updater import (
    UpdateManager,
    _extract_portable_zip,
    _is_official_asset_url,
    check_for_updates,
    parse_sha256sums,
)
from replay_companion.version import APP_VERSION, GITHUB_RELEASES_URL, is_newer_version, parse_semver


def _rss_mib() -> float:
    if os.name != "nt":
        return 0.0

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    handle = ctypes.windll.kernel32.GetCurrentProcess()
    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
        return round(counters.WorkingSetSize / (1024 * 1024), 2)
    return 0.0


def _make_synthetic_video(path: Path, *, duration_sec: int = 20, fps: int = 10,
                          video_codec: str = "mpeg4", audio_codec: str = "aac") -> None:
    """Create a local synthetic video with four distinct slides and a 440 Hz tone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(path), mode="w") as container:
        vstream = container.add_stream(video_codec, rate=fps)
        vstream.gop_size = fps
        if video_codec == "libvpx-vp9":
            vstream.options = {"deadline": "realtime", "cpu-used": "8"}
        vstream.width = 960
        vstream.height = 540
        vstream.pix_fmt = "yuv420p"

        sr = 48000 if audio_codec == "libopus" else 16000
        astream = container.add_stream(audio_codec, rate=sr)
        astream.layout = "mono"

        total_frames = duration_sec * fps
        slide_frames = []
        colors = [(30, 60, 140), (140, 40, 50), (20, 120, 80), (120, 80, 20)]
        for idx, col in enumerate(colors):
            img = np.full((540, 960, 3), 245, dtype=np.uint8)
            img[60 + idx * 40:140 + idx * 40, 80:880] = col
            img[280:330, 80 + idx * 90:520 + idx * 90] = (40, 45, 55)
            slide_frames.append(img)

        for i in range(total_frames):
            s_idx = min(len(slide_frames) - 1, (i * len(slide_frames)) // max(1, total_frames))
            frame = av.VideoFrame.from_ndarray(slide_frames[s_idx], format="rgb24")
            for pkt in vstream.encode(frame):
                container.mux(pkt)
        for pkt in vstream.encode():
            container.mux(pkt)

        chunk = 1024
        for offset in range(0, duration_sec * sr, chunk):
            n = min(chunk, duration_sec * sr - offset)
            t = np.arange(offset, offset + n, dtype=np.float32) / sr
            pcm = (np.sin(2.0 * math.pi * 440.0 * t) * 0.25).astype(np.float32)
            aframe = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="fltp", layout="mono")
            aframe.sample_rate = sr
            for pkt in astream.encode(aframe):
                container.mux(pkt)
        for pkt in astream.encode():
            container.mux(pkt)


class ReleaseCandidateTests(unittest.TestCase):
    def test_version_consistency_and_safe_updater(self):
        repo_root = Path(__file__).resolve().parents[1]
        pkg = json.loads((repo_root / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], APP_VERSION)
        self.assertEqual(replay_companion.__version__, APP_VERSION)

        self.assertTrue(is_newer_version("1.0.0", "1.0.0-rc.1"))
        self.assertTrue(is_newer_version("1.0.0-rc.2", "1.0.0-rc.1"))
        self.assertTrue(is_newer_version("1.0.0-rc.1", "0.1.0-beta.1"))
        self.assertFalse(is_newer_version("1.0.0-rc.1", "1.0.0-rc.1"))
        self.assertGreater(parse_semver("1.0.0"), parse_semver("1.0.0-rc.1"))

        fake_releases = [
            {
                "tag_name": "v0.1.0-beta.1",
                "name": "Beta 1",
                "prerelease": True,
                "draft": False,
                "body": "Old beta",
                "html_url": "https://github.com/Cyc-io/lecture-desk/releases/tag/v0.1.0-beta.1",
                "published_at": "2026-12-12T00:00:00Z",
            },
            {
                "tag_name": "v1.0.0",
                "name": "Lecture Desk 1.0.0",
                "prerelease": False,
                "draft": False,
                "body": "Stable release notes",
                "html_url": "https://evil.example.invalid/malware.exe",  # Must be sanitized!
                "published_at": "2026-12-20T00:00:00Z",
            },
            {
                "tag_name": "v1.1.0-rc.1",
                "name": "Next RC",
                "prerelease": True,
                "draft": False,
                "body": "Preview notes",
                "html_url": "https://github.com/Cyc-io/lecture-desk/releases/tag/v1.1.0-rc.1",
                "published_at": "2026-12-25T00:00:00Z",
            },
        ]

        # Stable channel ignores v1.1.0-rc.1 and rejects untrusted html_url
        res_stable = check_for_updates(
            current_version="1.0.0-rc.1",
            include_prerelease=False,
            fetcher=lambda _url, _t: fake_releases,
        )
        self.assertTrue(res_stable["ok"])
        self.assertTrue(res_stable["hasUpdate"])
        self.assertEqual(res_stable["latest"]["tag"], "v1.0.0")
        self.assertEqual(res_stable["releasesUrl"], GITHUB_RELEASES_URL)

        # Pre-release channel sees v1.1.0-rc.1 with verified GitHub URL
        res_pre = check_for_updates(
            current_version="1.0.0-rc.1",
            include_prerelease=True,
            fetcher=lambda _url, _t: fake_releases,
        )
        self.assertTrue(res_pre["hasUpdate"])
        self.assertEqual(res_pre["latest"]["tag"], "v1.1.0-rc.1")
        self.assertIn("github.com/Cyc-io/lecture-desk/releases", res_pre["releasesUrl"])

        # Offline network failure degrades gracefully without raising
        def _offline(_url, _t):
            raise OSError("network unreachable")

        res_off = check_for_updates(fetcher=_offline)
        self.assertFalse(res_off["ok"])
        self.assertTrue(res_off["offline"])
        self.assertFalse(res_off["hasUpdate"])

        # Asset allowlist & self-update plan resolution
        self.assertTrue(_is_official_asset_url("https://github.com/Cyc-io/lecture-desk/releases/download/v1.0.2/LectureDesk-1.0.2-windows-x64-setup.exe"))
        self.assertTrue(_is_official_asset_url("https://objects.githubusercontent.com/github-production-release-asset/123"))
        self.assertFalse(_is_official_asset_url("http://github.com/Cyc-io/lecture-desk/releases/download/v1.0.2/a.exe"))
        self.assertFalse(_is_official_asset_url("https://evil.example.invalid/LectureDesk.exe"))

        releases_with_assets = [
            {
                "tag_name": "v9.9.9",
                "name": "拾课 v9.9.9",
                "prerelease": False,
                "draft": False,
                "body": "Security update",
                "html_url": "https://github.com/Cyc-io/lecture-desk/releases/tag/v9.9.9",
                "assets": [
                    {
                        "name": "LectureDesk-9.9.9-windows-x64-setup.exe",
                        "browser_download_url": "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/LectureDesk-9.9.9-windows-x64-setup.exe",
                        "size": 1234,
                    },
                    {
                        "name": "LectureDesk-9.9.9-windows-x64-portable.zip",
                        "browser_download_url": "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/LectureDesk-9.9.9-windows-x64-portable.zip",
                        "size": 5678,
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/SHA256SUMS.txt",
                        "size": 128,
                    },
                ],
            }
        ]
        plan_src = check_for_updates(current_version="1.0.1", fetcher=lambda _u, _t: releases_with_assets, mode="source")
        self.assertFalse(plan_src["canSelfUpdate"])
        plan_inst = check_for_updates(current_version="1.0.1", fetcher=lambda _u, _t: releases_with_assets, mode="installed")
        self.assertTrue(plan_inst["canSelfUpdate"])
        self.assertEqual(plan_inst["updateAsset"]["name"], "LectureDesk-9.9.9-windows-x64-setup.exe")
        plan_port = check_for_updates(current_version="1.0.1", fetcher=lambda _u, _t: releases_with_assets, mode="portable")
        self.assertTrue(plan_port["canSelfUpdate"])
        self.assertEqual(plan_port["updateAsset"]["name"], "LectureDesk-9.9.9-windows-x64-portable.zip")

    def test_self_updater_sha256_verification_portable_zip_and_apply(self):
        import hashlib
        import io
        import zipfile
        import httpx

        with tempfile.TemporaryDirectory(prefix="测试自更新_") as td:
            root = Path(td)
            updates_dir = root / "updates"
            app_dir_path = root / "app"
            app_dir_path.mkdir()

            # 1. Source mode cleanly refuses in-app binary update
            mgr_src = UpdateManager(updates_dir, current_version="1.0.1", mode_fn=lambda: "source", app_dir_fn=lambda: app_dir_path)
            with self.assertRaises(Problem):
                mgr_src.start_download()

            # 2. Installed mode: SHA-256 verification success + busy guard + detached launcher
            setup_bytes = b"MZ-SYNTHETIC-SETUP-PAYLOAD"
            setup_sha = hashlib.sha256(setup_bytes).hexdigest()
            sums_bytes = f"{setup_sha}  LectureDesk-9.9.9-windows-x64-setup.exe\n".encode("utf-8")

            def _fake_checker(**_kw):
                return {
                    "ok": True,
                    "hasUpdate": True,
                    "canSelfUpdate": True,
                    "latest": {"version": "9.9.9", "tag": "v9.9.9"},
                    "updateAsset": {
                        "name": "LectureDesk-9.9.9-windows-x64-setup.exe",
                        "url": "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/LectureDesk-9.9.9-windows-x64-setup.exe",
                        "size": len(setup_bytes),
                        "sha256": setup_sha,
                    },
                    "checksumAsset": {
                        "name": "SHA256SUMS.txt",
                        "url": "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/SHA256SUMS.txt",
                    },
                }

            def _make_downloader(payload_map):
                def _dl(url, dest, **_kw):
                    data = payload_map[url]
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                    cb = _kw.get("on_progress")
                    if cb:
                        cb(len(data), len(data))
                    return hashlib.sha256(data).hexdigest()
                return _dl

            mgr_inst = UpdateManager(updates_dir, current_version="1.0.1", mode_fn=lambda: "installed", app_dir_fn=lambda: app_dir_path)
            mgr_inst.start_download(
                checker=_fake_checker,
                downloader=_make_downloader({
                    "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/SHA256SUMS.txt": sums_bytes,
                    "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/LectureDesk-9.9.9-windows-x64-setup.exe": setup_bytes,
                }),
            )
            mgr_inst._worker.join(timeout=5)
            st = mgr_inst.status()
            self.assertEqual(st["stage"], "verified", st)
            self.assertTrue(st["canApply"])
            self.assertEqual(st["sha256"], setup_sha)

            with self.assertRaises(Problem):
                mgr_inst.prepare_and_launch_apply(is_busy_fn=lambda: True, launcher=lambda *_a: None)

            launched = []
            stopped = threading.Event()
            res_apply = mgr_inst.prepare_and_launch_apply(
                is_busy_fn=lambda: False,
                pid=4242,
                launcher=lambda ps1, args: launched.append((ps1, args)),
                shutdown_fn=stopped.set,
            )
            self.assertTrue(res_apply["applying"])
            self.assertEqual(len(launched), 1)
            self.assertTrue(launched[0][0].is_file())
            self.assertEqual(launched[0][1][:2], ["4242", "installed"])
            self.assertTrue(stopped.wait(timeout=2.5))

            # 3. SHA-256 mismatch rejects payload and deletes bad file
            mgr_bad = UpdateManager(updates_dir / "bad", current_version="1.0.1", mode_fn=lambda: "installed", app_dir_fn=lambda: app_dir_path)
            mgr_bad.start_download(
                checker=_fake_checker,
                downloader=_make_downloader({
                    "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/SHA256SUMS.txt": sums_bytes,
                    "https://github.com/Cyc-io/lecture-desk/releases/download/v9.9.9/LectureDesk-9.9.9-windows-x64-setup.exe": b"CORRUPTED",
                }),
            )
            mgr_bad._worker.join(timeout=5)
            bad_st = mgr_bad.status()
            self.assertEqual(bad_st["stage"], "failed")
            self.assertFalse(bad_st["canApply"])
            self.assertFalse((updates_dir / "bad" / "9.9.9" / "LectureDesk-9.9.9-windows-x64-setup.exe").exists())

            # 4. Portable ZIP safety: reject traversal and extract valid bundle
            bad_zip = root / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../evil.txt", "nope")
            with self.assertRaises(Problem):
                _extract_portable_zip(bad_zip, root / "bad_staged")

            good_zip = root / "good.zip"
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("LectureDesk/LectureDesk.exe", b"EXE")
                zf.writestr("LectureDesk/_internal/mod.pyd", b"PYD")
            good_zip.write_bytes(buf.getvalue())
            staged = _extract_portable_zip(good_zip, root / "good_staged")
            self.assertTrue((staged / "LectureDesk.exe").is_file())
            self.assertTrue((staged / "_internal" / "mod.pyd").is_file())
            self.assertEqual(parse_sha256sums(sums_bytes.decode()), {"LectureDesk-9.9.9-windows-x64-setup.exe": setup_sha})

            # 5. HTTP updater endpoints respond safely
            home = root / "srv_home"
            srv, _eng, _st = make_server(home, 0)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            base = f"http://127.0.0.1:{srv.server_port}"
            try:
                with httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False) as cli:
                    self.assertEqual(cli.post("/api/update-status", json={}).json()["stage"], "idle")
                    self.assertEqual(cli.post("/api/update-apply", json={}).status_code, 400)
                    self.assertEqual(cli.post("/api/update-cancel", json={}).json()["stage"], "idle")
            finally:
                srv.shutdown()
                srv.server_close()

    def test_runtime_portable_vs_installed_data_dir_separation(self):
        with tempfile.TemporaryDirectory(prefix="测试运行模式_") as td:
            base = Path(td)
            exe_dir = base / "app"
            exe_dir.mkdir()
            local_app = base / "localappdata"
            with mock.patch.object(runtime, "is_frozen", return_value=True), \
                 mock.patch.object(runtime, "app_dir", return_value=exe_dir), \
                 mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local_app), "LECTURE_DESK_HOME": ""}, clear=False):
                # Portable default uses <exe_dir>/data
                self.assertEqual(runtime.runtime_mode(), "portable")
                self.assertEqual(runtime.default_data_dir(), (exe_dir / "data").resolve())

                # Installed marker switches to %LOCALAPPDATA%\LectureDesk\data
                (exe_dir / "installed.marker").write_text("installed", encoding="utf-8")
                self.assertEqual(runtime.runtime_mode(), "installed")
                self.assertEqual(runtime.default_data_dir(), (local_app / "LectureDesk" / "data").resolve())

    def test_task_failure_isolation_duplicate_session_guard_and_queue_redaction(self):
        with tempfile.TemporaryDirectory(prefix="测试队列隔离_") as td:
            home = Path(td)
            notes = home / "notes"
            notes.mkdir()
            engine = Engine(notes, dict(DEFAULTS))
            engine.library = Library(notes)
            browser = BrowserManager(home / "browser_profile")
            coord = TaskCoordinator(engine, browser, home)

            good_mp4 = home / "ok_course.mp4"
            _make_synthetic_video(good_mp4, duration_sec=4, fps=5)
            bad_mp4 = home / "broken_course.mp4"
            bad_mp4.write_bytes(b"NOT_A_VALID_MP4")

            try:
                # Enqueue 1 failing task and 1 succeeding task simultaneously -> failure must NOT impact sibling!
                t_bad = coord.enqueue_offline_task({
                    "course": "损坏文件任务",
                    "mode": "assets_only",
                    "sourceKind": "local",
                    "filePath": str(bad_mp4),
                    "apiKey": "sk-secret-must-never-persist",
                    "assets": {"audio": True, "transcript": False, "slides": False, "ocr": False},
                })
                t_good = coord.enqueue_offline_task({
                    "course": "正常文件任务",
                    "mode": "assets_only",
                    "sourceKind": "local",
                    "filePath": str(good_mp4),
                    "assets": {"audio": True, "transcript": False, "slides": True, "ocr": False},
                })

                # Wait for both tasks to settle
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    tasks = {t["taskId"]: t for t in coord.list_offline_tasks()}
                    if tasks[t_bad["taskId"]]["status"] in ("failed", "cancelled") and tasks[t_good["taskId"]]["status"] == "completed":
                        break
                    time.sleep(0.15)

                tasks = {t["taskId"]: t for t in coord.list_offline_tasks()}
                self.assertEqual(tasks[t_bad["taskId"]]["status"], "failed")
                self.assertEqual(tasks[t_good["taskId"]]["status"], "completed")

                # Verify apiKey was NEVER written to offline_queue.json
                queue_raw = (home / "offline_queue.json").read_text(encoding="utf-8")
                self.assertNotIn("sk-secret-must-never-persist", queue_raw)

                # Verify duplicate active sessionId guard
                blocker = threading.Event()

                def slow_asr(*_args, **_kwargs):
                    blocker.wait(5)
                    return ["[1.0s] ok"]

                sid = "d" * 32
                t1 = coord.enqueue_offline_task({
                    "sessionId": sid,
                    "course": "并发互斥测试",
                    "mode": "assets_only",
                    "sourceKind": "local",
                    "filePath": str(good_mp4),
                    "assets": {"audio": True, "transcript": True, "slides": False, "ocr": False},
                }, asr_fn=slow_asr)
                try:
                    with self.assertRaises(Problem):
                        coord.enqueue_offline_task({
                            "sessionId": sid,
                            "course": "并发互斥测试",
                            "mode": "assets_only",
                            "sourceKind": "local",
                            "filePath": str(good_mp4),
                        })
                finally:
                    coord.cancel_offline_task(t1["taskId"])
                    blocker.set()
            finally:
                coord.shutdown()

    def test_real_local_winrt_ocr_and_optional_existing_sensevoice_asr(self):
        with tempfile.TemporaryDirectory(prefix="测试本地模型推理_") as td:
            root = Path(td)

            # 1. Real local Windows WinRT OCR on crisp synthetic slide PNG
            ocr = SlideOcrEngine()
            try:
                status = ocr.status()
                if status.get("available"):
                    slide_img = Image.new("RGB", (960, 540), "white")
                    draw = ImageDraw.Draw(slide_img)
                    try:
                        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 44)
                    except OSError:
                        font = ImageFont.load_default()
                    draw.text((80, 120), "Lecture Desk OCR Test 2026", fill="black", font=font)
                    draw.text((80, 240), "Pharmacokinetics Half Life", fill="black", font=font)
                    png_path = root / "中文路径测试_ocr.png"
                    slide_img.save(png_path)
                    text = ocr.recognize_file(png_path)
                    self.assertTrue("Lecture" in text or "OCR" in text or "2026" in text, f"Unexpected OCR output: {text!r}")
            finally:
                ocr.close()

            # 2. Real local SenseVoice ASR inference using ALREADY-EXISTING local model (NO download!)
            existing_model_dir = Path(r"C:\Users\cyc\Desktop\lecture-desk\data\models\sensevoice")
            if (existing_model_dir / "model.int8.onnx").is_file() and (existing_model_dir / "tokens.txt").is_file():
                wav_path = root / "audio-000000000000.wav"
                sr = 16000
                t = np.arange(sr * 2, dtype=np.float32) / sr
                pcm = (np.sin(2.0 * math.pi * 300.0 * t) * 4000).astype("<i2")
                with wave.open(str(wav_path), "wb") as wf:
                    wf.setparams((1, 2, sr, 0, "NONE", "NONE"))
                    wf.writeframes(pcm.tobytes())
                # Verifies real ONNX session initialization + inference completes cleanly with zero crash
                lines = transcribe([wav_path], existing_model_dir, lambda *_: None)
                self.assertIsInstance(lines, list)

    def test_stress_profile_and_cli_smoke_boot_first_and_repeated_launch(self):
        with tempfile.TemporaryDirectory(prefix="测试性能与启动_") as td:
            root = Path(td)
            home = root / "中文 数据目录"
            mp4 = root / "合成长课样本 20s.mp4"
            _make_synthetic_video(mp4, duration_sec=20, fps=10)

            rss_before = _rss_mib()
            t0 = time.monotonic()
            engine = Engine(home / "notes", dict(DEFAULTS))
            engine.library = Library(home / "notes")
            coord = TaskCoordinator(engine, BrowserManager(home / "browser_profile"), home)
            try:
                res = run_offline_pipeline(
                    engine=engine,
                    media_registry=coord.media_registry,
                    fingerprints=coord.fingerprints,
                    speed_history=coord.speed_history,
                    models_dir=home / "models" / "sensevoice",
                    videos_dir=home / "videos",
                    params={
                        "course": "性能压力测试课",
                        "mode": "full_multimedia",
                        "sourceKind": "local",
                        "filePath": str(mp4),
                        "slideInterval": 2.0,
                        "skipNote": True,
                    },
                    policy=build_resource_policies()["balanced"],
                    on_stage=lambda *_: None,
                    asr_fn=lambda *_: ["[2.0s] 第一段讲解内容", "[12.0s] 第二段讲解内容"],
                    ocr_fn=lambda p: f"OCR {p.name}",
                )
                deck = extract_slide_deck(home / "notes" / res["sessionId"])
                pdf_path, _ = export_slide_deck_pdf(engine.library, res["sessionId"], home / "exports", include_notes=False)
                self.assertTrue(pdf_path.is_file())
                self.assertGreaterEqual(deck["keptCount"], 3)
                # Sparse decoding must decode far fewer frames than full 200-frame video
                self.assertLess(res["perfMetrics"]["decodedFrames"], res["perfMetrics"]["estimatedTotalFrames"])
            finally:
                coord.shutdown()
            elapsed = time.monotonic() - t0
            rss_after = _rss_mib()
            self.assertLess(elapsed, 30.0)
            if rss_before > 0 and rss_after > 0:
                self.assertLess(rss_after - rss_before, 400.0)

            # First launch & repeated launch via launcher.py --smoke-boot on Chinese path
            repo_root = Path(__file__).resolve().parents[1]
            for run_idx in range(2):
                proc = subprocess.run(
                    [sys.executable, str(repo_root / "launcher.py"), "--smoke-boot", "--home", str(home)],
                    cwd=str(repo_root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"Launch #{run_idx + 1} failed: {proc.stderr or proc.stdout}")
                self.assertIn(f"SMOKE_BOOT_OK v{APP_VERSION}", proc.stdout)


if __name__ == "__main__":
    unittest.main()
