"""Offline DOCX export with Chinese typography and safe Markdown handling."""

from __future__ import annotations

import io
import re
import tempfile
import zipfile
from pathlib import Path

from .equations import equation
from .common import (
    ExportError,
    clean_image,
    frame_assets,
    local_asset,
    output_root,
    publish_unique,
    safe_component,
    session_metadata,
    session_source_directory,
    temporary_file,
    timestamp_label,
)

FONT_NAME = "Microsoft YaHei"
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
INLINE_RE = re.compile(r"(\$\$.+?\$\$|\$[^$]+\$|\\\(.+?\\\)|\\\[.+?\\\]|`[^`]+`|\*\*.+?\*\*|\*[^*]+\*|\[[^\]]+\]\([^)]+\))")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
LIST_RE = re.compile(r"^\s*(?:[-+*]\s+|\d+[.)]\s+)(.*)$")


def _set_font(run, size: float | None = None) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run.font.name = FONT_NAME
    if size:
        run.font.size = __import__("docx").shared.Pt(size)
    properties = run._element.get_or_add_rPr()
    fonts = properties.rFonts
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        properties.insert(0, fonts)
    fonts.set(qn("w:eastAsia"), FONT_NAME)
    fonts.set(qn("w:ascii"), FONT_NAME)
    fonts.set(qn("w:hAnsi"), FONT_NAME)


def _formula(paragraph, formula):
    try:
        paragraph._p.append(equation(formula))
    except ValueError:
        run = paragraph.add_run(f"[LaTeX 公式（未转换）] {formula}")
        run.italic = True
        _set_font(run, 10)


def _add_inline(paragraph, text: str) -> None:
    cursor = 0
    for match in INLINE_RE.finditer(text):
        if match.start() > cursor:
            run = paragraph.add_run(text[cursor:match.start()])
            _set_font(run)
        token = match.group(0)
        if token.startswith(("$", "\\(", "\\[")):
            width = 2 if token.startswith(("$$", "\\(", "\\[")) else 1
            _formula(paragraph, token[width:-width])
        elif token.startswith("`"):
            run = paragraph.add_run(token[1:-1])
            run.font.name = "Consolas"
            _set_font(run)
        elif token.startswith("**"):
            run = paragraph.add_run(token[2:-2])
            run.bold = True
            _set_font(run)
        elif token.startswith("*"):
            run = paragraph.add_run(token[1:-1])
            run.italic = True
            _set_font(run)
        else:
            run = paragraph.add_run(token[1:token.find("]")])
            _set_font(run)
        cursor = match.end()
    if cursor < len(text):
        run = paragraph.add_run(text[cursor:])
        _set_font(run)


def _set_keep_together(paragraph) -> None:
    paragraph.paragraph_format.keep_together = True


def _add_image(document, image_path: Path, caption: str = "") -> None:
    from docx.shared import Inches

    paragraph = document.add_paragraph()
    paragraph.alignment = 1
    shape = paragraph.add_run().add_picture(str(image_path) if isinstance(image_path, Path) else image_path,
                                             width=Inches(6.0))
    if shape.height > Inches(8):
        shape.width = int(shape.width * Inches(8) / shape.height)
        shape.height = Inches(8)
    paragraph.paragraph_format.keep_with_next = bool(caption)
    _set_keep_together(paragraph)
    if caption:
        caption_paragraph = document.add_paragraph()
        caption_paragraph.alignment = 1
        run = caption_paragraph.add_run(caption)
        run.italic = True
        _set_font(run, 9)
        _set_keep_together(caption_paragraph)


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells)


def _add_table(document, rows: list[str]) -> None:
    parsed = [_table_cells(row) for row in rows]
    columns = max((len(row) for row in parsed), default=0)
    if not columns:
        return
    table = document.add_table(rows=len(parsed), cols=columns)
    table.style = "Light Shading Accent 1"
    table.autofit = True
    for row_index, cells in enumerate(parsed):
        row = table.rows[row_index]
        for cell_index in range(columns):
            cell = row.cells[cell_index]
            _add_inline(cell.paragraphs[0], cells[cell_index] if cell_index < len(cells) else "")
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    _set_font(run, 9)
                    if row_index == 0:
                        run.bold = True
        row_properties = row._tr.get_or_add_trPr()
        from docx.oxml import OxmlElement
        row_properties.append(OxmlElement("w:cantSplit"))
        if row_index == 0:
            row_properties.append(OxmlElement("w:tblHeader"))


