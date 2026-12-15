"""Terminal teaching evaluation client & WeChat capture helper for lecture-desk-release."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from .offline_video import _parse_vod
from .provider import Problem

BASE_URL = "https://jwwx.cpu.edu.cn"
SIGN_KEY = "&signKey=123123"
REFRESH_CLIENT_KEY = "njlz@123"
DEFAULT_STATIC_VALID_CODE = "155cc6439a2bd898c289a0a86ee1058c"
DEFAULT_COMMENT = "教师备课充分，重点突出，讲解清晰耐心，课堂氛围良好，收获非常大！"

COMMON_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36 "
        "MicroMessenger/7.0.20.1781(0x6700143B) NetType/WIFI "
        "MiniProgramEnv/Windows WindowsWechat/WMPF "
        "WindowsWechat(0x63090a13) UnifiedPCWindowsWechat(0xf2542035) XWEB/26513"
    ),
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Content-Type": "application/json",
    "Referer": "https://servicewechat.com/wxbc8aa843742e5fce/69/page-frame.html",
    "xweb_xhr": "1",
}

_CAPTURE_ADDON_CODE = '''import json
from urllib.parse import parse_qs, urlparse
from mitmproxy import http

OUTPUT_FILE = r"__OUT__"


def response(flow: http.HTTPFlow) -> None:
    host = flow.request.pretty_host.lower()
    if "jwwx.cpu.edu.cn" not in host:
        return
    u = urlparse(flow.request.pretty_url)
    path = u.path
    token = flow.request.headers.get("x-token", "").strip()
    body = None
    try:
        raw = flow.response.get_text(strict=False)
        body = json.loads(raw) if raw else None
    except Exception:
        body = None

    update = {}
    if token:
        update["token"] = token
    if ("/wechatsessions/" in path or "/jscode2session" in path) and isinstance(body, dict):
        oid = body.get("openId") or body.get("appletsOpenId") or ""
        if oid:
            update["openId"] = oid
        if body.get("userId"):
            update["userId"] = body["userId"]
        if body.get("userRealName"):
            update["userName"] = body["userRealName"]
        if body.get("userNo"):
            update["userNo"] = body["userNo"]
    elif "/userresource" in path and isinstance(body, dict):
        update["hasSession"] = True
        for key in ("userId", "userName", "userNo", "collegeId", "collegeCode", "collegeName"):
            if body.get(key):
                update[key] = body[key]
    elif "/videoinfo/student/recordclasses" in path:
        qs = parse_qs(u.query)
        if qs.get("openId", [""])[0]:
            update["openId"] = qs["openId"][0]
    elif "/inprogressevaluation" in path and isinstance(body, dict):
        if body.get("activityId"):
            update["activityId"] = body["activityId"]
    elif "/studentevaluationtask" in path and flow.request.method == "GET" and isinstance(body, dict):
        qs = parse_qs(u.query)
        if qs.get("evaluationStatus", [""])[0] == "0":
            update["hasSession"] = True
            update["tasks"] = body.get("StudentEvaluationTaskList") or []

    if update:
        with open(OUTPUT_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(update, ensure_ascii=False) + "\\n")
'''


def mask_token(token: str) -> str:
    value = (token or "").strip()
    if len(value) <= 8:
        return "****" if value else ""
    return f"{value[:4]}****{value[-4:]}"


def find_mitmdump() -> Optional[str]:
    found = shutil.which("mitmdump")
    if found:
        return found
    candidates = [Path(sys.executable).resolve().parent / "mitmdump.exe"]
    roaming = Path.home() / "AppData" / "Roaming" / "Python"
    if roaming.is_dir():
        for scripts_dir in sorted(roaming.glob("Python*/Scripts"), reverse=True):
            candidates.append(scripts_dir / "mitmdump.exe")
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


def _md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest().lower()


def default_valid_code(path: str, params: dict) -> str:
    """Compute query validCode following the mini-program request rule."""
    clean_path = (path or "").split("?")[0]
    if clean_path.endswith("/inprogressevaluation"):
        return _md5_hex(SIGN_KEY)
    if clean_path.endswith("/studentevaluationtask"):
        if params.get("taskId"):
            return _md5_hex(f"taskId={params['taskId']}{SIGN_KEY}")
        if params.get("studentId"):
            return _md5_hex(f"studentId={params['studentId']}{SIGN_KEY}")
    if clean_path.endswith("/evaluationscledetail") and params.get("taskId"):
        return _md5_hex(f"taskId={params['taskId']}{SIGN_KEY}")
    if clean_path.endswith("/userresource") and params.get("userId"):
        return _md5_hex(f"id={params['userId']}{SIGN_KEY}")
    if clean_path.endswith("/evaluations") and params.get("userId"):
        return _md5_hex(f"id={params['userId']}{SIGN_KEY}")
    if "/evaluations/" in clean_path and params.get("eventId"):
        return _md5_hex(f"id={params['eventId']}{SIGN_KEY}")
    if clean_path.endswith("/evaluationdynamiccode") or clean_path.endswith("/evaluationIndicators"):
        return _md5_hex(SIGN_KEY)
    if "/evaluation/" in clean_path and (clean_path.endswith("/student") or clean_path.endswith("/student/score")):
        return _md5_hex(f"id={params.get('studentEvaluationId', '')}{SIGN_KEY}")
    if "/v1/videoinfo/" in clean_path and not clean_path.endswith("/recordclasses"):
        vid = clean_path.rsplit("/", 1)[-1]
        if vid:
            return _md5_hex(f"id={vid}{SIGN_KEY}")
    return DEFAULT_STATIC_VALID_CODE


def default_sign_headers(
    method: str,
    path: str,
    params: dict,
    body: Optional[dict] = None,
    user_id: str = "",
) -> dict:
    """Compute x-Time / x-Nonce / x-Sign headers matching service/requestIntance.js."""
    _ = (method, path, params, body)
    x_time = str(int(time.time() * 1000))
    x_nonce = _md5_hex(f"{user_id or ''}{x_time}{uuid.uuid4()}")
    x_sign = _md5_hex(f"{x_nonce}{x_time}{REFRESH_CLIENT_KEY}")
    return {
        "x-Time": x_time,
        "x-Nonce": x_nonce,
        "x-Sign": x_sign,
    }


def _sign_headers(
    sign_headers_fn: Callable,
    method: str,
    path: str,
    params: dict,
    body: Optional[dict],
    user_id: str,
) -> dict:
    if sign_headers_fn is default_sign_headers:
        return default_sign_headers(method, path, params, body, user_id=user_id)
    return sign_headers_fn(method, path, params, body)


def decode_response(response: httpx.Response):
    """Decode JSON responses that may use UTF-8 or GBK (e.g. gateway 401 messages)."""
    for encoding in ("utf-8", "gbk"):
        try:
            return json.loads(response.content.decode(encoding))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return response.text[:300]


def build_terminal_evaluation_payload(
    scale_detail: dict,
    user_id: str,
    user_name: str,
    comment_content: str = DEFAULT_COMMENT,
    prefer_mid_score: bool = False,
) -> dict:
    """Convert GET evaluationscledetail JSON into POST studentevaluationtask payload."""
    if not isinstance(scale_detail, dict):
        raise Problem("评教量表数据格式无效")
    user_id = (user_id or "").strip()
    user_name = (user_name or "").strip()
    if not user_id or not user_name:
        raise Problem("请先完成登录获取学号身份，或在高级设置中填写 userId 和姓名")

    general_comments = []
    general_score = 0.0
    for idx_gc, gc in enumerate(scale_detail.get("evaluationGeneralCommentVoList") or []):
        details = copy.deepcopy(gc.get("generalCommentDetailVoList") or [])
        chosen_proportion = 0.0
        for opt_i, opt in enumerate(details):
            selected = opt_i == 0
            opt["selected"] = selected
            if selected:
                chosen_proportion = float(opt.get("optionProportion") or 0.0)
        general_score += 100.0 * float(gc.get("proportion") or 0.0) * chosen_proportion
        general_comments.append({
            "generalCommentId": gc.get("generalCommentId"),
            "generalCommentContent": gc.get("generalCommentContent"),
            "proportion": gc.get("proportion"),
            "showOrder": gc.get("showOrder", idx_gc + 1),
            "generalCommentDetailVoList": details,
            "selected": True,
            "resultGeneralCommentDetailVoList": copy.deepcopy(details),
        })

    index_results = []
    index_score = 0.0
    raw_indexes = scale_detail.get("evaluationIndexVoList") or []
    for i, item in enumerate(raw_indexes):
        max_grade = item.get("gradeQuantity") or 10
        score = max(1, max_grade - 3) if (prefer_mid_score and i == len(raw_indexes) - 1) else max_grade
        proportion = float(item.get("proportion") or 0.0)
        index_score += (score / max_grade) * 100.0 * proportion
        entry = copy.deepcopy(item)
        entry["score"] = score
        index_results.append(entry)

    total_score = round(general_score + index_score)
    high_threshold = scale_detail.get("evaluationScore", 98)
    low_threshold = scale_detail.get("lowEvaluationScore", 90)
    min_words = int(scale_detail.get("suggestedWordCount") or 20)
    final_comment = (comment_content or "").strip()
    compact_len = len(re.sub(r"\s+", "", final_comment))
    if (total_score >= high_threshold or total_score < low_threshold) and compact_len < min_words:
        raise Problem(
            f"当前总分 {total_score} 触发评语必填校验（>={high_threshold} 或 <{low_threshold}），"
            f"请填写不少于 {min_words} 字的评语（当前有效字数 {compact_len} 字）。"
        )

    return {
        "evaluationResultGeneralCommentVoList": general_comments,
        "evaluationResultIndexVoList": index_results,
        "commentContent": final_comment,
        "commentDescription": scale_detail.get("commentDescription") or "",
        "submissionType": 1,
        "evaluationSource": 1,
        "totalScore": total_score,
        "userId": user_id,
        "userName": user_name,
        "wordNum": compact_len,
    }


def _validate_token(token: str) -> str:
    value = (token or "").strip()
    if not value or not re.fullmatch(r"[A-Za-z0-9._-]{8,256}", value):
        raise Problem("尚未获取到有效的微信小程序登录态（x-token），请先点击「微信打开即登录」")
    return value


def _validate_id(value: str, label: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", cleaned):
        raise Problem(f"请先完成登录获取有效的 {label}")
    return cleaned


def _make_client(token: str) -> httpx.Client:
    headers = dict(COMMON_HEADERS)
    headers["x-token"] = token
    return httpx.Client(base_url=BASE_URL, headers=headers, timeout=15, trust_env=False, follow_redirects=False)


def _normalize_tasks(raw_tasks: list) -> list[dict]:
    return [
        {
            "id": str(item.get("id", "")),
            "courseCode": str(item.get("courseCode") or ""),
            "courseName": str(item.get("courseName") or ""),
            "teacherName": str(item.get("teacherName") or ""),
            "reminderTime": str(item.get("reminderTime") or ""),
        }
        for item in (raw_tasks or [])
        if isinstance(item, dict) and item.get("id")
    ]


def fetch_pending_tasks(
    token: str,
    user_id: str,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Fetch active evaluation activityId and all pending courses (evaluationStatus=0)."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    owns = client is None
    client = client or _make_client(token)
    try:
        p1 = "/terminalEvaluationApi/api/v1/inprogressevaluation"
        q1 = {"validCode": valid_code_fn(p1, {})}
        r1 = client.get(p1, params=q1, headers=_sign_headers(sign_headers_fn, "GET", p1, q1, None, user_id))
        d1 = decode_response(r1)
        if not r1.is_success or not isinstance(d1, dict):
            if r1.status_code == 401:
                raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」或「从抓包记录载入」")
            msg = d1.get("message") if isinstance(d1, dict) else str(d1)
            raise Problem(f"获取评教活动失败（HTTP {r1.status_code}）：{msg}")
        if not d1.get("inProgress") or not d1.get("activityId"):
            return {"activityId": "", "tasks": [], "source": "live"}

        activity_id = str(d1["activityId"])
        p2 = "/terminalEvaluationApi/api/v1/studentevaluationtask"
        q2_base = {"activityId": activity_id, "studentId": user_id, "evaluationStatus": "0"}
        q2 = {**q2_base, "validCode": valid_code_fn(p2, q2_base)}
        r2 = client.get(p2, params=q2, headers=_sign_headers(sign_headers_fn, "GET", p2, q2, None, user_id))
        d2 = decode_response(r2)
        if not r2.is_success or not isinstance(d2, dict):
            if r2.status_code == 401:
                raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
            msg = d2.get("message") if isinstance(d2, dict) else str(d2)
            raise Problem(f"获取待评教列表失败（HTTP {r2.status_code}）：{msg}")

        return {
            "activityId": activity_id,
            "tasks": _normalize_tasks(d2.get("StudentEvaluationTaskList") or []),
            "source": "live",
        }
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def submit_evaluations(
    token: str,
    user_id: str,
    user_name: str,
    activity_id: str,
    task_ids: list[str],
    comment: str = DEFAULT_COMMENT,
    prefer_mid_score: bool = False,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Fetch each task scale and submit the terminal evaluation payload."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    activity_id = _validate_id(activity_id, "activityId")
    user_name = (user_name or "").strip()
    if not user_name:
        raise Problem("请先完成登录获取学生姓名")
    if not isinstance(task_ids, list) or not task_ids:
        raise Problem("请至少选择一门待评教课程")
    clean_ids = [_validate_id(tid, "taskId") for tid in task_ids]

    owns = client is None
    client = client or _make_client(token)
    results = []
    try:
        p_detail = "/terminalEvaluationApi/api/v1/evaluationscledetail"
        p_submit = "/terminalEvaluationApi/api/v1/studentevaluationtask"
        for tid in clean_ids:
            q_base = {"activityId": activity_id, "taskId": tid}
            vc = valid_code_fn(p_detail, q_base)
            q_detail = {**q_base, "validCode": vc}
            r_detail = client.get(
                p_detail,
                params=q_detail,
                headers=_sign_headers(sign_headers_fn, "GET", p_detail, q_detail, None, user_id),
            )
            scale = decode_response(r_detail)
            if not r_detail.is_success or not isinstance(scale, dict):
                msg = scale.get("message") if isinstance(scale, dict) else str(scale)
                results.append({"taskId": tid, "ok": False, "status": r_detail.status_code, "message": f"拉取量表失败：{msg}"})
                continue

            payload = build_terminal_evaluation_payload(
                scale,
                user_id=user_id,
                user_name=user_name,
                comment_content=comment,
                prefer_mid_score=prefer_mid_score,
            )
            q_submit = {**q_base, "validCode": vc}
            r_sub = client.post(
                p_submit,
                params=q_submit,
                json=payload,
                headers=_sign_headers(sign_headers_fn, "POST", p_submit, q_submit, payload, user_id),
            )
            if r_sub.is_success:
                results.append({
                    "taskId": tid,
                    "ok": True,
                    "status": r_sub.status_code,
                    "totalScore": payload["totalScore"],
                    "message": f"提交成功（{payload['totalScore']} 分）",
                })
            else:
                err = decode_response(r_sub)
                if r_sub.status_code == 412:
                    words = str(err).replace(",", "、")
                    msg = f"意见中涉及敏感词：{words}"
                elif r_sub.status_code == 401:
                    msg = "登录态已过期或无效，请重新获取微信登录态"
                else:
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                results.append({"taskId": tid, "ok": False, "status": r_sub.status_code, "message": f"提交失败：{msg}"})
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()

    succeeded = sum(1 for item in results if item["ok"])
    return {"results": results, "succeeded": succeeded, "failed": len(results) - succeeded}


def _normalize_inclass_items(raw_items: list) -> list[dict]:
    items = []
    for item in (raw_items or []):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        left_time = item.get("leftTime")
        stu_status = item.get("studentEvaluationStatus")
        is_open = (stu_status == 0) and (left_time is None or float(left_time) > 0)
        items.append({
            "id": str(item.get("id", "")),
            "studentEvaluationId": str(item.get("studentEvaluationId") or ""),
            "courseName": str(item.get("courseName") or ""),
            "creatorName": str(item.get("creatorName") or ""),
            "courseDate": str(item.get("courseDate") or ""),
            "segments": str(item.get("segments") or ""),
            "roomName": str(item.get("roomName") or ""),
            "courseTypeId": str(item.get("courseTypeId") or "0"),
            "creationSource": int(item.get("creationSource") or 0),
            "leftTime": left_time,
            "studentEvaluationStatus": stu_status,
            "evaluationStatus": item.get("evaluationStatus"),
            "score": item.get("score"),
            "open": is_open,
        })
    return items


def fetch_user_profile(
    token: str,
    user_id: str,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Fetch userNo and college metadata required for in-class evaluation submission."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    owns = client is None
    client = client or _make_client(token)
    try:
        path = f"/authoritycontrolplatformapi/api/v1/users/{user_id}/userresource"
        query = {"validCode": valid_code_fn(path, {"userId": user_id})}
        resp = client.get(path, params=query, headers=_sign_headers(sign_headers_fn, "GET", path, query, None, user_id))
        data = decode_response(resp)
        if not resp.is_success or not isinstance(data, dict):
            if resp.status_code == 401:
                raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
            raise Problem(f"获取用户信息失败（HTTP {resp.status_code}）")
        return {
            "userId": str(data.get("userId") or user_id),
            "userName": str(data.get("userName") or ""),
            "userNo": str(data.get("userNo") or data.get("userAccountNo") or ""),
            "collegeId": str(data.get("collegeId") or ""),
            "collegeCode": str(data.get("collegeCode") or ""),
            "collegeName": str(data.get("collegeName") or ""),
        }
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def fetch_inclass_evaluations(
    token: str,
    user_id: str,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Fetch in-class evaluation events and separate currently open items."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    owns = client is None
    client = client or _make_client(token)
    try:
        path = f"/teachingApi/v1/student/{user_id}/evaluations"
        query = {"validCode": valid_code_fn(path, {"userId": user_id})}
        resp = client.get(path, params=query, headers=_sign_headers(sign_headers_fn, "GET", path, query, None, user_id))
        data = decode_response(resp)
        if not resp.is_success or not isinstance(data, list):
            if resp.status_code == 401:
                raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
            msg = data.get("message") if isinstance(data, dict) else str(data)
            raise Problem(f"获取随堂评教列表失败（HTTP {resp.status_code}）：{msg}")
        all_items = _normalize_inclass_items(data)
        open_items = [item for item in all_items if item["open"]]
        return {"open": open_items, "total": len(all_items)}
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def _submit_single_inclass_event(
    client: httpx.Client,
    profile: dict,
    event: dict,
    stars: int,
    comment: str,
    select_good_tags: bool,
    valid_code_fn: Callable[[str, dict], str],
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict],
) -> dict:
    user_id = profile["userId"]
    event_id = str(event.get("id") or "")
    student_eval_id = str(event.get("studentEvaluationId") or "")
    course_type_id = str(event.get("courseTypeId") or "0")
    creation_source = int(event.get("creationSource") or 0)
    left_time = event.get("leftTime")
    if left_time is not None and float(left_time) <= 0:
        return {"eventId": event_id, "ok": False, "status": 400, "message": "当前随堂评教活动已结束"}

    p_ind = "/teachingApi/api/v1/evaluationIndicators"
    q_ind = {
        "courseTypeId": course_type_id,
        "usageRange": 1,
        "validCode": valid_code_fn(p_ind, {"courseTypeId": course_type_id}),
    }
    r_ind = client.get(p_ind, params=q_ind, headers=_sign_headers(sign_headers_fn, "GET", p_ind, q_ind, None, user_id))
    ind_data = decode_response(r_ind)
    if not r_ind.is_success or not isinstance(ind_data, dict):
        msg = ind_data.get("message") if isinstance(ind_data, dict) else str(ind_data)
        return {"eventId": event_id, "ok": False, "status": r_ind.status_code, "message": f"获取评教指标失败：{msg}"}

    classify = ind_data.get("IndicatorsDetailClassIfyList") or []
    detail_list = classify[0].get("evaluationIndicatorsDetailList") if classify and isinstance(classify[0], dict) else []
    if not detail_list:
        return {"eventId": event_id, "ok": False, "status": 400, "message": "随堂评教指标为空"}

    star_val = max(1, min(5, int(stars)))
    index_list = [
        {"indexId": item.get("id"), "starCount": star_val, "weight": item.get("weight")}
        for item in detail_list
        if isinstance(item, dict) and item.get("id") is not None
    ]
    tag_list = []
    if select_good_tags:
        for tag in (ind_data.get("evaluationTagList") or []):
            if isinstance(tag, dict) and tag.get("evaluationTagType") == 0:
                tag_list.append({
                    "tagId": tag.get("id"),
                    "tagContent": tag.get("evaluationTagName"),
                    "tagType": tag.get("evaluationTagType"),
                })
                if len(tag_list) >= 2:
                    break

    eval_indicator_id = ind_data.get("evaluationIndicatorsId")
    id_param = student_eval_id if creation_source == 0 else ""

    p_score = f"/teachingApi/v1/evaluation/{event_id}/student/score"
    vc = valid_code_fn(p_score, {"studentEvaluationId": student_eval_id})
    q_score = {"validCode": vc, "id": id_param}
    score_body = {
        "userId": user_id,
        "evaluationIndicatorId": eval_indicator_id,
        "studentEvaluationId": student_eval_id,
        "indexList": index_list,
    }
    r_score = client.post(
        p_score,
        params=q_score,
        json=score_body,
        headers=_sign_headers(sign_headers_fn, "POST", p_score, q_score, score_body, user_id),
    )
    score_res = decode_response(r_score)
    computed_score = score_res.get("score") if isinstance(score_res, dict) else None

    p_sub = f"/teachingApi/v1/evaluation/{event_id}/student"
    q_sub = {"validCode": vc, "creationSource": creation_source, "id": id_param}
    sub_body = {
        "userNo": profile.get("userNo") or "",
        "userId": user_id,
        "userName": profile.get("userName") or "",
        "studentCollegeId": profile.get("collegeId") or "",
        "studentCollegeCode": profile.get("collegeCode") or "",
        "studentCollegeName": profile.get("collegeName") or "",
        "evaluationIndicatorId": eval_indicator_id,
        "indexList": index_list,
        "comment": (comment or "").strip(),
        "tagList": tag_list,
        "evaluationType": 1,
    }
    r_sub = client.post(
        p_sub,
        params=q_sub,
        json=sub_body,
        headers=_sign_headers(sign_headers_fn, "POST", p_sub, q_sub, sub_body, user_id),
    )
    if r_sub.is_success:
        score_text = f"（{float(computed_score):.1f} 分）" if computed_score is not None else f"（{star_val} 星）"
        return {"eventId": event_id, "ok": True, "status": r_sub.status_code, "message": f"随堂评教成功{score_text}"}

    err = decode_response(r_sub)
    if r_sub.status_code == 401:
        msg = "登录态已过期或无效，请重新获取微信登录态"
    else:
        msg = err.get("message") if isinstance(err, dict) else str(err)
    return {"eventId": event_id, "ok": False, "status": r_sub.status_code, "message": f"提交失败：{msg}"}


def submit_inclass_evaluations(
    token: str,
    user_profile: dict,
    events: list[dict],
    stars: int = 5,
    comment: str = "",
    select_good_tags: bool = True,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Submit selected open in-class evaluation events."""
    token = _validate_token(token)
    user_id = _validate_id(str(user_profile.get("userId") or ""), "userId")
    if not isinstance(events, list) or not events:
        raise Problem("请至少选择一条进行中的随堂评教")

    owns = client is None
    client = client or _make_client(token)
    results = []
    try:
        profile = dict(user_profile)
        if not profile.get("userNo"):
            profile.update(fetch_user_profile(token, user_id, client=client, valid_code_fn=valid_code_fn, sign_headers_fn=sign_headers_fn))

        for item in events:
            event_id = _validate_id(str(item.get("id") or ""), "eventId")
            stu_eval_id = str(item.get("studentEvaluationId") or "")
            creation_source = int(item.get("creationSource") or 0)
            event_obj = dict(item)
            if creation_source == 0:
                p_det = f"/teachingApi/v1/student/{user_id}/evaluations/{event_id}"
                q_det = {"validCode": valid_code_fn(p_det, {"eventId": event_id})}
                r_det = client.get(p_det, params=q_det, headers=_sign_headers(sign_headers_fn, "GET", p_det, q_det, None, user_id))
                det = decode_response(r_det)
                if r_det.is_success and isinstance(det, dict):
                    event_obj.update(det)
                    event_obj.setdefault("studentEvaluationId", stu_eval_id)
            results.append(_submit_single_inclass_event(
                client, profile, event_obj, stars, comment, select_good_tags, valid_code_fn, sign_headers_fn
            ))
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()

    succeeded = sum(1 for r in results if r["ok"])
    return {"results": results, "succeeded": succeeded, "failed": len(results) - succeeded}


