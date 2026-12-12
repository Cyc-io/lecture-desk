import re
from urllib.parse import urlsplit

import httpx


class Problem(Exception):
    """Messages safe for the console."""


DEFAULT_BROWSER_URL = "https://ylb.cpu.edu.cn/"
INVALID_ENTRIES = {
    "https://id.cpu.edu.cn/sso/login",
    "https://ylb.cpu.edu.cn/teachingcenterstudentweb/index.html#/fullpage",
    "https://skt.cpu.edu.cn/ssoserver/login",
}
DEFAULTS = dict(baseURL="https://dashscope.aliyuncs.com/compatible-mode/v1",
                apiKey="", model="qwen-plus", vision=False, browserUrl=DEFAULT_BROWSER_URL)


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
        valid = (parsed.scheme in ("http", "https") and parsed.hostname and parsed.username is None
                 and parsed.port != 0 and not re.search(r"[\s\\?#\x00-\x1f]", url)
                 and httpx.URL(url).host == parsed.hostname)
    except (ValueError, httpx.InvalidURL):
        valid = False
    if not valid:
        raise Problem("请输入完整 HTTP(S) API 根地址，不含凭据、查询参数或锚点")
    return url.removesuffix("/chat/completions").rstrip("/")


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
    url = _check_url(fields.get("baseURL", ""))
    key = _check_key(fields.get("apiKey", ""), previous.get("apiKey", ""), url, previous.get("baseURL", ""),
                     bool(fields.get("clearKey")))
    return url, key


def configure(previous, fields):
    url, key = validate_endpoint(previous, fields)
    model = fields.get("model", fields.get("textModel", ""))
    if not isinstance(model, str) or not re.fullmatch(r"[\w./:+@-]{1,160}", model.strip()):
        raise Problem("请填写有效的模型名称")
    return dict(baseURL=url, apiKey=key, model=model.strip(), vision=fields.get("vision") is True,
                browserUrl=entry_url(fields.get("browserUrl", previous.get("browserUrl"))))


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

    def complete(self, model, prompt, images=()):
        content = [{"type": "text", "text": prompt}]
        for frame in images:
            url = "data:image/jpeg;base64," + frame["jpegBase64"]
            content.append({"type": "image_url", "image_url": {"url": url}})
        try:
            response = self.client.post("chat/completions", json={
                "model": model, "messages": [{"role": "user", "content": content if images else prompt}],
            })
            if not response.is_success:
                code = response.status_code
                if images and (code in (400, 413, 415, 422) or re.search(
                        r"image_url|vision|multimodal|图片|图像|image input", response.text[:2048], re.I)):
                    raise ImagesRejected(f"图片请求被拒绝（HTTP {code}）")
                raise Problem(f"对话接口返回 HTTP {code}，请检查地址、权限和模型名称")
            data = response.json()
            if images and isinstance(data, dict) and data.get("error"):
                raise ImagesRejected("中转站返回图片请求错误")
            result = data["choices"][0]["message"]["content"]
            if not isinstance(result, str) or not result.strip():
                raise Problem("模型返回空内容")
            return result
        except httpx.HTTPError:
            raise Problem("对话接口连接失败或超时") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise Problem("对话接口响应格式不兼容") from None
