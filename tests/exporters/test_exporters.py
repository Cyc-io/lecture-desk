import json
import os
import posixpath
import re
import subprocess
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from docx import Document
from PIL import Image

from replay_companion.exporters import (
    export_docx, export_markdown_course, export_markdown_session, export_pdf, pdf,
)
from replay_companion.exporters.common import ExportError, local_asset, safe_component
from replay_companion.library import Library
from tests.exporters.sample import COURSE, REPORT, SID, fixture

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


class ExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.notes = self.root / "模拟 本地资料"
        self.folder = fixture(self.notes)
        self.out = self.root / "课堂 导出"
        self.lib = Library(self.notes)
        self.lib.scan()
        self.modules = Path(os.environ.get("LECTURE_TEST_MODULES", pdf.MODULES))

    def edit(self, text):
        self.lib.save_note(SID, text, expected_revision=self.lib.note_state(SID)["revision"])

    def test_markdown_local_and_private(self):
        self.edit(REPORT + "\n![示例](board-0000075000.jpg)\n![拒绝](../private.jpg)\n"
                  "![远程](https://invalid.example/test.png)\n<img src='https://invalid.example'>")
        folder = export_markdown_session(self.lib, SID, self.out)
        md = (folder / "note.md").read_text("utf8")
        self.assertTrue(md.startswith("---\ntitle:"))
        self.assertIn(r"\frac", md)
        self.assertIn("01:15", md)
        self.assertNotIn("NEVER_INCLUDE_CONFIG", md)
        self.assertNotIn("private.jpg", md)
        self.assertNotIn("<img", md)
        self.assertNotIn("test.png", md)
        images = re.findall(r"!\[.*?\]\((.*?)\)", md)
        self.assertEqual(len(images), 2)
        for relative in images:
            self.assertTrue((folder / relative).resolve().is_relative_to(folder))
            with Image.open(folder / relative) as image:
                image.verify()
        other = export_markdown_session(self.lib, SID, self.out, include_front_matter=False)
        self.assertNotEqual(folder, other)
        self.assertTrue((other / "note.md").read_text("utf8").startswith("# "))

    def test_batch_same_date_and_prefix(self):
        fixture(self.notes, SID[:-1] + "2")
        fixture(self.notes, SID[:-1] + "3", COURSE + "拓展")
        self.lib.scan()
        archive = export_markdown_course(self.lib, COURSE, self.out, zip_bundle=True)
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            names = z.namelist()
            self.assertEqual(len(names), 5)
            notes = [p for p in names if p.endswith("/note.md")]
            self.assertEqual(len(notes), 2)
            index = z.read("index.md").decode()
            for note in notes:
                self.assertIn(note[:-3], index)
                md = z.read(note).decode()
                path, = re.findall(r"!\[.*?\]\((.*?)\)", md)
                target = posixpath.normpath(posixpath.join(posixpath.dirname(note), path))
                self.assertIn(target, names)
                self.assertTrue(target.startswith("attachments/"))
            self.assertNotIn(b"NEVER_INCLUDE_CONFIG", b"".join(z.read(name) for name in names))

    def test_old_board_jpeg(self):
        (self.folder / "note.json").unlink()
        self.lib.scan()
        folder = export_markdown_session(self.lib, SID, self.out)
        self.assertEqual(len(list(folder.rglob("*.jpg"))), 1)
        self.assertIn("PPT · 01:15", (folder / "note.md").read_text("utf8"))

    def test_windows_names_and_path_escape(self):
        for reserved in ["CON", "aux.jpg", "LPT1", "COM2.txt"]:
            self.assertTrue(safe_component(reserved).startswith("_"))
        for name in ("../课程?*:|", "a\\b", " . ", "课"*300):
            clean = safe_component(name)
            self.assertTrue(0 < len(clean) <= 72)
            self.assertNotRegex(clean, r'[<>:"/\\|?*]')
        (self.notes / "private.jpg").write_bytes(b"private")
        for value in ("../private.jpg", "%2e%2e/private.jpg", "C:/private.jpg",
                      "file:///private.jpg", "//host/x.jpg", "NUL.jpg", "foo:stream.jpg",
                      "http://[invalid", "x\\y.jpg", "test%00.jpg"):
            self.assertIsNone(local_asset(self.folder, value))
        sid = "c" * 32
        fixture(self.notes, sid, '../CON:?*<课程>' + '长' * 160)
        self.lib.scan()
        root = self.out / ("子目录" * 20) / ("路径" * 30)
        bundle = export_markdown_session(self.lib, sid, root, zip_bundle=True)
        self.assertEqual(bundle.parent, root)
        self.assertTrue(zipfile.is_zipfile(bundle))

    def test_parallel_publish_no_overwrite(self):
        path = export_markdown_session(self.lib, SID, self.out, zip_bundle=True)
        path.write_bytes(b"existing")
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(lambda _: export_markdown_session(self.lib, SID, self.out, zip_bundle=True),
                                  range(6)))
        self.assertEqual(len(set(paths)), 6)
        self.assertEqual(path.read_bytes(), b"existing")
        self.assertTrue(all(zipfile.is_zipfile(p) for p in paths))
        self.assertFalse(list(self.out.glob(".lecture-*")))

    def test_cleanup_when_export_fails(self):
        with patch("replay_companion.exporters.markdown._zip_tree", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                export_markdown_session(self.lib, SID, self.out, zip_bundle=True)
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 1)):
            with self.assertRaises(ExportError):
                export_pdf(self.lib, SID, self.out, browser=__file__)
        with patch("replay_companion.exporters.word._render_markdown", side_effect=ValueError):
            with self.assertRaises(ValueError):
                export_docx(self.lib, SID, self.out)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_trash_excluded(self):
        self.lib.soft_delete(SID)
        for exporter in (export_markdown_session, export_docx, export_pdf):
            with self.assertRaises(ExportError):
                exporter(self.lib, SID, self.out)

    def test_word_native_math_and_fallback(self):
        self.edit(REPORT + "\n" + r"\[\sqrt{x^2+y_1}\]" + "\n$$\n" + r"\unknown{x}" + "\n$$\n文末段落")
        path = export_docx(self.lib, SID, self.out)
        doc = Document(path)
        self.assertEqual(len(doc.inline_shapes), 1)
        self.assertEqual(doc.tables[0].cell(2, 0).text, "不放回")
        text = "\n".join(p.text for p in doc.paragraphs)
        for term in ("课后练习", "文末段落", "未转换", r"\unknown{x}", "01:15"):
            self.assertIn(term, text)
        self.assertTrue(any(p.style.name.startswith("Heading") for p in doc.paragraphs))
        self.assertEqual(doc.sections[0].header.paragraphs[0].text, COURSE)
        with zipfile.ZipFile(path) as z:
            self.assertIsNone(z.testzip())
            self.assertIn(b" PAGE ", z.read("word/footer1.xml"))
            xml = z.read("word/document.xml")
            for tag in (b"<m:f>", b"<m:rad>", b"<m:sSup>", b"<w:tblHeader", b"<w:cantSplit"):
                self.assertIn(tag, xml)
            self.assertNotIn(b"NEVER_INCLUDE_CONFIG", xml)

    def test_pdf_markup_is_inert(self):
        markup = '</script><script>alert("bad")</script><img src="https://invalid.example/x">'
        session = self.lib.get_session(SID)
        path = self.root / "print.html"
        for modules in (self.modules, self.root / "missing"):
            with patch.object(pdf, "MODULES", modules):
                pdf._write_html(path, session, markup, [(markup, "01:15")], [], self.folder, self.root)
                html = path.read_text("utf8")
                self.assertNotIn("<script>alert", html)
                self.assertNotIn("<img src=\"https", html)
                self.assertIn("default-src 'none'", html)
                self.assertIn("img-src data:", html)
                if pdf._katex_assets():
                    script = (self.root / "renderer.js").read_text("utf8")
                    self.assertIn("trust:false", script)
                    self.assertNotIn(markup, script)
                    self.assertNotIn("url(fonts/", (self.root / "katex.css").read_text())

    @unittest.skipUnless(PdfReader and pdf.find_browser(), "需本地浏览器及测试依赖 pypdf")
    def test_pdf_browser_and_fallback(self):
        for enhanced in (True, False):
            with self.subTest(katex=enhanced), patch.object(
                    pdf, "MODULES", self.modules if enhanced else self.root / "missing"):
                if enhanced and not pdf._katex_assets():
                    self.skipTest("需项目 npm ci 后的本地资源")
                path = export_pdf(self.lib, SID, self.out)
                reader = PdfReader(path)
                self.assertGreaterEqual(len(reader.pages), 1)
                text = "".join(page.extract_text() for page in reader.pages).replace(" ", "")
                for phrase in ("条件概率", "课后练习", "不放回", "01:15", "课堂逐字稿"):
                    self.assertIn(phrase, text)
                self.assertNotIn("NEVER_INCLUDE_CONFIG", text)
                self.assertEqual("未渲染" in text, not enhanced)
                self.assertTrue(any(len(page.images) for page in reader.pages))
                for page in reader.pages:
                    self.assertAlmostEqual(float(page.mediabox.width), 595, delta=2)
                    self.assertAlmostEqual(float(page.mediabox.height), 842, delta=2)