def submit_inclass_by_dynamic_code(
    token: str,
    user_profile: dict,
    dynamic_code: str,
    stars: int = 5,
    comment: str = "",
    select_good_tags: bool = True,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Join an in-class evaluation by teacher dynamic code and submit automatically."""
    token = _validate_token(token)
    user_id = _validate_id(str(user_profile.get("userId") or ""), "userId")
    code = (dynamic_code or "").strip()
    if not code or not re.fullmatch(r"[A-Za-z0-9_-]{2,32}", code):
        raise Problem("请输入有效的课堂随堂评教动态码")

    owns = client is None
    client = client or _make_client(token)
    try:
        p_code = "/teachingApi/v1/evaluation/evaluationdynamiccode"
        q_code = {
            "validCode": valid_code_fn(p_code, {}),
            "evaluationDynamicCode": code,
            "studentId": user_id,
        }
        r_code = client.get(p_code, params=q_code, headers=_sign_headers(sign_headers_fn, "GET", p_code, q_code, None, user_id))
        ev = decode_response(r_code)
        if r_code.status_code == 404:
            raise Problem("随堂评教动态码错误或已失效")
        if r_code.status_code == 409:
            raise Problem("您已评价过该次随堂评教")
        if r_code.status_code == 401:
            raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
        if not r_code.is_success or not isinstance(ev, dict) or not ev.get("id"):
            msg = ev.get("message") if isinstance(ev, dict) else str(ev)
            raise Problem(f"查询动态码评教失败（HTTP {r_code.status_code}）：{msg}")

        profile = dict(user_profile)
        if not profile.get("userNo"):
            profile.update(fetch_user_profile(token, user_id, client=client, valid_code_fn=valid_code_fn, sign_headers_fn=sign_headers_fn))

        ev_obj = dict(ev)
        ev_obj.setdefault("studentEvaluationId", "")
        result = _submit_single_inclass_event(
            client, profile, ev_obj, stars, comment, select_good_tags, valid_code_fn, sign_headers_fn
        )
        return {
            "courseName": str(ev_obj.get("courseName") or ""),
            "creatorName": str(ev_obj.get("creatorName") or ""),
            **result,
        }
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def _build_wx_mp4_url(outer_ip: str, store_path: str) -> Optional[str]:
    base = (outer_ip or "").strip().rstrip("/")
    rel = (store_path or "").strip().lstrip("/")
    if not base or not rel:
        return None
    url = f"{base}/{rel}"
    try:
        _parse_vod(url)
    except Problem:
        return None
    return url


def fetch_wx_terms_and_courses(
    token: str,
    user_id: str,
    open_id: str = "",
    school_year: str = "",
    term: str = "",
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Fetch available semesters and the authenticated student's enrolled recorded courses."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    clean_open_id = (open_id or "").strip()
    owns = client is None
    client = client or _make_client(token)
    try:
        p_now = "/courseApi/v1/terms/nowterm"
        q_now = {"validCode": valid_code_fn(p_now, {})}
        r_now = client.get(p_now, params=q_now, headers=_sign_headers(sign_headers_fn, "GET", p_now, q_now, None, user_id))
        d_now = decode_response(r_now)
        if r_now.status_code == 401:
            raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")

        p_rec = "/courseApi/v1/term/recent"
        q_rec = {"futureTermNum": 0, "previousTermNum": 7, "validCode": valid_code_fn(p_rec, {})}
        r_rec = client.get(p_rec, params=q_rec, headers=_sign_headers(sign_headers_fn, "GET", p_rec, q_rec, None, user_id))
        d_rec = decode_response(r_rec)
        if r_rec.status_code == 401:
            raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")

        now_obj = d_now if (r_now.is_success and isinstance(d_now, dict)) else {}
        terms: list[dict] = []
        seen_terms: set[tuple[str, str]] = set()
        raw_terms = ([now_obj] if now_obj.get("schoolYear") else []) + (d_rec if isinstance(d_rec, list) else [])
        for t in raw_terms:
            if not isinstance(t, dict) or not t.get("schoolYear"):
                continue
            sy = str(t.get("schoolYear") or "")
            tm = str(t.get("term") or "")
            if not sy or not tm or (sy, tm) in seen_terms:
                continue
            seen_terms.add((sy, tm))
            terms.append({
                "schoolYear": sy,
                "term": tm,
                "label": str(t.get("schoolYearTermNickName") or t.get("termText") or f"{sy} 第{tm}学期"),
                "isCurrent": bool(now_obj and sy == str(now_obj.get("schoolYear") or "") and tm == str(now_obj.get("term") or "")),
            })

        sel_year = (school_year or "").strip() or (str(now_obj.get("schoolYear") or "") if now_obj else (terms[0]["schoolYear"] if terms else ""))
        sel_term = (term or "").strip() or (str(now_obj.get("term") or "") if now_obj else (terms[0]["term"] if terms else ""))
        if not sel_year or not sel_term:
            raise Problem("未能获取到当前学期信息")

        p_cls = "/teachingApi/v1/videoinfo/student/recordclasses"
        q_cls = {
            "studentId": user_id,
            "schoolYear": sel_year,
            "term": sel_term,
            "validCode": valid_code_fn(p_cls, {}),
        }
        if clean_open_id:
            q_cls["openId"] = clean_open_id
        r_cls = client.get(p_cls, params=q_cls, headers=_sign_headers(sign_headers_fn, "GET", p_cls, q_cls, None, user_id))
        d_cls = decode_response(r_cls)
        if r_cls.status_code == 401:
            raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
        if not r_cls.is_success or not isinstance(d_cls, list):
            msg = d_cls.get("message") if isinstance(d_cls, dict) else str(d_cls)
            raise Problem(f"获取课程列表失败（HTTP {r_cls.status_code}）：{msg}")

        courses = []
        for c in d_cls:
            if not isinstance(c, dict) or not c.get("classId"):
                continue
            weeks = [str(w).strip() for w in (c.get("weeks") or []) if str(w).strip()]
            courses.append({
                "classId": str(c.get("classId") or ""),
                "courseId": str(c.get("courseId") or ""),
                "courseName": str(c.get("courseName") or ""),
                "teacherNames": str(c.get("teacherNames") or ""),
                "className": str(c.get("classNickName") or c.get("className") or ""),
                "weeks": weeks,
                "maxUpdateDate": str(c.get("maxUpdateDate") or ""),
                "schoolYear": sel_year,
                "term": sel_term,
            })
        courses.sort(key=lambda item: (item["maxUpdateDate"], item["courseName"]), reverse=True)
        return {
            "terms": terms,
            "selectedYear": sel_year,
            "selectedTerm": sel_term,
            "courses": courses,
        }
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def fetch_wx_course_videos(
    token: str,
    user_id: str,
    class_id: str,
    school_year: str,
    term: str,
    weeks: Optional[list[str]] = None,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> list[dict]:
    """Fetch all recorded lecture video entries for a student's class across specified weeks."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    cid = _validate_id(class_id, "classId")
    sy = (school_year or "").strip()
    tm = (term or "").strip()
    if not sy or not tm:
        raise Problem("缺少学年或学期参数")

    week_list = [str(w).strip() for w in (weeks or []) if str(w).strip()]
    if not week_list:
        week_list = [str(w) for w in range(1, 21)]
    week_list = week_list[:30]

    owns = client is None
    client = client or _make_client(token)
    path = "/teachingApi/v1/videoinfos"

    def _fetch_week(wk: str) -> list[dict]:
        query = {
            "openStatus": 1,
            "groupIds": cid,
            "week": wk,
            "schoolYear": sy,
            "term": tm,
            "validCode": valid_code_fn(path, {}),
        }
        resp = client.get(path, params=query, headers=_sign_headers(sign_headers_fn, "GET", path, query, None, user_id))
        data = decode_response(resp)
        if resp.status_code == 401:
            raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
        if not resp.is_success or not isinstance(data, list):
            msg = data.get("message") if isinstance(data, dict) else str(data)
            raise Problem(f"获取第 {wk} 周回放失败（HTTP {resp.status_code}）：{msg}")
        return data

    try:
        raw_rows: list[dict] = []
        if owns and len(week_list) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(week_list))) as pool:
                for rows in pool.map(_fetch_week, week_list):
                    raw_rows.extend(rows)
        else:
            for wk in week_list:
                raw_rows.extend(_fetch_week(wk))

        seen_ids: set[str] = set()
        videos: list[dict] = []
        for v in raw_rows:
            if not isinstance(v, dict) or not v.get("id"):
                continue
            vid = str(v["id"])
            if vid in seen_ids:
                continue
            seen_ids.add(vid)
            videos.append({
                "id": vid,
                "videoInfoName": str(v.get("videoInfoName") or ""),
                "courseName": str(v.get("courseName") or ""),
                "teacherNames": str(v.get("teacherNames") or ""),
                "week": str(v.get("week") or ""),
                "weekDay": str(v.get("weekDay") or ""),
                "classroomName": str(v.get("classroomName") or ""),
                "startTime": str(v.get("startTime") or ""),
                "endTime": str(v.get("endTime") or ""),
                "segments": [str(s) for s in (v.get("courseTableDetailSegmentList") or [])],
                "schoolYear": str(v.get("schoolYear") or sy),
                "term": str(v.get("term") or tm),
            })
        videos.sort(key=lambda item: (item["startTime"], item["id"]), reverse=True)
        return videos
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def fetch_wx_video_detail(
    token: str,
    user_id: str,
    video_id: str,
    client: Optional[httpx.Client] = None,
    valid_code_fn: Callable[[str, dict], str] = default_valid_code,
    sign_headers_fn: Callable[[str, str, dict, Optional[dict]], dict] = default_sign_headers,
) -> dict:
    """Fetch camera MP4 tracks for a specific replay lesson and validate all VOD URLs."""
    token = _validate_token(token)
    user_id = _validate_id(user_id, "userId")
    vid = _validate_id(video_id, "videoId")
    owns = client is None
    client = client or _make_client(token)
    try:
        path = f"/teachingApi/v1/videoinfo/{vid}"
        query = {"validCode": valid_code_fn(path, {"id": vid})}
        resp = client.get(path, params=query, headers=_sign_headers(sign_headers_fn, "GET", path, query, None, user_id))
        data = decode_response(resp)
        if resp.status_code == 401:
            raise Problem("微信登录态已过期或无效，请重新点击「微信打开即登录」")
        if not resp.is_success or not isinstance(data, dict) or not data.get("id"):
            msg = data.get("message") if isinstance(data, dict) else str(data)
            raise Problem(f"获取回放视频详情失败（HTTP {resp.status_code}）：{msg}")

        tracks: list[dict] = []
        seen_urls: set[str] = set()
        role_groups = (
            ("teacher", "教师画面", data.get("teacherViewFiles") or []),
            ("vga", "课件 / PPT", data.get("vgaViewFiles") or []),
            ("student", "学生画面", data.get("studentViewFiles") or []),
        )
        for role, role_label, files in role_groups:
            if not isinstance(files, list):
                continue
            for item in files:
                if not isinstance(item, dict):
                    continue
                outer_ip = str(item.get("outerIp") or data.get("outerIp") or "")
                store_path = str(item.get("videoStorePath") or "")
                mp4_url = _build_wx_mp4_url(outer_ip, store_path)
                if not mp4_url or mp4_url in seen_urls:
                    continue
                seen_urls.add(mp4_url)
                voice_val = item.get("voiceStaus")
                has_audio = (int(voice_val) != 0) if voice_val is not None else (role != "vga")
                tracks.append({
                    "role": role,
                    "roleLabel": role_label,
                    "deviceName": str(item.get("recordDeviceName") or role_label),
                    "url": mp4_url,
                    "duration": float(item.get("fileLength") or 0),
                    "fileSize": int(item.get("videoFileSize") or 0),
                    "hasAudio": has_audio,
                    "primary": role == "teacher",
                    "key": hashlib.sha256(mp4_url.encode()).hexdigest()[:24],
                })

        if not tracks:
            raise Problem("该节次暂无可用的已验证学校 VOD 回放视频地址")

        return {
            "id": str(data.get("id") or vid),
            "videoInfoName": str(data.get("videoInfoName") or ""),
            "courseName": str(data.get("courseName") or ""),
            "teacherNames": str(data.get("teacherNames") or ""),
            "week": str(data.get("week") or ""),
            "classroomName": str(data.get("classroomName") or ""),
            "startTime": str(data.get("startTime") or ""),
            "endTime": str(data.get("endTime") or ""),
            "tracks": tracks,
        }
    except httpx.HTTPError:
        raise Problem("连接教务小程序接口失败或超时，请检查网络") from None
    finally:
        if owns:
            client.close()


