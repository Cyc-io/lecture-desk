"""Slide deck extraction ("提取课件") from existing high-res keyframes + OCR.

Produces a curated chronological slide deck manifest (video-frame compilation,
never claiming to recover original editable PPTX) and exports:
  1. Pure slides PDF (pure-Python JPEG-wrapped PDF, aspect-ratio preserved, bounded size)
  2. Slides + aligned classroom explanation PDF (offline isolated Chromium print-to-PDF)

Design invariants:
  - Reuses existing ``board-*.jpg``, ``ocr.json``, ``transcript.json``, ``timeline.json``, ``chapters.json``
    and NEVER re-decodes the video.
  - No 8-image cap; keeps fuller versions of progressive animations and meaningful annotations.
  - Preserves contextual revisits when an earlier slide reappears in a later chapter or after a long gap.
  - Default mode is safe full-frame deduplication (auto_crop=False); optional conservative PPT ROI
    auto-crop can be toggled by the user.
  - Supports user preview & page exclusion persisted in ``slide_deck.json``.
"""
from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


from .exporters.common import (
    ExportError,
    output_root,
    publish_unique,
    session_metadata,
    temporary_file,
    timestamp_label,
)
from .exporters.pdf import find_browser
from .intelligence.chapters import load_chapters
from .timeline import load_timeline, map_recorded_to_video

BOARD_RE = re.compile(r"^board-(\d{1,16})\.jpg$")
DECK_MANIFEST_NAME = "slide_deck.json"
DECK_DISCLAIMER = "视频画面整理版（根据课堂视频实际出现画面整理，非原始可编辑 PPT，未由 AI 凭空补全）"


def _read_bgr(path: Path) -> Optional[np.ndarray]:
    import cv2
    import numpy as np

    try:
        raw = np.fromfile(str(path), dtype=np.uint8)
        if raw.size == 0:
            return None
        return cv2.imdecode(raw, cv2.IMREAD_COLOR)
    except OSError:
        return None


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _save_json_atomic(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _normalize_text_tokens(text: str) -> set[str]:
    clean = re.sub(r"\s+", "", (text or "").lower())
    clean = re.sub(r"[^\w\u4e00-\u9fff]", "", clean)
    if not clean:
        return set()
    tokens: set[str] = set()
    # Chinese character bigrams + English/number words
    for word in re.findall(r"[a-z0-9]{2,}", clean):
        tokens.add(word)
    cjk = re.findall(r"[\u4e00-\u9fff]+", clean)
    for run in cjk:
        if len(run) == 1:
            tokens.add(run)
        else:
            for i in range(len(run) - 1):
                tokens.add(run[i:i + 2])
    return tokens


def _text_similarity(a: str, b: str) -> tuple[float, float]:
    """Return (jaccard, containment_of_a_in_b)."""
    ta = _normalize_text_tokens(a)
    tb = _normalize_text_tokens(b)
    if not ta or not tb:
        return 0.0, 0.0
    inter = len(ta & tb)
    union = len(ta | tb)
    return inter / max(1, union), inter / max(1, len(ta))


def _frame_metrics(bgr: np.ndarray) -> dict[str, Any]:
    """Compute grayscale thumbnail, masked comparison thumbnail, sharpness, blank/webcam heuristics."""
    import cv2
    import numpy as np

    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    thumb = cv2.resize(gray, (320, 180), interpolation=cv2.INTER_AREA)
    # Mask bottom 7% (player controls / progress bar) and top 3% for stable comparison
    roi_y0 = int(180 * 0.03)
    roi_y1 = int(180 * 0.93)
    core = thumb[roi_y0:roi_y1, :]

    mean_lum = float(core.mean())
    std_lum = float(core.std())
    sharpness = float(cv2.Laplacian(core, cv2.CV_32F).var())

    # Edge density (slides with text/diagrams have crisp edges)
    edges = cv2.Canny(core, 60, 150)
    edge_ratio = float(np.count_nonzero(edges)) / float(edges.size)

    # Blank / solid / black screen check
    is_blank = (mean_lum < 14.0 and std_lum < 7.0) or (std_lum < 3.5 and sharpness < 2.5)

    # Pure teacher-webcam heuristic (YCrCb skin-tone ratio + lack of crisp slide edges/uniform bright background)
    small_bgr = cv2.resize(bgr, (160, 90), interpolation=cv2.INTER_AREA)
    ycrcb = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2YCrCb)
    cr = ycrcb[:, :, 1]
    cb = ycrcb[:, :, 2]
    skin_mask = (cr >= 133) & (cr <= 173) & (cb >= 77) & (cb <= 127)
    skin_ratio = float(np.count_nonzero(skin_mask)) / float(skin_mask.size)
    # Uniform light/dark slide background share
    hist = cv2.calcHist([core], [0], None, [32], [0, 256]).ravel()
    dominant_bin_ratio = float(hist.max()) / max(1.0, float(core.size))
    is_likely_webcam = (skin_ratio >= 0.22 and dominant_bin_ratio < 0.65 and edge_ratio < 0.05)

    # Foreground ink / content mass (pixels differing from dominant background luminance)
    dom_bin = int(np.argmax(hist))
    bg_lum = dom_bin * 8.0 + 4.0
    ink_ratio = float(np.count_nonzero(np.abs(core.astype(np.float32) - bg_lum) > 26.0)) / float(core.size)

    return {
        "width": int(w),
        "height": int(h),
        "thumb": thumb,
        "core": core,
        "mean_lum": mean_lum,
        "std_lum": std_lum,
        "sharpness": sharpness,
        "edge_ratio": edge_ratio,
        "ink_ratio": ink_ratio,
        "is_blank": is_blank,
        "is_likely_webcam": is_likely_webcam,
        "dominant_bin_ratio": dominant_bin_ratio,
    }


