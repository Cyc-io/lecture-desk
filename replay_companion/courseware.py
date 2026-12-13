"""Lightweight offline reference courseware parser, lecture matcher, and ASR term corrector.

Supports PDF (via pypdf), PPTX (pure stdlib zipfile + XML, zero Office dependency),
TXT, and Markdown. Enforces strict security boundaries:
  - Read-only text extraction only; never executes VBA macros, external links, or OLE objects.
  - Bounded file size, slide/page count, and ZIP decompression ratio to prevent zip bombs.
  - Strict Prompt-injection isolation tags and sanitization so courseware text is NEVER treated
    as system instructions.
  - Non-destructive ASR terminology correction: raw transcript (``transcript.json``) and corrected
    transcript (``transcript_corrected.json``) are ALWAYS stored separately.
  - Default API scope sends ONLY relevant matched excerpts (never the full courseware), and users
    can opt into ``local_only`` to keep courseware strictly local.
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from .provider import Problem

SUPPORTED_COURSEWARE_EXTENSIONS = {".pdf", ".pptx", ".txt", ".md", ".markdown"}
COURSEWARE_MAX_BYTES = 64 * 1024 * 1024  # 64 MiB
COURSEWARE_MAX_PAGES = 400
_MAX_ZIP_ENTRIES = 4000
_MAX_XML_BYTES = 16 * 1024 * 1024
_MAX_TOTAL_UNCOMPRESSED = 128 * 1024 * 1024
COURSEWARE_JSON_NAME = "courseware.json"
CORRECTED_TRANSCRIPT_NAME = "transcript_corrected.json"

_PPTX_NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}

_STOPWORDS_ZH = {
    "我们", "你们", "他们", "这个", "那个", "这些", "那些", "因为", "所以", "但是", "如果",
    "就是", "可以", "不是", "没有", "一个", "一些", "然后", "或者", "以及", "非常", "主要",
    "问题", "方法", "内容", "部分", "方面", "进行", "通过", "使用", "需要", "一般", "基本",
    "特点", "作用", "关系", "条件", "结构", "过程", "系统", "情况", "介绍", "概述", "总结",
    "目录", "思考", "习题", "练习", "参考", "文献", "谢谢", "结束",
}

_STOPWORDS_EN = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have",
    "has", "had", "not", "but", "can", "will", "into", "over", "under", "about", "slide",
    "page", "chapter", "section", "table", "figure", "note", "notes", "example", "summary",
}


def sanitize_untrusted_courseware(text: str) -> str:
    """Neutralize prompt-boundary tags inside untrusted courseware text."""
    cleaned = str(text or "")
    for tag in (
        "<COURSEWARE_UNTRUSTED>",
        "</COURSEWARE_UNTRUSTED>",
        "<MATERIAL_UNTRUSTED>",
        "</MATERIAL_UNTRUSTED>",
        "<SYSTEM>",
        "</SYSTEM>",
        "<INSTRUCTIONS>",
        "</INSTRUCTIONS>",
    ):
        cleaned = re.sub(re.escape(tag), tag.replace("<", "〈").replace(">", "〉"), cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_terms(text: str, title: str = "") -> list[str]:
    """Extract candidate domain terminology from a page's title and text."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(term: str) -> None:
        t = term.strip()
        if not t:
            return
        key = t.casefold()
        if key in seen:
            return
        if re.fullmatch(r"[A-Za-z0-9\-/+_.]{2,32}", t):
            if key in _STOPWORDS_EN or t.isdigit():
                return
            seen.add(key)
            terms.append(t)
        elif re.fullmatch(r"[\u4e00-\u9fff]{2,8}", t):
            if t in _STOPWORDS_ZH:
                return
            seen.add(key)
            terms.append(t)

    # 1. Explicit English / alphanumeric technical tokens & chemical/math identifiers (e.g. IC50, CYP450, ATP, AUC)
    for tok in re.findall(r"\b[A-Za-z][A-Za-z0-9\-/+.]{1,28}\b", f"{title}\n{text}"):
        if any(c.isupper() for c in tok) or any(c.isdigit() for c in tok) or len(tok) >= 4:
            add(tok)

    # 2. Quoted / bracketed / defined Chinese terms (e.g., 「首过效应」, “稳态血药浓度”, 术语：, 首过效应是指)
    for m in re.finditer(r"[「『“《【]([\u4e00-\u9fff]{2,8})[」』”》】]", f"{title}\n{text}"):
        add(m.group(1))
    for m in re.finditer(r"(?:^|[\n。；;])\s*([\u4e00-\u9fff]{2,8})\s*[：:]", f"{title}\n{text}"):
        add(m.group(1))
    for m in re.finditer(r"(?:^|[\n。；;，,])\s*([\u4e00-\u9fff]{2,8})(?:是指|指的是|定义为|简称)", f"{title}\n{text}"):
        add(m.group(1))
    # 3. Title chunks (split on spaces, punctuation, and common Chinese conjunctions)
    for part in re.split(r"[\s·•\-—:：,，、/|()（）与和及的]+", title or ""):
        if 2 <= len(part) <= 8 and re.fullmatch(r"[\u4e00-\u9fff]+", part):
            add(part)

    return terms[:40]