def pick_wx_tracks(tracks: list[dict], camera_mode: str = "auto") -> tuple[str, str]:
    """Select audio track key and slide track key for offline pipeline execution."""
    if not tracks:
        return "auto", "auto"
    by_role = lambda role: next((t for t in tracks if t.get("role") == role), None)
    with_audio = next((t for t in tracks if t.get("hasAudio")), None)
    audio_first = by_role("teacher") or with_audio or tracks[0]

    mode = (camera_mode or "auto").strip().lower()
    if mode == "teacher":
        chosen_audio = by_role("teacher") or audio_first
        chosen_slide = by_role("teacher") or chosen_audio
    elif mode == "vga":
        chosen_audio = audio_first
        chosen_slide = by_role("vga") or chosen_audio
    elif mode == "student":
        stu = by_role("student")
        chosen_audio = (stu if (stu and stu.get("hasAudio")) else None) or audio_first
        chosen_slide = stu or by_role("vga") or chosen_audio
    else:
        # auto: clean teacher audio + sharp VGA/PPT slides when available
        chosen_audio = audio_first
        chosen_slide = by_role("vga") or chosen_audio
    return str(chosen_audio["key"]), str(chosen_slide["key"])


def default_capture_path() -> Path:
    return Path.home() / "Desktop" / "wx-capture" / "api_dump.jsonl"