def _masked_diff(core_a: np.ndarray, core_b: np.ndarray) -> tuple[float, float]:
    """Compare two slide core thumbnails ignoring small PIP corner webcam overlays.

    Returns (overall_diff_ratio, added_content_ratio_in_b).
    """
    import cv2
    import numpy as np

    diff = cv2.absdiff(core_a, core_b)
    # Ignore small top-right or bottom-right PIP region (18% x 22%) if the rest of the frame is static
    h, w = diff.shape[:2]
    mask = np.ones((h, w), dtype=bool)
    pip_h, pip_w = int(h * 0.22), int(w * 0.18)
    # Check non-PIP area first
    non_pip_mask = mask.copy()
    non_pip_mask[:pip_h, w - pip_w:] = False
    non_pip_mask[h - pip_h:, w - pip_w:] = False

    non_pip_changed = float(np.count_nonzero(diff[non_pip_mask] > 20)) / max(1, int(np.count_nonzero(non_pip_mask)))
    full_changed = float(np.count_nonzero(diff > 20)) / float(diff.size)
    # If the main area barely changed (<1.2%) while only a corner PIP moved, use non-PIP diff
    effective_diff = non_pip_changed if non_pip_changed < 0.012 else full_changed

    # Measure directional change: how many pixels changed where B has higher edge/contrast than A
    edge_a = cv2.Canny(core_a, 50, 140)
    edge_b = cv2.Canny(core_b, 50, 140)
    new_edges_b = int(np.count_nonzero((edge_b > 0) & (edge_a == 0) & non_pip_mask))
    lost_edges_a = int(np.count_nonzero((edge_a > 0) & (edge_b == 0) & non_pip_mask))
    total_edges_a = max(1, int(np.count_nonzero((edge_a > 0) & non_pip_mask)))
    # Positive when B preserves almost all of A's edges and adds new ones (progressive animation/annotation)
    preserved_ratio = 1.0 - (lost_edges_a / total_edges_a)
    added_ratio = new_edges_b / max(1, int(np.count_nonzero(non_pip_mask)))
    return effective_diff, (added_ratio if preserved_ratio >= 0.72 else -1.0)


def detect_ppt_crop_box(bgr: np.ndarray) -> Optional[tuple[int, int, int, int]]:
    """Conservatively detect the rectangular PPT slide region (x1, y1, x2, y2).

    Only crops when a clean letterbox/pillarbox or split-screen slide rectangle is
    confidently identified (35%–96% of frame area). Otherwise returns None so edge
    formulas and blackboard notes are never accidentally cut off.
    """
    import cv2
    import numpy as np

    h, w = bgr.shape[:2]
    if h < 120 or w < 160:
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    # Step 1: Trim dark/uniform letterbox or pillarbox bars + bottom player control strip
    row_means = gray.mean(axis=1)
    row_stds = gray.std(axis=1)
    col_means = gray.mean(axis=0)
    col_stds = gray.std(axis=0)

    def _is_bar(mean_v: float, std_v: float) -> bool:
        return (mean_v < 24.0 and std_v < 14.0) or (mean_v < 45.0 and std_v < 6.0)

    y1 = 0
    while y1 < int(h * 0.25) and _is_bar(float(row_means[y1]), float(row_stds[y1])):
        y1 += 1
    y2 = h
    while y2 > int(h * 0.75) and _is_bar(float(row_means[y2 - 1]), float(row_stds[y2 - 1])):
        y2 -= 1
    x1 = 0
    while x1 < int(w * 0.30) and _is_bar(float(col_means[x1]), float(col_stds[x1])):
        x1 += 1
    x2 = w
    while x2 > int(w * 0.70) and _is_bar(float(col_means[x2 - 1]), float(col_stds[x2 - 1])):
        x2 -= 1

    # Step 2: Check for a clean side-by-side teacher camera pane on the right (20%–36% width)
    # separated by a dark vertical gutter or sharp brightness drop
    cur_w = x2 - x1
    cur_h = y2 - y1
    if cur_w > 320 and cur_h > 180:
        sub = gray[y1:y2, x1:x2]
        # Look for a vertical dark divider between 62% and 82% of width
        scan_l = int(cur_w * 0.62)
        scan_r = int(cur_w * 0.82)
        col_m = sub.mean(axis=0)
        col_s = sub.std(axis=0)
        dark_cols = [c for c in range(scan_l, scan_r) if col_m[c] < 32.0 and col_s[c] < 18.0]
        if len(dark_cols) >= 3:
            split_c = dark_cols[0]
            left_mean = float(sub[:, :split_c].mean())
            right_bgr = bgr[y1:y2, x1 + split_c:x2]
            right_ycrcb = cv2.cvtColor(cv2.resize(right_bgr, (80, 80)), cv2.COLOR_BGR2YCrCb)
            r_skin = float(np.count_nonzero(
                (right_ycrcb[:, :, 1] >= 133) & (right_ycrcb[:, :, 1] <= 173)
                & (right_ycrcb[:, :, 2] >= 77) & (right_ycrcb[:, :, 2] <= 127)
            )) / 6400.0
            if left_mean > 110.0 and (r_skin > 0.12 or float(sub[:, split_c:].mean()) < left_mean - 40.0):
                x2 = x1 + split_c

    # Conservative padding so formulas near edges are never clipped
    pad_x = max(2, int(w * 0.005))
    pad_y = max(2, int(h * 0.005))
    x1 = max(0, x1 - pad_x)
    y1 = max(0, y1 - pad_y)
    x2 = min(w, x2 + pad_x)
    y2 = min(h, y2 + pad_y)

    area_ratio = ((x2 - x1) * (y2 - y1)) / float(w * h)
    # Only apply if meaningful trim occurred (<= 96% area) and still a valid slide (>= 35% area)
    if 0.35 <= area_ratio <= 0.96 and (x2 - x1) >= 240 and (y2 - y1) >= 135:
        return (int(x1), int(y1), int(x2), int(y2))
    return None


