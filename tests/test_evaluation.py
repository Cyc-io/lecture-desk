"""Offline tests for the terminal evaluation view, session manager, and API routes."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx

from replay_companion.__main__ import make_server
from replay_companion.evaluation import (
    EvaluationSessionManager,
    build_terminal_evaluation_payload,
    default_sign_headers,
    default_valid_code,
    fetch_inclass_evaluations,
    fetch_pending_tasks,
    fetch_wx_course_videos,
    fetch_wx_terms_and_courses,
    fetch_wx_video_detail,
    mask_token,
    parse_capture_file,
    pick_wx_tracks,
    submit_evaluations,
    submit_inclass_by_dynamic_code,
    submit_inclass_evaluations,
)
from replay_companion.provider import Problem


class EvaluationTests(unittest.TestCase):
    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_signing_formulas_match_miniprogram(self):
        import hashlib
        self.assertEqual(default_valid_code("/terminalEvaluationApi/api/v1/inprogressevaluation", {}), "155cc6439a2bd898c289a0a86ee1058c")
        self.assertEqual(
            default_valid_code("/terminalEvaluationApi/api/v1/studentevaluationtask", {"studentId": "402822aaa03cd6e301a04922aa5636f3"}),
            "7068b7635bfdc59954063168149341ac",
        )
        self.assertEqual(
            default_valid_code("/terminalEvaluationApi/api/v1/evaluationscledetail", {"taskId": "402822d3a244405c01a2503e43d91d31"}),
            "ab12a2bbd1416d60aec31fe30c6d7510",
        )
        self.assertEqual(
            default_valid_code("/teachingApi/v1/student/402822aaa03cd6e301a04922aa5636f3/evaluations", {"userId": "402822aaa03cd6e301a04922aa5636f3"}),
            "8bd29cf616dbcdc4ca5e6f0e4eb057e3",
        )
        self.assertEqual(
            default_valid_code("/teachingApi/v1/evaluation/ev1/student", {"studentEvaluationId": ""}),
            hashlib.md5(b"id=&signKey=123123").hexdigest().lower(),
        )
        headers = default_sign_headers("GET", "/terminalEvaluationApi/api/v1/inprogressevaluation", {}, user_id="user_001")
        expected_sign = hashlib.md5(f"{headers['x-Nonce']}{headers['x-Time']}njlz@123".encode("utf-8")).hexdigest().lower()
        self.assertEqual(headers["x-Sign"], expected_sign)

    def test_payload_builder_and_comment_rules(self):
        scale = {
            "id": "1",
            "commentDescription": "请填写意见",
            "suggestedWordCount": 20,
            "evaluationScore": 98,
            "lowEvaluationScore": 90,
            "evaluationGeneralCommentVoList": [
                {
                    "generalCommentId": "zl-1",
                    "generalCommentContent": "教学效果",
                    "proportion": "0.15",
                    "showOrder": 1,
                    "generalCommentDetailVoList": [
                        {"optionId": "1-1", "optionContent": "A、优秀", "optionProportion": "1.0", "showOrder": 1, "selected": False},
                        {"optionId": "1-2", "optionContent": "B、良好", "optionProportion": "0.8", "showOrder": 2, "selected": False},
                    ],
                },
            ],
            "evaluationIndexVoList": [
                {"id": "1-1", "indexContent": "指标一", "gradeQuantity": 10, "proportion": "0.50", "showOrder": 0, "score": None},
                {"id": "1-2", "indexContent": "指标二", "gradeQuantity": 10, "proportion": "0.35", "showOrder": 1, "score": None},
            ],
        }
        with self.assertRaisesRegex(Problem, "不少于 20 字"):
            build_terminal_evaluation_payload(scale, "user_001", "测试", comment_content="太短")

        full = build_terminal_evaluation_payload(
            scale, "user_001", "测试", comment_content="非常认真负责，条理清晰，课堂氛围极佳，非常推荐！"
        )
        self.assertEqual(full["totalScore"], 100)
        self.assertEqual(full["wordNum"], 24)
        self.assertTrue(full["evaluationResultGeneralCommentVoList"][0]["resultGeneralCommentDetailVoList"][0]["selected"])

        mid = build_terminal_evaluation_payload(scale, "user_001", "测试", comment_content="", prefer_mid_score=True)
        self.assertEqual(mid["totalScore"], 90)

    def test_fetch_and_submit_with_mock_http(self):
        scale = {
            "commentDescription": "",
            "suggestedWordCount": 20,
            "evaluationScore": 98,
            "lowEvaluationScore": 90,
            "evaluationGeneralCommentVoList": [],
            "evaluationIndexVoList": [
                {"id": "1-1", "indexContent": "指标一", "gradeQuantity": 10, "proportion": "1.0", "showOrder": 0, "score": None},
            ],
        }

        def resp(status, body):
            r = MagicMock(spec=httpx.Response)
            r.status_code = status
            r.is_success = 200 <= status < 300
            r.content = json.dumps(body).encode("utf-8") if body is not None else b""
            r.text = ""
            return r

        fake_client = MagicMock(spec=httpx.Client)
        fake_client.get.side_effect = [
            resp(200, {"inProgress": True, "activityId": "act_001"}),
            resp(200, {"StudentEvaluationTaskList": [{"id": "task_001", "courseName": "高等代数", "teacherName": "顾彬"}]}),
            resp(200, scale),
        ]
        fake_client.post.return_value = resp(200, None)
        sign = lambda *_: {"x-sign": "s", "x-time": "1", "x-nonce": "n"}
        vc = lambda *_: "v"

        listed = fetch_pending_tasks("tok12345678", "user_001", client=fake_client, valid_code_fn=vc, sign_headers_fn=sign)
        self.assertEqual(listed["activityId"], "act_001")
        self.assertEqual(listed["tasks"][0]["id"], "task_001")

        submitted = submit_evaluations(
            "tok12345678", "user_001", "测试", "act_001", ["task_001"],
            comment="非常认真负责，条理清晰，课堂氛围极佳，非常推荐！",
            client=fake_client, valid_code_fn=vc, sign_headers_fn=sign,
        )
        self.assertEqual((submitted["succeeded"], submitted["failed"]), (1, 0))

    def test_session_manager_and_http_routes(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        dump = home / "api_dump.jsonl"
        dump.write_text("\n".join([
            json.dumps({
                "url": "https://jwwx.cpu.edu.cn/terminalEvaluationApi/api/v1/inprogressevaluation",
                "method": "GET",
                "status": 200,
                "request_headers": {"x-token": "1eb109a8-29d7-401d-8fcb-61c8a8c211ea"},
                "response_body": {"activityId": "act_001"},
            }),
            json.dumps({
                "url": "https://jwwx.cpu.edu.cn/authoritycontrolplatformapi/api/v1/users/user_001/userresource",
                "method": "GET",
                "status": 200,
                "response_body": {"userId": "user_001", "userName": "测试同学"},
            }),
            json.dumps({
                "url": "https://jwwx.cpu.edu.cn/terminalEvaluationApi/api/v1/studentevaluationtask?evaluationStatus=0",
                "method": "GET",
                "status": 200,
                "response_body": {"StudentEvaluationTaskList": [{"id": "task_001", "courseName": "高代", "teacherName": "顾彬"}]},
            }),
        ]), encoding="utf-8")

        mgr = EvaluationSessionManager(home / "eval_capture")
        st = mgr.load_from_capture_file(dump)
        self.assertTrue(st["loggedIn"])
        self.assertEqual(st["tokenMasked"], mask_token("1eb109a8-29d7-401d-8fcb-61c8a8c211ea"))
        self.assertNotIn("1eb109a8-29d7-401d-8fcb-61c8a8c211ea", json.dumps(st))

        server, engine, _ = make_server(home, 0)
        self.addCleanup(engine.stop)
        base = self.serve(server)
        with httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False) as client:
            bad_tasks = client.post("/api/eval-tasks", json={"token": "", "userId": "user_001"})
            self.assertEqual(bad_tasks.status_code, 400)

            with patch("replay_companion.evaluation.default_capture_path", return_value=dump):
                r = client.post("/api/eval-preview", json={})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["tasks"][0]["id"], "task_001")
                self.assertNotIn("1eb109a8-29d7-401d-8fcb-61c8a8c211ea", r.text)

            st_res = client.post("/api/eval-state", json={})
            self.assertEqual(st_res.status_code, 200)
            self.assertTrue(st_res.json()["loggedIn"])

    def test_inclass_evaluation_list_and_dynamic_code(self):
        def resp(status, body):
            r = MagicMock(spec=httpx.Response)
            r.status_code = status
            r.is_success = 200 <= status < 300
            r.content = json.dumps(body).encode("utf-8") if body is not None else b""
            r.text = ""
            return r

        indicators = {
            "evaluationIndicatorsId": "ind_001",
            "IndicatorsDetailClassIfyList": [
                {"evaluationIndicatorsDetailList": [{"id": "idx_1", "weight": "0.5"}, {"id": "idx_2", "weight": "0.5"}]}
            ],
            "evaluationTagList": [
                {"id": "tag_1", "evaluationTagName": "重点突出", "evaluationTagType": 0},
                {"id": "tag_2", "evaluationTagName": "节奏太快", "evaluationTagType": 1},
            ],
        }
        profile = {
            "userId": "user_001",
            "userName": "测试",
            "userNo": "2020260760",
            "collegeId": "1220",
            "collegeCode": "1220",
            "collegeName": "人工智能学院",
        }
        sign = lambda *_: {"x-Sign": "s", "x-Time": "1", "x-Nonce": "n"}
        vc = lambda *_: "v"

        fake_client = MagicMock(spec=httpx.Client)
        fake_client.get.side_effect = [
            resp(200, [
                {"id": "ev_open", "studentEvaluationId": "se_1", "courseName": "高代", "creatorName": "顾彬", "studentEvaluationStatus": 0, "leftTime": 120, "courseTypeId": "0", "creationSource": 0},
                {"id": "ev_done", "studentEvaluationId": "se_2", "courseName": "高数", "creatorName": "周森", "studentEvaluationStatus": 1, "leftTime": -10},
            ]),
            resp(200, {"id": "ev_open", "studentEvaluationId": "se_1", "courseTypeId": "0", "creationSource": 0, "leftTime": 100}),
            resp(200, indicators),
            resp(200, {"id": "ev_code", "courseName": "高数", "creatorName": "周森", "courseTypeId": "0", "creationSource": 1, "leftTime": 60}),
            resp(200, indicators),
        ]
        fake_client.post.side_effect = [
            resp(200, {"score": 100}),
            resp(200, None),
            resp(200, {"score": 80}),
            resp(200, None),
        ]

        listed = fetch_inclass_evaluations("tok12345678", "user_001", client=fake_client, valid_code_fn=vc, sign_headers_fn=sign)
        self.assertEqual(listed["total"], 2)
        self.assertEqual([x["id"] for x in listed["open"]], ["ev_open"])

        sub_list = submit_inclass_evaluations(
            "tok12345678", profile, listed["open"], stars=5, comment="很好", select_good_tags=True,
            client=fake_client, valid_code_fn=vc, sign_headers_fn=sign,
        )
        self.assertEqual((sub_list["succeeded"], sub_list["failed"]), (1, 0))

        sub_code = submit_inclass_by_dynamic_code(
            "tok12345678", profile, "1234", stars=4, comment="", select_good_tags=False,
            client=fake_client, valid_code_fn=vc, sign_headers_fn=sign,
        )
        self.assertTrue(sub_code["ok"])
        self.assertEqual(sub_code["courseName"], "高数")
        last_post_json = fake_client.post.call_args_list[-1].kwargs["json"]
        self.assertEqual(last_post_json["indexList"][0]["starCount"], 4)
        self.assertEqual(last_post_json["tagList"], [])

    def test_inclass_auto_watcher_cycle_dedup_and_expiry_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = EvaluationSessionManager(Path(tmp) / "eval_capture")
            mgr.token = "tok12345678"
            mgr.user_id = "user_001"
            mgr.user_name = "测试"
            mgr.auto_stars = 5
            mgr.auto_interval_sec = 30

            calls = {"submit": 0}

            def fake_fetch(token, uid):
                self.assertEqual((token, uid), ("tok12345678", "user_001"))
                return {
                    "open": [{"id": "ev_1", "courseName": "高等代数", "creatorName": "顾彬"}],
                    "total": 1,
                }

            def fake_submit(token, profile, events, **_kwargs):
                calls["submit"] += 1
                return {"results": [{"eventId": events[0]["id"], "ok": True, "message": "随堂评教成功（100.0 分）"}]}

            # First cycle finds and submits ev_1; second cycle skips already-handled ev_1.
            self.assertTrue(mgr.run_inclass_auto_once(fetch_fn=fake_fetch, submit_fn=fake_submit))
            self.assertTrue(mgr.run_inclass_auto_once(fetch_fn=fake_fetch, submit_fn=fake_submit))
            self.assertEqual(calls["submit"], 1)
            st = mgr.public_state()
            self.assertEqual(st["autoInclassDoneCount"], 1)
            self.assertTrue(any("高等代数" in line for line in st["autoInclassLogs"]))

            # Expired token stops the watcher cleanly.
            def expired_fetch(*_args):
                raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")

            self.assertFalse(mgr.run_inclass_auto_once(fetch_fn=expired_fetch, submit_fn=fake_submit))
            self.assertIn("已自动停止", mgr.public_state()["autoInclassStatus"])

    def test_wx_video_apis_signing_filtering_and_direct_enqueue_validation(self):
        # Verified videoinfo validCode against captured traffic
        self.assertEqual(
            default_valid_code("/teachingApi//v1/videoinfo/402822aaa0e5bb1401a26579bebe39c6", {}),
            "895d61ce102ad5df5f7426926c0060a4",
        )

        # Capture file parser extracts openId cleanly
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "api_dump.jsonl"
            records = [
                {
                    "url": "https://jwwx.cpu.edu.cn/authoritycontrolplatformapi/api/v1/wechatsessions/u1/?validCode=abc",
                    "status": 200,
                    "method": "GET",
                    "request_headers": {"x-token": "tok_wx_123456"},
                    "response_body": {"openId": "oid_wx_999", "userId": "user_wx_1"},
                },
                {
                    "url": "https://jwwx.cpu.edu.cn/authoritycontrolplatformapi/api/v1/users/user_wx_1/userresource",
                    "status": 200,
                    "method": "GET",
                    "request_headers": {"x-token": "tok_wx_123456"},
                    "response_body": {"userId": "user_wx_1", "userName": "王同学", "userNo": "20260001"},
                },
            ]
            dump.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
            parsed = parse_capture_file(dump)
            self.assertEqual(parsed["openId"], "oid_wx_999")
            self.assertEqual(parsed["userId"], "user_wx_1")

        def resp(status: int, body):
            r = MagicMock(spec=httpx.Response)
            r.status_code = status
            r.is_success = 200 <= status < 300
            r.content = json.dumps(body).encode("utf-8") if body is not None else b""
            r.encoding = "utf-8"
            return r

        sign = lambda *_: {"x-Sign": "s", "x-Time": "1", "x-Nonce": "n"}
        vc = lambda *_: "v"
        fake_client = MagicMock(spec=httpx.Client)
        fake_client.get.side_effect = [
            resp(200, {"schoolYear": "2026-2027", "term": "1", "schoolYearTermNickName": "2026-2027第一学期"}),
            resp(200, [{"schoolYear": "2026-2027", "term": "1", "schoolYearTermNickName": "2026-2027第一学期"}]),
            resp(200, [{
                "classId": "cls_01",
                "courseId": "c_01",
                "courseName": "高等代数",
                "teacherNames": "顾彬",
                "weeks": ["14", "15"],
                "maxUpdateDate": "2026-12-11",
            }]),
            resp(200, [{"id": "vid_01", "videoInfoName": "12-04 09:55-10:42", "courseName": "高等代数", "week": "14", "startTime": "2026-12-04 09:55:00"}]),
            resp(200, [{"id": "vid_02", "videoInfoName": "12-11 14:25-15:12", "courseName": "高等代数", "week": "15", "startTime": "2026-12-11 14:25:00"}]),
            resp(200, {
                "id": "vid_02",
                "courseName": "高等代数",
                "videoInfoName": "12-11 14:25-15:12",
                "teacherNames": "顾彬",
                "week": "15",
                "teacherViewFiles": [{"outerIp": "https://ylbvod58.cpu.edu.cn:7001/", "videoStorePath": "/2026/teacher.mp4", "fileLength": 2600, "voiceStaus": 1}],
                "vgaViewFiles": [{"outerIp": "https://ylbvod58.cpu.edu.cn:7001/", "videoStorePath": "/2026/vga.mp4", "fileLength": 2600, "voiceStaus": 0}],
                "studentViewFiles": [{"outerIp": "https://evil.example.com/", "videoStorePath": "/evil.mp4", "voiceStaus": 1}],
            }),
        ]

        courses_data = fetch_wx_terms_and_courses("tok_wx_123456", "user_wx_1", open_id="oid_wx_999", client=fake_client, valid_code_fn=vc, sign_headers_fn=sign)
        self.assertEqual(len(courses_data["courses"]), 1)
        self.assertEqual(courses_data["courses"][0]["classId"], "cls_01")

        videos = fetch_wx_course_videos("tok_wx_123456", "user_wx_1", "cls_01", "2026-2027", "1", ["14", "15"], client=fake_client, valid_code_fn=vc, sign_headers_fn=sign)
        self.assertEqual([v["id"] for v in videos], ["vid_02", "vid_01"])

        detail = fetch_wx_video_detail("tok_wx_123456", "user_wx_1", "vid_02", client=fake_client, valid_code_fn=vc, sign_headers_fn=sign)
        # Evil host filtered out by _parse_vod; only teacher & vga remain
        self.assertEqual([t["role"] for t in detail["tracks"]], ["teacher", "vga"])
        audio_k, slide_k = pick_wx_tracks(detail["tracks"], "auto")
        self.assertEqual(audio_k, detail["tracks"][0]["key"])
        self.assertEqual(slide_k, detail["tracks"][1]["key"])

    def test_wx_videos_enqueue_and_unsafe_vod_rejection(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        dump = home / "api_dump.jsonl"
        dump.write_text("\n".join([
            json.dumps({
                "url": "https://jwwx.cpu.edu.cn/authoritycontrolplatformapi/api/v1/wechatsessions/u1/?validCode=abc",
                "status": 200,
                "method": "GET",
                "request_headers": {"x-token": "tok_wx_123456"},
                "response_body": {"openId": "oid_wx_999", "userId": "user_wx_1"},
            }),
            json.dumps({
                "url": "https://jwwx.cpu.edu.cn/authoritycontrolplatformapi/api/v1/users/user_wx_1/userresource",
                "status": 200,
                "method": "GET",
                "request_headers": {"x-token": "tok_wx_123456"},
                "response_body": {"userId": "user_wx_1", "userName": "王同学"},
            }),
        ]), encoding="utf-8")

        server, engine, _ = make_server(home, 0)
        self.addCleanup(engine.stop)
        base = self.serve(server)

        with httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False) as client:
            with patch("replay_companion.evaluation.default_capture_path", return_value=dump):
                preview = client.post("/api/eval-preview", json={})
                self.assertEqual(preview.status_code, 200, preview.text)
                self.assertEqual(preview.json()["openId"], "oid_wx_999")

            # Reject unsafe directCloudTracks URL synchronously at enqueue time
            bad = client.post("/api/offline-enqueue", json={
                "course": "非法地址测试",
                "mode": "assets_only",
                "sourceKind": "cloud",
                "directCloudTracks": [{"url": "https://evil.example.com/test.mp4"}],
            })
            self.assertEqual(bad.status_code, 400)

            fake_detail = {
                "id": "vid_02",
                "courseName": "高等代数",
                "videoInfoName": "12-11 14:25-15:12",
                "teacherNames": "顾彬",
                "week": "15",
                "tracks": [
                    {
                        "role": "teacher",
                        "roleLabel": "教师画面",
                        "deviceName": "教师",
                        "url": "https://ylbvod58.cpu.edu.cn:7001/20261211/teacher.mp4",
                        "duration": 2600.0,
                        "fileSize": 1000000,
                        "hasAudio": True,
                        "primary": True,
                        "key": "tkey1234",
                    },
                    {
                        "role": "vga",
                        "roleLabel": "课件 / PPT",
                        "deviceName": "课件",
                        "url": "https://ylbvod58.cpu.edu.cn:7001/20261211/vga.mp4",
                        "duration": 2600.0,
                        "fileSize": 800000,
                        "hasAudio": False,
                        "primary": False,
                        "key": "vkey5678",
                    },
                ],
            }
            with patch("replay_companion.__main__.fetch_wx_video_detail", return_value=fake_detail), \
                 patch("replay_companion.tasks.TaskCoordinator.enqueue_offline_task", return_value={"taskId": "task_1", "status": "queued"}) as mock_enq:
                res = client.post("/api/wx-videos-enqueue", json={
                    "videos": [{"videoId": "vid_02"}],
                    "cameraMode": "auto",
                    "mode": "full_multimedia",
                })
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertEqual(body["count"], 1)
                enq_payload = mock_enq.call_args.args[0]
                self.assertEqual(enq_payload["sourceKind"], "cloud")
                self.assertEqual(enq_payload["audioTrackKey"], "tkey1234")
                self.assertEqual(enq_payload["slideTrackKey"], "vkey5678")
                self.assertIn("高等代数", enq_payload["course"])

    def test_offline_task_delete_clear_completed_and_created_at(self):
        from replay_companion.tasks import TaskCoordinator

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "offline_queue.json").write_text(json.dumps([
            {
                "taskId": "t_done",
                "sessionId": "s1",
                "course": "已完成课程",
                "mode": "fast_text",
                "sourceKind": "cloud",
                "status": "completed",
                "progress": 100.0,
                "stages": [],
                "download": {},
                "result": {},
                "error": None,
                "params": {"mode": "fast_text", "sourceKind": "cloud"},
                "createdAt": "2026-12-15T10:00:00+08:00",
                "updatedAt": "2026-12-15T10:05:00+08:00",
            },
            {
                "taskId": "t_fail",
                "sessionId": "s2",
                "course": "失败课程",
                "mode": "fast_text",
                "sourceKind": "local",
                "status": "failed",
                "progress": 20.0,
                "stages": [],
                "download": {},
                "result": None,
                "error": "示例错误",
                "params": {"mode": "fast_text", "sourceKind": "local"},
                "createdAt": "2026-12-15T10:10:00+08:00",
                "updatedAt": "2026-12-15T10:11:00+08:00",
            },
        ], ensure_ascii=False), encoding="utf-8")

        server, engine, _ = make_server(home, 0)
        self.addCleanup(engine.stop)
        base = self.serve(server)

        with httpx.Client(base_url=base, headers={"Origin": base, "X-Lecture": "1"}, trust_env=False) as client:
            init_data = client.post("/api/init", json={}).json()
            self.assertTrue(init_data["preferences"]["checkUpdatesOnStartup"])

            st = client.post("/api/status", json={}).json()
            by_id = {t["taskId"]: t for t in st["offlineTasks"]}
            self.assertEqual(by_id["t_done"]["createdAt"], "2026-12-15T10:00:00+08:00")

            # Clear completed removes t_done, preserves t_fail
            r_clr = client.post("/api/offline-task-clear-completed", json={})
            self.assertEqual(r_clr.status_code, 200, r_clr.text)
            self.assertEqual(r_clr.json()["removed"], 1)

            # Single delete removes failed task t_fail
            r_del = client.post("/api/offline-task-delete", json={"taskId": "t_fail"})
            self.assertEqual(r_del.status_code, 200, r_del.text)
            self.assertEqual(r_del.json()["deleted"], "t_fail")

            st_after = client.post("/api/status", json={}).json()
            self.assertEqual(st_after["offlineTasks"], [])

        # Active task deletion is rejected cleanly
        coord = TaskCoordinator(engine, MagicMock(), home)
        with coord._lock:
            coord._offline_tasks["t_run"] = {"taskId": "t_run", "status": "running", "params": {}}
        with self.assertRaises(Problem):
            coord.delete_offline_task("t_run")

    def test_parallel_local_asr_borrow_recognizer_and_concurrent_decode(self):
        import struct
        import wave
        from replay_companion import asr

        asr.release_shared_recognizer()
        self.addCleanup(asr.release_shared_recognizer)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)

        # 1. Pool lends distinct recognizer instances concurrently and reuses on return
        created = []
        with patch.object(asr, "_create_recognizer", side_effect=lambda *_a: created.append(object()) or created[-1]):
            barrier = threading.Barrier(2, timeout=2.0)
            held_ids = []

            def worker_borrow():
                with asr.borrow_recognizer(folder, num_threads=2) as rec:
                    held_ids.append(id(rec))
                    barrier.wait()

            t1 = threading.Thread(target=worker_borrow)
            t2 = threading.Thread(target=worker_borrow)
            t1.start(); t2.start()
            t1.join(); t2.join()
            self.assertEqual(len(set(held_ids)), 2)

            with asr.borrow_recognizer(folder, num_threads=2) as reused:
                self.assertIn(id(reused), held_ids)
            self.assertEqual(len(created), 2)

        # 2. Per-recognizer decode locks allow simultaneous decode_stream execution
        wav_path = folder / "audio-0.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(struct.pack("<" + "h" * 3200, *([1500] * 3200)))

        decode_barrier = threading.Barrier(2, timeout=2.0)

        class FakeRec:
            def __init__(self, label):
                self.label = label
            def create_stream(self):
                s = MagicMock()
                s.result.text = f"识别结果-{self.label}"
                return s
            def decode_stream(self, _stream):
                decode_barrier.wait()

        out_a, out_b, errs = [], [], []

        def run_decode(label, bucket):
            try:
                bucket.extend(asr.transcribe_chunk(wav_path, folder, recognizer=FakeRec(label), offset_sec=0.0))
            except BaseException as exc:
                errs.append(exc)

        da = threading.Thread(target=run_decode, args=("A", out_a))
        db = threading.Thread(target=run_decode, args=("B", out_b))
        da.start(); db.start()
        da.join(); db.join()
        self.assertEqual(errs, [])
        self.assertEqual(out_a, ["[0.00s] 识别结果-A"])
        self.assertEqual(out_b, ["[0.00s] 识别结果-B"])

    def test_desktop_window_launch_and_browser_fallback(self):
        import types
        from replay_companion import desktop

        # Unavailable pywebview cleanly returns False without raising
        with patch.object(desktop, "desktop_window_available", return_value=False):
            self.assertFalse(desktop.run_desktop_window("http://127.0.0.1:1234"))

        fake_win = MagicMock()
        created_args = {}
        started_args = {}
        fake_webview = types.SimpleNamespace(
            settings={"ALLOW_DOWNLOADS": False, "OPEN_EXTERNAL_LINKS_IN_BROWSER": False},
            create_window=lambda title, url, **kw: created_args.update({"title": title, "url": url, **kw}) or fake_win,
            start=lambda **kw: started_args.update(kw),
        )

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        storage_dir = Path(tmp.name) / "wv_profile"
        seen = []
        with patch.dict("sys.modules", {"webview": fake_webview}), \
             patch.object(desktop, "desktop_window_available", return_value=True), \
             patch.object(desktop, "hide_standalone_console"):
            ok = desktop.run_desktop_window(
                "http://127.0.0.1:4567",
                title="拾课测试",
                storage_dir=storage_dir,
                on_window_created=seen.append,
            )
        self.assertTrue(ok)
        self.assertTrue(fake_webview.settings["ALLOW_DOWNLOADS"])
        self.assertTrue(fake_webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"])
        self.assertEqual(created_args["url"], "http://127.0.0.1:4567")
        self.assertTrue(created_args["text_select"])
        self.assertFalse(started_args["private_mode"])
        self.assertEqual(started_args["storage_path"], str(storage_dir))
        self.assertEqual(seen, [fake_win])


if __name__ == "__main__":
    unittest.main(verbosity=2)
