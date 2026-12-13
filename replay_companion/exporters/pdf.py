"""Offline A4 PDF export through an isolated local Chromium profile."""

from __future__ import annotations

import base64
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


from .common import (
    ExportError,
    clean_image,
    frame_assets,
    local_asset,
    output_root,
    publish_unique,
    session_metadata,
    session_source_directory,
    temporary_file,
    timestamp_label,
)

IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
TOKEN_RE = re.compile(
    r"!\[[^\]]*\]\([^)\s]+(?:\s+\"[^\"]*\")?\)"
    r"|\$\$(?:.|\n)*?\$\$|\$[^$\n]+\$|\\\[(?:.|\n)*?\\\]|\\\([^\n]+?\\\)"
    r"|`[^`]+`|\*\*.+?\*\*|\*[^*]+\*|\[[^\]]+\]\([^)]+\)"
)
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
LIST_RE = re.compile(r"^\s*(?:([-+*])\s+|(\d+)[.)]\s+)(.*)$")


def find_browser() -> Path | None:
    for command in ("msedge", "chrome", "chromium", "google-chrome"):
        found = shutil.which(command) if os.name != "nt" else None
        if found:
            return Path(found).resolve()
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        / "Google/Chrome/Application/chrome.exe",
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
        Path("/usr/bin/google-chrome"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ]
    return next((path.resolve() for path in candidates if path.is_file()), None)


def _image_data(path: Path, *, cleaned=False) -> str:
    data = path.read_bytes() if cleaned else clean_image(path)
    return f"data:image/jpeg;base64,{base64.b64encode(data).decode('ascii')}"


def _safe_report_images(markdown: str, source_dir: Path,
                        images: dict[str, tuple[str, str]]) -> str:
    def replace(match: re.Match[str]) -> str:
        alt, raw_path = match.group(1), match.group(2)
        asset = local_asset(source_dir, raw_path)
        if asset is None or asset.stat().st_size > 10 * 1024 * 1024:
            return alt
        marker = f"LECTURE_LOCAL_IMAGE_{base64.urlsafe_b64encode(os.urandom(9)).decode('ascii')}"
        images[marker] = (alt, _image_data(asset))
        return marker

    return IMAGE_RE.sub(replace, markdown)


def _inline(text: str) -> str:
    parts: list[str] = []
    cursor = 0
    for match in TOKEN_RE.finditer(text):
        parts.append(html.escape(text[cursor:match.start()]))
        token = match.group(0)
        if token.startswith("!["):
            alt_match = re.match(r"!\[([^\]]*)\]", token)
            parts.append(html.escape(alt_match.group(1) if alt_match else ""))
        elif token.startswith("$$"):
            formula = token[2:-2].strip()
            parts.append('<div class="latex-fallback"><strong>LaTeX 公式（未渲染）</strong><br><code>'
                         + html.escape(formula) + "</code></div>")
        elif token.startswith("\\["):
            formula = token[2:-2].strip()
            parts.append('<div class="latex-fallback"><strong>LaTeX 公式（未渲染）</strong><br><code>'
                         + html.escape(formula) + "</code></div>")
        elif token.startswith("$") or token.startswith("\\("):
            formula = token[1:-1] if token.startswith("$") else token[2:-2]
            parts.append('<span class="latex-fallback">[LaTeX 公式（未渲染）: '
                         + html.escape(formula) + "]</span>")
        elif token.startswith("`"):
            parts.append("<code>" + html.escape(token[1:-1]) + "</code>")
        elif token.startswith("**"):
            parts.append("<strong>" + _inline(token[2:-2]) + "</strong>")
        elif token.startswith("*"):
            parts.append("<em>" + _inline(token[1:-1]) + "</em>")
        else:
            label = re.match(r"\[([^\]]+)\]", token)
            parts.append(html.escape(label.group(1) if label else token))
        cursor = match.end()
    parts.append(html.escape(text[cursor:]))
    return "".join(parts)


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells)