def compress_slide_image(
    source: Path,
    *,
    crop_box: Optional[tuple[int, int, int, int]] = None,
    max_long_edge: int = 1600,
    jpeg_quality: int = 85,
) -> tuple[bytes, int, int]:
    """Read slide image, optionally apply crop_box, resize keeping exact aspect ratio, encode JPEG."""
    from PIL import Image
    from PIL import ImageOps

    max_edge = max(400, min(3200, int(max_long_edge)))
    quality = max(55, min(95, int(jpeg_quality)))
    try:
        with Image.open(source) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            if crop_box is not None:
                x1, y1, x2, y2 = crop_box
                x1 = max(0, min(im.width - 1, int(x1)))
                y1 = max(0, min(im.height - 1, int(y1)))
                x2 = max(x1 + 1, min(im.width, int(x2)))
                y2 = max(y1 + 1, min(im.height, int(y2)))
                im = im.crop((x1, y1, x2, y2))
            w, h = im.size
            long_edge = max(w, h)
            if long_edge > max_edge:
                scale = max_edge / float(long_edge)
                new_w = max(1, int(round(w * scale)))
                new_h = max(1, int(round(h * scale)))
                im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
                w, h = im.size
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue(), w, h
    except (OSError, ValueError) as exc:
        raise ExportError(f"无法读取课件图片 {source.name}：{exc}") from exc


def _parse_transcript_entries(session_dir: Path, timeline: list[dict[str, Any]], source_type: str) -> list[tuple[float, str]]:
    raw = _load_json(session_dir / "transcript.json", [])
    if not isinstance(raw, list):
        return []
    entries: list[tuple[float, str]] = []
    for item in raw:
        ts: Optional[float] = None
        text = ""
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("content") or "").strip()
            if item.get("originalTime") is not None:
                try:
                    ts = float(item["originalTime"])
                except (TypeError, ValueError):
                    ts = None
            if ts is None:
                raw_t = item.get("timestamp", item.get("start"))
                if raw_t is not None:
                    try:
                        ts = float(raw_t)
                    except (TypeError, ValueError):
                        ts = None
                elif item.get("timestampMs") is not None:
                    try:
                        ts = float(item["timestampMs"]) / 1000.0
                    except (TypeError, ValueError):
                        ts = None
        elif isinstance(item, str):
            m = re.match(r"^\s*\[([0-9]+(?:\.[0-9]+)?)s\]\s*(.*)$", item)
            if m:
                ts = float(m.group(1))
                text = m.group(2).strip()
            else:
                text = item.strip()
        if not text:
            continue
        if ts is None:
            ts = 0.0
        elif timeline and source_type == "browser":
            mapped = map_recorded_to_video(ts, timeline)
            if mapped is not None:
                ts = mapped
        entries.append((max(0.0, ts), text))
    entries.sort(key=lambda pair: pair[0])
    return entries


def _chapter_for_time(t_sec: float, chapters: list[dict[str, Any]]) -> str:
    title = ""
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        try:
            start = float(ch.get("startSec", ch.get("start_sec", 0)))
        except (TypeError, ValueError):
            continue
        if t_sec >= start - 0.5:
            title = str(ch.get("title") or "").strip()
        else:
            break
    return title


def _ocr_map_for_session(session_dir: Path) -> dict[str, str]:
    raw = _load_json(session_dir / "ocr.json", [])
    mapping: dict[str, str] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("file"):
                mapping[str(item["file"])] = str(item.get("text") or "").strip()
    return mapping


