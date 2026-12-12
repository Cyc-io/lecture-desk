import base64
import re
from urllib.parse import urlsplit

import httpx


class Problem(Exception):
    """Messages safe for the console."""


DEFAULT_BROWSER_URL = "https://ylb.cpu.edu.cn/TeachingCenterStudentWeb/index.html#/fullpage/"

DEFAULTS = dict(
    baseURL="https://dashscope.aliyuncs.com/compatible-mode/v1",
    apiKey="",
    asrModel="qwen3-asr-flash",
    vlModel="qwen3-vl-plus",
    textModel="qwen-plus",
    asrBaseURL="",
    asrApiKey="",
    vlBaseURL="",
    vlApiKey="",
    browserUrl=DEFAULT_BROWSER_URL,
)


def _check_url(raw_url, allow_empty=False):
    if not isinstance(raw_url, str):
        raise Problem("配置格式错误")
    url = raw_url.strip().rstrip("/")
    if not url:
        if allow_empty:
            return ""
        raise Problem("请输入完整 HTTP(S) API 根地址")
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                 and parsed.port != 0 and not re.search(r"[\s\\?#\x00-\x1f]", url)
                 and httpx.URL(url).host == parsed.hostname)
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise Problem("请输入完整 HTTP(S) API 根地址，不含凭据、查询参数或锚点")
    return url


def _check_key(raw_key, prev_key, url, prev_url, clear=False):
    if not isinstance(raw_key, str):
        raise Problem("配置格式错误")
    key = raw_key.strip()
    if not key and not clear and url and url == prev_url:
        key = prev_key
    if not re.fullmatch(r"[!-~]*", key):
        raise Problem("密钥含无效字符")
    return key


def validate_endpoint(previous, fields):
    url = _check_url(fields.get("baseURL", ""), allow_empty=False)
    key = _check_key(fields.get("apiKey", ""), previous.get("apiKey", ""), url, previous.get("baseURL", ""),
                     bool(fields.get("clearKey")))
    return url, key


def configure(previous, fields):
    url, key = validate_endpoint(previous, fields)
    asr_url = _check_url(fields.get("asrBaseURL", ""), allow_empty=True)
    asr_key = _check_key(fields.get("asrApiKey", ""), previous.get("asrApiKey", ""), asr_url,
                         previous.get("asrBaseURL", ""), bool(fields.get("clearAsrKey"))) if asr_url else ""
    vl_url = _check_url(fields.get("vlBaseURL", ""), allow_empty=True)
    vl_key = _check_key(fields.get("vlApiKey", ""), previous.get("vlApiKey", ""), vl_url,
                        previous.get("vlBaseURL", ""), bool(fields.get("clearVlKey"))) if vl_url else ""

    browser_url = fields.get("browserUrl")
    if not isinstance(browser_url, str) or not browser_url.strip():
        browser_url = previous.get("browserUrl", DEFAULT_BROWSER_URL)
    else:
        browser_url = browser_url.strip()

    config = {
        "baseURL": url,
        "apiKey": key,
        "asrBaseURL": asr_url,
        "asrApiKey": asr_key,
        "vlBaseURL": vl_url,
        "vlApiKey": vl_key,
        "browserUrl": browser_url,
    }
    for field in ("asrModel", "vlModel", "textModel"):
        value = fields.get(field, "")
        if not isinstance(value, str):
            raise Problem("配置格式错误")
        value = value.strip()
        if field == "textModel" and not value:
            raise Problem("请至少填写「文本总结」模型 ID")
        if value and not re.fullmatch(r"[a-zA-Z0-9_./:+-]{1,120}", value):
            raise Problem("模型 ID 含无效字符")
        config[field] = value
    return config


def create_provider(settings, stage="text"):
    if stage == "asr" and settings.get("asrBaseURL"):
        return OpenAIProvider(settings["asrBaseURL"], settings.get("asrApiKey", ""))
    if stage == "vl" and settings.get("vlBaseURL"):
        return OpenAIProvider(settings["vlBaseURL"], settings.get("vlApiKey", ""))
    return OpenAIProvider(settings["baseURL"], settings["apiKey"])


class OpenAIProvider:
    def __init__(self, url, key):
        self.client = httpx.Client(
            base_url=url + "/", headers={"Authorization": "Bearer " + key} if key else {},
            timeout=180, trust_env=False, follow_redirects=False,
        )

    def list_models(self):
        try:
            response = self.client.get("models", timeout=20)
            if not response.is_success:
                raise Problem(f"拉取模型列表失败（HTTP {response.status_code}），请检查 Base URL 和 API Key")
            data = response.json()
            raw = data.get("data") if isinstance(data, dict) else None
            if isinstance(raw, list):
                ids = [item.get("id") for item in raw if isinstance(item, dict) and isinstance(item.get("id"), str)]
            elif isinstance(data, dict) and isinstance(data.get("models"), list):
                ids = [item.get("name") or item.get("id") for item in data["models"]
                       if isinstance(item, dict) and isinstance(item.get("name") or item.get("id"), str)]
            else:
                raise TypeError
            return sorted(set(ids))
        except httpx.HTTPError:
            raise Problem("连接模型列表接口失败或超时，请检查网络与 Base URL") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise Problem("该服务未返回标准 OpenAI 模型列表，请手动填写模型 ID") from None

    def request(self, endpoint, **kwargs):
        try:
            response = self.client.post(endpoint, **kwargs)
            if not response.is_success:
                raise Problem(f"{endpoint} 返回 HTTP {response.status_code}，请检查地址、权限和模型能力")
            data = response.json()
            text = data["text"] if endpoint.startswith("audio/") else data["choices"][0]["message"]["content"]
            if not isinstance(text, str):
                raise TypeError
            return text
        except httpx.HTTPError:
            raise Problem(f"{endpoint} 连接失败或超时") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise Problem(f"{endpoint} 响应格式不兼容") from None

    def transcribe(self, model, path):
        lower = model.lower()
        if lower.startswith(("qwen", "fun-asr")) or "omni" in lower:
            audio_uri = "data:audio/wav;base64," + base64.b64encode(path.read_bytes()).decode()
            return self.request("chat/completions", json={
                "model": model,
                "messages": [{
                    "role": "user",
                    "content": [{"type": "input_audio", "input_audio": {"data": audio_uri, "format": "wav"}}],
                }],
            })
        with path.open("rb") as audio:
            return self.request("audio/transcriptions", data={"model": model},
                                files={"file": ("audio.wav", audio, "audio/wav")})

    def complete(self, model, prompt, images=()):
        content = [{"type": "text", "text": prompt}]
        for path in images:
            url = "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()
            content.append({"type": "image_url", "image_url": {"url": url}})
        result = self.request("chat/completions", json={
            "model": model, "messages": [{"role": "user", "content": content if images else prompt}],
        })
        if not result.strip():
            raise Problem("模型返回空内容")
        return result
