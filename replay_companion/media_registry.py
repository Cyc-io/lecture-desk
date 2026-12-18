"""Allowlisted local media registry for safe HTTP Range video playback and lifecycle guards.
Never exposes arbitrary filesystem access. Never auto-deletes user-imported original videos."""
from __future__ import annotations

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import threading
from typing import Any, Optional

from .engine import read, save
from .fast_media import infer_media_mime, probe_media
from .provider import Problem
from .stage_cache import compute_media_fingerprint

SESSION_ID_RE = re.compile(r"^[a-f0-9]{32}$")


def _validate_media_path(raw_path: str | Path) -> tuple[Path, dict[str, Any]]:
    if not raw_path or "\x00" in str(raw_path):
        raise Problem("媒体文件路径无效")
    path = Path(raw_path).expanduser()
    if path.is_symlink():
        raise Problem("不支持符号链接媒体文件")
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise Problem("本地音视频文件不存在或无读取权限") from None
    if not resolved.is_file():
        raise Problem("目标路径不是有效的媒体文件")
    info = probe_media(resolved)
    return resolved, info


def _validate_mp4_path(raw_path: str | Path) -> Path:
    resolved, _ = _validate_media_path(raw_path)
    return resolved


class MediaRegistry:
    """Maintains an explicit allowlist mapping sessionId -> registered local MP4 file."""

    def __init__(self, home: Path) -> None:
        self.home = Path(home).resolve()
        self.videos_dir = (self.home / "videos").resolve()
        self.path = self.home / "media_registry.json"
        self._lock = threading.RLock()
        self._downloads: dict[str, Path] = {}
        self._entries: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        if self.path.is_file():
            try:
                raw = read(self.path)
                if isinstance(raw, dict):
                    return raw
            except (OSError, ValueError):
                pass
        return {}

    def _persist(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        save(self.path, self._entries)

    def register(
        self,
        session_id: str,
        file_path: str | Path,
        *,
        source_kind: str = "imported",
        fingerprint: Optional[str] = None,
        extra_tracks: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        if not SESSION_ID_RE.fullmatch(session_id or ""):
            raise Problem("课程会话 ID 无效")
        if source_kind not in ("imported", "downloaded"):
            raise Problem("媒体来源类型无效")
        resolved, media_info = _validate_media_path(file_path)
        size = resolved.stat().st_size
        fp = fingerprint or compute_media_fingerprint(resolved)
        entry = {
            "sessionId": session_id,
            "path": str(resolved),
            "fileName": resolved.name,
            "sourceKind": source_kind,
            "mediaType": media_info.get("mediaType", "video"),
            "mimeType": media_info.get("mimeType") or infer_media_mime(
                media_info.get("containerFormat", ""),
                bool(media_info.get("hasVideo")),
                resolved.suffix,
            ),
            "containerFormat": media_info.get("containerFormat", ""),
            "hasVideo": bool(media_info.get("hasVideo")),
            "hasAudio": bool(media_info.get("hasAudio")),
            "sizeBytes": size,
            "fingerprint": fp,
            "registeredAt": datetime.now().astimezone().isoformat(),
            "lastPositionSec": 0.0,
        }
        if extra_tracks:
            safe_tracks = {}
            for role, tpath in extra_tracks.items():
                if tpath:
                    safe_path, _ = _validate_media_path(tpath)
                    safe_tracks[role] = str(safe_path)
            if safe_tracks:
                entry["extraTracks"] = safe_tracks
        with self._lock:
            old = self._entries.get(session_id)
            if isinstance(old, dict) and old.get("lastPositionSec"):
                entry["lastPositionSec"] = float(old["lastPositionSec"])
            self._entries[session_id] = entry
            self._persist()
        return self.public_info(session_id)

    def relink(self, session_id: str, new_path: str | Path) -> dict[str, Any]:
        """Re-associate a local MP4 file with an existing session (e.g. after user moved the video)."""
        return self.register(session_id, new_path, source_kind="imported")

    def resolve_file(self, session_id: str) -> Optional[Path]:
        """Resolve allowlisted local media file for streaming. Never accepts arbitrary paths."""
        if not SESSION_ID_RE.fullmatch(session_id or ""):
            return None
        with self._lock:
            entry = self._entries.get(session_id)
        if not isinstance(entry, dict) or not entry.get("path"):
            return None
        p = Path(entry["path"])
        try:
            if p.is_symlink():
                return None
            resolved = p.resolve(strict=True)
            if not resolved.is_file():
                return None
            return resolved
        except OSError:
            return None

    def resolve_media(self, session_id: str) -> Optional[tuple[Path, str, str]]:
        """Return (path, mime_type, media_type) for an allowlisted local media entry."""
        resolved = self.resolve_file(session_id)
        if resolved is None:
            return None
        with self._lock:
            entry = self._entries.get(session_id) or {}
        media_type = str(entry.get("mediaType") or "video")
        mime_type = str(entry.get("mimeType") or infer_media_mime(
            entry.get("containerFormat", ""),
            media_type == "video",
            resolved.suffix,
        ))
        return resolved, mime_type, media_type

    def public_info(self, session_id: str) -> dict[str, Any]:
        """Return UI-safe media status (never leaks full local filesystem path)."""
        if not SESSION_ID_RE.fullmatch(session_id or ""):
            return {"linked": False, "available": False}
        with self._lock:
            entry = self._entries.get(session_id)
        if not isinstance(entry, dict):
            return {"linked": False, "available": False}
        resolved = self.resolve_file(session_id)
        available = resolved is not None
        size = resolved.stat().st_size if available else int(entry.get("sizeBytes") or 0)
        media_type = str(entry.get("mediaType") or "video")
        mime_type = str(entry.get("mimeType") or infer_media_mime(
            entry.get("containerFormat", ""),
            media_type == "video",
            Path(entry.get("fileName") or "").suffix,
        ))
        return {
            "linked": True,
            "available": available,
            "missing": not available,
            "fileName": entry.get("fileName") or "",
            "sourceKind": entry.get("sourceKind") or "imported",
            "mediaType": media_type,
            "mimeType": mime_type,
            "containerFormat": entry.get("containerFormat") or "",
            "hasVideo": bool(entry.get("hasVideo", media_type == "video")),
            "hasAudio": bool(entry.get("hasAudio", True)),
            "sizeBytes": size,
            "fingerprint": entry.get("fingerprint") or "",
            "lastPositionSec": round(float(entry.get("lastPositionSec") or 0.0), 2),
            "streamUrl": f"/api/media/{session_id}" if available else None,
            "canDeleteDownloaded": bool(
                available
                and entry.get("sourceKind") == "downloaded"
                and resolved is not None
                and resolved.is_relative_to(self.videos_dir)
            ),
        }

    def save_position(self, session_id: str, seconds: float) -> dict[str, Any]:
        if not SESSION_ID_RE.fullmatch(session_id or ""):
            raise Problem("课程会话 ID 无效")
        sec = max(0.0, float(seconds))
        with self._lock:
            entry = self._entries.get(session_id)
            if not isinstance(entry, dict):
                return {"sessionId": session_id, "lastPositionSec": sec}
            entry["lastPositionSec"] = round(sec, 2)
            self._persist()
        return {"sessionId": session_id, "lastPositionSec": round(sec, 2)}

    def delete_downloaded_video(self, session_id: str, *, confirmed: bool = False) -> dict[str, Any]:
        """Explicitly delete a downloaded video file inside data/videos/.
        NEVER deletes user-imported original files and NEVER touches notes/transcripts."""
        if confirmed is not True:
            raise Problem("删除下载视频需要明确确认（confirmed=true）")
        if not SESSION_ID_RE.fullmatch(session_id or ""):
            raise Problem("课程会话 ID 无效")
        with self._lock:
            entry = self._entries.get(session_id)
        if not isinstance(entry, dict):
            raise Problem("该课程未关联本地视频")
        if entry.get("sourceKind") != "downloaded":
            raise Problem("用户手动导入的原始视频受保护，禁止由此接口删除")
        resolved = self.resolve_file(session_id)
        if resolved is None:
            return {"deleted": False, "bytesFreed": 0, "message": "视频文件已不存在"}
        if not resolved.is_relative_to(self.videos_dir):
            raise Problem("仅允许删除程序下载目录中的视频文件")
        freed = resolved.stat().st_size
        resolved.unlink()
        return {
            "deleted": True,
            "sessionId": session_id,
            "bytesFreed": freed,
            "message": "已删除下载的视频，课程笔记、逐字稿与 PPT 均已完整保留",
        }

    def list_entries(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._entries.items()}

    @staticmethod
    def _download_id(path: Path, stat: os.stat_result) -> str:
        identity = (os.path.normcase(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        return hashlib.sha256(repr(identity).encode()).hexdigest()

    def delete_downloads(self, ids, *, confirmed=False):
        if confirmed is not True or not isinstance(ids, list) or not ids or not all(
            isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key) for key in ids
        ):
            raise Problem("请勾选下载视频并确认删除")
        deleted, failed = [], []
        with self._lock:
            protected = set()
            for entry in self._entries.values():
                if entry.get("sourceKind") == "imported":
                    paths = [entry.get("path"), *(entry.get("extraTracks") or {}).values()]
                    protected.update(Path(path) for path in paths if path)
            for key in dict.fromkeys(ids):
                path = self.download_path(key)
                try:
                    if (not path or path in protected or path.parent != self.videos_dir
                            or self._download_id(path, path.stat()) != key):
                        failed.append(key)
                        continue
                    path.unlink()
                    self._downloads.pop(key, None)
                    deleted.append(key)
                except OSError:
                    failed.append(key)
        return {"deleted": deleted, "failed": failed}

    def downloaded_videos(self, notes_dir: Path) -> list[dict[str, Any]]:
        """Include registered downloads (also in former folders) and managed MP4s without notes."""
        by_path: dict[Path, dict] = {}
        allowed: dict[str, Path] = {}

        def include(path: Path, session=None, role="main"):
            if path.suffix.lower() != ".mp4" or not path.is_absolute():
                return
            if path not in by_path:
                try:
                    if path.resolve(strict=True) != path or not path.is_file():
                        return
                    stat = path.stat()
                    if not stat.st_size:
                        return
                    modified = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat()
                except (OSError, ValueError, RuntimeError, OverflowError):
                    return
                key = self._download_id(path, stat)
                allowed[key] = path
                by_path[path] = {
                    "id": key, "fileName": path.name, "sizeBytes": stat.st_size,
                    "modified": modified, "role": role, "sessions": [],
                    "streamUrl": f"/api/media/downloads/{key}",
                }
            if session and session not in by_path[path]["sessions"]:
                by_path[path]["sessions"].append(session)

        imported = set()
        for sid, entry in self.list_entries().items():
            if entry.get("sourceKind") == "imported":
                paths = [entry.get("path"), *(entry.get("extraTracks") or {}).values()]
                imported.update(Path(path) for path in paths if path)
                continue
            if not SESSION_ID_RE.fullmatch(sid) or entry.get("sourceKind") != "downloaded":
                continue
            session = None
            try:
                metadata = read(notes_dir / sid / "session.json")
                if isinstance(metadata, dict) and metadata.get("course"):
                    session = {"sessionId": sid, "course": metadata["course"],
                               "lesson": metadata.get("lessonTitle", ""),
                               "duration": metadata.get("duration", 0)}
            except (OSError, ValueError):
                pass
            include(Path(entry.get("path") or ""), session)
            for role, path in (entry.get("extraTracks") or {}).items():
                if path:
                    include(Path(path), session, role)

        # Never expose unrelated user files in a custom video directory.
        for path in self.videos_dir.glob("lecture-*.mp4"):
            if path not in imported and re.fullmatch(r"lecture-[a-f0-9]{24}\.mp4", path.name):
                include(path)
        for path, row in by_path.items():
            row["canDelete"] = path.parent == self.videos_dir and path not in imported
        with self._lock:
            self._downloads = allowed
        return sorted(by_path.values(), key=lambda row: row["modified"], reverse=True)

    def download_path(self, key: str) -> Optional[Path]:
        if not isinstance(key, str):
            return None
        with self._lock:
            path = self._downloads.get(key)
        try:
            if path and path.resolve(strict=True) == path and path.is_file():
                return path
        except (OSError, RuntimeError):
            pass
        return None