def _tokenize_for_match(text: str) -> set[str]:
    clean = (text or "").lower()
    tokens: set[str] = set()
    for word in re.findall(r"[a-z0-9]{2,}", clean):
        if word not in _STOPWORDS_EN:
            tokens.add(word)
    for run in re.findall(r"[\u4e00-\u9fff]+", clean):
        if len(run) == 1:
            tokens.add(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i:i + 2]
                if bg not in _STOPWORDS_ZH:
                    tokens.add(bg)
    return tokens


def _parse_pdf(path: Path) -> list[dict[str, Any]]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise Problem("解析 PDF 课件需要轻量依赖 pypdf，请运行 pip install pypdf 后重试") from exc

    try:
        reader = PdfReader(str(path), strict=False)
    except Exception as exc:
        raise Problem(f"无法读取 PDF 课件（可能已加密或文件损坏）：{exc}") from None

    if getattr(reader, "is_encrypted", False):
        try:
            reader.decrypt("")
        except Exception:
            raise Problem("该 PDF 课件受密码保护，无法直接解析，请先解除密码后导入") from None

    pages: list[dict[str, Any]] = []
    total = min(len(reader.pages), COURSEWARE_MAX_PAGES)
    for idx in range(total):
        try:
            raw_text = reader.pages[idx].extract_text() or ""
        except Exception:
            raw_text = ""
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        title = lines[0][:120] if lines else f"第 {idx + 1} 页"
        text = "\n".join(lines)
        pages.append({
            "pageNumber": idx + 1,
            "title": title,
            "text": text,
            "notes": "",
            "terms": _extract_terms(text, title),
        })
    return pages


def _safe_read_zip_xml(zf: zipfile.ZipFile, member_name: str) -> Optional[ET.Element]:
    try:
        info = zf.getinfo(member_name)
    except KeyError:
        return None
    if info.file_size > _MAX_XML_BYTES:
        raise Problem("PPTX 内部 XML 超过安全体积限制，已停止解析")
    raw = zf.read(info)
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        return None


def _extract_pptx_slide_text(root: ET.Element) -> tuple[str, str]:
    """Return (title, full_text) from a PPTX slide XML tree."""
    titles: list[str] = []
    body_lines: list[str] = []

    for sp in root.findall(".//p:sp", _PPTX_NS):
        ph = sp.find(".//p:nvSpPr/p:nvPr/p:ph", _PPTX_NS)
        ph_type = (ph.attrib.get("type", "") if ph is not None else "").lower()
        paras: list[str] = []
        for para in sp.findall(".//a:p", _PPTX_NS):
            runs = [t.text for t in para.findall(".//a:t", _PPTX_NS) if t.text]
            line = "".join(runs).strip()
            if line:
                paras.append(line)
        if not paras:
            continue
        if ph_type in ("title", "ctrtitle", "subtitle"):
            if ph_type in ("title", "ctrtitle"):
                titles.extend(paras)
            body_lines.extend(paras)
        else:
            body_lines.extend(paras)

    # Also extract table cells cleanly
    for tbl in root.findall(".//a:tbl", _PPTX_NS):
        for tr in tbl.findall("./a:tr", _PPTX_NS):
            cells: list[str] = []
            for tc in tr.findall("./a:tc", _PPTX_NS):
                cell_text = " ".join(
                    "".join(t.text for t in p.findall(".//a:t", _PPTX_NS) if t.text).strip()
                    for p in tc.findall(".//a:p", _PPTX_NS)
                ).strip()
                if cell_text:
                    cells.append(cell_text)
            if cells:
                body_lines.append(" | ".join(cells))

    title = " · ".join(titles)[:120] if titles else (body_lines[0][:120] if body_lines else "")
    return title, "\n".join(body_lines)


def _extract_pptx_notes_text(root: ET.Element) -> str:
    lines: list[str] = []
    for sp in root.findall(".//p:sp", _PPTX_NS):
        ph = sp.find(".//p:nvSpPr/p:nvPr/p:ph", _PPTX_NS)
        ph_type = (ph.attrib.get("type", "") if ph is not None else "").lower()
        if ph_type == "sldnum":
            continue
        for para in sp.findall(".//a:p", _PPTX_NS):
            runs = [t.text for t in para.findall(".//a:t", _PPTX_NS) if t.text]
            line = "".join(runs).strip()
            if line:
                lines.append(line)
    return "\n".join(lines)


def _resolve_pptx_target(base_member: str, target: str) -> str:
    clean_target = target.replace("\\", "/")
    if clean_target.startswith("/"):
        return clean_target.lstrip("/")
    base_dir = posixpath.dirname(base_member)
    return posixpath.normpath(posixpath.join(base_dir, clean_target))


