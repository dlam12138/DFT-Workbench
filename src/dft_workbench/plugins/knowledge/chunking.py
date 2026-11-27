"""Structure-aware chunking with stable character locations.

Chunks follow document structure (headings, paragraphs, table rows, code
blocks) instead of cutting every document to a fixed length. The character
offsets refer to the normalized ``document.txt`` of the same revision, so a
citation can be located in the stored snapshot without re-parsing it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .text import sha256_text

CHUNKER_NAME = "structure"
CHUNKER_VERSION = "1.0.0"
TARGET_CHARS = 1200
MAX_CHARS = 3000
MIN_CHARS = 200


@dataclass
class Block:
    kind: str
    text: str
    level: int = 0
    page: int | None = None
    meta: dict[str, str] = field(default_factory=dict)


@dataclass
class Chunk:
    ordinal: int
    heading: str
    section_path: str
    text: str
    char_start: int
    char_end: int
    page: int | None
    kind: str
    extraction: dict = field(default_factory=dict)

    def as_record(self, revision_id: str) -> dict:
        return {
            "chunk_id": make_chunk_id(revision_id, self.ordinal, self.text),
            "ordinal": self.ordinal,
            "heading": self.heading,
            "section_path": self.section_path,
            "text": self.text,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "page": self.page,
            "kind": self.kind,
            "char_count": len(self.text),
            "sha256": sha256_text(self.text),
            "extraction": self.extraction,
        }


def make_chunk_id(revision_id: str, ordinal: int, text: str) -> str:
    return "ck_" + sha256_text(f"{revision_id}\n{ordinal}\n{text}")[:24]


def merge_extractions(items: list[dict]) -> dict:
    """Collapse per-page extraction metadata into one passage-level record.

    A passage that mixes native and OCR pages is marked ``mixed`` and keeps the
    lowest confidence, so a caller cannot mistake it for clean native text.
    """
    present = [item for item in items if item]
    if not present:
        return {}
    methods = []
    for item in present:
        method = str(item.get("method", "native"))
        if method not in methods:
            methods.append(method)
    confidences = [float(item["confidence"]) for item in present if isinstance(item.get("confidence"), (int, float))]
    ocr_items = [item for item in present if str(item.get("method", "")) in {"ocr", "native+ocr"}]
    preferred = ocr_items[0] if ocr_items else present[0]
    result = {
        "method": methods[0] if len(methods) == 1 else "mixed",
        "methods": methods,
        "engine": preferred.get("engine", "native"),
        "engine_version": preferred.get("engine_version", ""),
        "model": preferred.get("model", ""),
        "page": preferred.get("page"),
    }
    if confidences:
        result["confidence"] = round(min(confidences), 3)
    return result


def _split_oversized(text: str, limit: int) -> list[str]:
    """Split a long block on sentence boundaries, then hard-split on characters."""
    pieces: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = max(window.rfind("\n"), window.rfind("。 "), window.rfind(". "), window.rfind("; "))
        if cut < limit // 2:
            cut = limit
        else:
            cut += 1
        pieces.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        pieces.append(remaining)
    return [piece for piece in pieces if piece]


def build_document_text(blocks: list[Block]) -> tuple[str, list[tuple[int, int]]]:
    """Join blocks with blank lines and return the text plus each block's span."""
    text_parts: list[str] = []
    spans: list[tuple[int, int]] = []
    cursor = 0
    for block in blocks:
        if text_parts:
            cursor += 2
        start = cursor
        text_parts.append(block.text)
        cursor += len(block.text)
        spans.append((start, cursor))
    return "\n\n".join(text_parts), spans


