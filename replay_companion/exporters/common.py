"""Shared safe-path and local-media helpers for exporters."""

from __future__ import annotations

import base64
import io
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from replay_companion.library import LibraryError

INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_FILENAME = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$", re.IGNORECASE)
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


class ExportError(LibraryError):
    """An export could not be safely completed."""


def safe_component(value: str, fallback: str = "lecture", limit: int = 72) -> str:
    text = INVALID_FILENAME.sub("_", str(value)).strip().rstrip(". ")
    text = re.sub(r"\s+", " ", text)
    text = text[:limit].rstrip(". ")
    if not text or text in {".", ".."}:
        text = fallback
    if RESERVED_FILENAME.fullmatch(text):
        text = "_" + text
    return text


def output_root(value: str | os.PathLike[str]) -> Path:
    root = Path(value).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        raise ExportError("导出目标必须是目录")
    return root


def create_unique_directory(root: Path, name: str) -> Path:
    base = safe_component(name)
    number = 1
    while True:
        candidate = root / (base if number == 1 else f"{base} ({number})")
        try:
            candidate.mkdir()
            if candidate.resolve().parent != root.resolve():
                candidate.rmdir()
                raise ExportError("导出路径越出目标目录")
            return candidate
        except FileExistsError:
            number += 1


def publish_no_overwrite(temporary: Path, destination: Path) -> Path:
    """Publish atomically when possible and never replace an existing file."""
    if destination.exists():
        raise FileExistsError(destination)
    try:
        os.link(temporary, destination)
        temporary.unlink(missing_ok=True)
        return destination
    except FileExistsError:
        raise
    except (OSError, NotImplementedError):
        created = False
        try:
            descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            created = True
            with os.fdopen(descriptor, "wb") as target, temporary.open("rb") as source:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            temporary.unlink(missing_ok=True)
            return destination
        except Exception:
            if created:
                destination.unlink(missing_ok=True)
            raise


def publish_unique(temporary: Path, root: Path, stem: str, suffix: str) -> Path:
    """Atomically publish to the first available numbered name."""
    base = safe_component(stem)
    extension = suffix if suffix.startswith(".") else "." + suffix
    number = 1
    while True:
        name = base + extension if number == 1 else f"{base} ({number}){extension}"
        destination = root / name
        if destination.parent.resolve() != root.resolve():
            raise ExportError("导出路径越出目标目录")
        try:
            return publish_no_overwrite(temporary, destination)
        except FileExistsError:
            number += 1


def local_asset(source_dir: Path, markdown_path: str) -> Path | None:
    """Resolve only an existing relative image under the session directory."""
    candidate_text = unquote(markdown_path.strip())
    if not candidate_text or "\\" in candidate_text:
        return None
    if ":" in candidate_text or any(ord(ch) < 32 for ch in candidate_text):
        return None
    try:
        parsed = urlsplit(candidate_text)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or candidate_text.startswith("/"):
        return None
    relative = Path(candidate_text)
    if relative.is_absolute() or any(part.rstrip(". ") != part or RESERVED_FILENAME.fullmatch(part) for part in relative.parts):
        return None
    try:
        candidate = (source_dir / relative).resolve(strict=True)
        if (candidate != source_dir.resolve() / relative or not candidate.is_relative_to(source_dir.resolve())
                or candidate.suffix.lower() not in IMAGE_SUFFIXES):
            return None
        return candidate if candidate.is_file() else None
    except (OSError, ValueError):
        return None


def clean_image(source: Path | bytes) -> bytes:
    """Decode a bounded raster, strip metadata and emit a portable JPEG."""
    from PIL import Image, ImageOps

    if isinstance(source, Path):
        if source.stat().st_size > 10 * 1024 * 1024:
            raise ExportError("单张图片超过 10 MiB 限制")
        source = source.read_bytes()
    try:
        with Image.open(io.BytesIO(source), formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
            if image.width * image.height > 24_000_000:
                raise ExportError("图片尺寸过大")
            image = ImageOps.exif_transpose(image).convert("RGBA")
            rgb = Image.new("RGB", image.size, "white")
            rgb.paste(image, mask=image.getchannel("A"))
            output = io.BytesIO()
            rgb.save(output, "JPEG", quality=94, subsampling=0)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ExportError("无法读取课堂图片") from exc


def frame_assets(session: dict, destination: Path, relative_prefix: str = "assets") -> list[dict]:
    """Prefer the engine's selected slides. Older recordings may only have board JPGs."""
    frames = (session.get("note") or {}).get("frames")
    slides = []
    for frame in frames if isinstance(frames, list) else []:
        if not isinstance(frame, dict):
            continue
        encoded = frame.get("jpegBase64")
        if not isinstance(encoded, str) or len(encoded) > 14_000_000:
            continue
        try:
            stamp = max(0, int(frame.get("timestampMs", 0)))
            slides.append((stamp, base64.b64decode(encoded, validate=True)))
        except (ValueError, TypeError, OverflowError):
            continue
    if not slides:
        directory = session_source_directory(session)
        for path in sorted(directory.glob("board-*.jpg")):
            match = re.fullmatch(r"board-([0-9]{1,16})\.jpg", path.name)
            if match and local_asset(directory, path.name):
                slides.append((int(match[1]), path))
    result = []
    assets_dir = destination / relative_prefix
    for index, (stamp, source) in enumerate(slides):
        assets_dir.mkdir(parents=True, exist_ok=True)
        filename = f"slide-{stamp:010d}-{index + 1:02d}.jpg"
        target = assets_dir / filename
        with target.open("xb") as stream:
            stream.write(clean_image(source))
        result.append({"path": target, "relative_path": (Path(relative_prefix) / filename).as_posix(),
                       "timestamp_ms": stamp})
    return result


def session_source_directory(session: dict) -> Path:
    path = Path(session["directory"]).resolve()
    if not path.is_dir():
        raise ExportError("课程资料目录不存在")
    return path


def session_metadata(session: dict) -> str:
    recorded = session.get("recorded_at", "")
    try:
        recorded = datetime.fromisoformat(recorded).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        pass
    values = [recorded, session.get("semester"), session.get("teacher")]
    for key, suffix in (("week", "周"), ("section", "节")):
        value = session.get(key)
        if value:
            values.append(f"第{value}{suffix}" if str(value).isdigit() else value)
    return "　".join(str(value) for value in values if value)


def timestamp_label(milliseconds: int | float) -> str:
    seconds = max(0, int(float(milliseconds) / 1000))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def temporary_file(root: Path, suffix: str) -> Path:
    with tempfile.NamedTemporaryFile(prefix=".lecture-export-", suffix=suffix, dir=root, delete=False) as stream:
        return Path(stream.name)
