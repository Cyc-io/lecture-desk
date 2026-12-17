"""Download a selected, authorized CPU lecture MP4. No credentials or redirects."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, ExitStack
from dataclasses import dataclass, field
import hashlib
import http.client
from pathlib import Path
import re
import shutil
import time
from urllib.parse import urlsplit


from .browser import CDPClient, fake_ip_hijacked
from .errors import CAMPUS_HINT
from .provider import Problem
from .video import LIMIT


@dataclass(frozen=True)
class Track:
    index: int
    width: int
    height: int
    duration: float
    primary: bool
    _src: str = field(repr=False)
    muted: bool = False
    paused: bool = False
    has_audio_hint: bool | None = None
    ready_state: int = 0
    is_slides: bool = False

    @property
    def key(self):
        return hashlib.sha256(self._src.encode()).hexdigest()[:24]

    def public(self):
        return dict(
            key=self.key,
            index=self.index,
            width=self.width,
            height=self.height,
            duration=self.duration,
            primary=self.primary,
            isSlides=self.is_slides,
            muted=self.muted,
            paused=self.paused,
            hasAudioHint=self.has_audio_hint,
            readyState=self.ready_state,
        )


def _parse_vod(src):
    # Never turn the browser probe into a general-purpose URL fetcher.
    try:
        u = urlsplit(src)
        port = u.port
    except ValueError:
        raise Problem("媒体地址无效") from None
    host = (u.hostname or "").lower()
    if (u.scheme != "https" or u.username is not None or u.password is not None
            or port != 7001 or not re.fullmatch(r"ylbvod\d*\.cpu\.edu\.cn", host)
            or not u.path.lower().endswith(".mp4")
            or not src.isascii() or re.search(r"[\x00-\x20\x7f\\?#]", src)):
        raise Problem("仅支持已验证的云课堂 HTTPS MP4，其他来源请导入本地视频")
    return host, port, u.path


def _path(src):
    return _parse_vod(src)[2]


def tracks(browser, tab_id):
    """Read only the current video elements in the selected player's frame."""
    try:
        with closing(CDPClient(browser.resolve(tab_id))) as client:
            root = client.call("Runtime.evaluate", {"expression": "location.origin",
                                                    "returnByValue": True})["result"].get("value")
            if root not in ("https://ylb.cpu.edu.cn", "https://skt.cpu.edu.cn"):
                return []
            client.enable()
            player = client.player(0, probe=True)
            if not player:
                return []
            sid, context = client.selected
            script = """
              [...document.querySelectorAll('video')].filter(v => v.currentSrc || v.src || v.srcObject)
              .map((v,i) => {
                const audioBytes = Number(v.webkitAudioDecodedByteCount || 0);
                const audioTracksLen = v.audioTracks && typeof v.audioTracks.length === 'number' ? v.audioTracks.length : null;
                let hasAudioHint = null;
                if (typeof v.mozHasAudio === 'boolean') hasAudioHint = v.mozHasAudio;
                else if (audioTracksLen !== null) hasAudioHint = audioTracksLen > 0;
                else if (audioBytes > 0) hasAudioHint = true;
                return {
                  i,
                  slides: [v, v.parentElement, v.parentElement?.parentElement].some(el =>
                    el && /ppt|slide|screen|desktop|courseware|课件|投屏|屏幕|电脑画面/i.test(
                      [el.id, el.className, el.title, el.getAttribute('aria-label'), el.dataset.type].join(' ')
                    )) || /ppt|screen|desktop|slide/i.test(v.currentSrc.split('?')[0].split('/').pop()),
                  src: v.mediaKeys ? '' : v.currentSrc,
                  w: v.videoWidth,
                  h: v.videoHeight,
                  d: Number.isFinite(v.duration) ? v.duration : 0,
                  muted: Boolean(v.muted),
                  paused: Boolean(v.paused),
                  readyState: Number(v.readyState || 0),
                  hasAudioHint,
                };
              })
            """
            items = client.call("Runtime.evaluate", dict(expression=script, contextId=context,
                                                        returnByValue=True), sid)["result"]["value"]
    except Problem:
        raise
    except Exception:
        raise Problem(CAMPUS_HINT + "课程页读取失败，请保持播放器打开") from None
    result = []
    for item in items:
        try:
            _path(item["src"])
        except Problem:
            continue
        result.append(Track(
            item["i"], item["w"], item["h"], item["d"],
            item["i"] == player["index"], item["src"],
            muted=bool(item.get("muted", False)),
            paused=bool(item.get("paused", False)),
            has_audio_hint=item.get("hasAudioHint"),
            ready_state=int(item.get("readyState") or 0),
            is_slides=bool(item.get("slides")),
        ))
    return result