def _align_transcript_to_slides(
    slides: list[dict[str, Any]],
    transcript_entries: list[tuple[float, str]],
) -> None:
    """Attach the classroom transcript spoken during each slide's active time window."""
    if not slides:
        return
    for idx, slide in enumerate(slides):
        start_t = float(slide.get("originalTime", slide["timestampMs"] / 1000.0))
        if idx + 1 < len(slides):
            end_t = float(slides[idx + 1].get("originalTime", slides[idx + 1]["timestampMs"] / 1000.0))
        else:
            end_t = float("inf")
        lines = [
            f"[{timestamp_label(t * 1000)}] {txt}"
            for t, txt in transcript_entries
            if (start_t - 1.0) <= t < end_t
        ]
        if idx == 0 and not lines and transcript_entries:
            # Include brief intro lines before the very first slide
            lines = [
                f"[{timestamp_label(t * 1000)}] {txt}"
                for t, txt in transcript_entries
                if t < end_t
            ]
        slide["transcriptLines"] = lines
        joined = " ".join(txt for t, txt in transcript_entries if (start_t - 1.0) <= t < end_t)
        slide["transcriptSnippet"] = (joined[:220] + "…") if len(joined) > 220 else joined


def extract_slide_deck(
    session_dir: Path,
    *,
    auto_crop: bool = False,
    rebuild: bool = False,
    max_long_edge: int = 1600,
    jpeg_quality: int = 85,
) -> dict[str, Any]:
    """Build or load the curated chronological slide deck manifest from existing keyframes."""
    import numpy as np

    session_dir = Path(session_dir)
    manifest_path = session_dir / DECK_MANIFEST_NAME
    existing = _load_json(manifest_path, None)

    board_files = sorted(
        (p for p in session_dir.glob("board-*.jpg") if BOARD_RE.fullmatch(p.name) and not p.is_symlink()),
        key=lambda p: int(BOARD_RE.fullmatch(p.name).group(1)),
    )
    source_sig = [f"{p.name}:{p.stat().st_size}" for p in board_files]

    if (
        not rebuild
        and isinstance(existing, dict)
        and existing.get("sourceSignature") == source_sig
        and bool(existing.get("autoCrop", False)) == bool(auto_crop)
    ):
        return existing

    # Preserve previous user manual removals if rebuilding with same files
    prev_removed: set[str] = set()
    if isinstance(existing, dict) and isinstance(existing.get("slides"), list):
        for s in existing["slides"]:
            if isinstance(s, dict) and s.get("removed") and s.get("sourceFile"):
                prev_removed.add(str(s["sourceFile"]))

    session_meta = _load_json(session_dir / "session.json", {})
    source_type = str(session_meta.get("source") or "")
    timeline = load_timeline(session_dir)
    chapters = load_chapters(session_dir).get("chapters") or []
    ocr_by_file = _ocr_map_for_session(session_dir)
    transcript_entries = _parse_transcript_entries(session_dir, timeline, source_type)

    analyzed: list[dict[str, Any]] = []
    skipped_blank = 0
    skipped_webcam = 0
    skipped_blur = 0
    skipped_duplicate = 0
    progressive_replaced = 0

    for path in board_files:
        m = BOARD_RE.fullmatch(path.name)
        if not m:
            continue
        ts_ms = int(m.group(1))
        recorded_sec = ts_ms / 1000.0
        orig_sec = recorded_sec
        if timeline and source_type == "browser":
            mapped = map_recorded_to_video(recorded_sec, timeline)
            if mapped is not None:
                orig_sec = mapped
        bgr = _read_bgr(path)
        if bgr is None:
            continue
        metrics = _frame_metrics(bgr)
        ocr_text = ocr_by_file.get(path.name, "")
        if metrics["is_blank"] and not ocr_text:
            skipped_blank += 1
            continue
        analyzed.append({
            "path": path,
            "file": path.name,
            "timestampMs": ts_ms,
            "originalTime": round(orig_sec, 2),
            "chapterTitle": _chapter_for_time(orig_sec, chapters),
            "ocrText": ocr_text,
            "metrics": metrics,
            "bgr_shape": (metrics["height"], metrics["width"]),
        })

    # Only filter likely-webcam frames if there are also non-webcam slide frames
    has_real_slides = any(not item["metrics"]["is_likely_webcam"] or bool(item["ocrText"]) for item in analyzed)
    filtered_candidates: list[dict[str, Any]] = []
    for item in analyzed:
        if has_real_slides and item["metrics"]["is_likely_webcam"] and not item["ocrText"]:
            skipped_webcam += 1
            continue
        filtered_candidates.append(item)

    # Sharpness baseline for dropping extreme transition blur when sharper frames exist
    sharp_vals = [c["metrics"]["sharpness"] for c in filtered_candidates if c["metrics"]["sharpness"] > 0]
    blur_floor = min(15.0, float(np.median(sharp_vals)) * 0.12) if len(sharp_vals) >= 4 else 0.0

    kept: list[dict[str, Any]] = []
    # Track previously seen slides for cross-chapter / long-gap revisit context
    history: list[dict[str, Any]] = []

    for item in filtered_candidates:
        m = item["metrics"]
        if blur_floor > 0 and m["sharpness"] < blur_floor and not item["ocrText"] and len(filtered_candidates) > 1:
            skipped_blur += 1
            continue

        if not kept:
            entry = {**item, "revisit": False, "progressiveMerged": 0}
            kept.append(entry)
            history.append(entry)
            continue

        prev = kept[-1]
        diff_ratio, added_edge_ratio = _masked_diff(prev["metrics"]["core"], m["core"])
        ocr_jacc, ocr_prev_in_cur = _text_similarity(prev["ocrText"], item["ocrText"])

        # Case 1: Near-identical consecutive frame -> keep the sharper / richer OCR one
        same_visual = diff_ratio < 0.018
        same_ocr = bool(prev["ocrText"] and item["ocrText"] and ocr_jacc >= 0.88)
        if same_visual or (diff_ratio < 0.045 and same_ocr):
            cur_score = len(item["ocrText"]) * 2.0 + m["ink_ratio"] * 400.0 + m["sharpness"] * 0.05
            prev_score = len(prev["ocrText"]) * 2.0 + prev["metrics"]["ink_ratio"] * 400.0 + prev["metrics"]["sharpness"] * 0.05
            if cur_score > prev_score + 1.5:
                # Replace with sharper / cleaner version of the exact same page, keeping earliest timestamp? Keep current sharper frame
                kept[-1] = {**item, "revisit": prev["revisit"], "progressiveMerged": prev["progressiveMerged"]}
                history[-1] = kept[-1]
            skipped_duplicate += 1
            continue

        # Case 2: Progressive PPT animation or incremental blackboard/annotation on the SAME slide
        # Condition: moderate visual diff (1.8% - 14%), B preserves A's edges/OCR and adds content,
        # within the same chapter and reasonable time span (< 240s).
        # If both frames have OCR text and previous OCR disappeared (<0.55 containment), it is a NEW slide!
        same_chapter = (prev["chapterTitle"] == item["chapterTitle"])
        dt_prev = item["originalTime"] - prev["originalTime"]
        both_have_ocr = bool(prev["ocrText"]) and bool(item["ocrText"])
        ocr_contradicts = both_have_ocr and ocr_prev_in_cur < 0.55
        ocr_grew = (
            both_have_ocr
            and diff_ratio <= 0.16
            and ocr_prev_in_cur >= 0.80
            and len(item["ocrText"]) >= len(prev["ocrText"]) + 6
        )
        visual_progressive = (
            not ocr_contradicts
            and 0.018 <= diff_ratio <= 0.14
            and added_edge_ratio >= 0.0025
            and m["ink_ratio"] >= prev["metrics"]["ink_ratio"] - 0.004
        )
        if same_chapter and dt_prev < 240.0 and (ocr_grew or visual_progressive):
            # Keep the more complete progressive version!
            kept[-1] = {
                **item,
                "revisit": prev["revisit"],
                "progressiveMerged": prev["progressiveMerged"] + 1,
                "firstSeenMs": prev.get("firstSeenMs", prev["timestampMs"]),
            }
            history[-1] = kept[-1]
            progressive_replaced += 1
            continue

        # Case 3: Check if this slide matches an EARLIER slide (revisit vs brief flicker)
        matched_earlier_idx: Optional[int] = None
        for h_idx in range(len(kept) - 2, -1, -1):
            earlier = kept[h_idx]
            e_diff, _ = _masked_diff(earlier["metrics"]["core"], m["core"])
            e_jacc, _ = _text_similarity(earlier["ocrText"], item["ocrText"])
            if e_diff < 0.018 or (e_diff < 0.04 and e_jacc >= 0.88):
                matched_earlier_idx = h_idx
                break

        if matched_earlier_idx is not None:
            earlier = kept[matched_earlier_idx]
            intervening_slides = len(kept) - 1 - matched_earlier_idx
            time_gap = item["originalTime"] - earlier["originalTime"]
            different_chapter = bool(item["chapterTitle"] and earlier["chapterTitle"] and item["chapterTitle"] != earlier["chapterTitle"])
            # Allow revisit if in a different chapter OR after >= 180s & >= 2 intervening slides
            if different_chapter or (time_gap >= 180.0 and intervening_slides >= 2):
                entry = {**item, "revisit": True, "progressiveMerged": 0}
                kept.append(entry)
                history.append(entry)
            else:
                # Brief back-and-forth flicker -> deduplicate
                skipped_duplicate += 1
            continue

        # Distinct new slide
        entry = {**item, "revisit": False, "progressiveMerged": 0}
        kept.append(entry)
        history.append(entry)

    slides_out: list[dict[str, Any]] = []
    for idx, item in enumerate(kept, start=1):
        crop_box: Optional[tuple[int, int, int, int]] = None
        w, h = item["metrics"]["width"], item["metrics"]["height"]
        if auto_crop:
            bgr = _read_bgr(item["path"])
            if bgr is not None:
                crop_box = detect_ppt_crop_box(bgr)
                if crop_box is not None:
                    w = crop_box[2] - crop_box[0]
                    h = crop_box[3] - crop_box[1]
        ocr_text = item["ocrText"]
        slide_id = f"slide-{idx:04d}-{item['timestampMs']}"
        slides_out.append({
            "id": slide_id,
            "index": idx,
            "sourceFile": item["file"],
            "timestampMs": item["timestampMs"],
            "originalTime": item["originalTime"],
            "timeLabel": timestamp_label(item["originalTime"] * 1000.0),
            "chapterTitle": item["chapterTitle"],
            "sharpness": round(item["metrics"]["sharpness"], 2),
            "ocrText": ocr_text,
            "ocrSnippet": (ocr_text[:160] + "…") if len(ocr_text) > 160 else ocr_text,
            "revisit": bool(item["revisit"]),
            "progressiveMerged": int(item["progressiveMerged"]),
            "cropped": crop_box is not None,
            "cropBox": list(crop_box) if crop_box is not None else None,
            "width": int(w),
            "height": int(h),
            "removed": item["file"] in prev_removed,
        })

    _align_transcript_to_slides(slides_out, transcript_entries)

    manifest = {
        "version": 1,
        "disclaimer": DECK_DISCLAIMER,
        "autoCrop": bool(auto_crop),
        "maxLongEdge": int(max_long_edge),
        "jpegQuality": int(jpeg_quality),
        "generatedAt": datetime.now().astimezone().isoformat(),
        "sourceCount": len(board_files),
        "keptCount": len(slides_out),
        "activeCount": sum(1 for s in slides_out if not s["removed"]),
        "stats": {
            "sourceFrames": len(board_files),
            "keptSlides": len(slides_out),
            "skippedBlank": skipped_blank,
            "skippedWebcam": skipped_webcam,
            "skippedBlur": skipped_blur,
            "skippedDuplicate": skipped_duplicate,
            "progressiveMerged": progressive_replaced,
        },
        "sourceSignature": source_sig,
        "slides": slides_out,
    }
    _save_json_atomic(manifest_path, manifest)
    return manifest


