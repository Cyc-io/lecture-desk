"""Import authorized standalone MP4 files. Never forward session credentials."""
import http.client
import ipaddress
import socket
from socket import getaddrinfo
import tempfile
import time
import uuid
import wave
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit


from .capture import Board
from .engine import course_name, save
from .presets import PRESETS
from .provider import Problem

LIMIT = 8 * 1024**3


def copy_stream(source, out, size=None):
    if size is not None and not 0 < size <= LIMIT:
        raise Problem("请选择非空且不超过 8 GiB 的 MP4")
    deadline = time.monotonic() + 3600
    while size is None or out.tell() < size:
        block = source.read(min(1024**2, size - out.tell()) if size else 1024**2)
        if not block:
            break
        if out.tell() + len(block) > LIMIT or time.monotonic() > deadline:
            raise Problem("文件超出 8 GiB 或传输超时")
        out.write(block)
    if size is not None and out.tell() != size:
        raise Problem("视频传输中断")


def download(url, out):
    if not isinstance(url, str):
        raise Problem("请输入 HTTPS 视频直链")
    current = url
    for _ in range(4):
        u = urlsplit(current)
        if (u.scheme != "https" or not u.hostname or u.username is not None or u.fragment
                or u.port not in (None, 443) or "\\" in current or not current.isascii()):
            raise Problem("请输入已授权的 HTTPS 视频直链（443 端口），不支持登录页、HTTP 明文或带锚点链接")
        try:
            address = getaddrinfo(u.hostname, 443, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
            ip = ipaddress.ip_address(address)
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise Problem("仅支持公网视频直链，校园内网或本地资源请使用「选择本地 MP4」")
            # Pin the validated address while verifying TLS against the original hostname.
            conn = http.client.HTTPSConnection(u.hostname, timeout=30)
            conn._create_connection = lambda *args, **kwargs: socket.create_connection((address, 443), 30)
            try:
                conn.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""))
                with conn.getresponse() as res:
                    if res.status in (301, 302, 303, 307, 308):
                        location = res.headers.get("Location")
                        if not location:
                            raise Problem("直链重定向缺少目标地址，请先保存为本地 MP4 后导入")
                        current = urljoin(current, location)
                        continue
                    if res.status in (401, 403):
                        raise Problem("该链接需要登录权限或已过期，不支持直接拉取受保护播放页，请使用本地 MP4 或录屏")
                    if res.headers.get_content_type() == "text/html":
                        raise Problem("该链接返回的是网页（可能是统一认证登录页或播放页），并非 MP4 直链")
                    if res.status != 200:
                        raise Problem(f"无法下载该视频直链（HTTP {res.status}），请先下载到本机后导入")
                    copy_stream(res, out, res.length)
                    return
            finally:
                conn.close()
        except Problem:
            raise
        except (OSError, http.client.HTTPException):
            raise Problem("下载失败，请检查视频直链是否有效，或先下载到本机后导入") from None
    raise Problem("视频直链重定向次数过多，请先下载到本地 MP4 后导入")


def extract(src, folder, progress):
    import av
    import cv2

    src.seek(0)
    if src.read(12)[4:8] != b"ftyp":
        raise Problem("文件不是可识别的 MP4")
    src.seek(0)
    board, sample_at, duration, samples, count = Board(), 0, 0, 0, 0
    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    audio = None

    def write_audio(frame):
        nonlocal audio, samples
        for chunk in resampler.resample(frame):
            if audio is None or audio.tell() >= 120 * 16000:
                if audio:
                    audio.close()
                audio = wave.open(str(folder / f"audio-{samples * 1000 // 16000:012}.wav"), "wb")
                audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            audio.writeframes(chunk.to_ndarray().tobytes())
            samples += chunk.samples

    try:
        with av.open(src, format="mov", options={"protocol_whitelist": "none"}) as video:
            if not video.streams.video:
                raise Problem("缺少视频轨道")
            stream = video.streams.video[0]
            if stream.width * stream.height > 16000000:
                raise Problem("请先将视频缩小到 4K 以内")
            stream.thread_type = "AUTO"
            tracks = [stream, *video.streams.audio[:1]]
            start = (video.start_time or 0) / av.time_base
            for frame in video.decode(*tracks):
                if isinstance(frame, av.AudioFrame):
                    write_audio(frame)
                    continue
                t = max(0, (frame.time or 0) - start)
                duration = max(duration, t + float(frame.duration or 0) * float(frame.time_base))
                if t < sample_at:
                    continue
                sample_at = int(t) + 1
                progress(f"已处理 {int(t)} 秒 · 板书 {count} 张")
                result = board.sample(frame.to_ndarray(format="bgr24"), t)
                if result:
                    stamp, best = result
                    name = f"board-{int(stamp * 1000):012}.jpg"
                    (folder / name).write_bytes(cv2.imencode(".jpg", best)[1].tobytes())
                    count += 1
            if samples:
                write_audio(None)
    except av.FFmpegError:
        raise Problem("视频解码失败，请使用未加密的标准 MP4") from None
    finally:
        if audio:
            audio.close()
    if not samples and not count:
        raise Problem("视频没有可用音频或稳定板书")
    return round(max(duration, samples / 16000), 2), count


def import_video(engine, data, state, source=None, size=None):
    if not isinstance(data, dict):
        raise Problem("视频参数格式错误")
    course = course_name(data["course"])
    preset = data["preset"]
    if preset not in PRESETS:
        raise Problem("未知学科预设")
    sid = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(dir=engine.root.parent) as temp:
        folder = Path(temp) / "session"
        folder.mkdir()
        with tempfile.TemporaryFile(dir=temp) as src:
            if source is None:
                download(data["url"], src)
            else:
                copy_stream(source, src, size)
            duration, count = extract(src, folder, lambda msg: state.update(importing=msg))
        session = dict(course=course, sessionId=sid, preset=preset, duration=duration,
                       createdAt=datetime.now().astimezone().isoformat(), bookmarks=[],
                       speed=1, source="mp4", boardCount=count)
        save(folder / "session.json", session)
        folder.rename(engine.root / sid)
        return session