def resolve_tracks(browser, tab_id):
    """Probe requested tab first; if it is the library list tab or stale,
    fall back when there is a single open playback tab (rank >= 2) with tracks."""
    try:
        found = tracks(browser, tab_id) if tab_id else []
    except Problem:
        found = []
    if found:
        return tab_id, found
    candidates = []
    for item in browser.tabs().get("tabs", []):
        cid = item.get("id")
        if not cid or cid == tab_id or item.get("rank", 0) < 2:
            continue
        try:
            tr = tracks(browser, cid)
        except Problem:
            continue
        if tr:
            candidates.append((cid, tr))
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise Problem("当前选中的是「课程列表页」而非播放页，且打开了多个录播页，请在下拉框中选择对应的「录播播放页」")
    return tab_id, []


BLOCK = 1024 * 1024
WORKERS = 3


def _block(conn, path, first, last, identity, cancelled, host="ylbvod58.cpu.edu.cn"):
    headers = {"Range": f"bytes={first}-{last}", "Accept-Encoding": "identity"}
    if identity:
        headers["If-Range"] = identity[1]
    last_exc = None
    for attempt in range(3):
        if cancelled():
            raise Problem("下载已取消")
        try:
            conn.request("GET", path, headers=headers)
            with conn.getresponse() as res:
                if res.status != 206:
                    raise Problem(CAMPUS_HINT + f"学校媒体服务未提供分段数据（HTTP {res.status}），请导入本地视频")
                if res.headers.get_content_type() != "video/mp4":
                    raise Problem(CAMPUS_HINT + "未收到 MP4 媒体数据")
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", res.getheader("Content-Range", ""))
                if not match:
                    raise Problem(CAMPUS_HINT + "视频响应缺少有效的分段位置")
                begin, end, total = map(int, match.groups())
                if not 0 < total <= LIMIT:
                    raise Problem("视频大小不在 8 GiB 限制内")
                tag = res.getheader("ETag", "")
                validator = tag if tag.startswith('"') else res.getheader("Last-Modified")
                if not validator or (identity and identity != (total, validator)):
                    raise Problem(CAMPUS_HINT + "无法确认分段属于同一视频，请重新选择课程")
                if begin != first or end != min(last, total - 1) or res.length != end - begin + 1:
                    raise Problem(CAMPUS_HINT + "视频分段位置或长度不符")
                data = res.read()
                if len(data) != end - begin + 1:
                    raise http.client.IncompleteRead(data)
                if not first and data[4:8] != b"ftyp":
                    raise Problem(CAMPUS_HINT + "响应不是标准 MP4")
                return data, (total, validator)
        except (OSError, http.client.HTTPException) as exc:
            last_exc = exc
            conn.close()
            if attempt < 2:
                time.sleep(attempt + 1)
    if isinstance(last_exc, TimeoutError) and fake_ip_hijacked(host):
        raise Problem(CAMPUS_HINT + "连接学校媒体服务超时：检测到虚拟网卡代理（如 FlClash TUN · 198.18.x.x）拦截了校园内网视频源，"
                      "请在 FlClash 中关闭虚拟网卡，或将 *.cpu.edu.cn 与 192.168.0.0/16 设为直连（DIRECT）后重试")
    raise Problem(CAMPUS_HINT + "视频传输中断，重试后仍无法完成")