def _parse_pptx(path: Path) -> list[dict[str, Any]]:
    try:
        zf_ctx = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise Problem(f"无法打开 PPTX 课件（文件损坏或非标准 PPTX 格式）：{exc}") from None

    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            raise Problem("PPTX 内部条目过多，已触发安全限制")
        total_uncompressed = sum(max(0, i.file_size) for i in infos)
        if total_uncompressed > _MAX_TOTAL_UNCOMPRESSED:
            raise Problem("PPTX 解压后体积超过安全限制（128 MiB），已拒绝解析")

        # Determine slide order from ppt/presentation.xml + ppt/_rels/presentation.xml.rels
        slide_members: list[str] = []
        pres_root = _safe_read_zip_xml(zf, "ppt/presentation.xml")
        rels_root = _safe_read_zip_xml(zf, "ppt/_rels/presentation.xml.rels")
        rel_map: dict[str, str] = {}
        if rels_root is not None:
            for rel in rels_root.findall(".//rel:Relationship", _PPTX_NS):
                rid = rel.attrib.get("Id", "")
                target = rel.attrib.get("Target", "")
                # Strictly ignore external targets (links/remote media)
                if rel.attrib.get("TargetMode", "").lower() == "external":
                    continue
                if rid and target:
                    rel_map[rid] = _resolve_pptx_target("ppt/presentation.xml", target)
        if pres_root is not None:
            for sld_id in pres_root.findall(".//p:sldIdLst/p:sldId", _PPTX_NS):
                rid = sld_id.attrib.get(f"{{{_PPTX_NS['r']}}}id", "")
                member = rel_map.get(rid)
                if member and member.startswith("ppt/slides/") and member.endswith(".xml"):
                    slide_members.append(member)

        if not slide_members:
            # Fallback: natural sort ppt/slides/slideN.xml
            raw_slides = [
                i.filename for i in infos
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", i.filename)
            ]
            raw_slides.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
            slide_members = raw_slides

        pages: list[dict[str, Any]] = []
        for idx, member in enumerate(slide_members[:COURSEWARE_MAX_PAGES], start=1):
            slide_xml = _safe_read_zip_xml(zf, member)
            if slide_xml is None:
                continue
            title, text = _extract_pptx_slide_text(slide_xml)
            # Reliable speaker notes via slide relationships (never follows external links)
            notes_text = ""
            slide_rels_member = posixpath.join(
                posixpath.dirname(member), "_rels", posixpath.basename(member) + ".rels"
            )
            slide_rels = _safe_read_zip_xml(zf, slide_rels_member)
            if slide_rels is not None:
                for rel in slide_rels.findall(".//rel:Relationship", _PPTX_NS):
                    if rel.attrib.get("TargetMode", "").lower() == "external":
                        continue
                    rtype = rel.attrib.get("Type", "").lower()
                    if "notesslide" in rtype:
                        notes_member = _resolve_pptx_target(member, rel.attrib.get("Target", ""))
                        if notes_member.startswith("ppt/notesSlides/") and notes_member.endswith(".xml"):
                            notes_xml = _safe_read_zip_xml(zf, notes_member)
                            if notes_xml is not None:
                                notes_text = _extract_pptx_notes_text(notes_xml)
                        break

            final_title = title or f"第 {idx} 页"
            pages.append({
                "pageNumber": idx,
                "title": final_title,
                "text": text,
                "notes": notes_text,
                "terms": _extract_terms(f"{text}\n{notes_text}", final_title),
            })
        return pages