def update_slide_deck_selection(
    session_dir: Path,
    *,
    removed_ids: Optional[list[str]] = None,
    restore_all: bool = False,
) -> dict[str, Any]:
    """Persist user's kept/removed slide selections without touching original board JPGs."""
    session_dir = Path(session_dir)
    manifest_path = session_dir / DECK_MANIFEST_NAME
    manifest = _load_json(manifest_path, None)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("slides"), list):
        manifest = extract_slide_deck(session_dir)

    removed_set = set() if restore_all else set(str(x) for x in (removed_ids or []))
    for slide in manifest["slides"]:
        if isinstance(slide, dict):
            slide["removed"] = False if restore_all else (slide.get("id") in removed_set or slide.get("sourceFile") in removed_set)

    manifest["activeCount"] = sum(1 for s in manifest["slides"] if not s.get("removed"))
    manifest["updatedAt"] = datetime.now().astimezone().isoformat()
    _save_json_atomic(manifest_path, manifest)
    return manifest


def render_slide_preview_jpeg(
    session_dir: Path,
    slide_id: str,
    *,
    max_long_edge: int = 1200,
    jpeg_quality: int = 82,
) -> bytes:
    """Render a single slide preview JPEG (respecting autoCrop cropBox if present)."""
    session_dir = Path(session_dir)
    manifest = _load_json(session_dir / DECK_MANIFEST_NAME, None)
    if not isinstance(manifest, dict):
        raise ExportError("尚未生成课件预览清单")
    target = next((s for s in manifest.get("slides", []) if isinstance(s, dict) and s.get("id") == slide_id), None)
    if target is None:
        raise ExportError("未找到指定课件页面")
    src = session_dir / str(target.get("sourceFile") or "")
    if not src.is_file() or src.is_symlink() or src.resolve().parent != session_dir.resolve():
        raise ExportError("课件图片文件不存在或路径无效")
    box = target.get("cropBox")
    crop_tuple = tuple(int(v) for v in box) if isinstance(box, list) and len(box) == 4 else None
    data, _, _ = compress_slide_image(src, crop_box=crop_tuple, max_long_edge=max_long_edge, jpeg_quality=jpeg_quality)
    return data


