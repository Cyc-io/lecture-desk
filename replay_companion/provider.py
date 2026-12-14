"""Model provider configuration, endpoint validation, DPAPI key resolution and OpenAI client."""
from __future__ import annotations

import math
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from .errors import friendly_http_error
from .schedule import normalize_weekly_schedule
from .security.api_keys import (
    ApiKeyStore,
    ApiKeyStoreError,
    DecryptionError,
    EndpointMismatchError,
    UnsupportedPlatformError,
)

from .version import APP_VERSION

_TEMPLATE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_VALID_STRATEGIES = {"hybrid", "time", "topic", "source"}


class Problem(Exception):
    """Messages safe for the console."""


DEFAULT_BROWSER_URL = "https://ylb.cpu.edu.cn/"
INVALID_ENTRIES = {
    "https://id.cpu.edu.cn/sso/login",
    "https://ylb.cpu.edu.cn/teachingcenterstudentweb/index.html#/fullpage",
    "https://skt.cpu.edu.cn/ssoserver/login",
}
DEFAULTS: dict[str, Any] = dict(
    baseURL="https://dashscope.aliyuncs.com/compatible-mode/v1",
    apiKey="",
    model="qwen-plus",
    vision=False,
    astraDirectVideo=False,
    browserUrl=DEFAULT_BROWSER_URL,
    noteTemplate="standard",
    noteRequirements="",
    notePrices={},
    chunkStrategy="hybrid",
    weeklySchedule=[],
)


def entry_url(value):
    value = value.strip() if isinstance(value, str) else ""
    if not value or value.rstrip("/").lower() in INVALID_ENTRIES:
        return DEFAULT_BROWSER_URL
    return value


class ImagesRejected(Problem):
    pass


def _check_url(raw_url):
    if not isinstance(raw_url, str):
        raise Problem("配置格式错误")
    url = raw_url.strip().rstrip("/")
    if not url:
        raise Problem("请输入完整 HTTP(S) API 根地址")
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and parsed.username is None
            and parsed.port != 0
            and not re.search(r"[\s\\?#\x00-\x1f]", url)
            and httpx.URL(url).host == parsed.hostname
        )
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise Problem("请输入完整 HTTP(S) API 根地址，不含凭据、查询参数或锚点")
    return url.removesuffix("/chat/completions").removesuffix("/responses").rstrip("/")


def _check_key(raw_key, prev_key, url, prev_url, clear=False):
    if not isinstance(raw_key, str):
        raise Problem("配置格式错误")
    key = raw_key.strip()
    if not key and not clear and url and url == prev_url:
        key = prev_key
    if not re.fullmatch(r"[!-~]*", key):
        raise Problem("密钥含无效字符")
    return key


def _check_prices(raw_prices) -> dict[str, dict[str, Any]]:
    if raw_prices is None:
        return {}
    if not isinstance(raw_prices, dict):
        raise Problem("模型价格配置格式错误")
    cleaned: dict[str, dict[str, Any]] = {}
    for model_name, entry in raw_prices.items():
        if not isinstance(model_name, str) or not model_name.strip() or len(model_name) > 160:
            raise Problem("价格配置中的模型名称无效")
        if entry is None:
            continue
        if not isinstance(entry, dict):
            raise Problem(f"模型 {model_name} 的价格格式错误")
        try:
            inp = float(entry.get("input_per_million", entry.get("input", 0)))
            out = float(entry.get("output_per_million", entry.get("output", 0)))
        except (TypeError, ValueError):
            raise Problem(f"模型 {model_name} 的价格必须是有效数字") from None
        if not (math.isfinite(inp) and math.isfinite(out) and inp >= 0 and out >= 0):
            raise Problem(f"模型 {model_name} 的价格必须为非负有限数")
        currency = str(entry.get("currency", "CNY")).strip().upper()
        if currency == "RMB":
            currency = "CNY"
        if currency not in ("USD", "CNY"):
            raise Problem(f"模型 {model_name} 的货币仅支持 CNY 或 USD")
        cleaned[model_name.strip()] = {
            "input_per_million": inp,
            "output_per_million": out,
            "currency": currency,
        }
    return cleaned


def validate_endpoint(previous, fields):
    url = _check_url(fields.get("baseURL", ""))
    key = _check_key(
        fields.get("apiKey", ""),
        previous.get("apiKey", ""),
        url,
        previous.get("baseURL", ""),
        bool(fields.get("clearKey")),
    )
    return url, key


