"""Tests for optional GPT-6.3 Astra direct video-to-notes configuration and pipeline.

Strictly uses synthetic short local videos and a local mock OpenAI Files + Responses HTTP server:
no real course videos, no paid external APIs, and no real user API keys.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid
import wave
import zipfile

import httpx

import pack
from replay_companion.__main__ import make_server
from replay_companion.astra_video import (
    ASTRA_MAX_VIDEO_BYTES,
    ASTRA_MODEL_ID,
    AstraVideoError,
    generate_note_from_video_astra,
    is_astra_video_model,
    is_valid_remote_file_id,
    validate_video_timeline_citations,
)
from replay_companion.stage_cache import compute_media_fingerprint
from replay_companion.benchmarks import SpeedHistory
from replay_companion.engine import Engine, save
from replay_companion.exporters import export_transcript_markdown, export_transcript_txt
from replay_companion.intelligence.generator import CancellationToken
from replay_companion.intelligence.templates import TemplateRegistry
from replay_companion.media_registry import MediaRegistry
from replay_companion.offline_pipeline import build_resource_policies, run_offline_pipeline
from replay_companion.provider import DEFAULTS, Problem, configure
from replay_companion.stage_cache import FingerprintIndex
from replay_companion.tasks import TaskCoordinator
from tests.test_offline_pipeline import make_synthetic_mp4


def make_synthetic_wav(path: Path, duration: float = 2.0, sample_rate: int = 16000) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * int(duration * sample_rate))
    return path


class _MockAstraServer:
    """Local mock HTTP server implementing OpenAI /v1/files and /v1/responses."""

    def __init__(
        self,
        *,
        expected_key: str = "sk-mock-astra-test",
        upload_status: int = 200,
        upload_body: dict | None = None,
        responses_status: int = 200,
        responses_body: dict | None = None,
        responses_delay: float = 0.0,
        delete_status: int = 200,
        polls: list[dict | int | None] | None = None,
        disconnect_post: bool = False,
    ) -> None:
        self.expected_key = expected_key
        self.upload_status = upload_status
        self.upload_body = upload_body
        self.responses_status = responses_status
        self.responses_body = responses_body
        self.responses_delay = responses_delay
        self.delete_status = delete_status
        self.polls = list(polls or [])
        self.disconnect_post = disconnect_post

        self.requests: list[dict] = []
        self.uploaded_files: dict[str, bytes] = {}
        self.deleted_file_ids: list[str] = []
        self.responses_started = threading.Event()
        self.release_responses = threading.Event()
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._server.server_port
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send_json(self, code: int, payload: dict) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            def do_GET(self):
                with parent._lock:
                    parent.requests.append({"method": "GET", "path": self.path})
                if self.path != "/v1/responses/resp_test" or not parent.polls:
                    return self._send_json(404, {})
                item = parent.polls.pop(0)
                if item is None:
                    # Drop the connection before any HTTP status line (RemoteProtocolError).
                    self.close_connection = True
                    return
                if isinstance(item, int):
                    return self._send_json(item, {})
                return self._send_json(200, {"id": "resp_test", **item})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else b""
                auth = self.headers.get("Authorization", "")
                content_type = self.headers.get("Content-Type", "")
                with parent._lock:
                    parent.requests.append({
                        "method": "POST",
                        "path": self.path,
                        "auth": auth,
                        "content_type": content_type,
                        "size": len(body),
                        "body": body,
                    })

                if parent.expected_key and auth != f"Bearer {parent.expected_key}":
                    return self._send_json(401, {"error": {"code": "invalid_api_key", "message": "Invalid mock key"}})

                if self.path == "/v1/files":
                    if parent.upload_status != 200:
                        return self._send_json(
                            parent.upload_status,
                            parent.upload_body or {"error": {"message": "Mock upload failure"}},
                        )
                    fid = f"file-mock-{uuid.uuid4().hex[:10]}"
                    with parent._lock:
                        parent.uploaded_files[fid] = body
                    return self._send_json(200, parent.upload_body or {"id": fid, "purpose": "user_data", "bytes": len(body)})

                if self.path == "/v1/responses/resp_test/cancel":
                    return self._send_json(200, {"id": "resp_test", "status": "cancelled"})
                if self.path == "/v1/responses":
                    parent.responses_started.set()
                    if parent.disconnect_post:
                        self.close_connection = True
                        return
                    if parent.responses_delay > 0:
                        parent.release_responses.wait(timeout=parent.responses_delay)
                    if parent.responses_status != 200:
                        return self._send_json(
                            parent.responses_status,
                            parent.responses_body or {"error": {"message": "Mock responses failure"}},
                        )
                    default_md = (
                        "# 合成课程直传笔记\n\n"
                        "## 核心推导\n"
                        "- 讲师在黑板写下核心公式 $E = mc^2$ 并口头解释边界条件 [视频 00:01]。\n"
                        "- 切换到第二张演示页并强调实验对照结果 [视频 00:04]。\n\n"
                        "```lecture-chapters\n"
                        '[{"startTime": 0, "title": "课程导入", "heading": "核心推导"}, '
                        '{"startTime": 4, "title": "实验对照", "heading": "核心推导"}]\n'
                        "```"
                    )
                    payload = parent.responses_body or {
                        "id": "resp-mock-001",
                        "status": "completed",
                        "output": [
                            {"type": "video_read_call", "status": "completed"},
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": default_md}],
                            },
                        ],
                        "usage": {
                            "input_tokens": 2400,
                            "output_tokens": 350,
                            "input_tokens_details": {"cached_tokens": 400},
                        },
                    }
                    return self._send_json(200, payload)

                return self._send_json(404, {"error": {"message": f"Unknown endpoint {self.path}"}})

            def do_DELETE(self):
                auth = self.headers.get("Authorization", "")
                with parent._lock:
                    parent.requests.append({"method": "DELETE", "path": self.path, "auth": auth})
                if self.path.startswith("/v1/files/"):
                    fid = self.path.removeprefix("/v1/files/")
                    with parent._lock:
                        parent.deleted_file_ids.append(fid)
                    return self._send_json(parent.delete_status, {"id": fid, "deleted": parent.delete_status == 200})
                return self._send_json(404, {"error": {"message": "not found"}})

        return Handler

    def __enter__(self) -> _MockAstraServer:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.release_responses.set()
        self._server.shutdown()
        self._server.server_close()


class AstraDirectVideoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.notes_root = self.home / "notes"
        self.video_path = make_synthetic_mp4(self.home / "synthetic_lecture.mp4", duration=6.0, fps=4)
        self.audio_path = make_synthetic_wav(self.home / "synthetic_audio.wav", duration=2.0)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _create_session(self, engine: Engine, *, course: str = "合成测试课", existing_note: str = "") -> str:
        sid = uuid.uuid4().hex
        sdir = engine.root / sid
        sdir.mkdir(parents=True, exist_ok=True)
        save(sdir / "session.json", {
            "course": course,
            "sessionId": sid,
            "preset": "general",
            "createdAt": "2026-12-13T10:00:00+08:00",
            "duration": 6.0,
            "source": "mp4",
            "bookmarks": [],
            "recordingState": "stopped",
        })
        if existing_note:
            engine.library.scan()
            state = engine.library.note_state(sid)
            engine.library.save_generated_note(sid, existing_note, expected_revision=state["revision"])
        return sid

    def test_defaults_and_ui_constraints(self) -> None:
        self.assertIs(DEFAULTS["astraDirectVideo"], False)
        cfg = configure(DEFAULTS, {"baseURL": "https://api.openai.com/v1", "model": ASTRA_MODEL_ID})
        self.assertIs(cfg["astraDirectVideo"], False)
        cfg_on = configure(DEFAULTS, {"baseURL": "https://api.openai.com/v1", "model": ASTRA_MODEL_ID, "astraDirectVideo": True})
        self.assertIs(cfg_on["astraDirectVideo"], True)
        with self.assertRaises(Problem):
            configure(DEFAULTS, {"baseURL": "https://api.openai.com/v1", "model": ASTRA_MODEL_ID, "astraDirectVideo": "yes"})

        self.assertTrue(is_astra_video_model("gpt-6.3-astra"))
        self.assertTrue(is_astra_video_model("gpt-6.3-astra-2026-12-01"))
        self.assertFalse(is_astra_video_model("qwen-plus"))
        self.assertFalse(is_astra_video_model("gpt-4o"))

        repo_root = Path(__file__).resolve().parents[1]
        html = (repo_root / "web" / "index.html").read_text("utf-8")
        js = (repo_root / "web" / "app.js").read_text("utf-8")
        self.assertIn('id="setAstraDirectVideo"', html)
        self.assertIn('id="genAstraVideoBox"', html)
        self.assertIn('id="genAstraUploadConfirm"', html)
        self.assertNotIn("木瓜", html)
        self.assertNotIn("木瓜", js)

    def _background_video(self, mock, **kwargs):
        with patch("replay_companion.astra_video._use_background", return_value=True), patch(
            "replay_companion.astra_video._POLL_SECONDS", 0.01
        ):
            return generate_note_from_video_astra(
                video_path=self.video_path, course_name="合成课",
                settings={"baseURL": mock.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                api_key="sk-mock-astra-test", template=TemplateRegistry().get("standard"),
                confirmed=True, **kwargs,
            )

    def test_background_poll_disconnect_recovers_without_second_submission(self):
        from replay_companion.astra_video import _use_background
        self.assertTrue(_use_background("https://api.openai.com/v1/"))
        self.assertFalse(_use_background("https://api.openai.com.example/v1"))
        self.assertFalse(_use_background("https://other.example/v1"))
        progress = []
        with _MockAstraServer(
            responses_body={"status": "queued", "id": "resp_test"},
            polls=[None, 503, {"status": "in_progress"}, {
                "status": "completed", "output_text": "完整笔记 [视频 00:01]",
                "usage": {"input_tokens": 124, "output_tokens": 18},
            }],
        ) as mock:
            result = self._background_video(mock, progress=progress.append)
            self.assertTrue(result.complete)
            self.assertIn("完整笔记", result.report)
            self.assertEqual(result.usage["request_count"], 1)
            self.assertEqual(result.usage["input_tokens"], 124)
            self.assertTrue(result.remote_file_deleted)
            self.assertTrue(any("重新连接" in e["detail"] for e in progress))
            self.assertEqual([r["path"] for r in mock.requests if r["method"] == "POST"],
                             ["/v1/files", "/v1/responses"])
            payload = json.loads(mock.requests[1]["body"])
            self.assertIs(payload["background"], True)
            self.assertIs(payload["store"], False)
            self.assertEqual([r["path"] for r in mock.requests if r["method"] == "GET"],
                             ["/v1/responses/resp_test"] * 4)
            self.assertEqual(len(mock.deleted_file_ids), 1)

    def test_submission_disconnect_is_not_replayed_and_cleanup_reaches_task(self):
        with _MockAstraServer(disconnect_post=True) as mock:
            settings = {**DEFAULTS, "baseURL": mock.base_url, "apiKey": "sk-mock-astra-test",
                        "model": ASTRA_MODEL_ID, "astraDirectVideo": True}
            engine = Engine(self.notes_root, settings)
            coordinator = TaskCoordinator(engine, None, self.home)
            sid = self._create_session(engine, course="合成课", existing_note="旧笔记")
            coordinator.media_registry.register(sid, self.video_path, source_kind="imported")
            with patch.object(coordinator, "_spawn_worker", side_effect=lambda worker: worker()):
                coordinator.start_generation_task("合成课", sid, direct_video=True, direct_video_confirmed=True)
            task = coordinator.list_generation_tasks()[0]
            self.assertEqual(task["status"], "failed")
            self.assertIs(task.get("remoteDeleted"), True, task["error"])
            self.assertIn("RemoteProtocolError", task["error"])
            self.assertIn("未自动重发", task["error"])
            self.assertNotIn("超时", task["error"])
            self.assertEqual(engine.library.note_state(sid)["markdown"], "旧笔记")
            self.assertEqual([r["method"] for r in mock.requests], ["POST", "POST", "DELETE"])

    def test_submission_timeout_is_not_replayed_and_pending_delete_is_unconfirmed(self):
        with _MockAstraServer(responses_delay=0.5, delete_status=202) as mock:
            with self.assertRaisesRegex(AstraVideoError, "等待服务端响应超时.*ReadTimeout") as caught:
                self._background_video(mock, response_timeout=0.15)
            self.assertIs(caught.exception.remote_file_deleted, False)
            self.assertEqual([r["method"] for r in mock.requests], ["POST", "POST", "DELETE"])

    def test_background_deadline_stops_job_before_cleanup(self):
        with _MockAstraServer(responses_body={"id": "resp_test", "status": "in_progress"}) as mock:
            with patch("replay_companion.astra_video._BACKGROUND_LIMIT", 0):
                with self.assertRaisesRegex(AstraVideoError, "已停止查询"):
                    self._background_video(mock)
            self.assertEqual(mock.requests[2]["path"], "/v1/responses/resp_test/cancel")
            self.assertEqual(mock.requests[3]["method"], "DELETE")

    def test_background_cancel_stops_job_before_cleanup(self):
        token = CancellationToken()
        with _MockAstraServer(responses_body={"id": "resp_test", "status": "queued"}) as mock:
            result = self._background_video(mock, cancellation=token, progress=lambda e:
                token.cancel() if "等待云端排队" in e["detail"] else None)
            self.assertTrue(result.cancelled)
            self.assertTrue(result.remote_file_deleted)
            self.assertEqual(mock.requests[2]["path"], "/v1/responses/resp_test/cancel")
            self.assertEqual(mock.requests[3]["method"], "DELETE")

    def test_background_rejects_mismatch_and_partial_answers(self):
        for data in [
            {"id": "resp_other", "status": "completed", "output_text": "别的结果"},
            {"status": "incomplete", "output_text": "不完整的结果"},
        ]:
            with self.subTest(data=data), _MockAstraServer(
                responses_body={"status": "in_progress", "id": "resp_test"}, polls=[data]
            ) as mock:
                with self.assertRaises(AstraVideoError) as caught:
                    self._background_video(mock)
                self.assertTrue(caught.exception.remote_file_deleted)
                self.assertEqual(len(mock.deleted_file_ids), 1)

    def test_background_retry_limit_and_unsafe_id(self):
        with _MockAstraServer(responses_body={"status": "queued", "id": "resp_test"}, polls=[None]*6) as mock:
            with self.assertRaisesRegex(AstraVideoError, "RemoteProtocolError"):
                self._background_video(mock)
            self.assertEqual(sum(r["method"] == "GET" for r in mock.requests), 5)
            self.assertEqual(mock.requests[-2]["path"], "/v1/responses/resp_test/cancel")
            self.assertEqual(mock.requests[-1]["method"], "DELETE")
        with _MockAstraServer(responses_body={"status": "queued", "id": "../files/other"}) as mock:
            with self.assertRaisesRegex(AstraVideoError, "任务编号无效"):
                self._background_video(mock)
            self.assertEqual([r["method"] for r in mock.requests], ["POST", "POST", "DELETE"])

    def test_direct_video_success_protocol_library_and_cleanup(self) -> None:
        with _MockAstraServer(expected_key="sk-mock-astra-test") as mock:
            settings = {
                **DEFAULTS,
                "baseURL": mock.base_url,
                "apiKey": "sk-mock-astra-test",
                "model": ASTRA_MODEL_ID,
                "astraDirectVideo": True,
                "notePrices": {
                    ASTRA_MODEL_ID: {"input_per_million": 8.0, "output_per_million": 40.0, "currency": "USD"},
                },
            }
            registry = MediaRegistry(self.home)
            engine = Engine(self.notes_root, settings, media_resolver=registry.resolve_file)
            sid = self._create_session(engine, course="物理演示课")
            registry.register(sid, self.video_path, source_kind="imported")

            out = engine.generate(
                "物理演示课",
                sid,
                direct_video=True,
                direct_video_confirmed=True,
            )
            self.assertTrue(out["directVideo"])
            self.assertFalse(out["partial"])
            self.assertIn("[视频 00:01]", out["report"])
            self.assertIn("[视频 00:04]", out["report"])
            self.assertNotIn("lecture-chapters", out["report"])

            # Verify exact official OpenAI Files + Responses video_read protocol (no /chat/completions!)
            paths = [(r["method"], r["path"]) for r in mock.requests]
            self.assertEqual(paths[0], ("POST", "/v1/files"))
            self.assertEqual(paths[1], ("POST", "/v1/responses"))
            self.assertEqual(paths[2][0], "DELETE")
            self.assertTrue(paths[2][1].startswith("/v1/files/file-mock-"))
            self.assertNotIn(("POST", "/v1/chat/completions"), paths)

            upload_req = mock.requests[0]
            self.assertIn(b'name="purpose"', upload_req["body"])
            self.assertIn(b"user_data", upload_req["body"])
            self.assertIn(self.video_path.read_bytes(), upload_req["body"])

            resp_payload = json.loads(mock.requests[1]["body"].decode("utf-8"))
            self.assertNotIn("background", resp_payload)
            self.assertEqual(resp_payload["model"], ASTRA_MODEL_ID)
            self.assertEqual(resp_payload["tools"], [{"type": "video_read", "execution": "server"}])
            content_blocks = resp_payload["input"][0]["content"]
            video_ref = next(b for b in content_blocks if b.get("type") == "input_video_reference")
            self.assertEqual(video_ref["execution"], "server")
            self.assertTrue(video_ref["file_id"].startswith("file-mock-"))
            self.assertEqual(mock.deleted_file_ids, [video_ref["file_id"]])

            # Verify saved into existing library with usage, citations, and chapters
            intel = out["intelligence"]
            self.assertEqual(intel["mode"], "astra_direct_video")
            self.assertTrue(intel["direct_video"]["remote_file_deleted"])
            self.assertTrue(intel["citation_validation"]["valid"])
            self.assertEqual(intel["usage"]["input_tokens"], 2400)
            self.assertEqual(intel["usage"]["output_tokens"], 350)
            self.assertGreater(intel["usage"]["cost"], 0)
            self.assertEqual(intel["usage"]["currency"], "USD")
            self.assertEqual(len(intel["chapters"]), 2)

            saved_session = engine.library.get_session(sid)
            self.assertIn("[视频 00:01]", saved_session["note"]["report"])
            self.assertEqual(saved_session["note"]["intelligence"]["mode"], "astra_direct_video")

    def test_upload_refusal_and_disabled_toggle_send_zero_requests(self) -> None:
        with _MockAstraServer() as mock:
            registry = MediaRegistry(self.home)
            existing_md = "# 已有手写笔记\n保留此内容不被覆盖。"

            # Case 1: Feature toggle disabled by default
            settings_off = {**DEFAULTS, "baseURL": mock.base_url, "apiKey": "sk-mock-astra-test", "model": ASTRA_MODEL_ID}
            engine_off = Engine(self.notes_root, settings_off, media_resolver=registry.resolve_file)
            sid = self._create_session(engine_off, existing_note=existing_md)
            registry.register(sid, self.video_path, source_kind="imported")
            with self.assertRaises(AstraVideoError) as ctx_off:
                engine_off.generate("合成测试课", sid, direct_video=True, direct_video_confirmed=True)
            self.assertIn("未启用", str(ctx_off.exception))
            self.assertEqual(mock.requests, [])

            # Case 2: Toggle enabled, but user refused/did not confirm upload for this task
            engine_off.settings["astraDirectVideo"] = True
            with self.assertRaises(AstraVideoError) as ctx_refuse:
                engine_off.generate("合成测试课", sid, direct_video=True, direct_video_confirmed=False)
            self.assertIn("未确认", str(ctx_refuse.exception))
            self.assertEqual(mock.requests, [])
            self.assertEqual(engine_off.library.note_state(sid)["markdown"], existing_md)

    def test_failure_modes_unsupported_model_auth_size_and_remote_errors(self) -> None:
        templates = TemplateRegistry()
        tpl = templates.get("standard")

        # 1. Local unsupported model -> zero HTTP calls, no auto-switch
        with _MockAstraServer() as mock:
            with self.assertRaises(AstraVideoError) as ctx:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": mock.base_url, "model": "qwen-plus", "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("不支持 GPT-6.3 Astra", str(ctx.exception))
            self.assertIn("不会自动切换服务商", str(ctx.exception))
            self.assertEqual(mock.requests, [])

        # 2. Missing API key on remote endpoint -> zero HTTP calls
        with self.assertRaises(AstraVideoError) as ctx_nokey:
            generate_note_from_video_astra(
                video_path=self.video_path,
                course_name="测试",
                settings={"baseURL": "https://api.openai.com/v1", "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                api_key="",
                template=tpl,
                confirmed=True,
            )
        self.assertIn("API Key", str(ctx_nokey.exception))

        # 3. Local size limit exceeded -> zero HTTP calls
        with _MockAstraServer() as mock:
            with self.assertRaises(AstraVideoError) as ctx_size:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": mock.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                    max_video_bytes=128,
                )
            self.assertIn("上限", str(ctx_size.exception))
            self.assertEqual(mock.requests, [])

        # 4. Audio-only / unsupported container rejected before upload
        with _MockAstraServer() as mock:
            with self.assertRaises(AstraVideoError) as ctx_audio:
                generate_note_from_video_astra(
                    video_path=self.audio_path,
                    course_name="测试",
                    settings={"baseURL": mock.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("纯音频", str(ctx_audio.exception))
            self.assertEqual(mock.requests, [])

        # 5. Remote auth failure (HTTP 401 & 403) -> fails cleanly, no provider switch
        with _MockAstraServer(expected_key="sk-different-key") as mock_401:
            with self.assertRaises(AstraVideoError) as ctx_401:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": mock_401.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-wrong",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("401", str(ctx_401.exception))
            self.assertEqual(len(mock_401.requests), 1)

        with _MockAstraServer(upload_status=403, upload_body={"error": {"message": "Forbidden"}}) as mock_403:
            with self.assertRaises(AstraVideoError) as ctx_403:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": mock_403.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("403", str(ctx_403.exception))

        # 6. Remote media size limit (HTTP 413)
        with _MockAstraServer(upload_status=413, upload_body={"error": {"message": "File too large"}}) as mock_413:
            with self.assertRaises(AstraVideoError) as ctx_413:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": mock_413.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("413", str(ctx_413.exception))

        # 7. Remote endpoint does not support video_read / responses (HTTP 400/404) + cleans up uploaded file!
        with _MockAstraServer(
            responses_status=400,
            responses_body={"error": {"message": "Unknown tool type: video_read is not supported"}},
        ) as mock_unsup:
            with self.assertRaises(AstraVideoError) as ctx_unsup:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": mock_unsup.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("不支持 GPT-6.3 Astra 官方视频理解接口", str(ctx_unsup.exception))
            self.assertEqual(len(mock_unsup.deleted_file_ids), 1)

    def test_cancellation_mid_responses_preserves_existing_note_and_cleans_remote_file(self) -> None:
        with _MockAstraServer(responses_delay=8.0) as mock:
            settings = {
                **DEFAULTS,
                "baseURL": mock.base_url,
                "apiKey": "sk-mock-astra-test",
                "model": ASTRA_MODEL_ID,
                "astraDirectVideo": True,
            }
            registry = MediaRegistry(self.home)
            engine = Engine(self.notes_root, settings, media_resolver=registry.resolve_file)
            existing_md = "# 原始已确认笔记\n不应被取消的任务破坏。"
            sid = self._create_session(engine, course="取消测试课", existing_note=existing_md)
            registry.register(sid, self.video_path, source_kind="imported")

            holder: dict = {}

            def run_gen():
                holder["result"] = engine.generate(
                    "取消测试课",
                    sid,
                    direct_video=True,
                    direct_video_confirmed=True,
                )

            t = threading.Thread(target=run_gen, daemon=True)
            t.start()
            self.assertTrue(mock.responses_started.wait(timeout=5.0), "Mock /v1/responses was not reached in time")
            cancel_resp = engine.cancel_generation(sid)
            self.assertTrue(cancel_resp["cancelled"])
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive(), "Generation thread did not exit promptly after cancellation")

            res = holder["result"]
            self.assertTrue(res["cancelled"])
            self.assertTrue(res["preservedExisting"])
            self.assertEqual(engine.library.note_state(sid)["markdown"], existing_md)
            self.assertEqual(len(mock.deleted_file_ids), 1)
            self.assertTrue(res["intelligence"]["direct_video"]["remote_file_deleted"])

        # Pre-upload cancellation -> zero HTTP calls
        with _MockAstraServer() as mock_pre:
            token = CancellationToken()
            token.cancel()
            res_pre = generate_note_from_video_astra(
                video_path=self.video_path,
                course_name="测试",
                settings={"baseURL": mock_pre.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                api_key="sk-mock-astra-test",
                template=TemplateRegistry().get("standard"),
                confirmed=True,
                cancellation=token,
            )
            self.assertTrue(res_pre.cancelled)
            self.assertEqual(mock_pre.requests, [])

    def test_citation_duration_validation(self) -> None:
        md = "- 正确点 [视频 00:03]\n- 越界点 [视频 02:30]"
        info = validate_video_timeline_citations(md, duration=6.0)
        self.assertFalse(info["valid"])
        self.assertEqual(info["invalid_count"], 1)
        self.assertIn("待核对", info["repaired_markdown"])

    def test_offline_regression_unchanged_and_http_server_integration(self) -> None:
        # 1. Pure offline no-Key pipeline (default astraDirectVideo=False) still extracts ASR, slides, OCR & exports transcript
        engine = Engine(self.notes_root, dict(DEFAULTS))
        registry = MediaRegistry(self.home)
        fingerprints = FingerprintIndex(self.home)
        speed = SpeedHistory(self.home)
        stages: list[tuple[str, str]] = []

        result = run_offline_pipeline(
            engine=engine,
            media_registry=registry,
            fingerprints=fingerprints,
            speed_history=speed,
            models_dir=self.home / "models",
            videos_dir=self.home / "videos",
            params={
                "course": "离线回归课",
                "mode": "full_multimedia",
                "sourceKind": "local",
                "filePath": str(self.video_path),
                "enableOcr": True,
                "enableFilter": False,
            },
            policy=build_resource_policies()["balanced"],
            on_stage=lambda k, s, p, d: stages.append((k, s)),
            asr_fn=lambda wav, offset, model_dir: [f"[{offset:.1f}s] 本地语音转写回归测试内容"],
            ocr_fn=lambda img: "模拟本地 OCR 标题",
        )
        self.assertTrue(result["offlineMode"])
        self.assertFalse(result["noteGenerated"])
        self.assertGreaterEqual(result["transcriptCount"], 1)
        self.assertGreaterEqual(result["ocrCount"], 1)

        sid = result["sessionId"]
        export_dir = self.home / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        txt_path, _ = export_transcript_txt(engine.library, sid, export_dir)
        md_path, _ = export_transcript_markdown(engine.library, sid, export_dir)
        self.assertIn("本地语音转写回归测试内容", txt_path.read_text("utf-8"))
        self.assertIn("本地语音转写回归测试内容", md_path.read_text("utf-8"))

        # 2. HTTP server integration: settings toggle + DPAPI key protection + refusal + success + offline cancel
        with _MockAstraServer() as mock, patch(
            "replay_companion.__main__.assets",
            return_value={"/": (b"<!doctype html>", "text/html; charset=utf-8")},
        ):
            srv_home = self.home / "srv"
            server, _srv_engine, _srv_browser = make_server(srv_home, 0)
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            headers = {"X-Lecture": "1", "Origin": base}
            try:
                with httpx.Client(base_url=base, headers=headers, timeout=15.0, trust_env=False) as client:
                    init_res = client.post("/api/init", json={}).json()
                    self.assertIs(init_res["settings"]["astraDirectVideo"], False)
                    self.assertEqual(init_res["astraVideo"]["modelId"], ASTRA_MODEL_ID)
                    self.assertEqual(init_res["astraVideo"]["maxVideoBytes"], ASTRA_MAX_VIDEO_BYTES)

                    # Enable optional GPT-6.3 Astra direct video config in existing API settings
                    save_res = client.post("/api/settings", json={
                        "baseURL": mock.base_url,
                        "apiKey": "sk-mock-astra-test",
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                        "noteTemplate": "standard",
                        "chunkStrategy": "hybrid",
                        "noteRequirements": "",
                        "notePrices": {},
                    })
                    self.assertEqual(save_res.status_code, 200, save_res.text)
                    self.assertIs(save_res.json()["settings"]["astraDirectVideo"], True)
                    # Existing DPAPI key protection: plaintext key must never leak to config.json or init payload
                    disk_cfg = json.loads((srv_home / "config.json").read_text("utf-8"))
                    self.assertNotIn("apiKey", disk_cfg)
                    self.assertNotIn("sk-mock-astra-test", json.dumps(save_res.json()))

                    # Probe local file first (same as real UI) to obtain bound fileName/sizeBytes/fingerprint
                    probe_res = client.post("/api/offline-probe-local", json={"paths": [str(self.video_path)], "mode": "fast_text"})
                    self.assertEqual(probe_res.status_code, 200, probe_res.text)
                    f_info = probe_res.json()["files"][0]
                    valid_consent = {
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "fileName": f_info["fileName"],
                        "sizeBytes": f_info["sizeBytes"],
                        "fingerprint": f_info["fingerprint"],
                    }

                    # Refusal without per-task confirmation -> HTTP 400, zero mock requests
                    refuse_res = client.post("/api/offline-enqueue", json={
                        "course": "拒绝上传测试",
                        "mode": "fast_text",
                        "sourceKind": "local",
                        "filePath": str(self.video_path),
                        "directVideo": True,
                        "directVideoConfirmed": False,
                        "directVideoConsent": valid_consent,
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(refuse_res.status_code, 400)
                    self.assertEqual(mock.requests, [])

                    # Refusal when directVideoConsent is missing or tampered (swapped fingerprint) -> HTTP 400, zero upload
                    no_consent_res = client.post("/api/offline-enqueue", json={
                        "course": "缺少绑定凭据测试",
                        "mode": "fast_text",
                        "sourceKind": "local",
                        "filePath": str(self.video_path),
                        "directVideo": True,
                        "directVideoConfirmed": True,
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(no_consent_res.status_code, 400)
                    self.assertEqual(mock.requests, [])

                    # Refusal when timeRanges specified on direct video -> HTTP 400, zero upload
                    range_res = client.post("/api/offline-enqueue", json={
                        "course": "区间冲突测试",
                        "mode": "fast_text",
                        "sourceKind": "local",
                        "filePath": str(self.video_path),
                        "timeRanges": "00:00:01-00:00:03",
                        "directVideo": True,
                        "directVideoConfirmed": True,
                        "directVideoConsent": valid_consent,
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(range_res.status_code, 400)
                    self.assertEqual(mock.requests, [])

                    # /api/offline-upload refusal before disk write -> HTTP 400 and ZERO orphan files in videos/
                    from urllib.parse import quote as _quote
                    bad_upload_meta = {
                        "course": "拒绝上传不落盘",
                        "mode": "fast_text",
                        "fileName": self.video_path.name,
                        "directVideo": True,
                        "directVideoConfirmed": False,
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    }
                    up_refuse = client.post(
                        "/api/offline-upload",
                        content=self.video_path.read_bytes(),
                        headers={"X-Video": _quote(json.dumps(bad_upload_meta))},
                    )
                    self.assertEqual(up_refuse.status_code, 400)
                    videos_dir = srv_home / "videos"
                    self.assertEqual(list(videos_dir.glob("import-*")) if videos_dir.exists() else [], [])

                    # Confirmed per-task direct video via offline-enqueue -> succeeds and stores in library
                    ok_res = client.post("/api/offline-enqueue", json={
                        "course": "直传端到端测试",
                        "mode": "fast_text",
                        "sourceKind": "local",
                        "filePath": str(self.video_path),
                        "directVideo": True,
                        "directVideoConfirmed": True,
                        "directVideoConsent": valid_consent,
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(ok_res.status_code, 200, ok_res.text)
                    task_id = ok_res.json()["taskId"]
                    target_sid = ok_res.json()["sessionId"]

                    final_task = None
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        status = client.post("/api/status", json={}).json()
                        found = next((t for t in status["offlineTasks"] if t["taskId"] == task_id), None)
                        if found and found["status"] in ("completed", "failed", "cancelled"):
                            final_task = found
                            break
                        time.sleep(0.1)
                    self.assertIsNotNone(final_task)
                    self.assertEqual(final_task["status"], "completed", final_task)
                    self.assertTrue(final_task["result"]["directVideo"])
                    self.assertEqual(final_task["result"]["transcriptCount"], 0)
                    self.assertEqual(final_task["result"]["boardCount"], 0)

                    # Verify offline_queue.json NEVER persists directVideoConfirmed or directVideoConsent
                    queue_text = (srv_home / "offline_queue.json").read_text("utf-8")
                    self.assertNotIn("directVideoConfirmed", queue_text)
                    self.assertNotIn("directVideoConsent", queue_text)

                    sess = client.post("/api/library/session", json={"sessionId": target_sid}).json()
                    self.assertIn("[视频 00:01]", sess["note"]["report"])
                    self.assertEqual(sess["note"]["intelligence"]["mode"], "astra_direct_video")

                    # Reader-side /api/generate with tampered file fingerprint -> HTTP 400, zero new requests
                    req_before = len(mock.requests)
                    tampered_res = client.post("/api/generate", json={
                        "course": "直传端到端测试",
                        "sessionId": target_sid,
                        "directVideo": True,
                        "directVideoConfirmed": True,
                        "directVideoConsent": {**valid_consent, "fingerprint": "tampered-fp-0000"},
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(tampered_res.status_code, 400)
                    self.assertEqual(len(mock.requests), req_before)

                    # Reader-side /api/generate with stale destination -> HTTP 400
                    stale_res = client.post("/api/generate", json={
                        "course": "直传端到端测试",
                        "sessionId": target_sid,
                        "directVideo": True,
                        "directVideoConfirmed": True,
                        "directVideoConsent": valid_consent,
                        "baseURL": "https://other.example/v1",
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(stale_res.status_code, 400)

                    # Reader-side /api/generate with upload refusal -> HTTP 400
                    gen_refuse = client.post("/api/generate", json={
                        "course": "直传端到端测试",
                        "sessionId": target_sid,
                        "directVideo": True,
                        "directVideoConfirmed": False,
                        "directVideoConsent": valid_consent,
                        "baseURL": mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(gen_refuse.status_code, 400)
                    self.assertEqual(len(mock.requests), req_before)
            finally:
                server.shutdown()
                server.server_close()

        # 3. Offline queue cancellation during slow /v1/responses + settings locked + bare retry refused + recordingState reset
        with _MockAstraServer(responses_delay=8.0) as slow_mock, patch(
            "replay_companion.__main__.assets",
            return_value={"/": (b"<!doctype html>", "text/html; charset=utf-8")},
        ):
            srv_home2 = self.home / "srv_cancel"
            server2, _e2, _b2 = make_server(srv_home2, 0)
            threading.Thread(target=server2.serve_forever, daemon=True).start()
            base2 = f"http://127.0.0.1:{server2.server_port}"
            headers2 = {"X-Lecture": "1", "Origin": base2}
            try:
                with httpx.Client(base_url=base2, headers=headers2, timeout=15.0, trust_env=False) as client2:
                    client2.post("/api/settings", json={
                        "baseURL": slow_mock.base_url,
                        "apiKey": "sk-mock-astra-test",
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                        "noteTemplate": "standard",
                        "chunkStrategy": "hybrid",
                        "noteRequirements": "",
                        "notePrices": {},
                    })
                    fp2 = compute_media_fingerprint(self.video_path)
                    consent2 = {
                        "baseURL": slow_mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "fileName": self.video_path.name,
                        "sizeBytes": self.video_path.stat().st_size,
                        "fingerprint": fp2,
                    }
                    enq = client2.post("/api/offline-enqueue", json={
                        "course": "取消离线直传测试",
                        "mode": "fast_text",
                        "sourceKind": "local",
                        "filePath": str(self.video_path),
                        "directVideo": True,
                        "directVideoConfirmed": True,
                        "directVideoConsent": consent2,
                        "baseURL": slow_mock.base_url,
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(enq.status_code, 200, enq.text)
                    tid = enq.json()["taskId"]
                    cancel_sid = enq.json()["sessionId"]
                    self.assertTrue(slow_mock.responses_started.wait(timeout=5.0))

                    # Settings change must be blocked while offline Astra task is active
                    set_while_busy = client2.post("/api/settings", json={
                        "baseURL": "https://other.example/v1",
                        "apiKey": "",
                        "model": ASTRA_MODEL_ID,
                        "vision": False,
                        "astraDirectVideo": True,
                    })
                    self.assertEqual(set_while_busy.status_code, 400)

                    cancel_res = client2.post("/api/offline-task-cancel", json={"taskId": tid})
                    self.assertEqual(cancel_res.status_code, 200)
                    deadline = time.monotonic() + 6.0
                    while time.monotonic() < deadline and not slow_mock.deleted_file_ids:
                        time.sleep(0.1)
                    self.assertEqual(len(slow_mock.deleted_file_ids), 1)
                    status2 = client2.post("/api/status", json={}).json()
                    task_after = next(t for t in status2["offlineTasks"] if t["taskId"] == tid)
                    self.assertEqual(task_after["status"], "cancelled")

                    # Verify session.json recordingState was reset to stopped (not stuck in processing)
                    s_meta = {}
                    meta_deadline = time.monotonic() + 2.0
                    while time.monotonic() < meta_deadline:
                        s_meta = json.loads((srv_home2 / "notes" / cancel_sid / "session.json").read_text("utf-8"))
                        if s_meta.get("recordingState") == "stopped":
                            break
                        time.sleep(0.05)
                    self.assertEqual(s_meta.get("recordingState"), "stopped")

                    # Bare retry without fresh per-task confirmation MUST be rejected (HTTP 400)
                    reqs_before_retry = len(slow_mock.requests)
                    bare_retry = client2.post("/api/offline-task-retry", json={"taskId": tid})
                    self.assertEqual(bare_retry.status_code, 400)
                    self.assertEqual(len(slow_mock.requests), reqs_before_retry)
            finally:
                server2.shutdown()
                server2.server_close()

    def test_security_hardening_file_id_sanitization_silent_mp4_and_pack_allowlist(self) -> None:
        templates = TemplateRegistry()
        tpl = templates.get("standard")

        # 1. Unsafe file_id traversal from malicious/buggy /v1/files response -> rejected, zero DELETE sent
        self.assertTrue(is_valid_remote_file_id("file-abc_123.mp4"))
        self.assertFalse(is_valid_remote_file_id("../evil/delete"))
        self.assertFalse(is_valid_remote_file_id("file/sub"))
        with _MockAstraServer(upload_body={"id": "../escape/secret"}) as bad_id_mock:
            with self.assertRaises(AstraVideoError) as ctx_id:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": bad_id_mock.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertIn("无效或不安全", str(ctx_id.exception))
            self.assertEqual(bad_id_mock.deleted_file_ids, [])
            self.assertFalse(any(r["method"] == "DELETE" for r in bad_id_mock.requests))

        # 2. Error detail sanitization + failed remote cleanup surfaced on error path
        with _MockAstraServer(
            responses_status=500,
            responses_body={"error": {"message": "Upstream leaked sk-secretkey1234567890abcd"}},
            delete_status=500,
        ) as leak_mock:
            with self.assertRaises(AstraVideoError) as ctx_leak:
                generate_note_from_video_astra(
                    video_path=self.video_path,
                    course_name="测试",
                    settings={"baseURL": leak_mock.base_url, "model": ASTRA_MODEL_ID, "astraDirectVideo": True},
                    api_key="sk-mock-astra-test",
                    template=tpl,
                    confirmed=True,
                )
            self.assertNotIn("sk-secretkey1234567890abcd", str(ctx_leak.exception))
            self.assertIn("云端临时视频文件自动清理未确认成功", str(ctx_leak.exception))
            self.assertIs(ctx_leak.exception.remote_file_deleted, False)

        # 3. Silent MP4 (video-only, no audio track) succeeds in direct_video mode even under fast_text
        silent_mp4 = make_synthetic_mp4(self.home / "silent_slides.mp4", duration=4.0, fps=4, include_audio=False)
        with _MockAstraServer() as mock_silent:
            eng = Engine(
                self.notes_root / "silent_eng",
                {
                    **DEFAULTS,
                    "baseURL": mock_silent.base_url,
                    "apiKey": "sk-mock-astra-test",
                    "model": ASTRA_MODEL_ID,
                    "astraDirectVideo": True,
                },
            )
            res = run_offline_pipeline(
                engine=eng,
                media_registry=MediaRegistry(self.home / "silent_home"),
                fingerprints=FingerprintIndex(self.home / "silent_home"),
                speed_history=SpeedHistory(self.home / "silent_home"),
                models_dir=self.home / "models",
                videos_dir=self.home / "videos",
                params={
                    "course": "无音轨板书课",
                    "mode": "fast_text",
                    "sourceKind": "local",
                    "filePath": str(silent_mp4),
                    "directVideo": True,
                    "directVideoConfirmed": True,
                    "directVideoConsent": {
                        "baseURL": mock_silent.base_url,
                        "model": ASTRA_MODEL_ID,
                        "fileName": silent_mp4.name,
                        "sizeBytes": silent_mp4.stat().st_size,
                        "fingerprint": compute_media_fingerprint(silent_mp4),
                    },
                    "requireConsentBinding": True,
                },
                policy=build_resource_policies()["balanced"],
                on_stage=lambda k, s, p, d: None,
            )
            self.assertTrue(res["directVideo"])
            self.assertTrue(res["noteGenerated"])

        # 4. pack.py source allowlist includes replay_companion/astra_video.py
        src_zip = self.home / "source_check.zip"
        pack.build_archive(src_zip)
        with zipfile.ZipFile(src_zip) as zf:
            names = set(zf.namelist())
            self.assertIn("lecture-desk/replay_companion/astra_video.py", names)
            self.assertIn("lecture-desk/THIRD_PARTY_NOTICES.md", names)


if __name__ == "__main__":
    unittest.main()
