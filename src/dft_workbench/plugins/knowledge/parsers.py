"""Parsers for the formats the corpus actually uses.

HTML (MediaWiki), Markdown, plain text, DOCX and text PDF are supported. Navigation,
edit links and repeated template blocks are dropped; formulas keep their alt text
and tables keep their row structure. Nothing is executed and no macro or embedded
script is evaluated.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from ...core.errors import ErrorCode, WorkbenchError
from .chunking import Block, paragraph_blocks
from .text import normalize_text

PARSER_HTML = "mediawiki-html"
PARSER_MARKDOWN = "markdown"
PARSER_TEXT = "plain-text"
PARSER_DOCX = "docx"
PARSER_PDF = "pdf-text"
PARSER_VERSION = "2.0.1"

_SKIP_TAGS = {"script", "style", "noscript", "nav", "header", "footer", "form", "svg", "iframe", "button", "audio"}
_SKIP_CLASSES = {
    "mw-editsection",
    "toc",
    "navbox",
    "printfooter",
    "catlinks",
    "noprint",
    "mw-jump-link",
    "mw-indicators",
    "vector-toc",
    "vector-menu",
    "mw-footer",
    "sidebar",
    "navbox-styles",
}
_SKIP_IDS = {"toc", "mw-navigation", "footer", "catlinks", "mw-panel"}
_CONTENT_TAGS = {"main", "article"}
_CONTENT_CLASSES = {"mw-parser-output", "md-content", "rst-content", "postbody", "document"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_VERSION_RE = re.compile(r"VASP\s*([0-9]\.[0-9](?:\.[0-9])?)")


@dataclass
class ParsedDocument:
    title: str
    blocks: list[Block] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    parser_name: str = ""
    parser_version: str = PARSER_VERSION
    page_count: int | None = None
    pages: list[dict] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def plain_text(self) -> str:
        return "\n\n".join(block.text for block in self.blocks)

    def version_mentions(self) -> list[str]:
        seen: list[str] = []
        for match in _VERSION_RE.finditer(self.plain_text):
            value = match.group(1)
            if value not in seen:
                seen.append(value)
        return seen


def _clean_inline(value: str) -> str:
    value = value.replace("\u200b", "").replace("\ufeff", "")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    return value.strip()


class _WikiHtmlParser(HTMLParser):
    """Non-executing HTML reader with MediaWiki-aware content isolation.

    Open elements are tracked on an explicit stack. A skipped subtree or the
    ``#mw-content-text`` boundary is entered once and left when *that* element
    closes, which keeps malformed nesting from either leaking navigation text or
    silently dropping the article body.
    """

    def __init__(self, *, restrict_content: bool = True, require_marker: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._restrict_content = restrict_content
        self._require_marker = require_marker
        self.blocks: list[Block] = []
        self.title = ""
        self._in_title = False
        self._open: list[tuple[str, bool, bool]] = []
        self._skip_depth = 0
        self._content_depth = 0
        self._saw_content_div = False
        self._buffer: list[str] = []
        self._kind = "paragraph"
        self._heading_level = 0
        self._row: list[str] | None = None
        self._pre_depth = 0

    # -- state -----------------------------------------------------------
    def _active(self) -> bool:
        if self._skip_depth:
            return False
        if self._restrict_content and self._require_marker and not self._content_depth:
            return False
        return not (self._saw_content_div and not self._content_depth)

    def _push(self, tag: str, skip: bool, content: bool) -> None:
        self._open.append((tag, skip, content))
        if skip:
            self._skip_depth += 1
        if content:
            self._saw_content_div = True
            self._content_depth += 1

    def _pop_to(self, tag: str) -> bool:
        index = None
        for position in range(len(self._open) - 1, -1, -1):
            if self._open[position][0] == tag:
                index = position
                break
        if index is None:
            return False
        while len(self._open) > index:
            _, skip, content = self._open.pop()
            if skip:
                self._skip_depth = max(0, self._skip_depth - 1)
            if content:
                self._content_depth = max(0, self._content_depth - 1)
        return True

    def _flush(self) -> None:
        text = "".join(self._buffer)
        self._buffer = []
        if self._pre_depth:
            text = text.strip("\n")
        else:
            text = _clean_inline(text)
        if not text:
            return
        if self._kind == "heading":
            heading = text[:200]
            self.blocks.append(Block(kind="heading", text=heading, level=self._heading_level or 2))
            if not self.title and self._heading_level == 1:
                self.title = heading
            return
        if self._kind == "table_cell":
            if self._row is not None:
                self._row.append(text)
            return
        self.blocks.append(Block(kind=self._kind, text=text))

    # -- HTMLParser hooks -------------------------------------------------
    def handle_starttag(self, tag, attrs):  # noqa: C901 - a linear tag dispatch is clearer
        attributes = {name: (value or "") for name, value in attrs}
        classes = set(attributes.get("class", "").split())
        identifier = attributes.get("id", "")
        skip = tag in _SKIP_TAGS or bool(classes & _SKIP_CLASSES) or identifier in _SKIP_IDS
        content = self._restrict_content and (
            tag in _CONTENT_TAGS
            or attributes.get("role") == "main"
            or (tag == "div" and identifier == "mw-content-text")
            or bool(classes & _CONTENT_CLASSES)
        )
        if tag == "title":
            self._in_title = True
        if tag in _VOID_TAGS:
            if tag == "img":
                self._image(attributes)
            elif tag == "br" and self._active():
                self._buffer.append("\n" if self._pre_depth else " ")
            return
        self._push(tag, skip, content)
        if not self._active():
            return
        if tag in _HEADINGS:
            self._flush()
            self._kind = "heading"
            self._heading_level = _HEADINGS[tag]
            return
        if tag == "p":
            self._flush()
            self._kind = "paragraph"
            return
        if tag == "li":
            self._flush()
            self._kind = "list_item"
            return
        if tag in {"dt", "dd"}:
            self._flush()
            self._kind = "definition"
            return
        if tag == "pre":
            self._flush()
            self._kind = "code"
            self._pre_depth += 1
            return
        if tag == "table":
            self._flush()
            return
        if tag == "tr":
            self._flush()
            self._row = []
            return
        if tag in {"td", "th"}:
            self._flush()
            self._kind = "table_cell"
            return

    def _image(self, attributes: dict[str, str]) -> None:
        if not self._active():
            return
        alt = attributes.get("alt", "")
        if not alt:
            return
        cleaned = re.sub(r"^\[math\]", "", alt).strip()
        cleaned = re.sub(r"^\\displaystyle\s*\{?", "", cleaned)
        cleaned = cleaned[len("{\\displaystyle ") :] if cleaned.startswith("{\\displaystyle ") else cleaned
        cleaned = cleaned.rstrip("}")
        self._buffer.append(" $" + _clean_inline(cleaned) + "$ ")

    def handle_startendtag(self, tag, attrs):
        if tag in _VOID_TAGS:
            self.handle_starttag(tag, attrs)
            return
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in _VOID_TAGS:
            return
        was_active = self._active()
        if not self._pop_to(tag):
            return
        if not was_active:
            return
        if tag in _HEADINGS:
            self._flush()
            self._kind = "paragraph"
            self._heading_level = 0
            return
        if tag in {"p", "li", "dt", "dd"}:
            self._flush()
            self._kind = "paragraph"
            return
        if tag == "pre":
            self._flush()
            self._pre_depth = max(0, self._pre_depth - 1)
            self._kind = "paragraph"
            return
        if tag in {"td", "th"}:
            self._flush()
            self._kind = "table_row" if self._row is not None else "paragraph"
            return
        if tag == "tr":
            self._flush()
            if self._row:
                cells = [cell for cell in self._row if cell]
                if cells:
                    self.blocks.append(Block(kind="table_row", text=" | ".join(cells)))
            self._row = None
            self._kind = "paragraph"

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self._active():
            return
        self._buffer.append(data)


def parse_html(raw: str, *, fallback_title: str = "") -> ParsedDocument:
    def run(restrict: bool, require_marker: bool = False) -> tuple[str, list[Block], bool]:
        parser = _WikiHtmlParser(restrict_content=restrict, require_marker=require_marker)
        parser.feed(raw)
        parser.close()
        parser._flush()
        blocks = [block for block in parser.blocks if block.text.strip()]
        return (parser.title or fallback_title).strip(), blocks, parser._saw_content_div

    title, blocks, saw_content = run(True)
    if saw_content:
        # Navigation often precedes the content wrapper; a second strict pass
        # drops everything before the first marker instead of indexing menus.
        strict_title, strict_blocks, _ = run(True, require_marker=True)
        if strict_blocks:
            title, blocks = strict_title, strict_blocks
    if not blocks:
        title, blocks, _ = run(False)
    warnings: list[str] = []
    if not blocks:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The HTML document contained no readable text.")
    if len(blocks) < 3:
        warnings.append("Very little text was extracted; the page may be a redirect or a stub.")
    return ParsedDocument(
        title=title or fallback_title or "untitled",
        blocks=blocks,
        warnings=warnings,
        parser_name=PARSER_HTML,
    )


def parse_markdown(raw: str, *, fallback_title: str = "") -> ParsedDocument:
    blocks: list[Block] = []
    paragraph: list[str] = []
    fence: list[str] = []
    in_fence = False
    table_rows: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            text = _clean_inline(" ".join(paragraph))
            if text:
                blocks.append(Block(kind="paragraph", text=text))
            paragraph.clear()

    def flush_table() -> None:
        if table_rows:
            blocks.append(Block(kind="table", text="\n".join(table_rows)))
            table_rows.clear()

    for line in raw.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_fence:
                blocks.append(Block(kind="code", text="\n".join(fence)))
                fence = []
                in_fence = False
            else:
                flush_paragraph()
                flush_table()
                in_fence = True
            continue
        if in_fence:
            fence.append(line.rstrip())
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            flush_paragraph()
            flush_table()
            blocks.append(Block(kind="heading", text=_clean_inline(heading.group(2)), level=len(heading.group(1))))
            continue
        if stripped.startswith("|") and stripped.count("|") >= 2:
            flush_paragraph()
            if not re.fullmatch(r"\|[\s:|-]+\|", stripped):
                table_rows.append(_clean_inline(stripped.strip("|").replace("|", " | ")))
            continue
        flush_table()
        item = re.match(r"^[-*+]\s+(.*)$", stripped) or re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if item:
            flush_paragraph()
            blocks.append(Block(kind="list_item", text=_clean_inline(item.group(1))))
            continue
        if stripped.startswith(">"):
            flush_paragraph()
            blocks.append(Block(kind="quote", text=_clean_inline(stripped.lstrip(">").strip())))
            continue
        if not stripped:
            flush_paragraph()
            continue
        paragraph.append(stripped)
    if in_fence and fence:
        blocks.append(Block(kind="code", text="\n".join(fence)))
    flush_paragraph()
    flush_table()
    title = fallback_title
    for block in blocks:
        if block.kind == "heading" and block.level == 1:
            title = block.text
            break
    if not blocks:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The Markdown document contained no readable text.")
    return ParsedDocument(title=title or "untitled", blocks=blocks, parser_name=PARSER_MARKDOWN)


def parse_text(raw: str, *, fallback_title: str = "") -> ParsedDocument:
    blocks = paragraph_blocks(normalize_text(raw))
    if not blocks:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The text document contained no readable text.")
    first = blocks[0].text
    return ParsedDocument(
        title=fallback_title or (first[:80] if first else "untitled"),
        blocks=blocks,
        parser_name=PARSER_TEXT,
    )


_DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def parse_docx(payload: bytes, *, fallback_title: str = "") -> ParsedDocument:
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
        xml = archive.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError, OSError):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The DOCX container is unreadable.") from None
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The DOCX document body is not valid XML.") from None

    blocks: list[Block] = []
    body = root.find("w:body", _DOCX_NS)
    if body is None:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The DOCX document has no body.")
    for child in body:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            texts = [node.text or "" for node in child.iterfind(".//w:t", _DOCX_NS)]
            text = _clean_inline("".join(texts))
            if not text:
                continue
            style = child.find("w:pPr/w:pStyle", _DOCX_NS)
            style_value = style.get(f"{{{_DOCX_NS['w']}}}val", "") if style is not None else ""
            heading = re.match(r"(?:Heading|标题)\s*([1-6])", style_value, re.IGNORECASE)
            if heading:
                blocks.append(Block(kind="heading", text=text, level=int(heading.group(1))))
            else:
                blocks.append(Block(kind="paragraph", text=text))
        elif tag == "tbl":
            for row in child.iterfind(".//w:tr", _DOCX_NS):
                cells = []
                for cell in row.iterfind(".//w:tc", _DOCX_NS):
                    cell_text = "".join(node.text or "" for node in cell.iterfind(".//w:t", _DOCX_NS))
                    cells.append(_clean_inline(cell_text))
                if any(cells):
                    blocks.append(Block(kind="table_row", text=" | ".join(cells)))
    if not blocks:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The DOCX document contained no readable text.")
    title = fallback_title
    for block in blocks:
        if block.kind == "heading":
            title = block.text
            break
    return ParsedDocument(title=title or "untitled", blocks=blocks, parser_name=PARSER_DOCX)


def _looks_like_table_of_contents(text: str) -> bool:
    """Reject PDF navigation lines such as ``1.2 Convergence .... 14``."""
    compact = text.strip()
    if len(compact) < 16:
        return False
    if re.search(r"\.{4,}\s*\d+", compact):
        return True
    dots = compact.count(".")
    return dots / len(compact) > 0.28


def _useful_ocr_line(text: str) -> bool:
    """Drop isolated symbols that OCR produces around formulas.

    A line made only of punctuation or a single letter carries no retrievable
    meaning and would otherwise be indexed as evidence. Formulas are explicitly
    out of OCR's reliable scope, so this is a conservative filter, not a repair.
    """
    compact = text.strip()
    if len(compact) < 3:
        return False
    meaningful = sum(1 for char in compact if char.isalnum() or "\u4e00" <= char <= "\u9fff")
    return meaningful >= 2


def parse_pdf(
    path: Path,
    *,
    python_executable: str,
    timeout_seconds: int = 120,
    fallback_title: str = "",
    ocr: dict | None = None,
    render_dir: Path | None = None,
) -> ParsedDocument:
    """Extract text through fixed PDF and OCR workers.

    The native worker reads the text layer and renders pages that need OCR. The
    optional OCR worker receives only those rendered images. A page keeps its
    native text even when OCR fails; pages that produced nothing are reported,
    never silently dropped. Scanned formulas and subscripts are explicitly
    flagged because OCR misreads them.
    """
    worker = Path(__file__).with_name("pdf_worker.py")
    interpreter = Path(python_executable) if python_executable else None
    if interpreter is None or not interpreter.is_absolute() or not interpreter.is_file():
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE,
            "No PDF backend is configured; set plugins.knowledge.pdf_python_executable locally.",
        )
    ocr = dict(ocr or {})
    request = {
        "input": str(path),
        "dpi": _clamp(ocr.get("dpi", 200), 72, 600),
        "min_native_chars": _clamp(ocr.get("min_native_chars", 40), 0, 100_000),
        "max_ocr_pages": _clamp(ocr.get("max_pages", 12), 0, 2000),
        "max_pages": _clamp(ocr.get("max_pdf_pages", 400), 1, 20_000),
        "max_render_pixels": _clamp(ocr.get("max_render_pixels", 40_000_000), 100_000, 80_000_000),
        "max_chars_per_page": _clamp(ocr.get("max_chars_per_page", 8000), 100, 100_000),
        "render_dir": str(render_dir) if render_dir else "",
    }
    try:
        completed = subprocess.run(
            [str(interpreter), "-I", str(worker), json.dumps(request)],
            capture_output=True,
            timeout=max(5, min(timeout_seconds, 600)),
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The PDF worker exceeded its time limit.") from None
    except OSError:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The configured PDF worker could not start.") from None
    try:
        payload = json.loads(completed.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The PDF worker returned no usable result.") from None
    if not payload.get("ok"):
        code = ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE if payload.get("unavailable") else ErrorCode.KNOWLEDGE_PARSE_FAILED
        message = "The PDF text backend is unavailable." if payload.get("unavailable") else "The PDF could not be parsed."
        raise WorkbenchError(code, message)

    pages = [dict(page) for page in payload.get("pages", [])]
    warnings = [str(item) for item in payload.get("warnings", [])]
    pending = [page for page in pages if page.get("method") == "ocr_pending"]
    ocr_info: dict = {}
    ocr_error_code = ""
    identity_status = str(ocr.get("identity_status", "disabled"))
    if pending:
        if not ocr.get("enabled"):
            for page in pending:
                page["method"] = "none"
                page["reason"] = "OCR disabled by configuration"
            warnings.append(
                f"{len(pending)} page(s) have no text layer and were not OCR'd because OCR is disabled."
            )
        elif identity_status in {"mismatch", "unavailable", "missing"}:
            ocr_error_code = (
                ErrorCode.KNOWLEDGE_OCR_MODEL_MISMATCH
                if identity_status == "mismatch"
                else ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE
            )
            for page in pending:
                page["method"] = "none"
                page["reason"] = f"OCR identity is {identity_status}; OCR is not admitted"
            warnings.append(
                f"{len(pending)} scanned page(s) were not OCR'd because the local OCR identity is "
                f"{identity_status} (manifest and installed models must match)."
            )
        else:
            ocr_result, ocr_error_code = _run_ocr_worker(
                pending,
                ocr=ocr,
                warnings=warnings,
            )
            if ocr_result is not None:
                ocr_info = {
                    "engine": ocr_result.get("engine", ""),
                    "engine_version": ocr_result.get("engine_version", ""),
                    "backend_version": ocr_result.get("backend_version", ""),
                    "models": ocr_result.get("models", []),
                }
                ocr_pages = {int(item.get("page", 0)): item for item in ocr_result.get("pages", [])}
                warnings.extend(str(item) for item in ocr_result.get("warnings", []))
                for page in pending:
                    item = ocr_pages.get(int(page["number"]))
                    text = normalize_text(str(item.get("text", ""))) if item else ""
                    page["ocr_text"] = text
                    page["ocr_chars"] = len(text)
                    page["confidence"] = item.get("confidence") if item else None
                    page["engine"] = ocr_result.get("engine", "")
                    page["engine_version"] = ocr_result.get("engine_version", "")
                    if not text:
                        page["method"] = "none"
                        page["reason"] = page.get("reason") or "OCR produced no text"
                        warnings.append(
                            f"Page {page['number']} produced no text from either the native layer or OCR."
                        )
                    elif page.get("native_chars"):
                        page["method"] = "native+ocr"
                    else:
                        page["method"] = "ocr"
            else:
                for page in pending:
                    page["method"] = "none"
                    page["reason"] = "OCR backend unavailable"
                warnings.append(
                    f"{len(pending)} page(s) have no text layer and OCR could not run; "
                    "their content is not indexed."
                )

    blocks: list[Block] = []
    page_meta: list[dict] = []
    dropped_toc = 0
    dropped_ocr_symbols = 0
    for page in pages:
        number = int(page.get("number", 0))
        native_text = normalize_text(str(page.get("text", "")))
        ocr_text = normalize_text(str(page.get("ocr_text", "")))
        method = str(page.get("method", "none"))
        extraction = {
            "method": method,
            "page": number,
            "engine": "native" if method == "native" else page.get("engine", ""),
            "engine_version": page.get("engine_version", ""),
            "confidence": page.get("confidence"),
        }
        added = 0
        for text, part_method in ((native_text, "native"), (ocr_text, "ocr")):
            if not text.strip():
                continue
            for block in paragraph_blocks(text, page=number):
                if _looks_like_table_of_contents(block.text):
                    dropped_toc += 1
                    continue
                if part_method == "ocr" and not _useful_ocr_line(block.text):
                    dropped_ocr_symbols += 1
                    continue
                block.meta["extraction"] = dict(extraction, method=part_method)
                blocks.append(block)
                added += 1
        page_meta.append(
            {
                "page": number,
                "method": method,
                "native_chars": int(page.get("native_chars", 0) or 0),
                "ocr_chars": int(page.get("ocr_chars", 0) or 0),
                "confidence": page.get("confidence"),
                "engine": page.get("engine", ""),
                "engine_version": page.get("engine_version", ""),
                "image": page.get("image", ""),
                "reason": page.get("reason", ""),
            }
        )
        if added == 0 and method == "none":
            page_meta[-1]["indexed"] = False

    indexed_pages = sum(1 for page in page_meta if page["method"] != "none")
    ocr_pages = sum(1 for page in page_meta if page["method"] in {"ocr", "native+ocr"})
    if ocr_pages:
        warnings.append(
            f"{ocr_pages} page(s) were OCR'd. OCR misreads formulas, subscripts, signs and numbers; "
            "verify any equation or parameter value against the page image."
        )
    if dropped_toc:
        warnings.append(f"{dropped_toc} table-of-contents line(s) were dropped as navigation, not evidence.")
    if dropped_ocr_symbols:
        warnings.append(
            f"{dropped_ocr_symbols} isolated OCR symbol line(s) were dropped; formulas are not reliably OCR'd."
        )
    backend = str(payload.get("backend", ""))
    if backend:
        warnings.append(f"PDF text extracted with {backend} {payload.get('backend_version', '')}".strip())
    if not blocks:
        if ocr_error_code:
            raise WorkbenchError(
                ocr_error_code,
                "This PDF has no readable text layer and OCR did not produce a usable layer.",
            )
        if pending and not ocr.get("enabled"):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE,
                "This PDF has no text layer and OCR is disabled; it is not indexed as text.",
            )
        if pending:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE,
                "This PDF has no readable text layer and the OCR backend produced nothing usable.",
            )
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_PARSE_FAILED,
            "No text layer was found; this PDF needs OCR and is not indexed as text.",
        )
    return ParsedDocument(
        title=fallback_title or str(payload.get("title") or "untitled"),
        blocks=blocks,
        warnings=warnings,
        parser_name=PARSER_PDF,
        page_count=int(payload.get("page_count", 0)) or None,
        pages=page_meta,
        metadata={
            "pdf_backend": backend,
            "indexed_pages": str(indexed_pages),
            "ocr_pages": str(ocr_pages),
            "ocr_models": json.dumps(ocr_info.get("models", []), ensure_ascii=False),
            **{f"ocr_{key}": str(value) for key, value in ocr_info.items() if key != "models"},
        },
    )


def _clamp(value: object, low: int, high: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = low
    return max(low, min(high, number))


def _identity_matches(actual: dict, expected: dict) -> bool:
    """Compare the worker's real engine/model identity with the registered one."""
    if not isinstance(expected, dict) or not expected:
        return False
    for key in ("engine", "engine_version", "backend", "backend_version", "config_sha256"):
        if str(actual.get(key, "")) != str(expected.get(key, "")):
            return False
    actual_models = {
        str(item.get("name")): (str(item.get("sha256")), int(item.get("bytes", 0) or 0))
        for item in actual.get("models", [])
        if isinstance(item, dict)
    }
    expected_models = {
        str(item.get("name")): (str(item.get("sha256")), int(item.get("bytes", 0) or 0))
        for item in expected.get("models", [])
        if isinstance(item, dict)
    }
    return actual_models == expected_models and bool(actual_models)


