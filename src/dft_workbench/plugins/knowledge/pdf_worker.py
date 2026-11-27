"""Fixed PDF text-extraction worker.

Invoked as ``python -s pdf_worker.py '<json request>'``. It reads the given PDF,
extracts the native text layer page by page, and renders pages that have little
or no text into a caller-provided directory so a separate OCR worker can read
them. It prints one JSON object, never imports project code, and accepts no code
or shell input.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

MAX_PAGES_DEFAULT = 400


def _request() -> dict:
    payload = json.loads(sys.argv[1])
    if not isinstance(payload, dict) or "input" not in payload:
        raise ValueError("invalid request")
    return payload


def _native_pymupdf(path: str, request: dict) -> dict:
    import pymupdf  # type: ignore[import-not-found]

    dpi = max(72, min(600, int(request.get("dpi", 200))))
    min_native = max(0, min(100_000, int(request.get("min_native_chars", 40))))
    max_ocr_pages = max(0, min(2000, int(request.get("max_ocr_pages", 12))))
    max_pages = max(1, min(20_000, int(request.get("max_pages", MAX_PAGES_DEFAULT))))
    max_pixels = max(100_000, min(80_000_000, int(request.get("max_render_pixels", 40_000_000))))
    max_chars = max(100, min(100_000, int(request.get("max_chars_per_page", 8000))))
    render_dir = request.get("render_dir")
    render_root = Path(render_dir) if render_dir else None
    if render_root is not None:
        render_root.mkdir(parents=True, exist_ok=True)

    document = pymupdf.open(path)
    pages: list[dict] = []
    rendered = 0
    warnings: list[str] = []
    try:
        if document.needs_pass:
            return {"ok": False, "reason": "encrypted PDF", "unavailable": False}
        page_count = document.page_count
        for index in range(min(page_count, max_pages)):
            page = document[index]
            text = page.get_text("text") or ""
            stripped = text.strip()
            truncated = len(text) > max_chars
            if truncated:
                text = text[:max_chars]
                warnings.append(f"Page {index + 1}: native text was truncated at {max_chars} characters.")
            record = {
                "number": index + 1,
                "text": text,
                "native_chars": len(stripped),
                "truncated": truncated,
                "method": "native" if len(stripped) >= min_native else "none",
                "image": "",
                "reason": "",
            }
            if len(stripped) < min_native:
                if render_root is None:
                    record["reason"] = "no render directory configured"
                elif rendered >= max_ocr_pages:
                    record["reason"] = f"OCR page limit ({max_ocr_pages}) reached"
                    warnings.append(
                        f"Page {index + 1} has no text layer but the OCR page limit was reached."
                    )
                else:
                    width = page.rect.width * dpi / 72.0
                    height = page.rect.height * dpi / 72.0
                    if width * height > max_pixels:
                        record["reason"] = "page too large to render safely"
                    else:
                        pixmap = page.get_pixmap(dpi=dpi)
                        target = render_root / f"page-{index + 1:04d}.png"
                        pixmap.save(target)
                        record["image"] = str(target)
                        record["method"] = "ocr_pending"
                        record["pixel_size"] = [pixmap.width, pixmap.height]
                        rendered += 1
            pages.append(record)
        if page_count > max_pages:
            warnings.append(f"Only the first {max_pages} of {page_count} pages were read.")
        return {
            "ok": True,
            "backend": "pymupdf",
            "backend_version": getattr(pymupdf, "__version__", pymupdf.VersionBind),
            "pages": pages,
            "page_count": page_count,
            "title": (document.metadata or {}).get("title") or "",
            "warnings": warnings,
            "encrypted": False,
        }
    finally:
        document.close()


def _native_pypdf(path: str, request: dict) -> dict:
    from pypdf import PdfReader  # type: ignore[import-not-found]

    reader = PdfReader(path)
    if getattr(reader, "is_encrypted", False):
        return {"ok": False, "reason": "encrypted PDF", "unavailable": False}
    max_pages = max(1, min(20_000, int(request.get("max_pages", MAX_PAGES_DEFAULT))))
    max_chars = max(100, min(100_000, int(request.get("max_chars_per_page", 8000))))
    min_native = max(0, min(100_000, int(request.get("min_native_chars", 40))))
    pages = []
    warnings = []
    total = len(reader.pages)
    for index in range(min(total, max_pages)):
        page = reader.pages[index]
        text = page.extract_text() or ""
        stripped = text.strip()
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars]
            warnings.append(f"Page {index + 1}: native text was truncated at {max_chars} characters.")
        pages.append(
            {
                "number": index + 1,
                "text": text,
                "native_chars": len(stripped),
                "truncated": truncated,
                "method": "native" if len(stripped) >= min_native else "none",
                "image": "",
                "reason": "pypdf cannot render pages for OCR" if len(stripped) < min_native else "",
            }
        )
    if total > max_pages:
        warnings.append(f"Only the first {max_pages} of {total} pages were read.")
    metadata = reader.metadata or {}
    return {
        "ok": True,
        "backend": "pypdf",
        "backend_version": getattr(__import__("pypdf"), "__version__", ""),
        "pages": pages,
        "page_count": total,
        "title": str(metadata.get("/Title") or ""),
        "warnings": warnings + ["pypdf backend cannot render pages; OCR is unavailable for this document."],
        "encrypted": False,
    }


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        request = _request()
        path = str(request["input"])
    except (IndexError, KeyError, ValueError, json.JSONDecodeError):
        print(json.dumps({"ok": False, "reason": "invalid request", "unavailable": True}, ensure_ascii=True))
        return 0
    failed_backends = False
    for extractor in (_native_pymupdf, _native_pypdf):
        try:
            payload = extractor(path, request)
        except ImportError:
            failed_backends = True
            continue
        except Exception:  # noqa: BLE001 - parent converts this to a stable code
            failed_backends = True
            continue
        print(json.dumps(payload, ensure_ascii=True))
        return 0
    print(
        json.dumps(
            {
                "ok": False,
                "reason": "pdf_backend_unavailable" if failed_backends else "pdf_parse_failed",
                "unavailable": True,
            },
            ensure_ascii=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
