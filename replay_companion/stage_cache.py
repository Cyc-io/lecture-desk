"""Multi-stage processing cache and media fingerprinting isolated per session."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import threading
from typing import Any, Optional

from .engine import read, save

STAGE_ORDER = (
    "media_info",
    "audio",
    "asr",
    "slides",
    "ocr",
    "alignment",
    "ai_summary",
    "note",
)


def compute_media_fingerprint(path: Path) -> str:
    """Fast partial SHA-256 fingerprint (size + head/mid/tail 64 KiB). Never loads whole GB file."""
    p = Path(path)
    stat = p.stat()
    size = stat.st_size
    h = hashlib.sha256()
    h.update(f"size:{size}:".encode("ascii"))
    chunk_size = 65536
    with p.open("rb") as f:
        if size <= chunk_size * 3:
            h.update(f.read())
        else:
            h.update(f.read(chunk_size))
            f.seek(size // 2 - chunk_size // 2)
            h.update(f.read(chunk_size))
            f.seek(max(0, size - chunk_size))
            h.update(f.read(chunk_size))
    return h.hexdigest()[:32]


def stage_key(**parts: Any) -> str:
    """Deterministic SHA-256 cache key for a processing stage."""
    canonical = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


class StageCache:
    """Per-session stage cache manifest (`stage_cache.json`). Never shared across courses."""

    def __init__(self, session_dir: Path) -> None:
        self.session_dir = Path(session_dir)
        self.path = self.session_dir / "stage_cache.json"
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.is_file():
            try:
                loaded = read(self.path)
                if isinstance(loaded, dict):
                    loaded.setdefault("stages", {})
                    return loaded
            except (OSError, ValueError):
                pass
        return {"version": 1, "sessionId": self.session_dir.name, "stages": {}}

    def _persist(self) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        save(self.path, self._data)

    def get(self, stage: str) -> Optional[dict[str, Any]]:
        with self._lock:
            entry = self._data["stages"].get(stage)
            return dict(entry) if isinstance(entry, dict) else None

    def is_valid(self, stage: str, key: str, *, required_files: list[Path] | None = None) -> bool:
        with self._lock:
            entry = self._data["stages"].get(stage)
            if not isinstance(entry, dict) or entry.get("key") != key or entry.get("status") != "done":
                return False
            if required_files is not None:
                for p in required_files:
                    if not Path(p).is_file():
                        return False
            return True

    def mark_done(self, stage: str, key: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            entry = {
                "stage": stage,
                "key": key,
                "status": "done",
                "updatedAt": datetime.now().astimezone().isoformat(),
                "meta": meta or {},
            }
            self._data["stages"][stage] = entry
            self._persist()
            return dict(entry)

    def invalidate_from(self, stage: str) -> list[str]:
        """Invalidate `stage` and all downstream stages while preserving upstream cache."""
        with self._lock:
            if stage not in STAGE_ORDER:
                return []
            idx = STAGE_ORDER.index(stage)
            removed: list[str] = []
            for name in STAGE_ORDER[idx:]:
                if name in self._data["stages"]:
                    self._data["stages"].pop(name, None)
                    removed.append(name)
            if removed:
                self._persist()
            return removed

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._data, ensure_ascii=False))


class FingerprintIndex:
    """Tracks media fingerprints -> existing session records for duplicate import prompt.
    Strictly read-only lookup; never mixes cached artifacts between distinct sessions."""

    def __init__(self, home: Path) -> None:
        self.path = Path(home) / "media_fingerprints.json"
        self._lock = threading.RLock()
        self._data: dict[str, list[dict[str, Any]]] = self._load()

    def _load(self) -> dict[str, list[dict[str, Any]]]:
        if self.path.is_file():
            try:
                loaded = read(self.path)
                if isinstance(loaded, dict):
                    return loaded
            except (OSError, ValueError):
                pass
        return {}

    def _persist(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        save(self.path, self._data)

    def register(self, fingerprint: str, session_id: str, course: str, *, mode: str = "") -> None:
        if not fingerprint or not session_id:
            return
        with self._lock:
            bucket = self._data.setdefault(fingerprint, [])
            bucket = [item for item in bucket if item.get("sessionId") != session_id]
            bucket.insert(0, {
                "sessionId": session_id,
                "course": course,
                "mode": mode,
                "recordedAt": datetime.now().astimezone().isoformat(),
            })
            self._data[fingerprint] = bucket[:10]
            self._persist()

    def find(self, fingerprint: str, notes_root: Path) -> list[dict[str, Any]]:
        if not fingerprint:
            return []
        with self._lock:
            entries = list(self._data.get(fingerprint, []))
        existing = []
        for item in entries:
            sid = item.get("sessionId", "")
            path = Path(notes_root) / sid / "session.json"
            if sid and path.is_file():
                try:
                    session = read(path)
                except (ValueError, OSError):
                    continue
                if isinstance(session, dict):
                    existing.append(dict(item, course=session.get("course") or item.get("course")))
        return existing