def _run_ocr_worker(
    pending: list[dict], *, ocr: dict, warnings: list[str]
) -> tuple[dict | None, str]:
    """Run the fixed OCR worker; return ``(payload, error_code)``."""
    images = [
        {"page": int(page["number"]), "path": str(page.get("image", ""))}
        for page in pending
        if page.get("image")
    ]
    if not images:
        return None, ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE
    interpreter = Path(str(ocr.get("python_executable", "")))
    if not interpreter.is_absolute() or not interpreter.is_file():
        warnings.append("OCR is enabled but no OCR interpreter is configured.")
        return None, ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE
    site = Path(str(ocr.get("site_packages", "")))
    if site and (not site.is_absolute() or not site.is_dir()):
        warnings.append("OCR site-packages path is invalid; the OCR backend cannot be imported.")
        return None, ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE
    worker = Path(__file__).with_name("ocr_worker.py")
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}
    }
    if site:
        env["PYTHONPATH"] = str(site)
    env["PYTHONNOUSERSITE"] = "1"
    request = {
        "images": images,
        "max_chars_per_page": _clamp(ocr.get("max_chars_per_page", 8000), 100, 100_000),
    }
    try:
        completed = subprocess.run(
            [str(interpreter), "-s", str(worker), json.dumps(request)],
            capture_output=True,
            timeout=_clamp(int(ocr.get("timeout_seconds", 180)), 10, 1200),
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
    except subprocess.TimeoutExpired:
        warnings.append("The OCR worker exceeded its time limit; scanned pages were not indexed.")
        return None, ErrorCode.KNOWLEDGE_OCR_FAILED
    except OSError:
        warnings.append("The configured OCR worker could not start.")
        return None, ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE
    try:
        payload = json.loads(completed.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        warnings.append("The OCR worker returned no usable result.")
        return None, ErrorCode.KNOWLEDGE_OCR_FAILED
    if not payload.get("ok"):
        reason = str(payload.get("reason", "unknown"))[:160]
        warnings.append(f"OCR backend reported: {reason}")
        return None, ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE
    expected = ocr.get("expected_identity") or {}
    if expected and not _identity_matches(payload, expected):
        warnings.append("The OCR worker's actual engine/model hashes do not match the registered manifest.")
        return None, ErrorCode.KNOWLEDGE_OCR_MODEL_MISMATCH
    return payload, ""