def _transfer(track, out, progress, cancelled):
    host, port, path = _parse_vod(track._src)
    deadline = time.monotonic() + 3600
    with ExitStack() as stack:
        connections = [stack.enter_context(closing(http.client.HTTPSConnection(
            host, port, timeout=15))) for _ in range(WORKERS)]
        first, identity = _block(connections[0], path, 0, BLOCK - 1, None, cancelled, host)
        total = identity[0]
        if shutil.disk_usage(Path(out.name).parent).free < total + 128 * 1024**2:
            raise Problem("下载目录可用空间不足")
        out.write(first)
        progress(out.tell(), total)
        # Keep each connection busy even when an earlier range stalls.
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=WORKERS))
        pending = {}
        completed = len(first)
        chunk = 4 * BLOCK if total >= 64 * 1024**2 else BLOCK
        starts = iter(range(BLOCK, total, chunk))

        def submit(conn):
            start = next(starts, None)
            if start is not None:
                task = pool.submit(_block, conn, path, start, min(total, start + chunk) - 1,
                                   identity, cancelled, host)
                pending[task] = (conn, start)

        for conn in connections:
            submit(conn)
        while pending:
            ready, _ = wait(pending, return_when=FIRST_COMPLETED)
            for task in ready:
                conn, start = pending.pop(task)
                data, _ = task.result()
                if cancelled() or time.monotonic() >= deadline:
                    raise Problem(CAMPUS_HINT + "下载已取消或超时")
                out.seek(start)
                out.write(data)
                completed += len(data)
                progress(completed, total)
                submit(conn)
        return total


def verify(path, expected_duration):
    import av

    try:
        with path.open("rb") as src, av.open(src, format="mov", options={"protocol_whitelist": "none"}) as media:
            if not media.streams.video or not media.duration:
                raise Problem("视频没有有效画面或时长")
            duration = media.duration / av.time_base
            if expected_duration and abs(duration - expected_duration) > 3:
                raise Problem("下载视频与播放器时长不符")
            video = media.streams.video[0]
            if not 0 < video.width * video.height <= 16000000:
                raise Problem("不支持该视频尺寸")
            for position in (0, max(0, duration - 2)):
                media.seek(int(position * av.time_base))
                if next(media.decode(video), None) is None:
                    raise Problem("视频首尾解码失败")
            return dict(duration=duration, audio=bool(media.streams.audio),
                        width=video.width, height=video.height)
    except av.FFmpegError:
        raise Problem("MP4 解码失败，请导入本地视频") from None


def make_range_fetcher(track, *, cancelled=lambda: False):
    """Return a context-managed range fetcher using the exact same host/HTTPS/206 guards as _block."""
    host, port, path = _parse_vod(track._src)
    conn = http.client.HTTPSConnection(host, port, timeout=15)

    def fetch(first, last, identity):
        return _block(conn, path, first, last, identity, cancelled, host)

    def close():
        try:
            conn.close()
        except Exception:
            pass

    return fetch, close


