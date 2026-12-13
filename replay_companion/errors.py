"""Human-readable Chinese error translation for common runtime, media, network, and OS failures."""
from __future__ import annotations

import errno
import re
from typing import Any


CAMPUS_HINT = "请先确认已连接校园网或学校 VPN。"


def friendly_http_error(status_code: int, *, context: str = "对话接口", body: str = "") -> str:
    """Translate common OpenAI-compatible HTTP status codes into clear Chinese guidance."""
    snippet = (body or "")[:500].lower()
    if status_code == 401:
        return f"{context}鉴权失败（HTTP 401）：API Key 无效、已过期或与当前 Base URL 不匹配，请在「设置与诊断」重新核对密钥。"
    if status_code == 403:
        return f"{context}拒绝访问（HTTP 403）：当前账号无权限调用该模型或账户余额/额度不足，请检查服务商控制台权限。"
    if status_code == 404:
        return f"{context}未找到目标接口或模型（HTTP 404）：请确认 Base URL 末尾路径正确（通常以 /v1 结尾）且模型名称拼写无误。"
    if status_code == 413:
        return f"{context}请求内容过大（HTTP 413）：请尝试减小单段长度、关闭视觉识图或改用支持更长上下文的模型。"
    if status_code == 429:
        if "quota" in snippet or "insufficient" in snippet or "balance" in snippet or "余额" in snippet:
            return f"{context}额度不足或触发限流（HTTP 429）：请检查 API 账户余额，或稍后重试。"
        return f"{context}请求过于频繁（HTTP 429）：已触发服务商速率限制，建议等待 10～30 秒后重试，或在任务中心调低 AI 并发数。"
    if status_code in (500, 502, 503, 504):
        return f"{context}上游模型服务暂时不可用（HTTP {status_code}）：服务端繁忙或网关超时，请稍后重试。"
    return f"{context}返回异常状态（HTTP {status_code}）：请检查 Base URL、API Key 与模型名称是否正确。"


def friendly_port_error(port: int, exc: BaseException | None = None) -> str:
    """Translate bind/port-in-use errors into clear Chinese instructions."""
    port_text = f"端口 {port}" if port else "本地服务端口"
    return (
        f"启动失败：{port_text}已被其他程序占用（可能已打开另一个 Lecture Desk 窗口）。"
        f"请关闭已有程序，或使用 --port 0 自动分配空闲端口后重试。"
    )


def friendly_media_error(exc: BaseException | str, *, stage: str = "音视频解析") -> str:
    """Translate PyAV / FFmpeg / path / file permission failures into clear Chinese messages."""
    raw = str(exc or "").strip()
    low = raw.lower()

    if isinstance(exc, PermissionError) or "permission denied" in low or "winerror 5" in low or "winerror 32" in low:
        return f"{stage}失败：无权读取文件或文件正被其他程序占用，请关闭播放器/杀毒软件锁定后重试。"

    if isinstance(exc, FileNotFoundError) or "no such file" in low or "winerror 2" in low or "winerror 3" in low:
        return f"{stage}失败：找不到目标文件或目录（如路径含中文/空格或文件已被移动，请确认路径完整且文件未被转移）。"

    if "winerror 206" in low or "filename or extension is too long" in low or "file name too long" in low:
        return f"{stage}失败：文件路径过长（Windows 路径长度限制），请将文件移至较短目录或缩短含中文的文件名后重试。"

    if "invalid data" in low or "moov atom not found" in low or "end of file" in low or "invalid argument" in low:
        return f"{stage}失败：音视频文件不完整、封装损坏或下载未完成（缺少关键索引信息），请确认原文件可正常播放后重试。"

    if "drm" in low or "encrypt" in low or "cenc" in low or "decryption" in low:
        return f"{stage}失败：该媒体文件受加密/DRM 保护，无法离线解码；如为授权录播课请使用「实时后台挂课」模式。"

    if "codec" in low or "decoder" in low or "unsupported" in low:
        return f"{stage}失败：音视频编码格式不受当前解码器支持，请先使用常见格式（MP4/H.264/AAC 或 MP3/WAV/M4A）后重试。"

    if "unicode" in low or "codec can't encode" in low or "codec can't decode" in low or "gbk" in low:
        return f"{stage}失败：处理中文文件名或路径编码时发生异常，请确认系统路径可正常访问并重试。"

    return f"{stage}失败：无法解码当前媒体文件，请确认文件未损坏、未加密且本机有读取权限。"