def _render_markdown(document, markdown: str, source_dir: Path) -> None:
    from docx.shared import Pt

    lines = markdown.splitlines()
    index = 0
    fenced = False
    code_lines: list[str] = []
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith("```"):
            if fenced:
                paragraph = document.add_paragraph()
                paragraph.paragraph_format.left_indent = Pt(10)
                paragraph.paragraph_format.keep_together = True
                run = paragraph.add_run("\n".join(code_lines))
                run.font.name = "Consolas"
                run.font.size = Pt(9)
                _set_font(run)
                fenced = False
                code_lines = []
            else:
                fenced = True
                code_lines = []
            index += 1
            continue
        if fenced:
            code_lines.append(line)
            index += 1
            continue
        if not stripped or stripped == "---":
            index += 1
            continue
        if stripped.startswith(("$$", "\\[")):
            close = "$$" if stripped.startswith("$$") else "\\]"
            end = index
            if close not in stripped[2:]:
                end += 1
                while end < len(lines) and close not in lines[end]:
                    end += 1
            if end < len(lines) and lines[end].rstrip().endswith(close):
                formula = "\n".join(lines[index:end + 1]).strip()[2:-2].strip()
                paragraph = document.add_paragraph()
                paragraph.alignment = 1
                _formula(paragraph, formula)
                _set_keep_together(paragraph)
                index = end + 1
                continue
        heading = HEADING_RE.match(stripped)
        if heading:
            paragraph = document.add_heading(level=min(len(heading.group(1)), 4))
            _add_inline(paragraph, heading.group(2))
            paragraph.paragraph_format.keep_with_next = True
            index += 1
            continue
        image_match = IMAGE_RE.fullmatch(stripped)
        if image_match:
            image_path = local_asset(source_dir, image_match.group(2))
            if image_path:
                _add_image(document, io.BytesIO(clean_image(image_path)), image_match.group(1))
            index += 1
            continue
        if index + 1 < len(lines) and "|" in line and _is_separator(lines[index + 1]):
            table_lines = [line]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                table_lines.append(lines[index])
                index += 1
            _add_table(document, table_lines)
            continue
        if stripped.startswith(">"):
            paragraph = document.add_paragraph(style="Quote")
            _add_inline(paragraph, stripped.lstrip("> "))
            _set_keep_together(paragraph)
            index += 1
            continue
        list_match = LIST_RE.match(line)
        if list_match:
            numbered = bool(re.match(r"^\s*\d+[.)]", line))
            style = "List Number" if numbered else "List Bullet"
            paragraph = document.add_paragraph(style=style)
            _add_inline(paragraph, list_match.group(1))
            _set_keep_together(paragraph)
            index += 1
            continue
        paragraph = document.add_paragraph()
        _add_inline(paragraph, stripped)
        _set_keep_together(paragraph)
        index += 1
    if fenced and code_lines:
        paragraph = document.add_paragraph()
        run = paragraph.add_run("\n".join(code_lines))
        run.font.name = "Consolas"
        _set_font(run, 9)


def _page_number(paragraph) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = " PAGE "
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    value = OxmlElement("w:t")
    value.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instruction, separate, value, end])


def export_docx(library, session_id: str, destination: str | Path) -> Path:
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Inches, Pt
    except ImportError as exc:
        raise ExportError("Word 导出需要安装 python-docx（请运行 start.bat 或 pip install -r requirements.txt）") from exc

    session = library.get_session(session_id)
    if session.get("deleted_at"):
        raise ExportError("回收站中的课程不能直接导出")
    root = output_root(destination)
    title = safe_component(f"{session['course']}-{session_id[:8]}")
    temporary = temporary_file(root, ".docx")
    try:
        document = Document()
        section = document.sections[0]
        section.page_width = Inches(8.27)
        section.page_height = Inches(11.69)
        section.top_margin = Inches(0.88)
        section.bottom_margin = Inches(0.72)
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)
        for style_name in ("Normal", "Title", "Subtitle", "Heading 1", "Heading 2", "Heading 3", "Heading 4"):
            style = document.styles[style_name]
            style.font.name = FONT_NAME
            style._element.rPr.rFonts.set(__import__("docx").oxml.ns.qn("w:eastAsia"), FONT_NAME)
        document.styles["Normal"].font.size = Pt(10.5)
        from docx.oxml.ns import qn
        from docx.shared import RGBColor
        for border in document.styles["Title"].element.xpath("./w:pPr/w:pBdr/w:bottom"):
            border.set(qn("w:val"), "nil")
        for name, size in (("Title", 19), ("Heading 1", 16), ("Heading 2", 14), ("Heading 3", 12)):
            document.styles[name].font.size = Pt(size)
            document.styles[name].font.color.rgb = RGBColor(26, 56, 78)
        header = section.header.paragraphs[0]
        header.text = str(session["course"])
        header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for run in header.runs:
            _set_font(run, 8)
        footer = section.footer.paragraphs[0]
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _page_number(footer)

        heading = document.add_heading(level=0)
        _add_inline(heading, str(session["course"]))
        meta = document.add_paragraph()
        _add_inline(meta, session_metadata(session))
        for run in meta.runs:
            run.font.color.rgb = __import__("docx").shared.RGBColor(96, 96, 96)
            _set_font(run, 9)

        note = session.get("note") or {}
        report = str(note.get("report", "")) if isinstance(note, dict) else ""
        source_dir = session_source_directory(session)
        with tempfile.TemporaryDirectory(prefix="lecture-docx-assets-") as temp:
            temp_dir = Path(temp)
            _render_markdown(document, report, source_dir)
            transcript = session.get("transcript", [])
            if transcript:
                document.add_heading("课堂逐字稿", level=1)
                values = transcript if isinstance(transcript, list) else [transcript]
                for item in values:
                    text = item.get("text", "") if isinstance(item, dict) else str(item)
                    paragraph = document.add_paragraph()
                    _add_inline(paragraph, text)
                    _set_keep_together(paragraph)
            frames = frame_assets(session, temp_dir, "frames")
            if frames:
                document.add_heading("PPT 与课堂图片", level=1)
                for frame in frames:
                    _add_image(document, frame["path"], "PPT · " + timestamp_label(frame["timestamp_ms"]))
            document.save(temporary)
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ExportError("生成的 Word 文档内部校验失败")
        reopened = Document(temporary)
        if not reopened.paragraphs and not reopened.tables:
            raise ExportError("生成的 Word 文档没有可读内容")
        return publish_unique(temporary, root, title, ".docx")
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
