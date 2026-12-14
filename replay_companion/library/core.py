"""SQLite index, optimistic note editing, and legacy session discovery.

The original JSON and media files remain the durable lecture material. SQLite
indexes those files and stores library-only metadata plus note revisions.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 3
SESSION_ID_RE = re.compile(r"^[a-fA-F0-9]{32}$")
TIMESTAMP_RE = re.compile(r"^\s*\[([0-9]+(?:\.[0-9]+)?)s\]")


class LibraryError(RuntimeError):
    """Base error for library operations."""


class NoteConflict(LibraryError):
    """Raised when an edit is based on an obsolete note revision."""

    def __init__(self, expected: str, current: str):
        super().__init__("笔记已被其他操作修改，请刷新后合并更改")
        self.expected_revision = expected
        self.current_revision = current


class SessionNotFound(LibraryError):
    """A session is not present in the local notes directory."""


class UnsafeSessionPath(LibraryError):
    """A session identifier or resolved path is not safe to access."""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _atomic_replace(temporary: Path, target: Path) -> None:
    """Replace target atomically, retrying transient Windows sharing/antivirus locks."""
    _retry_windows_lock(lambda: temporary.replace(target))


def _retry_windows_lock(action):
    """Retry transient Windows sharing/antivirus PermissionError locks."""
    for attempt in range(10):
        try:
            return action()
        except PermissionError:
            if os.name != "nt" or attempt >= 9:
                raise
            time.sleep(0.01 * (attempt + 1))


def _revision(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return ""


def _as_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        values = re.split(r"[,，;；]", value)
    elif isinstance(value, (list, tuple, set)):
        values = value
    else:
        values = []
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, str):
            continue
        tag = item.strip()
        key = tag.casefold()
        if tag and len(tag) <= 100 and key not in seen:
            result.append(tag)
            seen.add(key)
        if len(result) >= 100:
            break
    return result


def _flatten_text(value: Any) -> list[tuple[str, float | None]]:
    """Return legacy transcript/OCR strings and best-effort timestamps."""
    result: list[tuple[str, float | None]] = []
    if isinstance(value, str):
        text = value.strip()
        match = TIMESTAMP_RE.match(text)
        result.append((text, float(match.group(1)) if match else None))
    elif isinstance(value, dict):
        text = next((_as_text(value.get(key)) for key in ("text", "content", "transcript", "value")
                     if value.get(key) is not None), "").strip()
        stamp = value.get("timestampMs", value.get("timestamp_ms"))
        if isinstance(stamp, (int, float)):
            stamp = float(stamp) / 1000
        else:
            stamp = value.get("timestamp", value.get("start", value.get("time")))
            try:
                stamp = float(stamp) if stamp is not None else None
            except (TypeError, ValueError):
                stamp = None
        if text:
            result.append((text, stamp))
    elif isinstance(value, (list, tuple)):
        for item in value:
            result.extend(_flatten_text(item))
    return result


class Library:
    """Index local ``data/notes/<sessionId>`` folders and manage note history.

    Reads use independent SQLite connections; writers are serialized per
    instance and use ``BEGIN IMMEDIATE`` to coordinate with other processes.
    """

    def __init__(self, notes_root: str | os.PathLike[str], database_path: str | os.PathLike[str] | None = None):
        self.root = Path(notes_root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database_path = Path(database_path).expanduser().resolve() if database_path else (
            self.root / ".lecture-library.sqlite3"
        )
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self.fts_tokenizer: str | None = None
        self._initialize_or_recover()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.database_path), timeout=15, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=15000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextlib.contextmanager
    def _read_db(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextlib.contextmanager
    def _write_db(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def _initialize_or_recover(self) -> None:
        with self._lifecycle_lock:
            try:
                self._initialize_database()
            except sqlite3.DatabaseError as exc:
                # Lock contention, permissions and migration errors are not corruption.
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB) and not str(exc).startswith("integrity_check:"):
                    raise
                self._quarantine_database()
                self._initialize_database()
                self.scan()

    def _initialize_database(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            check = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise sqlite3.DatabaseError(f"integrity_check: {check}")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise LibraryError(f"数据库 schema {version} 高于当前支持版本 {SCHEMA_VERSION}")
            if version == 0:
                connection.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY, course TEXT NOT NULL, semester TEXT, teacher TEXT,
                        week TEXT, section TEXT, tags_json TEXT NOT NULL DEFAULT '[]', favorite INTEGER NOT NULL DEFAULT 0,
                        recorded_at TEXT NOT NULL DEFAULT '', note_status TEXT NOT NULL DEFAULT 'empty',
                        duration REAL NOT NULL DEFAULT 0, note_version INTEGER NOT NULL DEFAULT 0,
                        note_revision TEXT NOT NULL DEFAULT '', source_type TEXT NOT NULL DEFAULT 'unknown',
                        session_path TEXT NOT NULL, file_signature TEXT NOT NULL DEFAULT '', deleted_at TEXT,
                        updated_at TEXT NOT NULL DEFAULT ''
                    );
                    CREATE INDEX sessions_course_idx ON sessions(course);
                    CREATE INDEX sessions_recorded_idx ON sessions(recorded_at DESC);
                    CREATE TABLE note_versions (
                        session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                        version INTEGER NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL,
                        source TEXT NOT NULL, revision TEXT NOT NULL, PRIMARY KEY(session_id, version)
                    );
                    CREATE TABLE search_docs (
                        doc_id INTEGER PRIMARY KEY,
                        session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                        field TEXT NOT NULL, text TEXT NOT NULL, folded_text TEXT NOT NULL,
                        location TEXT NOT NULL DEFAULT '', timestamp REAL
                    );
                    CREATE INDEX search_docs_session_idx ON search_docs(session_id);
                    PRAGMA user_version=1;
                    COMMIT;
                """)
                version = 1
            if version == 1:
                connection.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE sessions ADD COLUMN missing_files INTEGER NOT NULL DEFAULT 0;
                    CREATE TABLE session_tags (
                        session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
                        tag TEXT NOT NULL, folded_tag TEXT NOT NULL, PRIMARY KEY(session_id, folded_tag)
                    );
                    CREATE INDEX session_tags_tag_idx ON session_tags(folded_tag);
                    PRAGMA user_version=2;
                    COMMIT;
                """)
            if version < 3:
                connection.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE sessions ADD COLUMN managed_fields TEXT NOT NULL DEFAULT '[]';
                    UPDATE sessions SET file_signature='';
                """)
                # Older schemas did not record which fields had been edited.
                # Preserve existing management values instead of losing them on first scan.
                for row in connection.execute("SELECT * FROM sessions").fetchall():
                    tags = _as_tags(json.loads(row["tags_json"]))
                    keys = ["tags", "favorite"]
                    keys.extend(k for k in ("teacher", "semester", "week", "section") if row[k] is not None)
                    connection.execute("UPDATE sessions SET managed_fields=? WHERE session_id=?",
                                       (json.dumps(keys), row["session_id"]))
                    connection.executemany(
                        "INSERT OR IGNORE INTO session_tags VALUES(?,?,?)",
                        [(row["session_id"], tag, tag.casefold()) for tag in tags],
                    )
                connection.execute("PRAGMA user_version=3")
                connection.commit()
            self._ensure_fts(connection)
        finally:
            connection.close()

    def _ensure_fts(self, connection: sqlite3.Connection) -> None:
        self.fts_tokenizer = None
        # unicode61 splits on word boundaries and misses interior CJK substrings.
        try:
            connection.execute("CREATE VIRTUAL TABLE temp.probe USING fts5(text, tokenize='trigram')")
            connection.execute("DROP TABLE temp.probe")
        except sqlite3.OperationalError as exc:
            if "no such" not in str(exc).lower() and "tokenizer" not in str(exc).lower():
                raise
            connection.execute("CREATE TABLE IF NOT EXISTS fts_dirty (dirty INTEGER)")
            return
        existing = connection.execute("SELECT sql FROM sqlite_master WHERE name='search_fts'").fetchone()
        if existing and "trigram" not in existing[0]:
            connection.execute("DROP TABLE search_fts")
        connection.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING "
            "fts5(session_id UNINDEXED, field UNINDEXED, text, tokenize='trigram')"
        )
        self.fts_tokenizer = "trigram"
        # Refresh after migration, or after writes by a build without FTS.
        if existing and "trigram" in existing[0] and not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='fts_dirty'"
        ).fetchone():
            return
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DROP TABLE IF EXISTS fts_dirty")
        connection.execute("DELETE FROM search_fts")
        connection.execute("INSERT INTO search_fts(rowid,session_id,field,text) "
                           "SELECT doc_id,session_id,field,folded_text FROM search_docs")
        connection.commit()

    def _quarantine_database(self) -> Path | None:
        """Preserve a damaged index for diagnosis; rebuild only derived data."""
        with self._lifecycle_lock:
            if not self.database_path.exists():
                return None
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            quarantined = self.database_path.with_name(f"{self.database_path.name}.corrupt-{stamp}")
            self.database_path.replace(quarantined)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(self.database_path) + suffix)
                if sidecar.exists():
                    sidecar.replace(Path(str(quarantined) + suffix))
            return quarantined

    def rebuild_index(self) -> dict[str, int]:
        """Recreate the derived index from JSON without touching media files."""
        with self._lifecycle_lock, self._write_lock:
            self._initialize_or_recover()
            with self._write_db() as connection:
                connection.execute("UPDATE sessions SET file_signature=''")
            return self.scan()

    def _session_directory(self, session_id: str) -> Path:
        if not isinstance(session_id, str) or not SESSION_ID_RE.fullmatch(session_id):
            raise UnsafeSessionPath("录课编号无效")
        directory = self.root / session_id
        try:
            resolved = directory.resolve(strict=False)
            if resolved != directory or directory.is_symlink():
                raise UnsafeSessionPath("录课目录越出本地资料根目录")
        except OSError as exc:
            raise UnsafeSessionPath("无法验证录课目录") from exc
        return directory

    @staticmethod
    def _check_file(path: Path) -> None:
        if path.is_symlink() or path.resolve() != path:
            raise UnsafeSessionPath("拒绝读取重定向的课程文件")

    @staticmethod
    def _json_file(path: Path, default: Any = None) -> Any:
        Library._check_file(path)
        if not path.exists():
            return default
        return json.loads(_retry_windows_lock(lambda: path.read_text(encoding="utf-8-sig")))

    @staticmethod
    def _signature(directory: Path) -> str:
        digest = hashlib.sha256()
        for name in ("session.json", "note.json", "transcript.json", "reference.txt"):
            path = directory / name
            Library._check_file(path)
            digest.update(name.encode("utf-8"))
            if path.is_file():
                digest.update(_retry_windows_lock(path.read_bytes))
            else:
                digest.update(b"<missing>")
        digest.update(bytes([any(directory.glob("audio-*.wav"))]))
        return digest.hexdigest()

    @staticmethod
    def _normalize_note(note: Any) -> dict[str, Any]:
        if isinstance(note, str):
            return {"report": note, "transcript": [], "frames": []}
        if not isinstance(note, dict):
            raise ValueError("note.json 必须是 JSON 对象或笔记文本")
        normalized = dict(note)
        if "report" in normalized and not isinstance(normalized["report"], str):
            raise ValueError("笔记 report 必须是文本")
        normalized.setdefault("report", _as_text(normalized.get("markdown", normalized.get("content"))))
        normalized.setdefault("transcript", [])
        normalized.setdefault("frames", [])
        return normalized

    def _load_record(self, directory: Path) -> dict[str, Any]:
        session = self._json_file(directory / "session.json")
        if not isinstance(session, dict):
            raise ValueError("session.json 必须是 JSON 对象")
        session_id = _as_text(session.get("sessionId")) or directory.name
        if not SESSION_ID_RE.fullmatch(session_id) or session_id.casefold() != directory.name.casefold():
            raise ValueError("sessionId 与资料目录不匹配")
        course = _as_text(session.get("course", session.get("courseName"))).strip() or "未命名课程"
        note_path = directory / "note.json"
        note = self._normalize_note(self._json_file(note_path, {}))
        transcript_cache = self._json_file(directory / "transcript.json", [])
        transcript = note.get("transcript") or transcript_cache
        if not isinstance(transcript, (list, tuple, dict, str)):
            transcript = []
        created = _as_text(session.get("createdAt", session.get("recordedAt", session.get("recorded_at"))))
        duration = session.get("duration", session.get("durationSeconds", 0))
        try:
            duration = max(0.0, float(duration or 0))
        except (TypeError, ValueError):
            duration = 0.0
        record = {
            "session_id": session_id,
            "course": course,
            "semester": _as_text(session.get("semester", session.get("term"))).strip() or None,
            "teacher": _as_text(session.get("teacher", session.get("teacherName", session.get("instructor")))).strip() or None,
            "week": _as_text(session.get("week", session.get("weekNumber"))).strip() or None,
            "section": _as_text(session.get("section", session.get("lesson", session.get("sectionNumber")))).strip() or None,
            "tags": _as_tags(session["tags"]) if "tags" in session else None,
            "favorite": bool(session.get("favorite", False)),
            "recorded_at": created,
            "duration": duration,
            "source_type": _as_text(session.get("source", session.get("sourceType", "unknown"))) or "unknown",
            "directory": directory,
            "session": session,
            "note": note,
            "note_exists": note_path.is_file(),
            "report": note.get("report", ""),
            "transcript": transcript,
            "ocr": next((note.get(key) for key in ("ocr", "ocrResults", "ocr_results") if note.get(key)), []),
        }
        record["signature"] = self._signature(directory)
        return record

    def scan(self) -> dict[str, int]:
        """Index new or changed legacy session JSON; unchanged folders are skipped."""
        indexed = unchanged = errors = 0
        directories = sorted(path for path in self.root.iterdir() if path.is_dir() and not path.is_symlink())
        for directory in directories:
            if not SESSION_ID_RE.fullmatch(directory.name):
                continue
            try:
                self._session_directory(directory.name)
                if not (directory / "session.json").is_file():
                    continue
                with self._write_db() as connection:
                    signature = self._signature(directory)
                    prior = connection.execute(
                        "SELECT * FROM sessions WHERE session_id=? COLLATE NOCASE",
                        (directory.name,),
                    ).fetchone()
                    if prior and prior["file_signature"] == signature:
                        if prior["missing_files"]:
                            connection.execute("UPDATE sessions SET missing_files=0 WHERE session_id=?", (prior["session_id"],))
                        unchanged += 1
                        continue
                    record = self._load_record(directory)
                    if signature != record["signature"]:
                        raise ValueError("课程资料在扫描中发生变化，请重新扫描")
                    if prior:
                        self._apply_managed(record, prior)
                    tags = record["tags"] or []
                    report = record["report"]
                    revision = _revision(report)
                    has_transcript = bool(_flatten_text(record["transcript"]))
                    has_audio = any(directory.glob("audio-*.wav"))
                    note_status = ("ready" if record["note_exists"] and report.strip() else
                                   "transcribed" if has_transcript else
                                   "recorded" if record["duration"] or has_audio else "empty")
                    connection.execute("""
                        INSERT INTO sessions(session_id,course,semester,teacher,week,section,tags_json,favorite,
                            recorded_at,note_status,duration,note_revision,source_type,session_path,file_signature,
                            missing_files,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(session_id) DO UPDATE SET
                            course=excluded.course, semester=excluded.semester,
                            teacher=excluded.teacher, week=excluded.week,
                            section=excluded.section, tags_json=excluded.tags_json,
                            favorite=excluded.favorite, recorded_at=excluded.recorded_at, note_status=excluded.note_status,
                            duration=excluded.duration, note_revision=excluded.note_revision,
                            source_type=excluded.source_type, session_path=excluded.session_path,
                            file_signature=excluded.file_signature, missing_files=0, updated_at=excluded.updated_at
                    """, (record["session_id"], record["course"], record["semester"], record["teacher"],
                          record["week"], record["section"], json.dumps(tags, ensure_ascii=False),
                          record["favorite"], record["recorded_at"], note_status, record["duration"], revision,
                          record["source_type"], str(directory), record["signature"], 0, _now()))
                    connection.execute("DELETE FROM session_tags WHERE session_id=?", (record["session_id"],))
                    connection.executemany(
                        "INSERT INTO session_tags(session_id,tag,folded_tag) VALUES(?,?,?)",
                        [(record["session_id"], tag, tag.casefold()) for tag in tags],
                    )
                    version = self._snapshot(connection, record["session_id"], report, "scan")
                    connection.execute("UPDATE sessions SET note_version=? WHERE session_id=?",
                                       (version, record["session_id"]))
                    self._replace_search_docs(connection, record, tags)
                indexed += 1
            except (OSError, ValueError, UnsafeSessionPath, OverflowError):
                errors += 1
        with self._write_db() as connection:
            for row in connection.execute("SELECT session_id FROM sessions").fetchall():
                if not (self.root / row["session_id"] / "session.json").is_file():
                    connection.execute("UPDATE sessions SET missing_files=1 WHERE session_id=?", (row["session_id"],))
        return {"indexed": indexed, "unchanged": unchanged, "errors": errors}

    @staticmethod
    def _apply_managed(record: dict, row: sqlite3.Row) -> None:
        for key in json.loads(row["managed_fields"]):
            record[key] = json.loads(row["tags_json"]) if key == "tags" else row[key]

    @staticmethod
    def _tags_for(connection: sqlite3.Connection, session_id: str) -> list[str]:
        row = connection.execute("SELECT tags_json FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if not row:
            return []
        try:
            return _as_tags(json.loads(row["tags_json"]))
        except (TypeError, json.JSONDecodeError):
            return []

    @staticmethod
    def _insert_version(connection: sqlite3.Connection, session_id: str, content: str, source: str) -> int:
        version = connection.execute(
            "SELECT COALESCE(MAX(version),0)+1 AS next_version FROM note_versions WHERE session_id=?",
            (session_id,),
        ).fetchone()["next_version"]
        connection.execute(
            "INSERT INTO note_versions(session_id,version,content,created_at,source,revision) VALUES(?,?,?,?,?,?)",
            (session_id, version, content, _now(), source, _revision(content)),
        )
        return int(version)

    def _replace_search_docs(self, connection: sqlite3.Connection, record: dict[str, Any], tags: list[str]) -> None:
        session_id = record["session_id"]
        if self.fts_tokenizer:
            connection.execute("DELETE FROM search_fts WHERE session_id=?", (session_id,))
        connection.execute("DELETE FROM search_docs WHERE session_id=?", (session_id,))
        docs: list[tuple[str, str, str, float | None]] = []

        def add(field: str, text: str, location: str = "", timestamp: float | None = None) -> None:
            clean = text.strip()
            if clean:
                docs.append((field, clean, location, timestamp))

        add("course", record["course"], "session.json:course")
        add("teacher", record["teacher"] or "", "session.json:teacher")
        for tag in tags:
            add("tag", tag, "library:tag")
        for line_number, line in enumerate(record["report"].splitlines(), 1):
            match = TIMESTAMP_RE.match(line)
            add("note", line, f"note.json:report:L{line_number}", float(match.group(1)) if match else None)
        for position, (text, timestamp) in enumerate(_flatten_text(record["transcript"])):
            add("transcript", text, f"transcript[{position}]", timestamp)
        for position, (text, timestamp) in enumerate(_flatten_text(record["ocr"])):
            add("ocr", text, f"note.json:ocr[{position}]", timestamp)
        try:
            reference = (record["directory"] / "reference.txt").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            reference = ""
        for line_number, line in enumerate(reference.splitlines(), 1):
            add("ocr", line, f"reference.txt:L{line_number}")
        for field, text, location, timestamp in docs:
            cursor = connection.execute(
                "INSERT INTO search_docs(session_id,field,text,folded_text,location,timestamp) VALUES(?,?,?,?,?,?)",
                (session_id, field, text, text.casefold(), location, timestamp),
            )
            if self.fts_tokenizer:
                connection.execute("INSERT INTO search_fts(rowid,session_id,field,text) VALUES(?,?,?,?)",
                                   (cursor.lastrowid, session_id, field, text.casefold()))

    def list_sessions(self, include_deleted: bool = False, course: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if not include_deleted:
            clauses.append("deleted_at IS NULL")
        if course:
            clauses.append("course LIKE ? ESCAPE '\\'")
            parameters.append("%" + self._like_escape(course) + "%")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._read_db() as connection:
            rows = connection.execute("SELECT * FROM sessions" + where + " ORDER BY recorded_at DESC, session_id", parameters)
            return [self._session_dict(row) for row in rows]

    @staticmethod
    def _session_dict(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item.pop("managed_fields", None)
        try:
            item["tags"] = _as_tags(json.loads(item.pop("tags_json", "[]")))
        except (TypeError, json.JSONDecodeError):
            item["tags"] = []
            item.pop("tags_json", None)
        item["favorite"] = bool(item["favorite"])
        item["path"] = item.pop("session_path")
        return item

    def get_session(self, session_id: str) -> dict[str, Any]:
        directory = self._session_directory(session_id)
        with self._read_db() as connection:
            row = connection.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None:
            self.scan()
            with self._read_db() as connection:
                row = connection.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        if row is None or not (directory / "session.json").is_file():
            raise SessionNotFound("未找到本地课程资料")
        item = self._session_dict(row)
        try:
            note = self._normalize_note(self._json_file(directory / "note.json", {}))
            transcript = self._json_file(directory / "transcript.json", [])
        except (OSError, ValueError) as exc:
            raise LibraryError("课程笔记或逐字稿损坏，请检查原始文件") from exc
        item["note_revision"] = _revision(note["report"])
        item["note"] = note if (directory / "note.json").is_file() else None
        item["transcript"] = note.get("transcript") or transcript
        item["directory"] = str(directory)
        return item

    def update_metadata(self, session_id: str, **changes: Any) -> dict[str, Any]:
        allowed = {"course", "semester", "teacher", "week", "section", "tags", "favorite"}
        unknown = set(changes) - allowed
        if unknown or not changes:
            raise ValueError(f"仅支持更新 {', '.join(sorted(allowed))}")
        directory = self._session_directory(session_id)
        if "course" in changes:
            name = changes["course"]
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or "/" in name:
                raise LibraryError("请填写课程名（最多 100 字，不含斜线）")
            changes["course"] = name.strip()
        assignments: list[str] = []
        values: list[Any] = []
        normalized_tags: list[str] | None = None
        for field, value in changes.items():
            if field == "tags":
                normalized_tags = _as_tags(value)
                assignments.append("tags_json=?")
                values.append(json.dumps(normalized_tags, ensure_ascii=False))
            elif field == "favorite":
                if not isinstance(value, (bool, int)):
                    raise ValueError("favorite 必须是布尔值")
                assignments.append("favorite=?")
                values.append(int(bool(value)))
            else:
                if value is not None and (not isinstance(value, (str, int)) or len(str(value)) > 200):
                    raise ValueError(f"{field} 必须是 200 字以内的文本")
                assignments.append(f"{field}=?")
                values.append(str(value).strip() if value is not None else None)
        assignments.append("managed_fields=?")
        with self._write_db() as connection:
            exists = connection.execute("SELECT managed_fields FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if not exists:
                raise SessionNotFound("未找到本地课程资料")
            # The course name lives in session.json, unlike library-only fields.
            fields = sorted(set(json.loads(exists[0])).union(changes) - {"course"})
            values.extend([json.dumps(fields), _now(), session_id])
            connection.execute(f"UPDATE sessions SET {', '.join(assignments)}, updated_at=? WHERE session_id=?", values)
            if normalized_tags is not None:
                connection.execute("DELETE FROM session_tags WHERE session_id=?", (session_id,))
                connection.executemany(
                    "INSERT INTO session_tags(session_id,tag,folded_tag) VALUES(?,?,?)",
                    [(session_id, tag, tag.casefold()) for tag in normalized_tags],
                )
            row = connection.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            record = self._load_record(directory)
            self._apply_managed(record, row)
            rename = "course" in changes and changes["course"] != record["course"]
            if rename:
                record["course"] = record["session"]["course"] = changes["course"]
            self._replace_search_docs(connection, record, self._tags_for(connection, session_id))
            if rename:
                if self._signature(directory) != record["signature"]:
                    raise LibraryError("课程资料已变化，请刷新后重试")
                self._atomic_write_json(directory / "session.json", record["session"])
                signature = self._signature(directory) if row["file_signature"] == record["signature"] else ""
                connection.execute("UPDATE sessions SET file_signature=? WHERE session_id=?", (signature, session_id))
        return self.get_session(session_id)

    @staticmethod
    def _like_escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def search(self, query: str, *, course: str | None = None, start: str | None = None,
               end: str | None = None, tags: list[str] | tuple[str, ...] | None = None,
               session_id: str | None = None, fields: list[str] | tuple[str, ...] | None = None,
               limit: int = 50, include_deleted: bool = False) -> list[dict[str, Any]]:
        needle = query.strip()
        if not needle:
            return []
        limit = min(max(int(limit), 1), 200)
        clauses: list[str] = []
        parameters: list[Any] = []
        if not include_deleted:
            clauses.append("s.deleted_at IS NULL")
        if course:
            clauses.append("s.course LIKE ? ESCAPE '\\'")
            parameters.append("%" + self._like_escape(course) + "%")
        if start:
            clauses.append("s.recorded_at >= ?")
            parameters.append(start)
        if end:
            clauses.append("substr(s.recorded_at,1,10) <= ?" if len(end) == 10 else "s.recorded_at <= ?")
            parameters.append(end)
        if session_id:
            self._session_directory(session_id)
            clauses.append("s.session_id=?")
            parameters.append(session_id)
        supported = {"course", "teacher", "note", "transcript", "ocr", "tag"}
        if fields is not None:
            selected = [field for field in fields if field in supported]
            if not selected:
                return []
            clauses.append("d.field IN (" + ",".join("?" for _ in selected) + ")")
            parameters.extend(selected)
        for tag in _as_tags(tags):
            clauses.append("EXISTS (SELECT 1 FROM session_tags st WHERE st.session_id=s.session_id AND st.folded_tag=?)")
            parameters.append(tag.casefold())
        where = " AND ".join(clauses) if clauses else "1=1"
        folded = needle.casefold()
        rows: list[sqlite3.Row] = []
        with self._read_db() as connection:
            # SQLite selects bare columns from the row with min(doc_id) in each group.
            if self.fts_tokenizer and len(folded) >= 3 and "\x00" not in folded:
                phrase = '"' + folded.replace('"', '""') + '"'
                try:
                    rows = connection.execute(
                        "SELECT d.*,s.course,s.teacher,s.recorded_at,min(d.doc_id) AS first_doc FROM search_fts f "
                        "JOIN search_docs d ON d.doc_id=f.rowid JOIN sessions s ON s.session_id=d.session_id "
                        f"WHERE search_fts MATCH ? AND {where} GROUP BY d.session_id,d.field ORDER BY s.recorded_at DESC,d.doc_id LIMIT ?",
                        [phrase, *parameters, limit],
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                rows = connection.execute(
                    "SELECT d.*,s.course,s.teacher,s.recorded_at,min(d.doc_id) AS first_doc FROM search_docs d "
                    "JOIN sessions s ON s.session_id=d.session_id "
                    f"WHERE instr(d.folded_text,?)>0 AND {where} GROUP BY d.session_id,d.field ORDER BY s.recorded_at DESC,d.doc_id LIMIT ?",
                    [folded, *parameters, limit],
                ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            text = row["text"]
            index = text.casefold().find(folded)
            if index < 0:
                index = 0
            left, right = max(0, index - 54), min(len(text), index + len(needle) + 90)
            snippet = ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")
            results.append({
                "sessionId": row["session_id"], "course": row["course"], "teacher": row["teacher"],
                "recordedAt": row["recorded_at"], "field": row["field"], "snippet": snippet,
                "location": row["location"], "timestamp": row["timestamp"],
            })
        return results

    def note_state(self, session_id: str) -> dict[str, Any]:
        item = self.get_session(session_id)
        markdown = (item["note"] or {}).get("report", "")
        return {"markdown": markdown, "revision": _revision(markdown), "version": item["note_version"]}

    def list_versions(self, session_id: str) -> list[dict[str, Any]]:
        self._session_directory(session_id)
        with self._read_db() as connection:
            rows = connection.execute(
                "SELECT version,created_at,source,revision,length(content) AS characters "
                "FROM note_versions WHERE session_id=? ORDER BY version DESC", (session_id,)
            )
            return [dict(row) for row in rows]

    def get_version(self, session_id: str, version: int) -> dict[str, Any]:
        self._session_directory(session_id)
        with self._read_db() as connection:
            row = connection.execute(
                "SELECT version,content,created_at,source,revision FROM note_versions "
                "WHERE session_id=? AND version=?", (session_id, int(version))
            ).fetchone()
        if row is None:
            raise SessionNotFound("未找到该笔记版本")
        return dict(row)

    def before_generation(self, session_id: str, expected_revision: str) -> dict[str, Any]:
        """Snapshot the current note before an external generator starts."""
        self.get_session(session_id)
        with self._write_db() as connection:
            row, note = self._check_revision(connection, session_id, expected_revision)
            version = self._snapshot(connection, session_id, note["report"], "before-generation")
            if version != row["note_version"]:
                connection.execute("UPDATE sessions SET note_version=? WHERE session_id=?", (version, session_id))
            return {"markdown": note["report"], "revision": expected_revision, "version": version}

    def _check_revision(self, connection, session_id, expected_revision):
        row = connection.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
        directory = self._session_directory(session_id)
        if not row or not (directory / "session.json").is_file():
            raise SessionNotFound("未找到本地课程资料")
        if row["deleted_at"]:
            raise LibraryError("请先从回收站恢复课程")
        note = self._normalize_note(self._json_file(directory / "note.json", {}))
        current = _revision(note["report"])
        if expected_revision != current:
            raise NoteConflict(expected_revision, current)
        return row, note

    def _snapshot(self, connection, session_id, markdown, source):
        latest = connection.execute(
            "SELECT version,revision FROM note_versions WHERE session_id=? ORDER BY version DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if latest and latest["revision"] == _revision(markdown):
            return latest["version"]
        if not markdown and not latest:
            return 0
        return self._insert_version(connection, session_id, markdown, source)

    def save_note(self, session_id: str, markdown: str, *, expected_revision: str,
                  source: str = "edit") -> dict[str, Any]:
        return self._save(session_id, markdown, expected_revision, source, {})

    def save_generated_note(self, session_id: str, markdown: str, *, expected_revision: str,
                            frames: list | None = None, transcript: list | None = None,
                            warning: str | None = None, intelligence: dict | None = None) -> dict[str, Any]:
        """Accept the engine's result in memory, before it writes note.json."""
        extra = {k: v for k, v in dict(frames=frames, transcript=transcript, warning=warning,
                                       intelligence=intelligence).items()
                 if v is not None}
        return self._save(session_id, markdown, expected_revision, "generated", extra)

    def get_reference(self, session_id: str) -> str:
        directory = self._session_directory(session_id)
        path = directory / "reference.txt"
        self._check_file(path)
        if not path.is_file():
            return ""
        try:
            return path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as exc:
            raise LibraryError("无法读取课件补充文本") from exc

    def save_reference(self, session_id: str, text: str) -> dict[str, Any]:
        if not isinstance(text, str):
            raise TypeError("课件补充文本必须是字符串")
        if len(text) > 500_000:
            raise ValueError("课件补充文本过长（最多 50 万字符）")
        self.get_session(session_id)
        directory = self._session_directory(session_id)
        path = directory / "reference.txt"
        self._check_file(path)
        with self._write_db() as connection:
            row = connection.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if not row or not (directory / "session.json").is_file():
                raise SessionNotFound("未找到本地课程资料")
            if row["deleted_at"]:
                raise LibraryError("请先从回收站恢复课程")
            if text.strip():
                temporary: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                                     prefix=".reference.txt.", suffix=".tmp",
                                                     dir=directory, delete=False) as stream:
                        temporary = Path(stream.name)
                        stream.write(text)
                        stream.flush()
                        os.fsync(stream.fileno())
                    _atomic_replace(temporary, path)
                except Exception:
                    if temporary:
                        temporary.unlink(missing_ok=True)
                    raise
            elif path.exists():
                path.unlink()
            record = self._load_record(directory)
            self._apply_managed(record, row)
            self._replace_search_docs(connection, record, self._tags_for(connection, session_id))
            connection.execute("UPDATE sessions SET file_signature=?, updated_at=? WHERE session_id=?",
                               (record["signature"], _now(), session_id))
        return {"sessionId": session_id, "characters": len(text)}

    def _save(self, session_id, markdown, expected_revision, source, extra):
        if not isinstance(markdown, str):
            raise TypeError("Markdown 笔记必须是文本")
        if not isinstance(expected_revision, str) or not expected_revision:
            raise ValueError("保存笔记必须提供 expected_revision")
        self.get_session(session_id)
        directory = self._session_directory(session_id)
        path = directory / "note.json"
        with self._write_db() as connection:
            row, note = self._check_revision(connection, session_id, expected_revision)
            record = self._load_record(directory)
            if note != record["note"]:
                raise NoteConflict(expected_revision, _revision(record["report"]))
            self._apply_managed(record, row)
            self._snapshot(connection, session_id, note["report"], "pre-edit")
            version = self._snapshot(connection, session_id, markdown, source)
            note.update(extra, report=markdown)
            record.update(report=markdown, transcript=note.get("transcript") or record["transcript"])
            self._replace_search_docs(connection, record, self._tags_for(connection, session_id))
            revision = _revision(markdown)
            status = ("ready" if markdown.strip() else "transcribed" if record["transcript"] else
                      "recorded" if record["duration"] or any(directory.glob("audio-*.wav")) else "empty")
            # Stage the DB changes first. JSON is authoritative after the atomic rename.
            # If commit is interrupted, the old signature forces reconciliation on scan.
            if self._signature(directory) != record["signature"]:
                raise NoteConflict(expected_revision, _revision(self._load_record(directory)["report"]))
            if note != record["note"] or not record["note_exists"]:
                self._atomic_write_json(path, note)
            signature = self._signature(directory) if row["file_signature"] == record["signature"] else ""
            connection.execute(
                "UPDATE sessions SET note_status=?,note_version=?,note_revision=?,file_signature=?,updated_at=? "
                "WHERE session_id=?", (status, version, revision, signature, _now(), session_id),
            )
            return {"markdown": markdown, "revision": revision, "version": version}

    @staticmethod
    def _atomic_write_json(path: Path, value: Any) -> None:
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             prefix=f".{path.name}.", suffix=".tmp",
                                             dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            _atomic_replace(temporary, path)
        except Exception:
            if temporary:
                temporary.unlink(missing_ok=True)
            raise

    def restore_version(self, session_id: str, version: int, *, expected_revision: str) -> dict[str, Any]:
        old = self.get_version(session_id, version)
        return self.save_note(session_id, old["content"], expected_revision=expected_revision,
                              source=f"restore:{int(version)}")

    def soft_delete(self, session_id: str) -> dict[str, Any]:
        self._session_directory(session_id)
        with self._write_db() as connection:
            cursor = connection.execute("UPDATE sessions SET deleted_at=?,updated_at=? WHERE session_id=?",
                                        (_now(), _now(), session_id))
            if not cursor.rowcount:
                raise SessionNotFound("未找到本地课程资料")
        return self.get_session(session_id)

    def list_trash(self) -> list[dict[str, Any]]:
        return [item for item in self.list_sessions(include_deleted=True) if item["deleted_at"]]

    def restore_session(self, session_id: str) -> dict[str, Any]:
        directory = self._session_directory(session_id)
        if not (directory / "session.json").is_file():
            raise SessionNotFound("原始课程文件不存在，无法恢复")
        with self._write_db() as connection:
            cursor = connection.execute(
                "UPDATE sessions SET deleted_at=NULL,missing_files=0,updated_at=? WHERE session_id=?",
                (_now(), session_id),
            )
            if not cursor.rowcount:
                raise SessionNotFound("未找到可恢复的课程记录")
        return self.get_session(session_id)

    def purge_session(self, session_id: str, *, confirmed: bool = False) -> None:
        """Permanently remove a session only after an explicit confirmation flag."""
        if confirmed is not True:
            raise LibraryError("永久删除需要 confirmed=True 的明确调用")
        directory = self._session_directory(session_id)
        with self._write_db() as connection:
            row = connection.execute("SELECT deleted_at FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if not row or not row[0]:
                raise LibraryError("请先将课程移入回收站")
            if directory.exists():
                self._session_directory(session_id)
                shutil.rmtree(directory)
            if self.fts_tokenizer:
                connection.execute("DELETE FROM search_fts WHERE session_id=?", (session_id,))
            connection.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