def friendly_model_download_error(exc: BaseException | str) -> str:
    """Translate ASR model download timeout / network / verification errors into clear Chinese."""
    raw = str(exc or "").strip()
    low = raw.lower()
    if "timed out" in low or "timeout" in low or "超时" in raw:
        return "语音模型下载超时：网络连接缓慢或不稳定，请点击「继续」断点续传，或在「设置与诊断 → 本地语音模型」使用离线导入。"
    if "sha" in low or "校验" in raw or "checksum" in low or "hash" in low:
        return "语音模型文件校验未通过（文件可能传输不完整）：已拒绝覆盖现有文件，请重新续传或核对离线导入文件的完整性。"
    if "connect" in low or "dns" in low or "getaddrinfo" in low or "ssl" in low or "tls" in low or "proxy" in low:
        return "无法连接语音模型下载源（可能受校园网/代理限制）：请检查网络，或手工下载后在「设置与诊断」中离线导入模型。"
    if "no space" in low or "disk" in low or "空间" in raw:
        return "磁盘剩余空间不足，语音模型下载已暂停；请清理空间后点击「继续」断点续传。"
    return f"语音模型下载失败：{raw or '网络或文件系统异常，请检查网络与磁盘权限后重试。'}"


def friendly_error(exc: BaseException | str, *, context: str = "操作") -> str:
    """General fallback translator for uncaught OS/network/media/API exceptions."""
    if isinstance(exc, OSError):
        err_no = getattr(exc, "errno", None)
        win_err = getattr(exc, "winerror", None)
        if err_no in (errno.EADDRINUSE, 10048) or win_err == 10048:
            return friendly_port_error(0, exc)
        if err_no == errno.ENOSPC or win_err == 112:
            return f"{context}失败：磁盘空间不足，请先在「设置与诊断 → 存储管理」清理缓存或释放磁盘空间后重试。"
        if win_err == 206 or err_no == errno.ENAMETOOLONG:
            return f"{context}失败：文件路径过长（含中文路径或层级过深），请缩短目录名或文件名后重试。"
        if isinstance(exc, PermissionError) or err_no == errno.EACCES or win_err in (5, 32):
            return f"{context}失败：文件被其他程序占用或缺少读写权限，请检查目录权限后重试。"
        if isinstance(exc, FileNotFoundError) or err_no == errno.ENOENT or win_err in (2, 3):
            return f"{context}失败：找不到指定文件或目录，请确认中文路径及文件名存在且未被移动。"

    raw = str(exc or "").strip()
    low = raw.lower()
    if any(word in context for word in ("云课堂", "学校媒体", "视频拉取")) and (
        isinstance(exc, (TimeoutError, ConnectionError))
        or re.search(r"timeout|timed out|dns|getaddrinfo|name resolution|超时|拉流|流拉取|传输中断", low)
    ):
        return CAMPUS_HINT + f"{context}连接失败，请检查播放器和学校服务后重试。"
    if any(k in low for k in ("401", "unauthorized")):
        return friendly_http_error(401, context=context, body=raw)
    if any(k in low for k in ("429", "rate limit", "too many requests")):
        return friendly_http_error(429, context=context, body=raw)
    if any(k in low for k in ("timed out", "timeout", "readtimeout", "connecttimeout")):
        return f"{context}超时：网络响应过慢或上游服务未及时返回，请检查网络后重试。"
    if any(k in low for k in ("ffmpeg", "libav", "moov atom", "invalid data found")):
        return friendly_media_error(exc, stage=context)
    if re.search(r"address already in use|winerror 10048", low):
        return friendly_port_error(0, exc)
    return raw or f"{context}失败，请检查文件权限、磁盘空间或模型服务配置。"
