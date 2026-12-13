"""Markdown and Obsidian exports using only local lecture materials."""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path

from replay_companion.library import LibraryError

from .common import (
    ExportError,
    clean_image,
    create_unique_directory,
    frame_assets,
    local_asset,
    output_root,
    publish_unique,
    safe_component,
    session_source_directory,
    temporary_file,
    timestamp_label,
)

IMAGE_MARKDOWN_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
TRANSCRIPT_TIME_RE = re.compile(r"^\s*\[([0-9]+(?:\.[0-9]+)?)s\]\s*(.*)$")


def _yaml_value(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _rewrite_markdown_images(markdown: str, source_dir: Path, output_dir: Path) -> str:
    copied = 0

    def replace(match: re.Match) -> str:
        nonlocal copied
        alt, raw_path = match.group(1), match.group(2)
        alt = _inert(alt)
        asset = local_asset(source_dir, raw_path)
        if asset is None or asset.stat().st_size > 10 * 1024 * 1024:
            return alt
        copied += 1
        assets_dir = output_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        target_name = f"linked-{copied:03d}.jpg"
        (assets_dir / target_name).write_bytes(clean_image(asset))
        return f"![{alt}](assets/{target_name})"

    # No active HTML, reference images or wiki transclusions in generated text.
    chunks = []
    start = 0
    for match in IMAGE_MARKDOWN_RE.finditer(markdown):
        chunks.append(_inert(markdown[start:match.start()]))
        chunks.append(replace(match))
        start = match.end()
    chunks.append(_inert(markdown[start:]))
    return "".join(chunks)


def _inert(text: str) -> str:
    text = re.sub(r"<(?=[!/a-zA-Z][^>\n]*>)", "&lt;", text)
    return text.replace("![", r"\![")


def _transcript_lines(transcript) -> list[tuple[str, float | None]]:
    result: list[tuple[str, float | None]] = []
    values = transcript if isinstance(transcript, (list, tuple)) else [transcript]
    for item in values:
        stamp = None
        if isinstance(item, dict):
            text = str(item.get("text", item.get("content", ""))).strip()
            raw_stamp = item.get("timestampMs", item.get("timestamp", item.get("start")))
            try:
                stamp = float(raw_stamp) / 1000 if "timestampMs" in item else float(raw_stamp)
            except (TypeError, ValueError):
                stamp = None
        else:
            text = str(item).strip()
            match = TRANSCRIPT_TIME_RE.match(text)
            if match:
                stamp = float(match.group(1))
                text = match.group(2)
        if text:
            result.append((text, stamp))
    return result


def _build_note(session: dict, destination: Path, *, image_prefix: str = "assets",
                include_front_matter: bool = True) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    source_dir = session_source_directory(session)
    note = session.get("note") or {}
    report = str(note.get("report", "")) if isinstance(note, dict) else ""
    report = _rewrite_markdown_images(report, source_dir, destination)
    title = " ".join(str(session.get("course", "未命名课程")).splitlines()).strip() or "未命名课程"
    title = _inert(title)
    sections: list[str] = []
    if include_front_matter:
        metadata = [
            "---",
            f"title: {_yaml_value(title)}",
            f"session_id: {_yaml_value(session['session_id'])}",
            f"recorded_at: {_yaml_value(session.get('recorded_at', ''))}",
            f"semester: {_yaml_value(session.get('semester') or '')}",
            f"teacher: {_yaml_value(session.get('teacher') or '')}",
            f"week: {_yaml_value(session.get('week') or '')}",
            f"section: {_yaml_value(session.get('section') or '')}",
            f"tags: {_yaml_value(session.get('tags') or [])}",
            f"source: {_yaml_value(session.get('source_type') or 'unknown')}",
            "---",
        ]
        sections.append("\n".join(metadata))
    sections.append(f"# {title}\n\n{report}".rstrip())
    transcript = _transcript_lines(session.get("transcript", []))
    if transcript:
        lines = ["## 课堂逐字稿"]
        for text, timestamp in transcript:
            text = _inert(text)
            lines.append(f"- `{timestamp_label(timestamp * 1000)}` {text}" if timestamp is not None else f"- {text}")
        sections.append("\n".join(lines))
    frames = frame_assets(session, destination, image_prefix)
    if frames:
        lines = ["## PPT 与课堂图片"]
        for frame in frames:
            label = timestamp_label(frame["timestamp_ms"])
            relative = Path(image_prefix) / Path(frame["relative_path"]).name
            lines.append(f"![PPT · {label}]({relative.as_posix()})\n\n*{label}*" )
        sections.append("\n\n".join(lines))
    target = destination / "note.md"
    target.write_text("\n\n".join(section for section in sections if section.strip()) + "\n", encoding="utf-8", newline="\n")
    return target


def _zip_tree(folder: Path, archive_path: Path) -> None:
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(folder).as_posix())


def _export_folder_or_zip(root: Path, name: str, zip_bundle: bool, builder) -> Path:
    root = output_root(root)
    if not zip_bundle:
        destination = create_unique_directory(root, name)
        try:
            builder(destination)
            return destination
        except Exception:
            shutil.rmtree(destination, ignore_errors=True)
            raise
    stage = create_unique_directory(root, ".lecture-stage")
    temporary = None
    try:
        builder(stage)
        temporary = temporary_file(root, ".zip")
        _zip_tree(stage, temporary)
        return publish_unique(temporary, root, name, ".zip")
    except Exception:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def export_markdown_session(library, session_id: str, destination: str | Path, *,
                            include_front_matter: bool = True, zip_bundle: bool = False) -> Path:
    session = library.get_session(session_id)
    if session.get("deleted_at"):
        raise ExportError("回收站中的课程不能直接导出")
    name = f"{safe_component(session['course'])}-{session_id[:8]}"
    return _export_folder_or_zip(
        Path(destination), name, zip_bundle,
        lambda folder: _build_note(session, folder, include_front_matter=include_front_matter),
    )


def export_markdown_course(library, course: str, destination: str | Path, *,
                           include_front_matter: bool = True, zip_bundle: bool = False) -> Path:
    sessions = [item for item in library.list_sessions(course=course) if item["course"] == course]
    if not sessions:
        raise LibraryError(f"未找到课程：{course}")

    def build(folder: Path) -> None:
        index_lines = [f"# {_inert(course)}", "", "## 课程目录", ""]
        for item in sessions:
            full = library.get_session(item["session_id"])
            if full.get("deleted_at"):
                raise ExportError("课程已移入回收站")
            folder_name = safe_component(f"{item.get('recorded_at', '')[:10]}-{item['session_id']}")
            note_dir = folder / "sessions" / folder_name
            relative_prefix = f"../../attachments/{item['session_id']}"
            _build_note(full, note_dir, image_prefix=relative_prefix,
                        include_front_matter=include_front_matter)
            index_lines.append(f"- [[sessions/{folder_name}/note|{item.get('recorded_at', '')[:16]} · {item['session_id'][:8]}]]")
        (folder / "index.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8", newline="\n")

    safe_course = safe_component(course)
    return _export_folder_or_zip(Path(destination), safe_course, zip_bundle, build)
