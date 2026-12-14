import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from replay_companion.library import Library, LibraryError, NoteConflict, SessionNotFound, UnsafeSessionPath
from replay_companion.library.core import SCHEMA_VERSION, _atomic_replace

SID = "1" * 32
OTHER = "2" * 32
TEXT = "课堂重点是连续随机变量的分布函数。"


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8-sig")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "中文 课堂"
        self.folder = self.root / SID
        self.folder.mkdir(parents=True)
        self.meta = dict(sessionId=SID, course="概率论", teacher="陈老师", source="browser",
                         duration=90, createdAt="2026-12-10T10:30:00+08:00", tags=["期末"])
        write(self.folder / "session.json", self.meta)
        self.note = dict(report=TEXT, frames=[{"timestampMs": 12}], warning="保留字段",
                         transcript=["[21.45s] 接下来介绍二项分布"], ocrResults=[
                             {"timestampMs": 30000, "text": "投影上的正态分布曲线"}])
        write(self.folder / "note.json", self.note)
        write(self.folder / "transcript.json", self.note["transcript"])
        (self.folder / "audio-001.wav").write_bytes(b"fixture")
        self.lib = Library(self.root)
        self.assertEqual(self.lib.scan(), {"indexed": 1, "unchanged": 0, "errors": 0})
        self.rev = self.lib.note_state(SID)["revision"]

    def test_legacy_and_incremental(self):
        self.assertEqual(self.lib.scan()["unchanged"], 1)
        item = self.lib.get_session(SID)
        self.assertEqual((item["duration"], item["source_type"], item["note_status"]), (90, "browser", "ready"))
        write(self.folder / "note.json", "原来的文本笔记")
        self.assertEqual(self.lib.scan()["indexed"], 1)
        self.assertEqual(self.lib.note_state(SID)["markdown"], "原来的文本笔记")
        (self.folder / "note.json").unlink()
        self.lib.scan()
        self.assertEqual(self.lib.get_session(SID)["note_status"], "transcribed")
        self.assertTrue(self.lib.search("二项分布"))
        (self.folder / "session.json").unlink()
        self.lib.scan()
        self.assertEqual(self.lib.list_sessions()[0]["missing_files"], 1)
        write(self.folder / "session.json", self.meta)
        self.lib.scan()
        self.assertFalse(self.lib.get_session(SID)["missing_files"])

    def test_continuous_search_and_locations(self):
        for mode in (self.lib.fts_tokenizer, None):
            with patch.object(self.lib, "fts_tokenizer", mode):
                for query in ("随", "随机", "随机变量", "是连续随机变量的"):
                    hit, = self.lib.search(query)
                    self.assertIn(query, hit["snippet"])
                    self.assertEqual(hit["location"], "note.json:report:L1")
                for term, field, stamp in (("概率论", "course", None), ("陈老师", "teacher", None),
                                           ("二项分布", "transcript", 21.45), ("正态分布", "ocr", 30),
                                           ("期末", "tag", None)):
                    hit, = self.lib.search(term, fields=[field])
                    self.assertEqual(hit["timestamp"], stamp)
                self.assertFalse(self.lib.search("' OR 1=1 --"))
                self.assertFalse(self.lib.search("变量", course="%"))

    def test_course_time_and_tags(self):
        folder = self.root / OTHER
        folder.mkdir()
        write(folder / "session.json", dict(self.meta, sessionId=OTHER, course="统计学", tags=["课堂"]))
        write(folder / "note.json", {"markdown": ("随机变量\n" * 100)})
        self.lib.scan()
        self.assertEqual(len(self.lib.search("随机变量", limit=2)), 2)
        hit, = self.lib.search("随机变量", course="概率", start="2026-12-01", end="2026-12-10", tags=["期末"])
        self.assertEqual(hit["sessionId"], SID)
        self.assertFalse(self.lib.search("随机变量", tags=["期末", "课堂"]))
        self.assertFalse(self.lib.search("随机变量", start="2026-12-11"))

    def test_rename_survives_rebuild_without_touching_note_or_other_sessions(self):
        other = self.root / OTHER
        other.mkdir()
        write(other / "session.json", dict(self.meta, sessionId=OTHER))
        self.lib.scan()
        before = (self.folder / "note.json").read_bytes()
        versions = self.lib.list_versions(SID)
        result = self.lib.update_metadata(SID, course="  高等数学 · 极限  ", teacher="张老师")
        self.assertEqual(result["course"], "高等数学 · 极限")
        self.assertEqual(result["teacher"], "张老师")
        self.assertEqual(result["note_revision"], self.rev)
        self.assertEqual(self.lib.list_versions(SID), versions)
        self.assertEqual((self.folder / "note.json").read_bytes(), before)
        self.assertEqual((self.folder / "audio-001.wav").read_bytes(), b"fixture")
        self.assertEqual(json.loads((self.folder / "session.json").read_text("utf-8")),
                         dict(self.meta, course="高等数学 · 极限"))
        self.assertEqual([x["sessionId"] for x in self.lib.search("概率论", fields=["course"])], [OTHER])
        self.assertEqual(self.lib.search("极限", fields=["course"])[0]["sessionId"], SID)
        self.lib.rebuild_index()
        self.assertEqual(self.lib.get_session(SID)["course"], "高等数学 · 极限")

    def test_rename_validation_and_rollback(self):
        for name in (None, "  ", "a/b", "长" * 101):
            with self.assertRaises(LibraryError):
                self.lib.update_metadata(SID, course=name)
        with patch.object(self.lib, "_atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.lib.update_metadata(SID, course="高数", teacher="张老师")
        self.assertEqual(self.lib.get_session(SID)["course"], "概率论")
        self.assertEqual(self.lib.get_session(SID)["teacher"], "陈老师")
        self.assertFalse(self.lib.search("高数", fields=["course"]))

    def test_metadata_survives_edit_and_scan(self):
        self.lib.update_metadata(SID, teacher="周老师", tags=["复习", "Review", "review"],
                                 week=3, section=2, semester="秋季", favorite=True)
        self.assertFalse(self.lib.search("陈老师"))
        self.assertTrue(self.lib.search("周老师"))
        self.lib.save_note(SID, "新的内容", expected_revision=self.rev)
        write(self.folder / "session.json", dict(self.meta, duration=99))
        self.lib.scan()
        item = self.lib.get_session(SID)
        self.assertEqual((item["teacher"], item["tags"], item["favorite"]), ("周老师", ["复习", "Review"], True))
        self.assertEqual((item["week"], item["section"], item["duration"]), ("3", "2", 99))
        self.assertTrue(self.lib.search("周老师", tags=["REVIEW"]))
        self.assertFalse(self.lib.search("期末"))
        with self.assertRaises(ValueError):
            self.lib.update_metadata(SID, note_version=10)

    def test_history_and_material(self):
        files = [self.folder / "transcript.json", self.folder / "audio-001.wav", self.folder / "session.json"]
        original = [path.read_bytes() for path in files]
        current = self.lib.save_note(SID, "修改内容", expected_revision=self.rev)
        self.assertFalse(self.lib.search("随机变量"))
        restored = self.lib.restore_version(SID, 1, expected_revision=current["revision"])
        self.assertEqual(restored["markdown"], TEXT)
        self.assertEqual(self.lib.get_version(SID, 2)["content"], "修改内容")
        self.assertEqual([v["version"] for v in self.lib.list_versions(SID)], [3, 2, 1])
        self.assertEqual([path.read_bytes() for path in files], original)
        self.assertEqual(self.lib.get_session(SID)["note"], self.note)

    def test_ai_and_manual_conflict(self):
        snapshot = self.lib.before_generation(SID, self.rev)
        current = self.lib.save_note(SID, "手改", expected_revision=self.rev)
        with self.assertRaises(NoteConflict):
            self.lib.save_generated_note(SID, "重生成", expected_revision=snapshot["revision"])
        with self.assertRaises(NoteConflict):
            self.lib.before_generation(SID, self.rev)
        self.assertEqual(self.lib.note_state(SID)["markdown"], "手改")
        self.lib.save_generated_note(SID, "重生成", expected_revision=current["revision"],
                                     transcript=["[5s] 新转写"], frames=[], warning="")
        self.assertEqual(self.lib.get_version(SID, 2)["content"], "手改")
        self.assertEqual(self.lib.search("新转写")[0]["timestamp"], 5)

    def test_external_change_and_snapshot(self):
        write(self.folder / "note.json", {"report": "外部编辑"})
        with self.assertRaises(NoteConflict):
            self.lib.save_note(SID, "旧窗口", expected_revision=self.rev)
        rev = self.lib.note_state(SID)["revision"]
        snapshot = self.lib.before_generation(SID, rev)
        self.assertEqual(self.lib.get_version(SID, snapshot["version"])["content"], "外部编辑")

    def test_failed_write_rolls_back(self):
        with patch.object(self.lib, "_atomic_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.lib.save_note(SID, "失败编辑", expected_revision=self.rev)
        self.assertEqual(len(self.lib.list_versions(SID)), 1)
        self.assertTrue(self.lib.search("随机变量"))
        self.assertEqual(self.lib.note_state(SID)["markdown"], TEXT)

    def test_corruption_recovered_from_json(self):
        self.lib.database_path.write_bytes(b"corrupt")
        recovered = Library(self.root)
        self.assertTrue(recovered.search("随机变量"))
        self.assertTrue(list(self.root.glob("*.corrupt-*")))
        self.assertEqual(recovered.get_session(SID)["note"], self.note)

    def test_healthy_rebuild_preserves_history_and_trash(self):
        self.lib.save_note(SID, "重建内容", expected_revision=self.rev)
        self.lib.update_metadata(SID, tags=["本地标签"])
        self.lib.soft_delete(SID)
        self.assertEqual(self.lib.rebuild_index()["indexed"], 1)
        self.assertEqual(self.lib.list_trash()[0]["tags"], ["本地标签"])
        self.assertEqual(self.lib.get_version(SID, 1)["content"], TEXT)
        self.lib.restore_session(SID)
        self.assertTrue(self.lib.search("重建内容"))

    def test_migrate_and_reject_newer(self):
        self.lib.update_metadata(SID, teacher="迁移老师", tags=["期末", "额外标签"])
        with self.lib._write_db() as db:
            db.execute("ALTER TABLE sessions DROP COLUMN managed_fields")
            db.execute("ALTER TABLE sessions DROP COLUMN missing_files")
            db.execute("DROP TABLE session_tags")
            db.execute("PRAGMA user_version=1")
        migrated = Library(self.root)
        self.assertTrue(migrated.search("随机变量", tags=["期末"]))
        migrated.scan()
        self.assertTrue(migrated.search("迁移老师", tags=["额外标签"]))
        with migrated._write_db() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            db.execute("PRAGMA user_version=999")
        with self.assertRaises(LibraryError):
            Library(self.root)
        self.assertFalse(list(self.root.glob("*.corrupt-*")))

    def test_locked_db_not_quarantined(self):
        with patch.object(Library, "_initialize_database", side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                Library(self.root)
        self.assertFalse(list(self.root.glob("*.corrupt-*")))

    def test_no_trigram_then_reopen(self):
        original = Library._connect

        class NoTrigram(sqlite3.Connection):
            def execute(self, sql, *args):
                if "temp.probe" in sql:
                    raise sqlite3.OperationalError("no such tokenizer: trigram")
                return super().execute(sql, *args)

        def connect(lib):
            db = sqlite3.connect(lib.database_path, factory=NoTrigram, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            return db

        with patch.object(Library, "_connect", connect):
            legacy = Library(self.root)
            self.assertIsNone(legacy.fts_tokenizer)
            legacy.save_note(SID, "拼接连续中文内容", expected_revision=self.rev)
            self.assertTrue(legacy.search("连续中文"))
        self.assertIs(Library._connect, original)
        restored = Library(self.root)
        self.assertTrue(restored.search("连续中文"))
        self.assertFalse(restored.search("随机变量"))

    def test_generation_from_empty_cache_only(self):
        (self.folder / "note.json").unlink()
        self.lib.scan()
        state = self.lib.note_state(SID)
        self.lib.before_generation(SID, state["revision"])
        cache = (self.folder / "transcript.json").read_bytes()
        new = self.lib.save_generated_note(SID, "第一份报告", expected_revision=state["revision"],
                                           transcript=self.note["transcript"], frames=[], warning="")
        self.assertEqual(new, self.lib.note_state(SID))
        self.assertEqual(self.lib.search("二项分布")[0]["timestamp"], 21.45)
        self.assertEqual((self.folder / "transcript.json").read_bytes(), cache)

    def test_trash_and_explicit_purge(self):
        with self.assertRaises(LibraryError):
            self.lib.purge_session(SID, confirmed=True)
        self.lib.soft_delete(SID)
        self.assertFalse(self.lib.search("随机变量"))
        self.assertFalse(self.lib.list_sessions())
        self.assertTrue(self.lib.list_trash())
        with self.assertRaises(LibraryError):
            self.lib.save_note(SID, "错误", expected_revision=self.rev)
        self.lib.restore_session(SID)
        self.assertEqual(self.lib.get_session(SID)["note"], self.note)
        self.lib.soft_delete(SID)
        with self.assertRaises(LibraryError):
            self.lib.purge_session(SID)
        self.lib.purge_session(SID, confirmed=True)
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.lib.list_versions(SID))

    def test_invalid_session_and_corrupt_note(self):
        for name in ("../other", "", "C:\\", SID + "/.."):
            with self.assertRaises(UnsafeSessionPath):
                self.lib.get_session(name)
        with self.assertRaises(SessionNotFound):
            self.lib.note_state(OTHER)
        (self.folder / "note.json").write_text("{", encoding="utf8")
        self.assertEqual(self.lib.scan()["errors"], 1)
        with self.assertRaises(LibraryError):
            self.lib.save_note(SID, "覆盖", expected_revision=self.rev)
        self.assertEqual((self.folder / "note.json").read_text(), "{")

    def test_concurrent_search_writes_and_scans(self):
        second = Library(self.root)

        def task(i):
            lib = second if i % 2 else self.lib
            if i % 4 == 0:
                self.assertTrue(lib.search("概率论"))
            elif i % 4 == 1:
                self.assertEqual(lib.scan()["errors"], 0)
            else:
                try:
                    return lib.save_note(SID, f"胜出编辑{i}", expected_revision=self.rev)
                except NoteConflict:
                    return None

        with ThreadPoolExecutor(max_workers=6) as pool:
            winner, = filter(None, pool.map(task, range(20)))
        self.assertEqual(self.lib.note_state(SID), winner)
        self.assertTrue(second.search(winner["markdown"]))
        self.assertEqual(len(second.list_versions(SID)), 2)

    def test_atomic_replace_retries_transient_windows_permission_error(self):
        src = self.root / "src.tmp"
        dst = self.root / "dst.json"
        src.write_text('{"ok":true}', encoding="utf-8")
        attempts = {"count": 0}
        real_replace = Path.replace

        def flaky_replace(path_self, target):
            if path_self == src and attempts["count"] < 2:
                attempts["count"] += 1
                raise PermissionError(5, "Access is denied", str(target))
            return real_replace(path_self, target)

        with patch("replay_companion.library.core.os.name", "nt"), \
             patch("replay_companion.library.core.time.sleep"), \
             patch.object(Path, "replace", flaky_replace):
            _atomic_replace(src, dst)
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(dst.read_text(encoding="utf-8"), '{"ok":true}')
