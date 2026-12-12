import base64
import re
from urllib.parse import urlsplit

import httpx


class Problem(Exception):
    """Messages safe for the console."""


DEFAULTS = dict(baseURL="https://api.openai.com/v1", apiKey="", asrModel="whisper-1",
                vlModel="gpt-4o-mini", textModel="gpt-4o-mini")


def validate_endpoint(previous, fields):
    raw_url = fields.get("baseURL", "")
    raw_key = fields.get("apiKey", "")
    if not isinstance(raw_url, str) or not isinstance(raw_key, str):
        raise Problem("配置格式错误")
    url = raw_url.strip().rstrip("/")
    key = raw_key.strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                 and parsed.port != 0 and not re.search(r"[\s\\?#\x00-\x1f]", url)
                 and httpx.URL(url).host == parsed.hostname)
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise Problem("请输入完整 HTTP(S) API 根地址，不含凭据、查询参数或锚点")
    if not key and not fields.get("clearKey") and url == previous["baseURL"]:
        key = previous["apiKey"]
    if not re.fullmatch(r"[!-~]*", key):
        raise Problem("密钥含无效字符")
    return url, key


def configure(previous, fields):
    url, key = validate_endpoint(previous, fields)
    config = {"baseURL": url, "apiKey": key}
    for field in ("asrModel", "vlModel", "textModel"):
        value = fields.get(field, "")
        if not isinstance(value, str):
            raise Problem("配置格式错误")
        config[field] = value.strip()
        if not re.fullmatch(r"[a-zA-Z0-9_./:+-]{1,120}", config[field]):
            raise Problem("请填写三个有效模型 ID")
    return config


def create_provider(settings):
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
