"""Fixed offline OCR worker (RapidOCR / ONNX Runtime, CPU).

Invoked as ``python -s ocr_worker.py '<json request>'`` with the OCR site
packages supplied through ``PYTHONPATH`` by the parent process. It reads only the
image files named in the request, loads the models bundled with the package and
prints one JSON object. It never downloads models, executes code from the input,
or writes files.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import sys
import time
from pathlib import Path

MAX_CHARS_DEFAULT = 8000


def _engine_info() -> dict:
    import rapidocr_onnxruntime  # type: ignore[import-not-found]

    root = Path(rapidocr_onnxruntime.__file__).parent
    files = sorted((root / "models").glob("*.onnx"))
    digests = []
    for path in files:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        digests.append({"name": path.name, "sha256": digest, "bytes": path.stat().st_size})
    config = root / "config.yaml"
    config_digest = hashlib.sha256(config.read_bytes()).hexdigest() if config.is_file() else ""
    try:
        version = importlib.metadata.version("rapidocr-onnxruntime")
    except importlib.metadata.PackageNotFoundError:
        version = getattr(rapidocr_onnxruntime, "__version__", "unknown")
    return {
        "engine": "rapidocr-onnxruntime",
        "engine_version": version,
        "backend": "onnxruntime",
        "backend_version": _onnxruntime_version(),
        "models": digests,
        "config_sha256": config_digest,
    }


def _onnxruntime_version() -> str:
    try:
        return importlib.metadata.version("onnxruntime")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if len(sys.argv) > 1 and sys.argv[1] == "--probe":
        try:
            info = _engine_info()
        except Exception as exc:  # noqa: BLE001 - reported as unavailable
            print(
                json.dumps(
                    {"ok": False, "reason": f"OCR identity probe failed: {type(exc).__name__}", "unavailable": True},
                    ensure_ascii=True,
                )
            )
            return 0
        info["ok"] = True
        print(json.dumps(info, ensure_ascii=True))
        return 0
    try:
        request = json.loads(sys.argv[1])
        images = request["images"]
        if not isinstance(images, list) or not images:
            raise ValueError("no images")
    except (IndexError, KeyError, ValueError, json.JSONDecodeError):
        print(json.dumps({"ok": False, "reason": "invalid request", "unavailable": True}, ensure_ascii=True))
        return 0

    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
    except Exception as exc:  # noqa: BLE001 - reported as unavailable
        print(
            json.dumps(
                {"ok": False, "reason": f"OCR backend import failed: {type(exc).__name__}", "unavailable": True},
                ensure_ascii=True,
            )
        )
        return 0

    max_chars = int(request.get("max_chars_per_page", MAX_CHARS_DEFAULT))
    started = time.perf_counter()
    try:
        engine = RapidOCR()
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps(
                {"ok": False, "reason": f"OCR engine init failed: {type(exc).__name__}", "unavailable": True},
                ensure_ascii=True,
            )
        )
        return 0

    pages = []
    warnings = []
    for item in images:
        page = int(item.get("page", 0))
        path = str(item.get("path", ""))
        if not path or not Path(path).is_file():
            pages.append({"page": page, "text": "", "confidence": None, "boxes": 0, "error": "missing image"})
            warnings.append(f"Page {page}: rendered image is missing; no OCR text was produced.")
            continue
        try:
            result, _ = engine(path)
        except Exception as exc:  # noqa: BLE001 - per-page isolation
            pages.append({"page": page, "text": "", "confidence": None, "boxes": 0, "error": type(exc).__name__})
            warnings.append(f"Page {page}: OCR failed with {type(exc).__name__}.")
            continue
        texts = []
        scores = []
        for entry in result or []:
            try:
                _, text, score = entry
            except (TypeError, ValueError):
                continue
            if text:
                texts.append(str(text))
                scores.append(float(score))
        text = "\n".join(texts)
        truncated = len(text) > max_chars
        if truncated:
            text = text[:max_chars]
            warnings.append(f"Page {page}: OCR text was truncated at {max_chars} characters.")
        pages.append(
            {
                "page": page,
                "text": text,
                "confidence": round(sum(scores) / len(scores), 4) if scores else None,
                "boxes": len(texts),
                "truncated": truncated,
            }
        )

    info = _engine_info()
    info.update({"ok": True, "pages": pages, "warnings": warnings, "elapsed_seconds": round(time.perf_counter() - started, 2)})
    print(json.dumps(info, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