def _fallback_markdown(markdown: str) -> str:
    output: list[str] = []
    paragraph: list[str] = []
    index = 0
    lines = markdown.splitlines()

    def flush_paragraph() -> None:
        if paragraph:
            output.append("<p>" + _inline(" ".join(paragraph)) + "</p>")
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        if stripped.startswith("```"):
            flush_paragraph()
            code: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code.append(lines[index])
                index += 1
            output.append("<pre><code>" + html.escape("\n".join(code)) + "</code></pre>")
            index += 1 if index < len(lines) else 0
            continue
        heading = HEADING_RE.match(stripped)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            output.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            index += 1
            continue
        if index + 1 < len(lines) and "|" in line and _is_table_separator(lines[index + 1]):
            flush_paragraph()
            rows = [_table_cells(line)]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_table_cells(lines[index]))
                index += 1
            header = "".join("<th>" + _inline(cell) + "</th>" for cell in rows[0])
            body = "".join("<tr>" + "".join("<td>" + _inline(cell) + "</td>"
                                            for cell in row) + "</tr>" for row in rows[1:])
            output.append(f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>")
            continue
        list_match = LIST_RE.match(line)
        if list_match:
            flush_paragraph()
            ordered = bool(list_match.group(2))
            tag = "ol" if ordered else "ul"
            items = [list_match.group(3)]
            index += 1
            while index < len(lines):
                next_match = LIST_RE.match(lines[index])
                if not next_match or bool(next_match.group(2)) != ordered:
                    break
                items.append(next_match.group(3))
                index += 1
            output.append(f"<{tag}>" + "".join("<li>" + _inline(item) + "</li>" for item in items)
                          + f"</{tag}>")
            continue
        if stripped.startswith(">"):
            flush_paragraph()
            output.append("<blockquote><p>" + _inline(stripped.lstrip("> ")) + "</p></blockquote>")
            index += 1
            continue
        if re.fullmatch(r"(?:---+|\*\*\*+|___+)", stripped):
            flush_paragraph()
            output.append("<hr>")
            index += 1
            continue
        paragraph.append(stripped)
        index += 1
    flush_paragraph()
    return "\n".join(output)


from ..runtime import resource_root

MODULES = resource_root() / "node_modules"


def _katex_assets() -> tuple[Path, Path, Path] | None:
    modules = MODULES
    katex = modules / "katex/dist"
    markdown_it = modules / "markdown-it/dist/browser/markdown-it.umd.min.js"
    required = (katex / "katex.min.css", katex / "katex.min.js", markdown_it)
    if all(path.is_file() for path in required):
        return required
    return None


def _katex_document_files(work: Path, assets: tuple[Path, Path, Path]) -> None:
    css_path, katex_js, markdown_js = assets
    css = css_path.read_text(encoding="utf-8")
    font_pattern = re.compile(r"src:url\(fonts/([\w-]+\.woff2)\)([^}]*)")

    def embed_font(match: re.Match[str]) -> str:
        font = css_path.parent / "fonts" / match.group(1)
        if not font.is_file():
            raise ExportError("KaTeX 字体文件不完整，PDF 导出已停止")
        data = base64.b64encode(font.read_bytes()).decode("ascii")
        return f"src:url(data:font/woff2;base64,{data}) format('woff2')"

    css = font_pattern.sub(embed_font, css)
    if "url(fonts/" in css:
        raise ExportError("KaTeX CSS 仍包含外部字体路径")
    (work / "katex.css").write_text(css, encoding="utf-8")
    shutil.copyfile(katex_js, work / "katex.js")
    shutil.copyfile(markdown_js, work / "markdown-it.js")


def _write_html(path: Path, session: dict, report: str, transcript: list[tuple[str, str]],
                frames: list[dict], source_dir: Path, work: Path) -> None:
    image_map: dict[str, tuple[str, str]] = {}
    safe_report = _safe_report_images(report, source_dir, image_map)
    title = str(session.get("course") or "未命名课程")
    metadata = session_metadata(session)
    if frames:
        safe_report += "\n\n## PPT 与课堂图片\n"
        for frame in frames:
            data = _image_data(frame["path"], cleaned=True)
            marker = f"LECTURE_FRAME_{base64.urlsafe_b64encode(os.urandom(9)).decode('ascii')}"
            image_map[marker] = (f"PPT · {timestamp_label(frame['timestamp_ms'])}", data)
            safe_report += f"\n{marker}\n"
    transcript_payload = [{"timestamp": stamp, "text": text} for text, stamp in transcript]
    body = _fallback_markdown(safe_report)
    transcript_html = ""
    if transcript_payload:
        transcript_html = '<section class="transcript"><h2>课堂逐字稿</h2><ul>' + "".join(
            "<li>" + (f"<time>{html.escape(item['timestamp'])}</time> " if item["timestamp"] else "")
            + html.escape(item["text"]) + "</li>" for item in transcript_payload) + "</ul></section>"

    # Markdown rendering remains script-free unless this repository already carries
    # the locked local KaTeX/markdown-it bundles used by the desktop application.
    katex_assets = _katex_assets()
    scripts = ""
    styles = ""
    csp_script = ""
    if katex_assets:
        _katex_document_files(work, katex_assets)
        styles = '<link rel="stylesheet" href="katex.css">'
        # The fixed renderer below uses base64 to keep model Markdown inert in script context.
        csp_script = "script-src 'self' file:"
        app_script = r"""const md = window.markdownit({html:false, linkify:false, typographer:false})
  .disable(['link', 'image', 'autolink']);
md.inline.ruler.before('escape', 'math', (s, silent) => {
  const start = s.pos;
  const open = ['$$', '$', '\\(', '\\['].find(v => s.src.startsWith(v, start));
  if (!open) return false;
  const close = ({'\\(': '\\)', '\\[': '\\]'})[open] || open;
  let end = s.src.indexOf(close, start + open.length);
  while (end > 0 && s.src[end - 1] === '\\') end = s.src.indexOf(close, end + 1);
  if (end <= start + open.length || end + close.length > s.posMax) return false;
  if (!silent) {
    const t = s.push('math', '', 0);
    t.content = s.src.slice(start + open.length, end);
    t.meta = open === '$$' || open === '\\[';
  }
  s.pos = end + close.length;
  return true;
});
md.renderer.rules.math = (tokens, i) => window.katex.renderToString(tokens[i].content, {
  displayMode:tokens[i].meta, throwOnError:false, trust:false, maxSize:20, maxExpand:500
});
const payload = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob('PAYLOAD'), c=>c.charCodeAt(0))));
const rendered = document.createElement('article');
rendered.innerHTML = md.render(payload.report);
const walker = document.createTreeWalker(rendered, NodeFilter.SHOW_TEXT);
const nodes = [];
while (walker.nextNode()) nodes.push(walker.currentNode);
for (const node of nodes) {
  const parts = node.data.split(/(LECTURE_(?:LOCAL_IMAGE|FRAME)_[a-zA-Z0-9_-]{12})/g);
  if (parts.length === 1) continue;
  node.replaceWith(...parts.map(marker => {
    const item = payload.images[marker];
    if (!item || !item.src) return marker;
    const figure = document.createElement('figure');
    const image = document.createElement('img');
    image.alt = item.alt;
    image.src = item.src;
    const caption = document.createElement('figcaption');
    caption.textContent = item.alt;
    figure.append(image, caption);
    return figure;
  }));
}
document.getElementById('note').replaceChildren(...rendered.childNodes);"""
        image_payload = {marker: {"alt": alt, "src": uri} for marker, (alt, uri) in image_map.items()}
        payload = {"report": safe_report, "images": image_payload}
        encoded_payload = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        app_script = app_script.replace("PAYLOAD", encoded_payload)
        (work / "renderer.js").write_text(app_script, encoding="utf-8")
        scripts = '<script src="katex.js"></script><script src="markdown-it.js"></script><script src="renderer.js"></script>'
    # Keep printable content even if JS fails to initialize.
    for marker, (alt, uri) in image_map.items():
        image_html = (f'<figure><img src="{uri}" alt="{html.escape(alt, quote=True)}">'
                      f'<figcaption>{html.escape(alt)}</figcaption></figure>')
        body = body.replace(html.escape(marker), image_html)

    csp = "default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline' file:; " + csp_script
    html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>{styles}
<style>
@page{{size:A4;margin:16mm 15mm 18mm}}*{{box-sizing:border-box}}body{{font-family:"Microsoft YaHei","SimSun","Noto Sans CJK SC",Arial,sans-serif;color:#202124;font-size:10.5pt;line-height:1.65;overflow-wrap:anywhere}}
h1{{font-size:22pt;margin:0 0 4mm}}h2{{font-size:16pt;margin:8mm 0 3mm}}h3{{font-size:13pt;margin:6mm 0 2mm}}h1,h2,h3,h4{{break-after:avoid-page;page-break-after:avoid}}
p{{margin:0 0 3mm}}ul,ol{{padding-left:7mm;margin:2mm 0 4mm}}li{{margin:1mm 0;break-inside:avoid}}blockquote{{margin:3mm 0;padding:1mm 4mm;border-left:3px solid #aab4c0;color:#4c5661}}
table{{table-layout:fixed;border-collapse:collapse;width:100%;margin:4mm 0;break-inside:auto}}thead{{display:table-header-group}}tr{{break-inside:avoid;page-break-inside:avoid}}th,td{{border:1px solid #aab4c0;padding:2mm;vertical-align:top}}th{{background:#eef2f6}}
pre,code{{font-family:Consolas,"Courier New",monospace}}pre{{white-space:pre-wrap;background:#f4f5f7;padding:3mm;break-inside:avoid}}code{{overflow-wrap:anywhere}}
figure{{margin:4mm auto;text-align:center;break-inside:avoid;page-break-inside:avoid;max-width:100%}}figure img{{max-width:100%;max-height:230mm;object-fit:contain}}figcaption{{font-size:9pt;color:#5d6670;margin-top:1mm}}
.inline-image{{max-width:100%;max-height:100mm;vertical-align:middle}}.metadata{{color:#5d6670;font-size:9pt;margin:0 0 7mm}}.transcript{{margin-top:6mm}}.transcript li{{margin:2mm 0}}time{{color:#5d6670;font-variant-numeric:tabular-nums}}.latex-fallback{{margin:3mm 0;color:#6f3c00;break-inside:avoid}}
.katex-display{{break-inside:avoid;overflow:visible}}.katex{{font-size:1.02em}}
</style></head><body><main id="content"><h1 id="title">{html.escape(title)}</h1><p id="metadata" class="metadata">{html.escape(metadata)}</p><article id="note">{body}</article>{transcript_html}</main>{scripts}</body></html>"""
    path.write_text(html_doc, encoding="utf-8", newline="\n")


def _transcript(session: dict) -> list[tuple[str, str]]:
    value = session.get("transcript") or []
    values = value if isinstance(value, (list, tuple)) else [value]
    rows: list[tuple[str, str]] = []
    for item in values:
        timestamp = None
        if isinstance(item, dict):
            text = str(item.get("text", item.get("content", ""))).strip()
            raw = item.get("timestampMs", item.get("timestamp", item.get("start")))
            try:
                timestamp = float(raw) / 1000 if "timestampMs" in item else float(raw)
            except (TypeError, ValueError):
                timestamp = None
        else:
            text = str(item).strip()
            match = re.match(r"^\s*\[([0-9]+(?:\.[0-9]+)?)s\]\s*(.*)$", text)
            if match:
                timestamp, text = float(match.group(1)), match.group(2)
        if not text:
            continue
        label = timestamp_label(timestamp * 1000) if timestamp is not None else ""
        rows.append((text, label))
    return rows


def export_pdf(library, session_id: str, destination: str | Path, *,
               browser: str | Path | None = None, timeout: int = 120) -> Path:
    """Export one session as an offline PDF using a disposable browser profile."""
    session = library.get_session(session_id)
    if session.get("deleted_at"):
        raise ExportError("回收站中的课程不能直接导出")
    executable = Path(browser).expanduser().resolve() if browser else find_browser()
    if executable is None or not executable.is_file():
        raise ExportError("PDF 导出需要本机安装 Edge 或 Chrome；不会上传课程资料")
    root = output_root(destination)
    name = f"{session['course']}-{session_id[:8]}"
    temporary_pdf = temporary_file(root, ".pdf")
    try:
        with tempfile.TemporaryDirectory(prefix="lecture-pdf-isolated-") as temporary_dir:
            work = Path(temporary_dir)
            note = session.get("note") or {}
            report = str(note.get("report", "")) if isinstance(note, dict) else ""
            frames = frame_assets(session, work, "frames")
            html_path = work / "print.html"
            _write_html(html_path, session, report, _transcript(session), frames,
                        session_source_directory(session), work)
            profile = work / "browser-profile"
            command = [
                str(executable), "--headless", "--disable-gpu", "--host-resolver-rules=MAP * ~NOTFOUND",
                "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                "--disable-background-networking", "--disable-component-update", "--disable-sync",
                "--disable-default-apps", "--no-pdf-header-footer", f"--user-data-dir={profile}",
                f"--print-to-pdf={temporary_pdf}", "--run-all-compositor-stages-before-draw",
                "--virtual-time-budget=10000", html_path.as_uri(),
            ]
            options: dict = {"capture_output": True, "text": True, "errors": "replace", "timeout": timeout, "check": False}
            if os.name == "nt":
                options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                completed = subprocess.run(command, **options)
            except subprocess.TimeoutExpired as exc:
                raise ExportError(f"本地浏览器打印超时（{timeout} 秒）") from exc
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "本地浏览器未生成 PDF").strip()[-1200:]
                raise ExportError("本地浏览器 PDF 导出失败：" + detail)
        if not temporary_pdf.is_file() or temporary_pdf.stat().st_size < 100 or temporary_pdf.read_bytes()[:5] != b"%PDF-":
            raise ExportError("本地浏览器生成的 PDF 校验失败")
        return publish_unique(temporary_pdf, root, name, ".pdf")
    except Exception:
        temporary_pdf.unlink(missing_ok=True)
        raise