def _build_jpeg_pdf(pages: list[tuple[bytes, int, int]]) -> bytes:
    """Build a compact, standard PDF 1.4 directly embedding JPEG bytes via /DCTDecode.

    Zero recompression, exact original aspect ratio per page (72 pt/in scaled to ~720pt width),
    and zero external browser or PDF library dependency.
    """
    if not pages:
        raise ExportError("没有可导出的课件页面")

    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    # Reserve 1 = Catalog, 2 = Pages
    add_obj(b"")  # placeholder 1
    add_obj(b"")  # placeholder 2

    page_obj_ids: list[int] = []
    for idx, (jpeg_bytes, px_w, px_h) in enumerate(pages, start=1):
        # Preserve exact aspect ratio; normalize page long side to 792pt (~11 inches)
        long_px = max(1, max(px_w, px_h))
        scale = 792.0 / float(long_px)
        pt_w = round(px_w * scale, 2)
        pt_h = round(px_h * scale, 2)

        img_name = f"/Im{idx}"
        img_header = (
            f"<< /Type /XObject /Subtype /Image /Width {px_w} /Height {px_h} "
            f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
            f"/Length {len(jpeg_bytes)} >>\nstream\n"
        ).encode("ascii")
        img_id = add_obj(img_header + jpeg_bytes + b"\nendstream")

        content_stream = f"q {pt_w} 0 0 {pt_h} 0 0 cm {img_name} Do Q\n".encode("ascii")
        content_id = add_obj(
            f"<< /Length {len(content_stream)} >>\nstream\n".encode("ascii") + content_stream + b"endstream"
        )

        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {pt_w} {pt_h}] "
            f"/Resources << /XObject << {img_name} {img_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        page_id = add_obj(page_dict)
        page_obj_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_obj_ids)} >>".encode("ascii")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_num, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{obj_num} 0 obj\n".encode("ascii"))
        out.write(body)
        out.write(b"\nendobj\n")

    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode("ascii"))
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return out.getvalue()


