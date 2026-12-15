"""Structured local logging with conservative sensitive-data redaction."""

from __future__ import annotations

import copy
import json
import logging
import re
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from pathlib import Path
from typing import Any, Mapping

REDACTED = "<redacted>"
SENSITIVE_KEYS = {"api_key_entries", "api_key", "api_key_encrypted", "encrypted_api_key", "apikey", "authorization", "cookie", "cookies", "set_cookie", "password", "passwd", "secret", "signed_url", "signature", "sso_ticket", "ticket", "token", "access_token", "refresh_token", "student_account", "student_id", "account", "credential", "credentials", "browser_debug_id", "browser_debugging_id", "debugger_address", "debugging_endpoint", "remote_debugging_id", "remote_debugging_endpoint"}
PRIVATE_CONTENT_KEYS = {"audio", "audio_data", "base64", "browser_data", "browser_profile", "browser_profiles", "classroom_content", "content", "image", "images", "jpegbase64", "lecture_content", "lesson_content", "messages", "model_request", "ppt", "pptx", "presentation", "prompt", "raw_text", "recording", "recordings", "request_body", "response_body", "slides", "student", "students", "student_info", "student_name", "student_profile", "transcript", "transcription", "逐字稿", "课堂图片"}
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)[^\s,;]+")
_AUTH_RE = re.compile(r"(?i)(\b(?:authorization|cookie|set-cookie)\s*[:=]\s*)[^\r\n]+")
_URL_SECRET_RE = re.compile(r"(?i)([?&](?:api[_-]?key|access[_-]?token|auth|key|sig(?:nature)?|ticket|token|x-(?:amz|goog)-[^=]+)=)[^&#\s]+")
_KEY_VALUE_RE = re.compile(r"(?i)(\b[\w.-]*?(?:api[_ -]?key(?:[_ -]?encrypted)?|password|passwd|secret|sso[_ -]?ticket|student[_ -]?(?:id|account)|account|cookie|set-cookie|authorization|access[_ -]?token|debugger[_ -]?address|browser[_ -]?debug(?:ging)?[_ -]?(?:id|connection|endpoint)|remote[_ -]?debugging[_ -]?(?:id|endpoint))\b\s*[:=]\s*)[^\s,;]+")
_PRIVATE_BODY_RE = re.compile(r"(?i)(?:[\"'](?:audio(?:_data)?|browser_data|browser_profiles?|classroom_content|content|image(?:s)?|jpegbase64|lecture_content|lesson_content|messages|model_request|pptx?|presentation|prompt|raw_text|recordings?|request_body|response_body|slides|student(?:_info|_name|_profile)?|students|transcript(?:ion)?)[\"']\s*:|\b(?:audio(?:[_ -]data)?|browser[_ -](?:data|profiles?)|classroom[_ -]content|content|image(?:s)?|jpegbase64|lecture[_ -]content|lesson[_ -]content|messages|model[_ -]request|pptx?|presentation|prompt|raw[_ -]text|recordings?|request[_ -]body|response[_ -]body|slides|student(?:[_ -](?:info|name|profile))?|students|transcript(?:ion)?)\b\s*[:=])")
_DEBUG_CONNECTION_RE = re.compile(r"(?i)((?:wss?|https?)://[^/\s\"']+/devtools/(?:browser|page)/)[^?\s\"']+")
_URL_CREDENTIAL_RE = re.compile(r"(?i)((?:https?|wss?)://)[^/@\s:]+:[^/@\s]+@")
_API_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")
_PATH_RE = re.compile(r"(?:(?:[A-Za-z]:[\\/])|(?:\\\\[^\\/]+[\\/][^\\/]+[\\/])|(?:/(?:Users|home|private|var|tmp)/))[^\s\"']+")


def _key_name(key: Any) -> str:
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key))
    return re.sub(r"[-\s]+", "_", value).lower()


def sanitize_text(value: str) -> str:
    if not isinstance(value, str):
        return value
    if _PRIVATE_BODY_RE.search(value):
        return "<redacted:private-content>"
    value = _BEARER_RE.sub(r"\1" + REDACTED, value)
    value = _AUTH_RE.sub(r"\1" + REDACTED, value)
    value = _URL_SECRET_RE.sub(r"\1" + REDACTED, value)
    value = _KEY_VALUE_RE.sub(r"\1" + REDACTED, value)
    value = _URL_CREDENTIAL_RE.sub(r"\1" + REDACTED + "@", value)
    value = _DEBUG_CONNECTION_RE.sub(r"\1" + REDACTED, value)
    value = _API_TOKEN_RE.sub(REDACTED, value)
    return _PATH_RE.sub("<local-path>", value)


def sanitize_data(value: Any, *, key_hint: str | None = None) -> Any:
    key = _key_name(key_hint) if key_hint else ""
    sensitive_suffixes = ("api_key", "api_key_encrypted", "encrypted_api_key", "authorization", "cookie", "set_cookie", "password", "passwd",
                          "secret", "signature", "sso_ticket", "ticket", "token", "account",
                          "student_id", "credential", "credentials", "browser_debug_id",
                          "browser_debugging_id", "debugger_address", "debugging_endpoint",
                          "remote_debugging_id", "remote_debugging_endpoint")
    if (key in SENSITIVE_KEYS or any(key.endswith("_" + suffix) for suffix in sensitive_suffixes)
            or key in PRIVATE_CONTENT_KEYS):
        return REDACTED
    if isinstance(value, Mapping):
        return {str(k): sanitize_data(v, key_hint=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [sanitize_data(item, key_hint=key_hint) for item in value]
    if isinstance(value, Path):
        return "<local-path>"
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return REDACTED
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return sanitize_text(repr(value))
    return copy.deepcopy(value)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {"timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"), "level": record.levelname, "logger": record.name, "message": sanitize_text(record.getMessage())}
        if getattr(record, "task_id", None):
            payload["task_id"] = sanitize_text(str(record.task_id))
        if getattr(record, "details", None) is not None:
            payload["details"] = sanitize_data(record.details)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class SensitiveDataFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = sanitize_text(record.getMessage())
        record.args = ()
        if hasattr(record, "details"):
            record.details = sanitize_data(record.details)
        if getattr(record, "task_id", None) is not None:
            record.task_id = sanitize_text(str(record.task_id))
        return True


class TaskLoggerAdapter(logging.LoggerAdapter):
    def process(self, msg: Any, kwargs: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        extra = dict(kwargs.get("extra") or {})
        extra.setdefault("task_id", self.extra.get("task_id"))
        kwargs["extra"] = extra
        return msg, kwargs


def get_structured_logger(name: str, log_dir: str | Path, *, level: int | str = logging.INFO, rotation: str = "size", max_bytes: int = 5 * 1024 * 1024, when: str = "midnight", backup_count: int = 7, task_id: str | None = None) -> logging.Logger | TaskLoggerAdapter:
    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False
    for old_handler in logger.handlers[:]:
        logger.removeHandler(old_handler)
        old_handler.close()
    if rotation == "time":
        handler: logging.Handler = TimedRotatingFileHandler(directory / f"{name}.jsonl", when=when, backupCount=backup_count, encoding="utf-8", utc=True)
    elif rotation == "size":
        handler = RotatingFileHandler(directory / f"{name}.jsonl", maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    else:
        raise ValueError("rotation 必须是 'size' 或 'time'。")
    handler.addFilter(SensitiveDataFilter())
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    return TaskLoggerAdapter(logger, {"task_id": task_id}) if task_id is not None else logger