def download(track, folder, *, progress=lambda done, total: None, cancelled=lambda: False, reuse_existing=False):
    """Use an exclusive partial file. Publish only after size and decode checks."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"lecture-{track.key}.mp4"
    if dest.exists():
        if reuse_existing:
            verify(dest, track.duration)
            size = dest.stat().st_size
            progress(size, size)
            return dest
        raise Problem("本地已有同一视频，未覆盖")
    part = dest.with_suffix(".part")
    try:
        stream = part.open("xb")
    except FileExistsError:
        raise Problem("此视频正在下载或有未清理的临时文件") from None
    try:
        with stream:
            total = _transfer(track, stream, progress, cancelled)
        if part.stat().st_size != total or cancelled():
            raise Problem("下载不完整或已取消")
        verify(part, track.duration)
        if dest.exists():
            raise Problem("本地已有同名文件，未覆盖")
        part.rename(dest)
        return dest
    except OSError:
        raise Problem(CAMPUS_HINT + "下载失败，请检查网络、磁盘或目录权限") from None
    finally:
        part.unlink(missing_ok=True)


def fetch_selected(browser, tab_id, key, folder, **options):
    """Re-resolve immediately before download, rejecting stale UI selections."""
    for track in tracks(browser, tab_id):
        if track.key == key:
            return download(track, folder, **options)
    raise Problem("课程已切换或媒体地址失效，请重新选择")


def fetch_and_import(browser, tab_id, key, folder, engine, course, preset, state, *, cancelled=lambda: False):
    """Blocking worker entry. Caller owns the same exclusivity lock as /api/file."""
    from .engine import course_name
    from .presets import PRESETS
    from .video import import_video

    course = course_name(course)
    if preset not in PRESETS:
        raise Problem("未知学科预设")
    if engine.status()["recording"] or engine.auto_generating:
        raise Problem("请先结束录制或生成任务")

    def report(n, total):
        state["importing"] = f"下载课程视频 {n / total:.1%}"

    try:
        path = fetch_selected(browser, tab_id, key, folder, progress=report, cancelled=cancelled)
        if cancelled():
            raise Problem("已取消导入，下载的 MP4 已保留")
        with path.open("rb") as f:
            return import_video(engine, {"course": course, "preset": preset}, state, f, path.stat().st_size)
    finally:
        state.pop("importing", None)


def main():
    import argparse
    from .browser import BrowserManager

    parser = argparse.ArgumentParser(description="从已授权的云课堂播放器保存 MP4，不读取浏览器登录凭据")
    parser.add_argument("--profile", type=Path, default=Path(__file__).resolve().parents[1] / "data/browser_profile")
    parser.add_argument("--output", type=Path, default=Path.home() / "Downloads/LectureDesk")
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--choose", action="store_true", help="从列表选择一条视频保存")
    select.add_argument("--key", help="保存指定画面。省略时只列出已打开课程的可用画面")
    args = parser.parse_args()
    browser = BrowserManager(args.profile)
    if not browser._alive():
        raise Problem("请先使用「拾课」打开专用浏览器，选好已授权的录播课")
    choices = {}
    for page in browser._pages():
        if urlsplit(page["url"]).hostname not in ("ylb.cpu.edu.cn", "skt.cpu.edu.cn"):
            continue
        for track in tracks(browser, page["id"]):
            choices[track.key] = (page["id"], track)
    if not choices:
        raise Problem("未找到支持的 MP4，请打开课程播放器或导入本地视频")
    if not args.key:
        for i, (key, (_, track)) in enumerate(choices.items(), 1):
            role = "主画面" if track.primary else "其他画面"
            print(f"{i:2}. {key}  {role} #{track.index+1}  {track.width}×{track.height}  {track.duration:.1f} 秒")
        if not args.choose:
            print("再次运行时加 --key 和对应的 24 位标识，或用 --choose 选择")
            return
        answer = input("请选择获准保存的画面序号（直接回车取消）：").strip()
        if not answer:
            return
        if answer not in {str(i) for i in range(1, len(choices) + 1)}:
            raise Problem("序号无效")
        args.key = list(choices)[int(answer) - 1]
    if args.key not in choices:
        raise Problem("未找到该画面，请重新列出可用视频")

    last = -1

    def report(n, total):
        nonlocal last
        percent = n * 100 // total
        if percent != last:
            print(f"下载 {percent}%  {n/1e6:.1f}/{total/1e6:.1f} MB", flush=True)
            last = percent

    tab_id, _ = choices[args.key]
    path = fetch_selected(browser, tab_id, args.key, args.output, progress=report)
    print(f"已保存 {path}\n在「拾课」点击「选择本地 MP4」即可离线解析。")


if __name__ == "__main__":
    try:
        main()
    except Problem as exc:
        raise SystemExit(str(exc)) from None
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("下载已取消") from None
    except OSError:
        raise SystemExit("请检查浏览器、磁盘空间和文件夹写入权限") from None
