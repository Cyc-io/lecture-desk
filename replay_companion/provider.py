import base64
import re
from urllib.parse import urlsplit

import httpx


class Problem(Exception):
    """Messages safe for the console."""


DEFAULTS = dict(baseURL="https://api.openai.com/v1", apiKey="", asrModel="whisper-1",
                vlModel="gpt-4o-mini", textModel="gpt-4o-mini")


def configure(previous, fields):
    config = {}
    for field in DEFAULTS:
        value = fields.get(field, "")
        if not isinstance(value, str):
            raise Problem("配置格式错误")
        config[field] = value.strip()
    url = config["baseURL"] = config["baseURL"].rstrip("/")
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                 and parsed.port != 0 and not re.search(r"[\s\\?#\x00-\x1f]", url)
                 and httpx.URL(url).host == parsed.hostname)
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise Problem("请输入完整 HTTP(S) API 根地址，不含凭据、查询参数或锚点")
    if not config["apiKey"] and not fields.get("clearKey") and url == previous["baseURL"]:
        config["apiKey"] = previous["apiKey"]
    if not re.fullmatch(r"[!-~]*", config["apiKey"]):
        raise Problem("密钥含无效字符")
    for field in ("asrModel", "vlModel", "textModel"):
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
