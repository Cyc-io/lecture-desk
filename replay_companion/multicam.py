"""Multi-camera smart identification for cloud classroom and local multi-MP4 courses.
Never assumes resolution or muted state alone proves which track is PPT."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence


from .capture import Board
from .fast_media import _is_real_video_stream, _open_media_container, probe_media
from .offline_video import Track
from .provider import Problem


def _frame_text_density(gray: np.ndarray) -> float:
    """Estimate slide/text visual density using edge density + high-contrast horizontal structure."""
    import cv2
    import numpy as np

    small = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
    edges = cv2.Canny(small, 60, 150)
    edge_ratio = float(np.mean(edges > 0))
    # PPT slides tend to have clean light/dark uniform regions with sharp text strokes
    hist = cv2.calcHist([small], [0], None, [32], [0, 256]).flatten()
    hist /= max(hist.sum(), 1.0)
    dominant_bg = float(np.sort(hist)[-3:].sum())
    return round(min(1.0, edge_ratio * 2.5 + dominant_bg * 0.35), 4)


def analyze_local_cameras(paths: Sequence[str | Path]) -> dict[str, Any]:
    """Analyze 1..N local audio/video files using real stream probing + sparse visual sampling."""
    import av
    import cv2
    import numpy as np

    analyzed: list[dict[str, Any]] = []
    for idx, raw_path in enumerate(paths):
        p = Path(raw_path)
        info: dict[str, Any] = {
            "key": f"local-{idx + 1}",
            "index": idx,
            "label": f"媒体 {idx + 1} · {p.name}",
            "fileName": p.name,
            "mediaType": "video",
            "containerFormat": "",
            "width": 0,
            "height": 0,
            "duration": 0.0,
            "hasAudio": False,
            "hasVideo": False,
            "audioRms": 0.0,
            "textDensity": 0.0,
            "slideStability": 0.0,
            "changeFrequency": 0.0,
            "valid": False,
        }
        try:
            probed = probe_media(p)
            info["duration"] = probed["duration"]
            info["hasAudio"] = probed["hasAudio"]
            info["hasVideo"] = probed["hasVideo"]
            info["mediaType"] = probed["mediaType"]
            info["containerFormat"] = probed["containerFormat"]
            info["width"] = probed["width"]
            info["height"] = probed["height"]
            info["valid"] = bool(probed["hasVideo"])
            info["label"] = (
                f"音频 {idx + 1} · {p.name}"
                if probed["mediaType"] == "audio"
                else f"视频 {idx + 1} · {p.name}"
            )
            with p.open("rb") as f, _open_media_container(f) as media:
                dur = probed["duration"]
                v_streams = [s for s in media.streams.video if _is_real_video_stream(s)]
                if v_streams:
                    vs = v_streams[0]
                    # Sample up to 4 sparse timestamps to gauge text density & stability
                    points = [dur * r for r in (0.15, 0.4, 0.65, 0.85)] if dur > 2 else [0.0]
                    thumbs: list[np.ndarray] = []
                    densities: list[float] = []
                    for pt in points:
                        try:
                            media.seek(int(max(0.0, pt) * av.time_base), backward=True, any_frame=False)
                        except av.FFmpegError:
                            pass
                        frame = next(media.decode(vs), None)
                        if frame is not None:
                            gray = cv2.cvtColor(frame.to_ndarray(format="bgr24"), cv2.COLOR_BGR2GRAY)
                            densities.append(_frame_text_density(gray))
                            thumbs.append(cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA))
                    if densities:
                        info["textDensity"] = round(float(np.mean(densities)), 4)
                    if len(thumbs) >= 2:
                        diffs = [float(Board.diff(thumbs[i], thumbs[i - 1])) for i in range(1, len(thumbs))]
                        avg_diff = float(np.mean(diffs))
                        info["changeFrequency"] = round(avg_diff, 4)
                        # Slides have discrete page jumps (moderate diff, mostly stable) vs noisy camera
                        info["slideStability"] = round(max(0.0, 1.0 - min(1.0, avg_diff * 2.0)), 4)
                if media.streams.audio:
                    a_stream = media.streams.audio[0]
                    try:
                        media.seek(0)
                    except av.FFmpegError:
                        pass
                    rms_vals: list[float] = []
                    count = 0
                    for frame in media.decode(a_stream):
                        arr = frame.to_ndarray().astype(np.float32)
                        if arr.size:
                            rms_vals.append(float(np.sqrt(np.mean(arr ** 2))))
                        count += 1
                        if count >= 20:
                            break
                    if rms_vals:
                        info["audioRms"] = round(float(np.mean(rms_vals)), 5)
        except (OSError, av.FFmpegError, Problem):
            pass
        analyzed.append(info)

    audio_rec, slide_rec, notes = _score_cameras(analyzed, has_visual_metrics=True)
    return {
        "tracks": analyzed,
        "recommendedAudio": audio_rec,
        "recommendedSlide": slide_rec,
        "notes": notes,
    }


def analyze_cloud_tracks(cloud_tracks: Sequence[Track]) -> dict[str, Any]:
    """Build transparent multi-camera recommendations from read-only cloud Track probes.
    Explicitly avoids assuming resolution or muted state alone proves PPT."""
    items: list[dict[str, Any]] = []
    for idx, tr in enumerate(cloud_tracks):
        pub = tr.public()
        pub["label"] = f"视频 {idx + 1} ({tr.width}×{tr.height}{' · 主播放器' if tr.primary else ''})"
        if pub.get("isSlides"):
            pub["label"] += " · PPT 视角"
        pub["hasAudio"] = tr.has_audio_hint if tr.has_audio_hint is not None else (not tr.muted)
        items.append(pub)
    audio_rec, slide_rec, notes = _score_cameras(items, has_visual_metrics=False)
    return {
        "tracks": items,
        "recommendedAudio": audio_rec,
        "recommendedSlide": slide_rec,
        "notes": notes,
    }


def _score_cameras(tracks: list[dict[str, Any]], *, has_visual_metrics: bool) -> tuple[str | None, str | None, list[str]]:
    if not tracks:
        return None, None, ["未检测到可用视频流"]
    if len(tracks) == 1:
        only = tracks[0]["key"]
        if tracks[0].get("mediaType") == "audio":
            return only, None, ["检测到纯音频文件，将自动跳过视频抽帧与 OCR，直接转写语音并整理笔记。"]
        return only, only, ["当前仅检测到 1 路视频，音频与 PPT 画面默认均使用该路。"]

    notes: list[str] = []

    def audio_score(item: dict[str, Any]) -> tuple:
        has_audio = 1 if item.get("hasAudio") else 0
        rms = float(item.get("audioRms") or 0.0)
        unmuted = 1 if not item.get("muted", False) else 0
        primary = 1 if item.get("primary", False) else 0
        dur = float(item.get("duration") or 0.0)
        return (has_audio, 1 if rms > 0.001 else 0, unmuted, primary, dur)

    audio_best = max(tracks, key=audio_score)
    audio_key = audio_best["key"]

    if has_visual_metrics:
        def slide_score(item: dict[str, Any]) -> tuple:
            # Combine text/edge density, slide stability, and resolution (never resolution alone!)
            density = float(item.get("textDensity") or 0.0)
            stability = float(item.get("slideStability") or 0.0)
            pixels = int(item.get("width") or 0) * int(item.get("height") or 0)
            # Moderate resolution preference only as tie-breaker after content signals
            content_score = density * 0.65 + stability * 0.35
            return (round(content_score, 3), 1 if pixels >= 640 * 480 else 0, float(item.get("duration") or 0.0))

        slide_best = max(tracks, key=slide_score)
        slide_key = slide_best["key"]
        notes.append(
            f"已综合音轨能量、画面文字密度与页面稳定性：推荐「{audio_best['label']}」作为音频源，"
            f"「{slide_best['label']}」作为 PPT 画面源（您可随时手动切换并设置时间偏移校正）。"
        )
    else:
        # Cloud browser probe cannot read cross-origin pixels reliably; be honest and let user confirm!
        marked = next((t for t in tracks if t.get("isSlides")), None)
        if marked:
            return audio_key, marked["key"], ["已识别课件视角，PPT 分析优先使用该画面。"]
        slide_best = next((t for t in tracks if t.get("primary")), tracks[0])
        slide_key = slide_best["key"]
        notes.append(
            "检测到多路云课堂视频。仅凭分辨率或静音属性不能确认哪一路一定是 PPT 画面，"
            "已默认选中主播放器；如 PPT 在辅助机位，请在高级选项中手动指定画面来源，系统仅下载所选机位。"
        )
    return audio_key, slide_key, notes