def configure(previous, fields):
    url, key = validate_endpoint(previous, fields)
    model = fields.get("model", fields.get("textModel", previous.get("model", DEFAULTS["model"])))
    if not isinstance(model, str) or not re.fullmatch(r"[\w./:+@-]{1,160}", model.strip()):
        raise Problem("请填写有效的模型名称")
    template = fields.get("noteTemplate", previous.get("noteTemplate", DEFAULTS["noteTemplate"]))
    if not isinstance(template, str) or not _TEMPLATE_ID_RE.fullmatch(template.strip()):
        raise Problem("笔记模板 ID 无效")
    requirements = fields.get("noteRequirements", previous.get("noteRequirements", ""))
    if requirements is None:
        requirements = ""
    if not isinstance(requirements, str) or len(requirements) > 2000:
        raise Problem("额外笔记要求不能超过 2000 字")
    strategy = fields.get("chunkStrategy", previous.get("chunkStrategy", DEFAULTS["chunkStrategy"]))
    if not isinstance(strategy, str) or strategy not in _VALID_STRATEGIES:
        raise Problem("分段策略无效")
    raw_prices = fields.get("notePrices", previous.get("notePrices", {}))
    prices = _check_prices(raw_prices)
    raw_astra = fields.get("astraDirectVideo", previous.get("astraDirectVideo", False))
    if not isinstance(raw_astra, bool):
        raise Problem("GPT-6.3 Astra 直接从视频生成笔记配置格式错误")
    raw_schedule = fields.get("weeklySchedule", previous.get("weeklySchedule", []))
    try:
        weekly_schedule = normalize_weekly_schedule(raw_schedule)
    except ValueError as exc:
        raise Problem(str(exc)) from None
    return dict(
        baseURL=url,
        apiKey=key,
        model=model.strip(),
        vision=fields.get("vision") is True,
        astraDirectVideo=raw_astra,
        browserUrl=entry_url(fields.get("browserUrl", previous.get("browserUrl"))),
        noteTemplate=template.strip(),
        noteRequirements=requirements.strip(),
        notePrices=prices,
        chunkStrategy=strategy,
        weeklySchedule=weekly_schedule,
    )


def persistable_settings(settings: dict[str, Any], *, keep_legacy_key: bool = False) -> dict[str, Any]:
    """Return config dict suitable for config.json without leaking plaintext API key."""
    data = {k: v for k, v in settings.items() if k != "apiKey"}
    if keep_legacy_key and settings.get("apiKey"):
        data["apiKey"] = settings["apiKey"]
    return data