def parse_capture_file(path: Path) -> dict[str, Any]:
    """Extract token, openId, user metadata, activityId, and pending tasks from api_dump.jsonl."""
    token = ""
    open_id = ""
    activity_id = ""
    user_id = ""
    user_name = ""
    user_no = ""
    college_id = ""
    college_code = ""
    college_name = ""
    tasks: list[dict] = []
    scales: set[str] = set()

    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            rec = json.loads(line)
            url = rec.get("url", "")
            req_token = (rec.get("request_headers") or {}).get("x-token", "").strip()
            if req_token and rec.get("status") == 200 and "jwwx.cpu.edu.cn" in url:
                token = req_token
            if ("/wechatsessions/" in url or "/jscode2session" in url) and rec.get("status") == 200 and isinstance(rec.get("response_body"), dict):
                rb = rec["response_body"]
                open_id = rb.get("openId") or rb.get("appletsOpenId") or open_id
                user_id = rb.get("userId") or user_id
                user_name = rb.get("userRealName") or user_name
                user_no = rb.get("userNo") or user_no
            elif "/inprogressevaluation" in url and rec.get("status") == 200 and isinstance(rec.get("response_body"), dict):
                activity_id = rec["response_body"].get("activityId") or activity_id
            elif "/userresource" in url and rec.get("status") == 200 and isinstance(rec.get("response_body"), dict):
                rb = rec["response_body"]
                user_id = rb.get("userId") or user_id
                user_name = rb.get("userName") or user_name
                user_no = rb.get("userNo") or rb.get("userAccountNo") or user_no
                college_id = rb.get("collegeId") or college_id
                college_code = rb.get("collegeCode") or college_code
                college_name = rb.get("collegeName") or college_name
            elif ("/studentevaluationtask" in url and rec.get("method") == "GET"
                  and "evaluationStatus=0" in url and rec.get("status") == 200
                  and isinstance(rec.get("response_body"), dict)):
                tasks = _normalize_tasks(rec["response_body"].get("StudentEvaluationTaskList") or [])
            elif "/evaluationscledetail" in url and rec.get("status") == 200 and "?" in url:
                query = url.split("?", 1)[1]
                kv = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                tid = kv.get("taskId", "")
                if tid:
                    scales.add(tid)

    for item in tasks:
        item["hasScale"] = item["id"] in scales

    return {
        "token": token,
        "openId": open_id,
        "activityId": activity_id,
        "userId": user_id,
        "userName": user_name,
        "userNo": user_no,
        "collegeId": college_id,
        "collegeCode": college_code,
        "collegeName": college_name,
        "tasks": tasks,
        "source": "capture",
    }