def _write_slides_with_notes_html(
    path: Path,
    session: dict[str, Any],
    rendered_slides: list[dict[str, Any]],
) -> None:
    title = str(session.get("course") or "未命名课程")
    meta = session_metadata(session)
    blocks: list[str] = []
    for i, item in enumerate(rendered_slides, start=1):
        uri = "data:image/jpeg;base64," + base64.b64encode(item["jpeg"]).decode("ascii")
        ch_badge = f" · {html.escape(item['chapterTitle'])}" if item.get("chapterTitle") else ""
        revisit_tag = " · [跨章节再次出现]" if item.get("revisit") else ""
        caption = f"第 {i} 页 · {html.escape(item['timeLabel'])}{ch_badge}{revisit_tag}"
        lines = item.get("transcriptLines") or []
        if lines:
            tr_html = "<ul class=\"talk-list\">" + "".join(f"<li>{html.escape(line)}</li>" for line in lines) + "</ul>"
        else:
            tr_html = '<p class="muted">本页时段暂无对应课堂语音逐字稿。</p>'
        ocr_html = ""
        if item.get("ocrText"):
            ocr_html = f'<div class="ocr-box"><strong>画面 OCR 摘录：</strong>{html.escape(item["ocrText"])}</div>'
        blocks.append(
            f'<section class="slide-page">'
            f'<div class="slide-head"><span>{caption}</span><span>视频画面整理版</span></div>'
            f'<figure class="slide-fig"><img src="{uri}" alt="{html.escape(caption, quote=True)}"></figure>'
            f'<div class="slide-notes"><h3>对应课堂讲解（原始逐字稿）</h3>{tr_html}{ocr_html}</div>'
            f'</section>'
        )

    csp = "default-src 'none'; img-src data:; style-src 'unsafe-inline';"
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{csp}">
<title>{html.escape(title)} - 提取课件（含课堂讲解）</title>
<style>
@page{{size:A4;margin:12mm 12mm 14mm}}*{{box-sizing:border-box}}
body{{font-family:"Microsoft YaHei","Noto Sans CJK SC",Arial,sans-serif;color:#1f2429;font-size:9.8pt;line-height:1.55;margin:0}}
.cover-head{{border-bottom:1.5px solid #d0d7de;padding-bottom:6px;margin-bottom:10px}}
.cover-head h1{{font-size:17pt;margin:0 0 3px}}
.cover-meta{{color:#57606a;font-size:8.8pt;margin:0}}
.disclaimer{{background:#f6f8fa;border:1px solid #d8dee4;border-radius:4px;padding:6px 10px;font-size:8.5pt;color:#4c5661;margin:8px 0 12px}}
.slide-page{{break-after:page;page-break-after:always;padding-top:2px}}
.slide-page:last-child{{break-after:auto;page-break-after:auto}}
.slide-head{{display:flex;justify-content:space-between;font-size:9pt;color:#4c5661;margin-bottom:6px;font-weight:600}}
.slide-fig{{margin:0 0 8px;text-align:center;background:#fafbfc;border:1px solid #e5e9ef;padding:4px}}
.slide-fig img{{max-width:100%;max-height:130mm;width:auto;height:auto;object-fit:contain;display:block;margin:0 auto}}
.slide-notes h3{{font-size:10.5pt;margin:6px 0 4px;color:#1f2429}}
.talk-list{{margin:0;padding-left:16px}}
.talk-list li{{margin:2px 0}}
.ocr-box{{margin-top:6px;padding:6px 8px;background:#f8fafc;border-left:3px solid #9aa5b1;font-size:8.6pt;color:#424a53;white-space:pre-wrap}}
.muted{{color:#6e7781;font-size:8.8pt;margin:2px 0}}
</style></head><body>
<header class="cover-head">
  <h1>{html.escape(title)} · 提取课件（含课堂讲解）</h1>
  <p class="cover-meta">{html.escape(meta)}</p>
  <div class="disclaimer">{html.escape(DECK_DISCLAIMER)}</div>
</header>
{''.join(blocks)}
</body></html>"""
    path.write_text(doc, encoding="utf-8", newline="\n")


def export_slide_deck_pdf(
    library,
    session_id: str,
    destination: str | Path,
    *,
    include_notes: bool = False,
    pptx: bool = False,
    auto_crop: Optional[bool] = None,
    max_long_edge: int = 1600,
    jpeg_quality: int = 85,
    browser: str | Path | None = None,
    timeout: int = 120,
) -> tuple[Path, dict[str, Any]]:
    """Export curated slide deck PDF: pure slides or slides + classroom explanation."""
    session = library.get_session(session_id)
    if session.get("deleted_at"):
        raise ExportError("回收站中的课程不能直接导出")
    session_dir = Path(session["directory"]).resolve()
    if not session_dir.is_dir():
        raise ExportError("课程资料目录不存在")

    existing = _load_json(session_dir / DECK_MANIFEST_NAME, None)
    use_crop = bool(auto_crop) if auto_crop is not None else bool((existing or {}).get("autoCrop", False))
    manifest = extract_slide_deck(
        session_dir,
        auto_crop=use_crop,
        rebuild=False,
        max_long_edge=max_long_edge,
        jpeg_quality=jpeg_quality,
    )
    active_slides = [s for s in manifest.get("slides", []) if isinstance(s, dict) and not s.get("removed")]
    if not active_slides:
        raise ExportError("当前课程没有可导出的课件页面（请确认已提取 PPT 关键帧且未全部移除）")

    session_dir_resolved = session_dir.resolve()
    rendered: list[dict[str, Any]] = []
    for slide in active_slides:
        src = session_dir / str(slide.get("sourceFile") or "")
        if not src.is_file() or src.is_symlink() or src.resolve().parent != session_dir_resolved:
            continue
        box = slide.get("cropBox") if use_crop else None
        crop_tuple = tuple(int(v) for v in box) if isinstance(box, list) and len(box) == 4 else None
        jpg_bytes, w, h = compress_slide_image(
            src,
            crop_box=crop_tuple,
            max_long_edge=max_long_edge,
            jpeg_quality=jpeg_quality,
        )
        rendered.append({
            **slide,
            "jpeg": jpg_bytes,
            "outWidth": w,
            "outHeight": h,
        })

    if not rendered:
        raise ExportError("未能读取有效的课件画面文件")

    root = output_root(destination)
    suffix_label = "提取课件含讲解" if include_notes else "提取课件"
    stem = f"{session['course']}-{suffix_label}-{session_id[:8]}"
    if pptx:
        from io import BytesIO
        from pptx import Presentation

        deck = Presentation()
        deck.slide_width = 12192000
        deck.slide_height = 6858000
        for page in rendered:
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            w, h = page["outWidth"], page["outHeight"]
            scale = min(deck.slide_width / w, deck.slide_height / h)
            w, h = round(w * scale), round(h * scale)
            slide.shapes.add_picture(BytesIO(page["jpeg"]), (deck.slide_width - w) // 2,
                                     (deck.slide_height - h) // 2, w, h)
        temp = temporary_file(root, ".pptx")
        try:
            deck.save(str(temp))
            published = publish_unique(temp, root, stem, ".pptx")
            return published, {"pageCount": len(rendered), "sizeBytes": published.stat().st_size}
        finally:
            temp.unlink(missing_ok=True)

    temp_pdf = temporary_file(root, ".pdf")

    try:
        if not include_notes:
            pdf_bytes = _build_jpeg_pdf([(r["jpeg"], r["outWidth"], r["outHeight"]) for r in rendered])
            temp_pdf.write_bytes(pdf_bytes)
        else:
            executable = Path(browser).expanduser().resolve() if browser else find_browser()
            if executable is None or not executable.is_file():
                raise ExportError("导出「课件 + 课堂讲解 PDF」需要本机安装 Edge 或 Chrome；您仍可导出纯课件 PDF。")
            with tempfile.TemporaryDirectory(prefix="lecture-slides-pdf-") as tdir:
                work = Path(tdir)
                html_path = work / "slides.html"
                _write_slides_with_notes_html(html_path, session, rendered)
                profile = work / "browser-profile"
                cmd = [
                    str(executable), "--headless", "--disable-gpu", "--host-resolver-rules=MAP * ~NOTFOUND",
                    "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                    "--disable-background-networking", "--disable-component-update", "--disable-sync",
                    "--disable-default-apps", "--no-pdf-header-footer", f"--user-data-dir={profile}",
                    f"--print-to-pdf={temp_pdf}", "--run-all-compositor-stages-before-draw",
                    "--virtual-time-budget=10000", html_path.as_uri(),
                ]
                opts: dict[str, Any] = {"capture_output": True, "text": True, "errors": "replace", "timeout": timeout, "check": False}
                if os.name == "nt":
                    opts["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                try:
                    done = subprocess.run(cmd, **opts)
                except subprocess.TimeoutExpired as exc:
                    raise ExportError(f"本地浏览器打印超时（{timeout} 秒）") from exc
                if done.returncode != 0:
                    detail = (done.stderr or done.stdout or "本地浏览器未生成 PDF").strip()[-800:]
                    raise ExportError("导出课件讲解 PDF 失败：" + detail)
            if not temp_pdf.is_file() or temp_pdf.stat().st_size < 100 or temp_pdf.read_bytes()[:5] != b"%PDF-":
                raise ExportError("生成的课件 PDF 校验失败")

        published = publish_unique(temp_pdf, root, stem, ".pdf")
        return published, {
            "pageCount": len(rendered),
            "includeNotes": bool(include_notes),
            "autoCrop": use_crop,
            "maxLongEdge": int(max_long_edge),
            "jpegQuality": int(jpeg_quality),
            "sizeBytes": published.stat().st_size,
            "disclaimer": DECK_DISCLAIMER,
        }
    except Exception:
        temp_pdf.unlink(missing_ok=True)
        raise