def public_settings(settings: dict[str, Any], key_status: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return safe settings snapshot for the web UI (never exposes keys or browserUrl)."""
    config = {k: v for k, v in settings.items() if k not in ("apiKey", "apiKeyEncrypted", "apiKeyEndpoint", "browserUrl")}
    if key_status is not None:
        has_usable = bool(key_status.get("hasKey")) and key_status.get("endpointMatches") is not False
        config["hasKey"] = has_usable
        config["keyStatus"] = dict(key_status)
    else:
        config["hasKey"] = bool(settings.get("apiKey"))
        config["keyStatus"] = {
            "hasKey": config["hasKey"],
            "protected": False,
            "endpointMatches": True if config["hasKey"] else None,
            "needsMigration": False,
            "reason": None,
        }
    return config


def resolve_api_key(
    key_store: ApiKeyStore | None,
    settings: dict[str, Any],
    *,
    endpoint: str | None = None,
    override_key: str = "",
    clear_key: bool = False,
) -> str:
    """Resolve an API key strictly in-memory for the confirmed endpoint."""
    if clear_key:
        return ""
    if not isinstance(override_key, str):
        raise Problem("密钥格式错误")
    typed = override_key.strip()
    if typed:
        if not re.fullmatch(r"[!-~]*", typed):
            raise Problem("密钥含无效字符")
        return typed
    target_url = _check_url(endpoint or settings.get("baseURL", ""))
    if key_store is None:
        if target_url == settings.get("baseURL", ""):
            return str(settings.get("apiKey") or "")
        return ""
    try:
        status = key_store.status(target_url)
    except ApiKeyStoreError as exc:
        raise Problem(str(exc)) from None
    if not status.has_key:
        return ""
    if status.needs_migration and not status.protected:
        raise Problem("检测到旧版明文 API Key，请先在「设置中心」点击迁移至 Windows DPAPI 保护存储后再使用")
    if status.endpoint_matches is False:
        raise Problem("API 地址已变化，请重新输入新地址对应的 API Key（不会自动复用旧密钥）")
    try:
        return key_store.read(endpoint=target_url)
    except EndpointMismatchError:
        raise Problem("API 地址已变化，请重新输入新地址对应的 API Key（不会自动复用旧密钥）") from None
    except DecryptionError:
        raise Problem("无法解密已保存的 API Key（可能更换了 Windows 用户），请重新输入并保存") from None
    except UnsupportedPlatformError as exc:
        raise Problem(str(exc)) from None
    except ApiKeyStoreError as exc:
        raise Problem(str(exc)) from None


def create_provider(settings):
    return OpenAIProvider(settings["baseURL"], settings.get("apiKey", ""))


class OpenAIProvider:
    def __init__(self, url, key):
        self.client = httpx.Client(
            base_url=url + "/",
            headers={"Authorization": "Bearer " + key} if key else {},
            timeout=180,
            trust_env=False,
            follow_redirects=False,
        )

    def list_models(self):
        try:
            response = self.client.get("models", timeout=20)
            if not response.is_success:
                raise Problem(friendly_http_error(response.status_code, context="拉取模型列表", body=response.text))
            data = response.json()
            raw = data.get("data") if isinstance(data, dict) else None
            if isinstance(raw, list):
                ids = [item.get("id") for item in raw if isinstance(item, dict) and isinstance(item.get("id"), str)]
            elif isinstance(data, dict) and isinstance(data.get("models"), list):
                ids = [
                    item.get("name") or item.get("id")
                    for item in data["models"]
                    if isinstance(item, dict) and isinstance(item.get("name") or item.get("id"), str)
                ]
            else:
                raise TypeError
            return sorted(set(ids))
        except httpx.HTTPError:
            raise Problem("连接模型列表接口失败或超时，请检查网络与 Base URL") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise Problem("该服务未返回标准 OpenAI 模型列表，请手动填写模型 ID") from None

    def test_connection(self, model: str = "") -> dict[str, Any]:
        """Run a real non-destructive connectivity check against the provider."""
        started = time.monotonic()
        try:
            models = self.list_models()
            elapsed_ms = int((time.monotonic() - started) * 1000)
            return {
                "ok": True,
                "method": "GET /models",
                "latencyMs": elapsed_ms,
                "modelCount": len(models),
                "modelAvailable": (model in models) if (model and models) else None,
                "models": models[:200],
            }
        except Problem as exc:
            # Some relays disable GET /models but support chat/completions.
            if not model:
                raise
            if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
                raise
            try:
                started = time.monotonic()
                res = self.client.post(
                    "chat/completions",
                    json={"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1},
                    timeout=20,
                )
                elapsed_ms = int((time.monotonic() - started) * 1000)
                if res.is_success:
                    return {
                        "ok": True,
                        "method": "POST /chat/completions",
                        "latencyMs": elapsed_ms,
                        "modelCount": None,
                        "modelAvailable": True,
                        "models": [],
                    }
                raise Problem(friendly_http_error(res.status_code, context="连通测试", body=res.text))
            except httpx.HTTPError:
                raise Problem("连接对话服务失败或超时，请检查网络与 Base URL") from None

    def complete_with_usage(self, model, prompt, images=()):
        content = [{"type": "text", "text": prompt}]
        for frame in images:
            url = "data:image/jpeg;base64," + frame["jpegBase64"]
            content.append({"type": "image_url", "image_url": {"url": url}})
        try:
            response = self.client.post(
                "chat/completions",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": content if images else prompt}],
                },
            )
            if not response.is_success:
                code = response.status_code
                if images and (
                    code in (400, 413, 415, 422)
                    or re.search(r"image_url|vision|multimodal|图片|图像|image input", response.text[:2048], re.I)
                ):
                    raise ImagesRejected(f"图片请求被拒绝（HTTP {code}）")
                raise Problem(friendly_http_error(code, context="对话接口", body=response.text))
            data = response.json()
            if images and isinstance(data, dict) and data.get("error"):
                raise ImagesRejected("中转站返回图片请求错误")
            result = data["choices"][0]["message"]["content"]
            if not isinstance(result, str) or not result.strip():
                raise Problem("模型返回空内容")
            payload: dict[str, Any] = {"choices": [{"message": {"content": result}}]}
            usage = data.get("usage")
            if isinstance(usage, dict):
                payload["usage"] = usage
            return payload
        except httpx.HTTPError:
            raise Problem("对话接口连接失败或超时") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise Problem("对话接口响应格式不兼容") from None

    def complete(self, model, prompt, images=()):
        return self.complete_with_usage(model, prompt, images)["choices"][0]["message"]["content"]


class UsageCompletionAdapter:
    """Adapter exposing complete_with_usage as complete() for NoteGenerator."""

    def __init__(self, provider: OpenAIProvider) -> None:
        self.provider = provider

    def complete(self, model: str, prompt: str, images=()):
        if hasattr(self.provider, "complete_with_usage"):
            return self.provider.complete_with_usage(model, prompt, images=images)
        return self.provider.complete(model, prompt, images=images)