def chunk_blocks(
    blocks: list[Block],
    *,
    target_chars: int = TARGET_CHARS,
    max_chars: int = MAX_CHARS,
    min_chars: int = MIN_CHARS,
    page_boundaries: bool = False,
) -> tuple[str, list[Chunk]]:
    """Chunk normalized blocks, optionally without crossing physical pages.

    ``page_boundaries`` is used only by the MinerU PDF policy. It prevents both
    the normal accumulation path and the trailing short-chunk merge from
    combining blocks that belong to different physical pages, so a citation's
    ``location.page`` always names the page that actually supplied its text.
    The default ``False`` preserves the legacy chunker byte-for-byte.
    """
    document_text, spans = build_document_text(blocks)
    usable = [(block, span) for block, span in zip(blocks, spans, strict=True) if block.text.strip()]
    if not usable:
        return document_text, []

    chunks: list[Chunk] = []
    section: list[tuple[int, str]] = []
    current: list[tuple[Block, tuple[int, int]]] = []

    def current_heading() -> str:
        for level in range(6, 0, -1):
            for item_level, title in reversed(section):
                if item_level == level:
                    return title
        return ""

    def flush() -> None:
        nonlocal current
        if not current:
            return
        start = current[0][1][0]
        end = current[-1][1][1]
        text = document_text[start:end]
        heading = current_heading()
        chunks.append(
            Chunk(
                ordinal=len(chunks),
                heading=heading,
                section_path=" > ".join(title for _, title in section),
                text=text,
                char_start=start,
                char_end=end,
                page=current[0][0].page,
                kind=current[0][0].kind,
                extraction=merge_extractions([item.meta.get("extraction", {}) for item, _ in current]),
            )
        )
        current = []

    for block, span in usable:
        if block.kind == "heading":
            if current:
                flush()
            level = max(1, min(6, block.level or 1))
            section = [(item_level, title) for item_level, title in section if item_level < level]
            section.append((level, block.text))
            continue
        if page_boundaries and current and block.page is not None and block.page != current[0][0].page:
            flush()
        length = sum(len(item.text) + 2 for item, _ in current)
        if current and length + len(block.text) > max_chars:
            flush()
        if len(block.text) > max_chars:
            flush()
            for piece in _split_oversized(block.text, target_chars):
                offset = document_text.find(piece, span[0])
                if offset < 0:
                    offset = span[0]
                chunks.append(
                    Chunk(
                        ordinal=len(chunks),
                        heading=current_heading(),
                        section_path=" > ".join(title for _, title in section),
                        text=piece,
                        char_start=offset,
                        char_end=offset + len(piece),
                        page=block.page,
                        kind=block.kind,
                        extraction=merge_extractions([block.meta.get("extraction", {})]),
                    )
                )
            continue
        current.append((block, span))
        if sum(len(item.text) + 2 for item, _ in current) >= target_chars:
            flush()

    if current:
        same_page_tail = not page_boundaries or (
            bool(chunks) and current[0][0].page is not None and current[0][0].page == chunks[-1].page
        )
        if chunks and same_page_tail and sum(len(item.text) + 2 for item, _ in current) < min_chars:
            tail = current
            previous = chunks[-1]
            merged_text = document_text[previous.char_start : tail[-1][1][1]]
            if len(merged_text) <= max_chars:
                chunks[-1] = Chunk(
                    ordinal=previous.ordinal,
                    heading=previous.heading,
                    section_path=previous.section_path,
                    text=merged_text,
                    char_start=previous.char_start,
                    char_end=tail[-1][1][1],
                    page=previous.page,
                    kind=previous.kind,
                    extraction=merge_extractions(
                        [previous.extraction, *[item.meta.get("extraction", {}) for item, _ in tail]]
                    ),
                )
                current = []
        if current:
            flush()

    return document_text, chunks


def paragraph_blocks(text: str, *, page: int | None = None) -> list[Block]:
    """Convert plain text (PDF pages, .txt) into paragraph blocks."""
    blocks: list[Block] = []
    for part in re.split(r"\n\s*\n", text):
        cleaned = part.strip()
        if not cleaned:
            continue
        for line in cleaned.split("\n"):
            line = line.strip()
            if line:
                blocks.append(Block(kind="paragraph", text=line, page=page))
    return blocks