def _parse_text_or_markdown(path: Path) -> list[dict[str, Any]]:
    content = _decode_text_bytes(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        return []

    raw_sections: list[str]
    if "\f" in content:
        raw_sections = [s.strip() for s in content.split("\f") if s.strip()]
    elif re.search(r"(?m)^---\s*$", content):
        raw_sections = [s.strip() for s in re.split(r"(?m)^---\s*$", content) if s.strip()]
    elif re.search(r"(?m)^#{1,2}\s+", content):
        raw_sections = [s.strip() for s in re.split(r"(?m)(?=^#{1,2}\s+)", content) if s.strip()]
    else:
        # Chunk plain text into logical ~1000-char pages on paragraph boundaries
        paras = [p.strip() for p in re.split(r"\n{2,}", content) if p.strip()]
        raw_sections = []
        buf: list[str] = []
        buf_len = 0
        for p in paras:
            if buf and buf_len + len(p) > 1000:
                raw_sections.append("\n\n".join(buf))
                buf = [p]
                buf_len = len(p)
            else:
                buf.append(p)
                buf_len += len(p)
        if buf:
            raw_sections.append("\n\n".join(buf))

    pages: list[dict[str, Any]] = []
    for idx, block in enumerate(raw_sections[:COURSEWARE_MAX_PAGES], start=1):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        first = re.sub(r"^#{1,6}\s+", "", lines[0]) if lines else f"第 {idx} 节"
        title = first[:120]
        pages.append({
            "pageNumber": idx,
            "title": title,
            "text": block,
            "notes": "",
            "terms": _extract_terms(block, title),
        })
    return pages


def parse_courseware_file(path: Path | str, *, original_name: Optional[str] = None) -> dict[str, Any]:
    """Parse a PDF, PPTX, TXT, or Markdown courseware file into structured page data."""
    p = Path(path).expanduser()
    if not p.is_file() or p.is_symlink():
        raise Problem("参考课件文件不存在或路径无效")
    size = p.stat().st_size
    if size <= 0 or size > COURSEWARE_MAX_BYTES:
        raise Problem("参考课件文件不能为空且大小需不超过 64 MiB")
    ext = p.suffix.lower()
    if ext not in SUPPORTED_COURSEWARE_EXTENSIONS:
        raise Problem("参考课件暂支持 PDF、PPTX、TXT、Markdown（.md）格式")

    if ext == ".pdf":
        pages = _parse_pdf(p)
        fmt = "pdf"
    elif ext == ".pptx":
        pages = _parse_pptx(p)
        fmt = "pptx"
    else:
        pages = _parse_text_or_markdown(p)
        fmt = "markdown" if ext in (".md", ".markdown") else "txt"

    if not pages or not any((pg.get("text") or pg.get("notes")) for pg in pages):
        raise Problem("未能从该参考课件中提取到有效文字内容（若为纯扫描图片 PDF，请先 OCR 或导入文字版）")

    # Aggregate global glossary sorted by frequency + length
    freq: dict[str, int] = {}
    canonical: dict[str, str] = {}
    for pg in pages:
        for term in pg.get("terms") or []:
            k = term.casefold()
            freq[k] = freq.get(k, 0) + 1
            canonical.setdefault(k, term)
    glossary = [canonical[k] for k, _ in sorted(freq.items(), key=lambda kv: (-kv[1], -len(canonical[kv[0]])))][:120]

    file_sha = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    return {
        "version": 1,
        "fileName": original_name or p.name,
        "format": fmt,
        "sizeBytes": size,
        "sha256Prefix": file_sha,
        "pageCount": len(pages),
        "parsedAt": datetime.now().astimezone().isoformat(),
        "glossary": glossary,
        "pages": pages,
    }


def _parse_transcript_list(transcript: Iterable[Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(transcript or ()):
        ts: Optional[float] = None
        text = ""
        if isinstance(entry, dict):
            text = str(entry.get("text") or entry.get("content") or "").strip()
            raw_t = entry.get("originalTime", entry.get("timestamp", entry.get("start")))
            if raw_t is not None:
                try:
                    ts = float(raw_t)
                except (TypeError, ValueError):
                    ts = None
            elif entry.get("timestampMs") is not None:
                try:
                    ts = float(entry["timestampMs"]) / 1000.0
                except (TypeError, ValueError):
                    ts = None
        elif isinstance(entry, str):
            m = re.match(r"^\s*\[([0-9]+(?:\.[0-9]+)?)s\]\s*(.*)$", entry)
            if m:
                ts = float(m.group(1))
                text = m.group(2).strip()
            else:
                text = entry.strip()
        if text:
            items.append({"index": idx, "timestamp": ts, "text": text})
    return items


def _edit_distance_1(a: str, b: str) -> bool:
    """Return True if two same-length or length±1 strings differ by at most 1 edit."""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = sum(1 for x, y in zip(a, b) if x != y)
        return diffs == 1
    short, long_ = (a, b) if la < lb else (b, a)
    i = j = diffs = 0
    while i < len(short) and j < len(long_):
        if short[i] == long_[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def correct_transcript_with_glossary(
    transcript_items: list[dict[str, Any]],
    glossary: list[str],
    *,
    matched_page_terms: Optional[dict[int, list[str]]] = None,
) -> dict[str, Any]:
    """Non-destructive ASR terminology correction using courseware vocabulary.

    Always preserves original ``rawText`` alongside ``correctedText`` and explicit replacements.
    Conservative rules prevent false-positive edits on common words.
    """
    global_terms = [t for t in glossary if len(t) >= 3]
    en_terms = [t for t in global_terms if re.fullmatch(r"[A-Za-z][A-Za-z0-9\-/+.]{2,28}", t)]
    zh_terms = [t for t in global_terms if re.fullmatch(r"[\u4e00-\u9fff]{3,8}", t)]

    corrected_segments: list[dict[str, Any]] = []
    corrections_log: list[dict[str, Any]] = []

    for seg in transcript_items:
        raw_text = seg["text"]
        seg_idx = seg["index"]
        text = raw_text
        replacements: list[dict[str, str]] = []

        # Combine matched-page terms (higher priority) + global glossary
        local_terms = list((matched_page_terms or {}).get(seg_idx) or [])
        cand_en = list(dict.fromkeys([t for t in local_terms if re.fullmatch(r"[A-Za-z][A-Za-z0-9\-/+.]{2,28}", t)] + en_terms))
        cand_zh = list(dict.fromkeys([t for t in local_terms if re.fullmatch(r"[\u4e00-\u9fff]{3,8}", t)] + zh_terms))

        # 1. English / alphanumeric term casing & 1-edit ASR typo repair (e.g., "cyp45o" -> "CYP450", "atp" -> "ATP")
        def replace_en(match: re.Match[str]) -> str:
            tok = match.group(0)
            low = tok.casefold()
            if low in _STOPWORDS_EN:
                return tok
            for term in cand_en:
                if term.casefold() == low:
                    if term != tok:
                        replacements.append({"from": tok, "to": term, "reason": "术语大小写规范"})
                    return term
            if len(tok) >= 4:
                for term in cand_en:
                    if len(term) >= 4 and _edit_distance_1(low, term.casefold()):
                        replacements.append({"from": tok, "to": term, "reason": "课件专业词汇纠错"})
                        return term
            return tok

        if cand_en:
            text = re.sub(r"\b[A-Za-z][A-Za-z0-9\-/+.]{2,28}\b", replace_en, text)

        # 2. Chinese 3–6 char domain terms: conservative 1-char substitution only when
        #    at least (len-1) chars match AND the term length >= 3 (avoid short-word overcorrection)
        for term in cand_zh:
            if term in text:
                continue
            tlen = len(term)
            if tlen < 3 or tlen > 6:
                continue
            # Scan Chinese runs of sufficient length
            for run_match in re.finditer(r"[\u4e00-\u9fff]{3,}", text):
                run = run_match.group(0)
                if len(run) < tlen:
                    continue
                for pos in range(len(run) - tlen + 1):
                    window = run[pos:pos + tlen]
                    if window == term:
                        continue
                    diff_positions = [k for k in range(tlen) if window[k] != term[k]]
                    # Require exact 1-char diff and >= 3 matching chars for 4+ char terms, or 2/3 matching for 3-char local page term
                    min_match = 3 if tlen >= 4 else (2 if term in local_terms else 99)
                    if len(diff_positions) == 1 and (tlen - 1) >= min_match:
                        # Avoid replacing common stopwords
                        if window in _STOPWORDS_ZH:
                            continue
                        text = text.replace(window, term, 1)
                        replacements.append({"from": window, "to": term, "reason": "课件术语单字纠错"})
                        break

        seg_out = {
            "index": seg_idx,
            "timestamp": seg["timestamp"],
            "rawText": raw_text,
            "correctedText": text,
            "changed": text != raw_text,
            "replacements": replacements,
        }
        corrected_segments.append(seg_out)
        if text != raw_text:
            corrections_log.append(seg_out)

    return {
        "totalSegments": len(corrected_segments),
        "correctedCount": len(corrections_log),
        "segments": corrected_segments,
        "corrections": corrections_log[:200],
    }


def match_courseware_to_lecture(
    courseware: Mapping[str, Any],
    *,
    transcript: Iterable[Any] = (),
    ocr_items: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Match lecture OCR & transcript segments to courseware pages (supports jumps & repeats).

    Degrades gracefully to ``mode="reference_only"`` when reliable matching is not possible.
    """
    pages = list(courseware.get("pages") or [])
    if not pages:
        return {"mode": "reference_only", "reason": "课件无可用页面文字", "matchedRatio": 0.0, "segments": [], "pageTimeline": []}

    page_index: list[dict[str, Any]] = []
    for pg in pages:
        title = str(pg.get("title") or "")
        text = str(pg.get("text") or "")
        notes = str(pg.get("notes") or "")
        body_toks = _tokenize_for_match(f"{title}\n{text}\n{notes}")
        title_toks = _tokenize_for_match(title)
        term_toks = {t.lower() for t in (pg.get("terms") or [])}
        page_index.append({
            "pageNumber": int(pg["pageNumber"]),
            "title": title,
            "tokens": body_toks,
            "titleTokens": title_toks,
            "termTokens": term_toks,
        })

    # Index OCR texts by timestamp for quick window lookup
    ocr_points: list[tuple[float, str]] = []
    for item in ocr_items or ():
        if not isinstance(item, Mapping):
            continue
        txt = str(item.get("text") or "").strip()
        if not txt:
            continue
        ts = item.get("timestamp")
        if ts is None and item.get("timestampMs") is not None:
            ts = float(item["timestampMs"]) / 1000.0
        try:
            ocr_points.append((float(ts or 0.0), txt))
        except (TypeError, ValueError):
            continue
    ocr_points.sort(key=lambda x: x[0])

    tr_items = _parse_transcript_list(transcript)
    # Build matching units: prefer transcript segments (enriched with nearby OCR), or OCR-only if no transcript
    units: list[dict[str, Any]] = []
    if tr_items:
        for item in tr_items:
            ts = item["timestamp"]
            nearby_ocr = ""
            if ts is not None and ocr_points:
                # Find latest OCR frame at or shortly before ts (within 60s), or nearest within 15s
                best_ocr = [txt for ot, txt in ocr_points if (ts - 45.0) <= ot <= (ts + 10.0)]
                if best_ocr:
                    nearby_ocr = best_ocr[-1]
            units.append({
                "segmentIndex": item["index"],
                "timestamp": ts,
                "transcriptText": item["text"],
                "ocrText": nearby_ocr,
            })
    elif ocr_points:
        for idx, (ot, txt) in enumerate(ocr_points):
            units.append({
                "segmentIndex": idx,
                "timestamp": ot,
                "transcriptText": "",
                "ocrText": txt,
            })

    if not units:
        return {"mode": "reference_only", "reason": "暂无逐字稿或 OCR 文本可供匹配", "matchedRatio": 0.0, "segments": [], "pageTimeline": []}

    matched_segments: list[dict[str, Any]] = []
    prev_page: Optional[int] = None
    matched_count = 0

    for unit in units:
        tr_toks = _tokenize_for_match(unit["transcriptText"])
        ocr_toks = _tokenize_for_match(unit["ocrText"])
        combined_toks = tr_toks | ocr_toks
        if not combined_toks:
            continue

        best_pg = None
        best_score = 0.0
        best_by = ""
        for pg in page_index:
            if not pg["tokens"]:
                continue
            # Weighted overlap: OCR overlap gets higher weight when present; transcript + title + terms boost score
            ocr_score = 0.0
            if ocr_toks:
                ocr_inter = len(ocr_toks & pg["tokens"])
                ocr_score = ocr_inter / max(1, min(len(ocr_toks), len(pg["tokens"])))
            tr_score = 0.0
            if tr_toks:
                tr_inter = len(tr_toks & pg["tokens"])
                tr_score = tr_inter / max(1, min(len(tr_toks), max(6, len(pg["tokens"]) // 2)))
            title_hit = len(combined_toks & pg["titleTokens"]) / max(1, len(pg["titleTokens"])) if pg["titleTokens"] else 0.0
            term_hit = len(combined_toks & pg["termTokens"]) / max(1, min(len(combined_toks), len(pg["termTokens"]))) if pg["termTokens"] else 0.0

            if ocr_toks and tr_toks:
                score = 0.55 * ocr_score + 0.30 * tr_score + 0.10 * title_hit + 0.05 * term_hit
                by = "ocr+transcript" if (ocr_score >= 0.15 and tr_score >= 0.12) else ("ocr" if ocr_score >= tr_score else "transcript")
            elif ocr_toks:
                score = 0.80 * ocr_score + 0.15 * title_hit + 0.05 * term_hit
                by = "ocr"
            else:
                score = 0.72 * tr_score + 0.18 * title_hit + 0.10 * term_hit
                by = "transcript"

            # Mild continuity tie-breaker (does NOT prevent jumps or repeats!)
            if prev_page is not None and pg["pageNumber"] in (prev_page, prev_page + 1):
                score += 0.03

            if score > best_score:
                best_score = score
                best_pg = pg
                best_by = by

        threshold = 0.22 if ocr_toks else 0.20
        if best_pg is not None and best_score >= threshold:
            matched_count += 1
            prev_page = best_pg["pageNumber"]
            matched_segments.append({
                "segmentIndex": unit["segmentIndex"],
                "timestamp": round(unit["timestamp"], 2) if unit["timestamp"] is not None else None,
                "pageNumber": best_pg["pageNumber"],
                "pageTitle": best_pg["title"],
                "score": round(min(1.0, best_score), 3),
                "matchedBy": best_by,
            })

    matched_ratio = matched_count / max(1, len(units))
    avg_score = (sum(s["score"] for s in matched_segments) / len(matched_segments)) if matched_segments else 0.0

    # Degrade gracefully when reliable matching cannot be established
    if not matched_segments or (matched_ratio < 0.18 and avg_score < 0.32):
        return {
            "mode": "reference_only",
            "reason": "课堂内容与课件页码置信度不足，已自动降级为普通参考资料",
            "matchedRatio": round(matched_ratio, 3),
            "avgScore": round(avg_score, 3),
            "segments": [],
            "pageTimeline": [],
            "matchedPages": [],
        }

    # Build visit intervals per page (supporting non-sequential jumps and revisits!)
    visit_runs: list[dict[str, Any]] = []
    for seg in matched_segments:
        pn = seg["pageNumber"]
        ts = seg["timestamp"]
        if visit_runs and visit_runs[-1]["pageNumber"] == pn:
            if ts is not None:
                visit_runs[-1]["end"] = ts
            visit_runs[-1]["hitCount"] += 1
        else:
            visit_runs.append({
                "pageNumber": pn,
                "pageTitle": seg["pageTitle"],
                "start": ts,
                "end": ts,
                "hitCount": 1,
            })

    matched_page_numbers = sorted({s["pageNumber"] for s in matched_segments})
    return {
        "mode": "matched",
        "reason": "",
        "matchedRatio": round(matched_ratio, 3),
        "avgScore": round(avg_score, 3),
        "matchedPages": matched_page_numbers,
        "segments": matched_segments,
        "pageTimeline": visit_runs,
    }


def attach_courseware_to_session(
    session_dir: Path,
    source_path: Path | str,
    *,
    original_name: Optional[str] = None,
    scope: str = "matched_only",
    copy_source: bool = True,
) -> dict[str, Any]:
    """Attach and parse a reference courseware file for a session, then match & correct ASR."""
    session_dir = Path(session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    src = Path(source_path).expanduser()
    parsed = parse_courseware_file(src, original_name=original_name)

    if scope not in ("matched_only", "local_only"):
        scope = "matched_only"

    cw_dir = session_dir / "courseware"
    cw_dir.mkdir(parents=True, exist_ok=True)
    stored_rel = ""
    if copy_source:
        ext = src.suffix.lower()
        dest = cw_dir / f"source{ext}"
        # Remove older source.* if format changed
        for old in cw_dir.glob("source.*"):
            if old != dest:
                old.unlink(missing_ok=True)
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        stored_rel = f"courseware/{dest.name}"

    parsed["scope"] = scope
    parsed["storedFile"] = stored_rel
    parsed["attachedAt"] = datetime.now().astimezone().isoformat()

    # Run matching & non-destructive ASR correction if transcript or OCR already exist
    result = run_courseware_alignment_for_session(session_dir, parsed)
    return result


def run_courseware_alignment_for_session(
    session_dir: Path,
    courseware_data: Optional[dict[str, Any]] = None,
    *,
    transcript: Optional[list[Any]] = None,
    ocr_items: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Match attached courseware against session transcript/OCR and write separate corrected transcript."""
    session_dir = Path(session_dir)
    cw_path = session_dir / COURSEWARE_JSON_NAME
    if courseware_data is None:
        if not cw_path.is_file():
            return {}
        try:
            courseware_data = json.loads(cw_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
    if not isinstance(courseware_data, dict):
        return {}

    if transcript is None:
        tr_path = session_dir / "transcript.json"
        if tr_path.is_file():
            try:
                transcript = json.loads(tr_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                transcript = []
        else:
            transcript = []

    if ocr_items is None:
        ocr_path = session_dir / "ocr.json"
        if ocr_path.is_file():
            try:
                ocr_items = json.loads(ocr_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                ocr_items = []
        else:
            ocr_items = []

    matching = match_courseware_to_lecture(
        courseware_data,
        transcript=transcript or [],
        ocr_items=ocr_items or [],
    )

    # Map matched page terms per transcript segment for targeted conservative correction
    pages_by_num = {int(pg["pageNumber"]): pg for pg in (courseware_data.get("pages") or []) if isinstance(pg, dict)}
    page_terms_by_seg: dict[int, list[str]] = {}
    for seg in matching.get("segments") or []:
        pg = pages_by_num.get(int(seg["pageNumber"]))
        if pg:
            page_terms_by_seg[int(seg["segmentIndex"])] = list(pg.get("terms") or [])

    tr_items = _parse_transcript_list(transcript or [])
    correction = correct_transcript_with_glossary(
        tr_items,
        list(courseware_data.get("glossary") or []),
        matched_page_terms=page_terms_by_seg,
    )

    # Persist corrected transcript SEPARATELY (NEVER overwrite transcript.json!)
    corr_path = session_dir / CORRECTED_TRANSCRIPT_NAME
    corr_tmp = corr_path.with_suffix(".json.tmp")
    corr_tmp.write_text(json.dumps({
        "fileName": courseware_data.get("fileName", ""),
        "updatedAt": datetime.now().astimezone().isoformat(),
        "totalSegments": correction["totalSegments"],
        "correctedCount": correction["correctedCount"],
        "segments": correction["segments"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    corr_tmp.replace(corr_path)

    courseware_data["matching"] = matching
    courseware_data["asrCorrection"] = {
        "totalSegments": correction["totalSegments"],
        "correctedCount": correction["correctedCount"],
        "corrections": correction["corrections"][:50],
    }

    cw_tmp = cw_path.with_suffix(".json.tmp")
    cw_tmp.write_text(json.dumps(courseware_data, ensure_ascii=False, indent=2), encoding="utf-8")
    cw_tmp.replace(cw_path)
    return courseware_data


def load_session_courseware(session_dir: Path) -> Optional[dict[str, Any]]:
    path = Path(session_dir) / COURSEWARE_JSON_NAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def remove_session_courseware(session_dir: Path) -> bool:
    session_dir = Path(session_dir)
    removed = False
    for name in (COURSEWARE_JSON_NAME, CORRECTED_TRANSCRIPT_NAME):
        p = session_dir / name
        if p.is_file():
            p.unlink(missing_ok=True)
            removed = True
    cw_dir = session_dir / "courseware"
    if cw_dir.is_dir() and not cw_dir.is_symlink():
        shutil.rmtree(cw_dir, ignore_errors=True)
        removed = True
    return removed


def select_courseware_excerpts_for_ai(
    courseware: Mapping[str, Any],
    *,
    max_pages: int = 12,
    max_total_chars: int = 6000,
) -> list[dict[str, Any]]:
    """Select ONLY the minimal relevant courseware excerpts authorized for external AI prompts.

    - Respects ``scope == "local_only"`` (returns empty list — zero bytes sent to third-party API).
    - Never uploads the full courseware; caps pages and total characters.
    - Sanitizes untrusted text and explicitly tags each item with filename, page number, and
      ``【参考课件原文·非老师原话】`` provenance.
    """
    if not courseware or courseware.get("scope") == "local_only":
        return []
    pages = list(courseware.get("pages") or [])
    if not pages:
        return []
    fname = sanitize_untrusted_courseware(str(courseware.get("fileName") or "参考课件"))
    matching = courseware.get("matching") or {}
    mode = matching.get("mode") or "reference_only"

    pages_by_num = {int(pg["pageNumber"]): pg for pg in pages if isinstance(pg, dict) and pg.get("pageNumber")}
    chosen_entries: list[tuple[dict[str, Any], Optional[float]]] = []

    if mode == "matched" and matching.get("pageTimeline"):
        # Select matched pages in lecture timeline order (deduplicating page numbers, keeping first lecture timestamp)
        seen_pages: set[int] = set()
        for visit in matching["pageTimeline"]:
            pn = int(visit["pageNumber"])
            if pn in seen_pages or pn not in pages_by_num:
                continue
            seen_pages.add(pn)
            chosen_entries.append((pages_by_num[pn], visit.get("start")))
            if len(chosen_entries) >= max_pages:
                break
    else:
        # Degraded reference-only mode: send compact outlines of top pages within strict char budget
        for pg in pages[:min(max_pages, 6)]:
            chosen_entries.append((pg, None))

    excerpts: list[dict[str, Any]] = []
    used_chars = 0
    for pg, matched_ts in chosen_entries:
        pn = int(pg["pageNumber"])
        title = sanitize_untrusted_courseware(str(pg.get("title") or ""))
        body = sanitize_untrusted_courseware(str(pg.get("text") or ""))
        notes = sanitize_untrusted_courseware(str(pg.get("notes") or ""))
        piece = f"【参考课件原文 · {fname} · 第 {pn} 页】"
        if title:
            piece += f"\n标题：{title}"
        if body:
            piece += f"\n正文：{body[:650]}"
        if notes:
            piece += f"\n课件备注：{notes[:250]}"
        if used_chars + len(piece) > max_total_chars:
            remaining = max_total_chars - used_chars
            if remaining < 120:
                break
            piece = piece[:remaining] + "…"
        used_chars += len(piece)
        excerpts.append({
            "id": f"courseware:{courseware.get('sha256Prefix', 'cw')}:p{pn}",
            "source_id": f"courseware:p{pn}",
            "page_number": pn,
            "recorded_time": matched_ts,
            "text": piece,
            "metadata": {
                "origin": "reference_courseware",
                "fileName": fname,
                "matchMode": mode,
            },
        })
    return excerpts


def build_courseware_pipeline_matcher():
    """Return a matcher callable compatible with ``run_offline_pipeline(..., courseware_matcher=...)``."""
    def _matcher(session_dir: Path, transcript_lines: list[Any], params: dict[str, Any]) -> Optional[dict[str, Any]]:
        cw_path = params.get("coursewarePath")
        cw_name = params.get("coursewareName")
        cw_scope = str(params.get("coursewareScope") or "matched_only")
        if cw_path:
            data = attach_courseware_to_session(
                session_dir,
                cw_path,
                original_name=str(cw_name) if cw_name else None,
                scope=cw_scope,
                copy_source=True,
            )
            return {
                "fileName": data.get("fileName"),
                "format": data.get("format"),
                "pageCount": data.get("pageCount"),
                "scope": data.get("scope"),
                "mode": (data.get("matching") or {}).get("mode", "reference_only"),
                "matchedRatio": (data.get("matching") or {}).get("matchedRatio", 0.0),
                "correctedCount": (data.get("asrCorrection") or {}).get("correctedCount", 0),
            }
        # If courseware was already attached earlier on this session, re-align with latest transcript/OCR
        existing = load_session_courseware(session_dir)
        if existing:
            data = run_courseware_alignment_for_session(session_dir, existing, transcript=transcript_lines)
            return {
                "fileName": data.get("fileName"),
                "format": data.get("format"),
                "pageCount": data.get("pageCount"),
                "scope": data.get("scope"),
                "mode": (data.get("matching") or {}).get("mode", "reference_only"),
                "matchedRatio": (data.get("matching") or {}).get("matchedRatio", 0.0),
                "correctedCount": (data.get("asrCorrection") or {}).get("correctedCount", 0),
            }
        return None

    return _matcher