class EvaluationSessionManager:
    """Manages captured WeChat session state and optional local mitmdump login capture."""

    def __init__(self, work_dir: Path):
        self.work_dir = work_dir
        self.lock = threading.Lock()
        self.token = ""
        self.open_id = ""
        self.user_id = ""
        self.user_name = ""
        self.user_no = ""
        self.college_id = ""
        self.college_code = ""
        self.college_name = ""
        self.activity_id = ""
        self.tasks: list[dict] = []
        self.capture_has_session = False
        self.inclass_open: list[dict] = []
        self.inclass_total = 0
        self.source = ""
        self.proc: Optional[subprocess.Popen] = None
        self.capture_out: Optional[Path] = None
        self.capture_error = ""
        self.capture_message = ""
        self.started_at = 0.0
        self.auto_stop: Optional[threading.Event] = None
        self.auto_thread: Optional[threading.Thread] = None
        self.auto_interval_sec = 60
        self.auto_stars = 5
        self.auto_comment = ""
        self.auto_good_tags = True
        self.auto_last_check = ""
        self.auto_status = ""
        self.auto_done_count = 0
        self.auto_logs: list[str] = []
        self.auto_handled_ids: set[str] = set()

    def public_state(self) -> dict:
        with self.lock:
            self._poll_capture_unlocked()
            return self._public_unlocked()

    def load_from_capture_file(self, dump_path: Optional[Path] = None) -> dict:
        path = dump_path or default_capture_path()
        if not path.is_file():
            raise Problem("未找到本地抓包文件（Desktop/wx-capture/api_dump.jsonl），请点击「微信打开即登录」")
        try:
            parsed = parse_capture_file(path)
        except (OSError, ValueError, TypeError):
            raise Problem("读取本地抓包文件失败，请确认 api_dump.jsonl 格式完整") from None
        with self.lock:
            if parsed["token"]:
                self.token = parsed["token"]
            if parsed.get("openId"):
                self.open_id = parsed["openId"]
            if parsed["userId"]:
                self.user_id = parsed["userId"]
            if parsed["userName"]:
                self.user_name = parsed["userName"]
            if parsed.get("userNo"):
                self.user_no = parsed["userNo"]
            if parsed.get("collegeId"):
                self.college_id = parsed["collegeId"]
            if parsed.get("collegeCode"):
                self.college_code = parsed["collegeCode"]
            if parsed.get("collegeName"):
                self.college_name = parsed["collegeName"]
            if parsed["activityId"]:
                self.activity_id = parsed["activityId"]
            self.tasks = parsed["tasks"]
            self.source = "capture"
        return self.public_state()

    def start_wechat_capture(self) -> dict:
        if sys.platform != "win32":
            raise Problem("微信客户端自动捕获仅支持 Windows")
        exe = find_mitmdump()
        if not exe:
            raise Problem("本机未检测到 mitmdump，请先安装 mitmproxy 或使用「从抓包记录载入」")

        with self.lock:
            if self.proc is not None and self.proc.poll() is None:
                return self._public_unlocked()
            self.work_dir.mkdir(parents=True, exist_ok=True)
            addon = self.work_dir / "wx_eval_addon.py"
            out_file = self.work_dir / "wx_eval_session.jsonl"
            out_file.write_text("", encoding="utf-8")
            addon.write_text(_CAPTURE_ADDON_CODE.replace("__OUT__", str(out_file)), encoding="utf-8")

            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.proc = subprocess.Popen(
                [exe, "--mode", "local:WeChatAppEx.exe", "-q", "-s", str(addon)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
            self.capture_out = out_file
            self.capture_error = ""
            self.capture_has_session = False
            self.capture_message = "正在等待微信登录……请在 PC 微信中点开学校小程序"
            self.started_at = time.monotonic()

        time.sleep(0.6)
        with self.lock:
            if self.proc is not None and self.proc.poll() is not None:
                err = ""
                try:
                    _, stderr = self.proc.communicate(timeout=1)
                    err = (stderr or "").strip()
                except Exception:
                    pass
                self.proc = None
                if "admin" in err.lower() or "privilege" in err.lower() or "access is denied" in err.lower() or "5" in err:
                    raise Problem("自动监听 PC 微信需要管理员权限，请右键「以管理员身份运行」启动拾课后重试")
                raise Problem(f"启动微信监听失败：{err[:160] or '请确认已安装 mitmproxy 证书并关闭占用端口程序'}")
            return self._public_unlocked()

    def stop_wechat_capture(self) -> dict:
        with self.lock:
            self._stop_proc_unlocked()
            if not self.capture_message.startswith("已登录"):
                self.capture_message = "已取消等待微信登录"
            return self._public_unlocked()

    def _public_unlocked(self) -> dict:
        return {
            "loggedIn": bool(self.token and self.user_id),
            "hasToken": bool(self.token),
            "tokenMasked": mask_token(self.token),
            "userId": self.user_id,
            "openId": self.open_id,
            "userName": self.user_name,
            "activityId": self.activity_id,
            "tasks": list(self.tasks),
            "inclassOpen": list(self.inclass_open),
            "inclassTotal": self.inclass_total,
            "source": self.source,
            "captureRunning": self.proc is not None and self.proc.poll() is None,
            "captureMessage": self.capture_message,
            "captureError": self.capture_error,
            "mitmdumpAvailable": bool(find_mitmdump()),
            "signerReady": True,
            "autoInclassRunning": self.auto_thread is not None and self.auto_thread.is_alive(),
            "autoInclassInterval": self.auto_interval_sec,
            "autoInclassLastCheck": self.auto_last_check,
            "autoInclassStatus": self.auto_status,
            "autoInclassDoneCount": self.auto_done_count,
            "autoInclassLogs": list(self.auto_logs),
        }

    def _stop_proc_unlocked(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None

    def _poll_capture_unlocked(self) -> None:
        if self.capture_out and self.capture_out.is_file():
            try:
                for line in self.capture_out.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    if item.get("token"):
                        self.token = item["token"]
                    if item.get("openId"):
                        self.open_id = item["openId"]
                    if item.get("userId"):
                        self.user_id = item["userId"]
                    if item.get("userName"):
                        self.user_name = item["userName"]
                    if item.get("userNo"):
                        self.user_no = item["userNo"]
                    if item.get("collegeId"):
                        self.college_id = item["collegeId"]
                    if item.get("collegeCode"):
                        self.college_code = item["collegeCode"]
                    if item.get("collegeName"):
                        self.college_name = item["collegeName"]
                    if item.get("activityId"):
                        self.activity_id = item["activityId"]
                    if item.get("hasSession"):
                        self.capture_has_session = True
                    if "tasks" in item:
                        self.tasks = _normalize_tasks(item["tasks"])
                        self.source = "wechat_capture"
            except (OSError, ValueError, TypeError):
                pass

        if self.proc is not None:
            if self.token and self.user_id and (self.tasks or (self.open_id and self.capture_has_session)):
                self._stop_proc_unlocked()
                if not self.source:
                    self.source = "wechat_capture"
                suffix = f"，共 {len(self.tasks)} 门待评教课程" if self.tasks else "（微信登录态已就绪）"
                self.capture_message = f"已登录：{self.user_name or self.user_id}{suffix}"
            elif self.proc.poll() is not None:
                err = ""
                try:
                    _, stderr = self.proc.communicate(timeout=1)
                    err = (stderr or "").strip()
                except Exception:
                    pass
                self.proc = None
                if not (self.token and self.tasks):
                    self.capture_error = err[:180] or "监听进程已提前退出（若提示权限不足，请以管理员身份运行拾课）"
                    self.capture_message = ""

    def resolve_credentials(self, token_override: str, user_id_override: str, user_name_override: str) -> tuple[str, str, str]:
        with self.lock:
            self._poll_capture_unlocked()
            token = (token_override or "").strip() or self.token
            uid = (user_id_override or "").strip() or self.user_id
            uname = (user_name_override or "").strip() or self.user_name
        return token, uid, uname

    def resolve_profile(self) -> tuple[str, dict]:
        with self.lock:
            self._poll_capture_unlocked()
            profile = {
                "userId": self.user_id,
                "openId": self.open_id,
                "userName": self.user_name,
                "userNo": self.user_no,
                "collegeId": self.college_id,
                "collegeCode": self.college_code,
                "collegeName": self.college_name,
            }
            return self.token, profile

    def _append_auto_log_unlocked(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.auto_logs.insert(0, f"[{stamp}] {line}")
        del self.auto_logs[20:]

    def run_inclass_auto_once(
        self,
        fetch_fn: Callable = fetch_inclass_evaluations,
        submit_fn: Callable = submit_inclass_evaluations,
    ) -> bool:
        """Run one poll-and-submit cycle; returns False if token expired and watcher should stop."""
        token, profile = self.resolve_profile()
        user_id = profile.get("userId", "")
        try:
            listed = fetch_fn(token, user_id)
        except Problem as exc:
            msg = str(exc)
            with self.lock:
                self.auto_last_check = time.strftime("%H:%M:%S")
                if "已过期" in msg or "无效" in msg or "未获取到" in msg:
                    self.auto_status = "登录态已过期，已自动停止定时监控，请重新登录"
                    self._append_auto_log_unlocked(self.auto_status)
                    return False
                self.auto_status = f"检查失败：{msg}"
                self._append_auto_log_unlocked(self.auto_status)
                return True

        open_items = listed.get("open") or []
        with self.lock:
            self.inclass_open = open_items
            self.inclass_total = int(listed.get("total") or 0)
            self.auto_last_check = time.strftime("%H:%M:%S")
            pending = [ev for ev in open_items if ev.get("id") and ev["id"] not in self.auto_handled_ids]
            for ev in pending:
                self.auto_handled_ids.add(ev["id"])
            stars = self.auto_stars
            comment = self.auto_comment
            good_tags = self.auto_good_tags
            interval = self.auto_interval_sec

        if not pending:
            with self.lock:
                self.auto_status = f"监控中（每 {interval} 秒检查，上次 {self.auto_last_check}，暂无新随堂评教）"
            return True

        try:
            res = submit_fn(
                token,
                profile,
                pending,
                stars=stars,
                comment=comment,
                select_good_tags=good_tags,
            )
            results = res.get("results") or []
            by_id = {ev["id"]: ev for ev in pending}
            with self.lock:
                for item in results:
                    ev = by_id.get(item.get("eventId"), {})
                    title = " · ".join(p for p in (ev.get("courseName"), ev.get("creatorName")) if p) or str(item.get("eventId"))
                    if item.get("ok"):
                        self.auto_done_count += 1
                        self._append_auto_log_unlocked(f"✓ {title}：{item.get('message')}")
                    else:
                        self._append_auto_log_unlocked(f"✕ {title}：{item.get('message')}")
                self.auto_status = f"监控中（每 {interval} 秒检查，累计自动完成 {self.auto_done_count} 条）"
                # Refresh open list locally by filtering out succeeded events
                ok_ids = {item.get("eventId") for item in results if item.get("ok")}
                self.inclass_open = [ev for ev in self.inclass_open if ev.get("id") not in ok_ids]
        except Problem as exc:
            msg = str(exc)
            with self.lock:
                if "已过期" in msg or "无效" in msg:
                    self.auto_status = "登录态已过期，已自动停止定时监控，请重新登录"
                    self._append_auto_log_unlocked(self.auto_status)
                    return False
                self.auto_status = f"自动提交失败：{msg}"
                self._append_auto_log_unlocked(self.auto_status)
        return True

    def start_inclass_auto(
        self,
        interval_sec: int = 60,
        stars: int = 5,
        comment: str = "",
        select_good_tags: bool = True,
        *,
        fetch_fn: Callable = fetch_inclass_evaluations,
        submit_fn: Callable = submit_inclass_evaluations,
    ) -> dict:
        token, profile = self.resolve_profile()
        _validate_token(token)
        _validate_id(profile.get("userId", ""), "userId")

        clamped_interval = max(15, min(3600, int(interval_sec or 60)))
        clamped_stars = max(1, min(5, int(stars or 5)))

        self.stop_inclass_auto()
        stop_event = threading.Event()
        with self.lock:
            self.auto_stop = stop_event
            self.auto_interval_sec = clamped_interval
            self.auto_stars = clamped_stars
            self.auto_comment = (comment or "").strip()
            self.auto_good_tags = bool(select_good_tags)
            self.auto_handled_ids.clear()
            self.auto_status = f"已开启随堂定时监控（每 {clamped_interval} 秒检查一次）"
            self._append_auto_log_unlocked(f"开启定时监控（间隔 {clamped_interval} 秒，默认 {clamped_stars} 星）")

        def worker() -> None:
            while not stop_event.is_set():
                keep_running = self.run_inclass_auto_once(fetch_fn=fetch_fn, submit_fn=submit_fn)
                if not keep_running:
                    stop_event.set()
                    break
                if stop_event.wait(clamped_interval):
                    break

        t = threading.Thread(target=worker, name="inclass-eval-watcher", daemon=True)
        with self.lock:
            self.auto_thread = t
        t.start()
        return self.public_state()

    def stop_inclass_auto(self) -> dict:
        with self.lock:
            ev = self.auto_stop
            t = self.auto_thread
            self.auto_stop = None
            self.auto_thread = None
            if ev is not None:
                ev.set()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        with self.lock:
            if ev is not None and not self.auto_status.startswith("登录态已过期"):
                self.auto_status = "已停止随堂定时监控"
                self._append_auto_log_unlocked("已停止定时监控")
            return self._public_unlocked()

    def close(self) -> None:
        self.stop_inclass_auto()
        with self.lock:
            self._stop_proc_unlocked()
