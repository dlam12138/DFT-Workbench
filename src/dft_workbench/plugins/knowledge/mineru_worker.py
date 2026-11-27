"""Fixed MinerU 4.2.3 worker.

The process starts with a stdlib-only import set. It reads one bounded request
from stdin, validates paths, source bytes and the fixed engine identity, and
only then imports pypdfium2/MinerU. Results go to one private file; stdout and
stderr are never used by the protocol.

Native text is extracted first with the upstream ``flash``/``txt`` path. Only
pages whose natural-language native text is below the configured threshold are
sent to one ``basic``/``ocr`` pass. Upstream page-range rewriting preserves the
original zero-based ``page_idx`` values; those values are validated rather than
remapped. Complex blocks are counted, never converted into trusted prose.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
import re
import stat
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

PROTOCOL_REQUEST = "dftw.mineru.request.v1"
PROTOCOL_PARSE = "dftw.mineru.parse.v1"
PROTOCOL_PROBE = "dftw.mineru.probe.v1"
MIDDLE_SCHEMA = "docvortex.middle"
MIDDLE_SCHEMA_VERSION = "2.0"
ENGINE = "mineru"
ENGINE_VERSION = "4.2.3"
DOCVORTEX_VERSION = "0.6.26"
OCR_RENDER_DPI = 200
IDENTITY_DISTRIBUTIONS = (
    "mineru",
    "pypdfium2",
    "docvortex",
    "onnxruntime-directml",
    "onnxruntime",
    "onnxruntime-gpu",
    "numpy",
    "pillow",
)
ENGINE_CONFIG = {
    "model_source": "local",
    "backend": "onnx",
    "device": "cpu",
    "telemetry": "disabled",
    "image_analysis": False,
}

MODEL_REPO = "MinerU-4_models_onnx"
MODEL_MANIFEST = ".mineru_files.json"
MODEL_COMPLETE = ".mineru_complete"
MODEL_METADATA_FILES = {MODEL_MANIFEST, MODEL_COMPLETE, ".msc", ".mdl", ".mv"}
MODEL_METADATA_DIRS = {".cache", "._____temp"}
REQUIRED_MODEL_PATHS = (
    "Layout/PP-DocLayoutV2/inference.onnx",
    "Layout/PP-DocLayoutV2/inference.yml",
    "MFR/pp_formulanet_plus_m/PP-FormulaNet_plus-M.onnx",
    "MFR/pp_formulanet_plus_m/PP-FormulaNet_plus-M_inference.yml",
    "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.onnx",
    "OCR/paddleocr/ch_PP-OCRv6_small_rec_inference.yml",
    "OCR/paddleocr/ch_PP-OCRv6_tiny_det_infer.onnx",
    "OCR/paddleocr/ch_PP-OCRv6_tiny_det_inference.yml",
    "OCR/paddleocr/seal_PP-OCRv4_det_infer.onnx",
    "OCR/paddleocr/seal_PP-OCRv4_det_inference.yml",
    "Table/PP-LCNet_x1_0_table_cls.onnx",
    "Table/slanet-plus.onnx",
    "Table/unet.onnx",
)

MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_INPUT_BYTES = 512 * 1024 * 1024
MAX_MODEL_FILES = 512
MAX_MODEL_BYTES = 8 * 1024 * 1024 * 1024
MAX_PAGES = 20_000
MAX_BLOCKS_PER_PAGE = 2_000
MAX_CHARS_PER_PAGE = 100_000
MAX_PAGE_RANGE_BYTES = 4_096
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
INLINE_TEXT = {"text", "ref_text"}
INLINE_TITLES = {"doc_title", "paragraph_title"}
CONTAINERS = {"list", "index"}
_SKIP_CATEGORIES = (
    (("image",), "image_blocks"),
    (("table",), "table_blocks"),
    (("chart",), "chart_blocks"),
    (("equation",), "equation_blocks"),
    (("code", "algorithm"), "code_blocks"),
    (("header", "footer", "page_number", "aside_text"), "page_aux_blocks"),
    (("caption", "footnote"), "caption_blocks"),
)


class WorkerFailure(Exception):
    """A fixed, non-leaking failure reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_reparse(path: Path) -> bool:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _valid_dir(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute() or not path.is_dir() or _is_reparse(path):
        return None
    return path


def _valid_work_file(value: object, work_dir: Path, name: str, *, must_exist: bool = True) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute() or path.name != name or path.parent != work_dir:
        return None
    if path.exists():
        if not path.is_file() or _is_reparse(path):
            return None
    elif must_exist:
        return None
    return path


def _python_version() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"


def _distribution_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in IDENTITY_DISTRIBUTIONS:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        except Exception:
            continue
    return versions


def _identity() -> dict[str, object]:
    return {
        "engine": ENGINE,
        "engine_version": _distribution_versions().get("mineru", ""),
        "python_version": _python_version(),
        "dependencies": _distribution_versions(),
        "config": dict(ENGINE_CONFIG),
    }


def _safe_model_name(value: object) -> bool:
    if not isinstance(value, str) or not value or "\\" in value:
        return False
    if any(ord(character) < 32 for character in value):
        return False
    path = PurePosixPath(value)
    return bool(
        path.parts
        and not path.is_absolute()
        and not PureWindowsPath(value).drive
        and path.as_posix() == value
        and ".." not in path.parts
        and path.name not in MODEL_METADATA_FILES
        and not any(part in MODEL_METADATA_DIRS for part in path.parts)
    )


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_MODEL_BYTES:
                raise WorkerFailure("model_mismatch")
            digest.update(chunk)
    return digest.hexdigest(), size


def _read_model_manifest(repo: Path) -> dict[str, int] | None:
    marker = repo / MODEL_MANIFEST
    if _is_reparse(marker) or not marker.is_file():
        return None
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(payload, dict) or payload.get("version") != 1:
        return None
    files = payload.get("files")
    if not isinstance(files, dict) or not files:
        return None
    if len(files) > MAX_MODEL_FILES:
        return None
    for name, size in files.items():
        if not _safe_model_name(name) or type(size) is not int or size < 0:
            return None
    return dict(files)


def _scan_models(model_dir: object) -> tuple[list[dict[str, object]], str]:
    base = _valid_dir(model_dir)
    if base is None:
        return [], "missing"
    repo = base / MODEL_REPO
    if not repo.is_dir() or _is_reparse(repo):
        return [], "missing"
    declared = _read_model_manifest(repo)
    if declared is None:
        return [], "mismatch"
    if any(name not in declared for name in REQUIRED_MODEL_PATHS):
        return [], "mismatch"
    actual: set[str] = set()
    try:
        for root, directories, names in os.walk(repo, followlinks=False):
            root_path = Path(root)
            directories[:] = sorted(
                name for name in directories if name not in MODEL_METADATA_DIRS
            )
            for name in directories:
                if _is_reparse(root_path / name):
                    return [], "mismatch"
            for name in names:
                if name in MODEL_METADATA_FILES:
                    continue
                candidate = root_path / name
                if _is_reparse(candidate) or not candidate.is_file():
                    return [], "mismatch"
                relative = candidate.relative_to(repo).as_posix()
                if not _safe_model_name(relative):
                    return [], "mismatch"
                actual.add(relative)
    except OSError:
        return [], "mismatch"
    if actual - declared.keys():
        return [], "mismatch"
    if declared.keys() - actual:
        return [], "missing"
    models: list[dict[str, object]] = []
    try:
        for name in sorted(declared):
            candidate = repo / name
            if (
                _is_reparse(candidate)
                or not candidate.is_file()
                or candidate.stat().st_size != declared[name]
                or declared[name] <= 0
            ):
                return [], "mismatch"
            digest, size = _hash_file(candidate)
            if size != declared[name]:
                return [], "mismatch"
            models.append({"name": f"{MODEL_REPO}/{name}", "sha256": digest, "bytes": size})
    except (OSError, WorkerFailure):
        return [], "mismatch"
    return models, ""


def _models_key(value: object) -> list[tuple[str, str, int]] | None:
    if not isinstance(value, list) or len(value) > MAX_MODEL_FILES:
        return None
    items: list[tuple[str, str, int]] = []
    for item in value:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        digest = item.get("sha256")
        size = item.get("bytes")
        if not _safe_model_name(name):
            return None
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            return None
        if type(size) is not int or size <= 0:
            return None
        items.append((name, digest, size))
    if len(set(name for name, _, _ in items)) != len(items):
        return None
    return sorted(items)


def _resolve_site_packages(request: dict[str, object]) -> Path | None:
    value = request.get("site_packages", "")
    if not isinstance(value, str) or not value.strip():
        return None
    site = _valid_dir(value)
    if site is None:
        raise WorkerFailure("backend_unavailable")
    return site


def _insert_site_packages(site: Path | None) -> None:
    if site is not None:
        value = str(site)
        if value not in sys.path:
            sys.path.insert(0, value)


def _configure_environment(work_dir: Path, request: dict[str, object]) -> None:
    for key in list(os.environ):
        upper = key.upper()
        if upper.startswith("MINERU_") or upper in {
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONSTARTUP",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
        }:
            os.environ.pop(key, None)
    home = work_dir / "home"
    temporary = work_dir / "tmp"
    caches = {
        "HF_HOME": home / "hf",
        "HUGGINGFACE_HUB_CACHE": home / "hf" / "hub",
        "TRANSFORMERS_CACHE": home / "hf" / "transformers",
        "MODELSCOPE_CACHE": home / "modelscope",
        "TORCH_HOME": home / "torch",
    }
    for directory in (home, temporary, home / "mineru", *caches.values()):
        directory.mkdir(parents=True, exist_ok=True)
    model_value = request.get("model_dir")
    if not isinstance(model_value, str) or not model_value.strip():
        model_value = str(work_dir / "models-missing")
    config_path = home / "mineru-config.yaml"
    config_path.write_text(
        "model:\n  base_dir: " + json.dumps(model_value) + "\n",
        encoding="utf-8",
    )
    os.environ.update(
        {
            "MINERU_MODEL_SOURCE": "local",
            "MINERU_MODEL_SMALL_BACKEND": "onnx",
            "MINERU_MODEL_ONNX_DEVICE": "cpu",
            "MINERU_DEVICE_MODE": "cpu",
            "MINERU_TELEMETRY_DISABLED": "1",
            "MINERU_HOME": str(home / "mineru"),
            "MINERU_CONFIG": str(config_path),
            "MINERU_PROCESSING_WINDOW_SIZE": "1",
            "MINERU_PDF_RENDER_THREADS": "1",
            "MINERU_INTRA_OP_NUM_THREADS": "2",
            "MINERU_INTER_OP_NUM_THREADS": "1",
            "DO_NOT_TRACK": "1",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "MODELSCOPE_OFFLINE": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "TEMP": str(temporary),
            "TMP": str(temporary),
            "OMP_NUM_THREADS": "2",
            "OPENBLAS_NUM_THREADS": "1",
            **{name: str(value) for name, value in caches.items()},
        }
    )


def _check_engine(expected: object) -> None:
    if not isinstance(expected, dict):
        raise WorkerFailure("identity_mismatch")
    actual = _identity()
    actual.pop("engine", None)
    wanted = expected.get("identity") if isinstance(expected.get("identity"), dict) else expected
    if not isinstance(wanted, dict):
        raise WorkerFailure("identity_mismatch")
    dependencies = actual.get("dependencies")
    if not isinstance(dependencies, dict) or dependencies.get("docvortex") != DOCVORTEX_VERSION:
        raise WorkerFailure("identity_mismatch")
    for key in ("engine_version", "python_version", "dependencies", "config"):
        if actual.get(key) != wanted.get(key):
            raise WorkerFailure("identity_mismatch")


def _clean_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    value = value.replace("​", "").replace("﻿", "")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t\f\v]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _span_text(spans: object, counters: dict[str, int]) -> str:
    if not isinstance(spans, list):
        counters["invalid_spans"] = counters.get("invalid_spans", 0) + 1
        return ""
    parts: list[str] = []
    for span in spans:
        if not isinstance(span, dict):
            counters["invalid_spans"] = counters.get("invalid_spans", 0) + 1
            continue
        kind = span.get("type")
        if kind == "text":
            content = span.get("content")
            if isinstance(content, str):
                parts.append(content)
            else:
                counters["invalid_spans"] = counters.get("invalid_spans", 0) + 1
        elif kind == "hyperlink":
            parts.append(_span_text(span.get("content"), counters))
        elif kind in {"equation_inline", "code_inline"}:
            counters["complex_inline_spans"] = counters.get("complex_inline_spans", 0) + 1
        else:
            counters["unknown_inline_spans"] = counters.get("unknown_inline_spans", 0) + 1
    return _clean_text("".join(parts))


def _count_skipped(kind: object, counters: dict[str, int]) -> None:
    name = str(kind) if isinstance(kind, str) else "unknown"
    lowered = name.lower()
    for prefixes, category in _SKIP_CATEGORIES:
        if any(prefix in lowered for prefix in prefixes):
            counters[category] = counters.get(category, 0) + 1
            return
    counters["unknown_blocks"] = counters.get("unknown_blocks", 0) + 1


def _extract_blocks(blocks: object, counters: dict[str, int], depth: int = 0) -> list[dict[str, object]]:
    if depth > 8 or not isinstance(blocks, list):
        if depth > 8:
            counters["nested_blocks"] = counters.get("nested_blocks", 0) + 1
        return []
    extracted: list[dict[str, object]] = []
    for block in blocks:
        if not isinstance(block, dict):
            counters["invalid_blocks"] = counters.get("invalid_blocks", 0) + 1
            continue
        kind = block.get("type")
        if kind in INLINE_TEXT:
            text = _span_text(block.get("content"), counters)
            if text:
                extracted.append({"kind": "paragraph", "text": text, "level": None})
            continue
        if kind in INLINE_TITLES:
            text = _span_text(block.get("content"), counters)
            if not text:
                continue
            if kind == "doc_title":
                level = 1
            else:
                try:
                    level = int(block.get("level", 2))
                except (TypeError, ValueError):
                    level = 2
                level = max(2, min(6, level))
            extracted.append({"kind": "heading", "text": text, "level": level})
            continue
        if kind in CONTAINERS:
            extracted.extend(_extract_blocks(block.get("content"), counters, depth + 1))
            continue
        _count_skipped(kind, counters)
    return extracted


def _cap_blocks(blocks: list[dict[str, object]], limit: int) -> tuple[list[dict[str, object]], bool]:
    capped: list[dict[str, object]] = []
    remaining = limit
    truncated = False
    for block in blocks:
        text = block.get("text")
        if not isinstance(text, str) or not text:
            continue
        if remaining <= 0:
            truncated = True
            break
        if len(text) > remaining:
            text = text[:remaining].rstrip()
            truncated = True
        if not text:
            break
        capped.append({"kind": block.get("kind", "paragraph"), "text": text, "level": block.get("level")})
        remaining -= len(text)
        if truncated:
            break
    return capped, truncated


def _blocks_text(blocks: list[dict[str, object]]) -> str:
    return _clean_text("\n\n".join(str(block.get("text", "")) for block in blocks))


def _middle_dict(result: object) -> dict[str, object]:
    if hasattr(result, "to_dict"):
        try:
            payload = result.to_dict(skip_defaults=True)
        except Exception:
            raise WorkerFailure("invalid_output") from None
    elif hasattr(result, "middle_json"):
        middle = result.middle_json
        if not hasattr(middle, "to_dict"):
            raise WorkerFailure("invalid_output")
        try:
            payload = middle.to_dict(skip_defaults=True)
        except Exception:
            raise WorkerFailure("invalid_output") from None
    else:
        raise WorkerFailure("invalid_output")
    if not isinstance(payload, dict):
        raise WorkerFailure("invalid_output")
    schema = payload.get("schema", payload.get("schema_id"))
    if schema != MIDDLE_SCHEMA or payload.get("schema_version") != MIDDLE_SCHEMA_VERSION:
        raise WorkerFailure("invalid_output")
    if not isinstance(payload.get("pages"), list):
        raise WorkerFailure("invalid_output")
    return payload


def _parse_pass(
    parse_callable,
    path: Path,
    *,
    tier: str,
    ocr_mode: str,
    page_range: str,
) -> dict[str, object]:
    try:
        result = parse_callable(
            str(path),
            tier=tier,
            ocr_mode=ocr_mode,
            image_analysis=False,
            page_range=page_range,
        )
    except Exception:
        raise WorkerFailure("parse_failed") from None
    return _middle_dict(result)


def _extract_page(
    page: object,
    *,
    page_count: int,
    requested: set[int],
    max_chars: int,
    counters: dict[str, int],
) -> dict[str, object]:
    if not isinstance(page, dict):
        raise WorkerFailure("invalid_output")
    page_idx = page.get("page_idx")
    if type(page_idx) is not int or page_idx not in requested or not 0 <= page_idx < page_count:
        raise WorkerFailure("invalid_output")
    blocks = _extract_blocks(page.get("blocks"), counters)
    capped, truncated = _cap_blocks(blocks, max_chars)
    return {
        "page_idx": page_idx,
        "page": page_idx + 1,
        "blocks": capped,
        "chars": len(_blocks_text(capped)),
        "truncated": truncated,
    }


def _extract_pages(
    middle: dict[str, object],
    *,
    page_count: int,
    requested: set[int],
    max_chars: int,
    counters: dict[str, int],
) -> dict[int, dict[str, object]]:
    pages: dict[int, dict[str, object]] = {}
    for page in middle.get("pages", []):
        record = _extract_page(
            page,
            page_count=page_count,
            requested=requested,
            max_chars=max_chars,
            counters=counters,
        )
        page_idx = int(record["page_idx"])
        if page_idx in pages:
            raise WorkerFailure("invalid_output")
        pages[page_idx] = record
    return pages


def _page_preflight(path: Path, *, page_limit: int) -> tuple[int, int, list[int]]:
    try:
        import pypdfium2
    except Exception:
        raise WorkerFailure("page_reader_unavailable") from None
    try:
        document = pypdfium2.PdfDocument(str(path), password=None, autoclose=False)
    except Exception:
        raise WorkerFailure("page_reader_unavailable") from None
    try:
        total = len(document)
        if type(total) is not int or total <= 0:
            raise WorkerFailure("page_reader_unavailable")
        processed = min(total, page_limit)
        pixels: list[int] = []
        # DocVortex renders at 200 DPI with a 3500 px long-edge cap.
        # Ignoring the cap leaves a conservative upper bound.
        scale = OCR_RENDER_DPI / 72.0
        for index in range(processed):
            width, height = document.get_page_size(index)
            if width <= 0 or height <= 0:
                raise WorkerFailure("page_reader_unavailable")
            pixels.append(math.ceil(width * scale) * math.ceil(height * scale))
    except WorkerFailure:
        raise
    except Exception:
        raise WorkerFailure("page_reader_unavailable") from None
    finally:
        try:
            document.close()
        except Exception:
            pass
    return total, processed, pixels


def _clamp(value: object, low: int, high: int, default: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _hash_matches(path: Path, expected_sha: object, expected_bytes: object) -> bool:
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        return False
    if type(expected_bytes) is not int or expected_bytes <= 0 or expected_bytes > MAX_INPUT_BYTES:
        return False
    try:
        if _is_reparse(path) or not path.is_file() or path.stat().st_size != expected_bytes:
            return False
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_INPUT_BYTES:
                    return False
                digest.update(chunk)
    except OSError:
        return False
    return size == expected_bytes and digest.hexdigest() == expected_sha


def _parse(request: dict[str, object], work_dir: Path) -> dict[str, object]:
    input_path = _valid_work_file(request.get("input"), work_dir, "input.pdf")
    if input_path is None or not _hash_matches(
        input_path, request.get("source_sha256"), request.get("source_bytes")
    ):
        raise WorkerFailure("invalid_request")
    expected = request.get("expected_identity")
    expected_models = _models_key(request.get("expected_models"))
    if expected_models is None:
        raise WorkerFailure("invalid_request")
    site = _resolve_site_packages(request)
    page_limit = _clamp(request.get("page_count_limit"), 1, MAX_PAGES, 400)
    min_native = _clamp(request.get("min_native_chars"), 0, MAX_CHARS_PER_PAGE, 40)
    max_ocr_pages = _clamp(request.get("max_ocr_pages"), 0, 2_000, 12)
    max_chars = _clamp(request.get("max_chars_per_page"), 100, MAX_CHARS_PER_PAGE, 8_000)
    max_pixels = _clamp(request.get("max_pixels"), 100_000, 80_000_000, 40_000_000)
    ocr_enabled = bool(request.get("ocr_enabled", False))
    _configure_environment(work_dir, request)
    _insert_site_packages(site)
    _check_engine(expected)
    total, processed, pixels = _page_preflight(input_path, page_limit=page_limit)
    try:
        from mineru.parser import parse as parse_callable
    except Exception:
        raise WorkerFailure("backend_unavailable") from None

    counters: dict[str, int] = {}
    warnings: list[str] = []
    requested = set(range(processed))
    native_middle = _parse_pass(
        parse_callable,
        input_path,
        tier="flash",
        ocr_mode="txt",
        page_range=f"1-{processed}",
    )
    native_pages = _extract_pages(
        native_middle,
        page_count=total,
        requested=requested,
        max_chars=max_chars,
        counters=counters,
    )
    records: dict[int, dict[str, object]] = {}
    for index in range(processed):
        page = native_pages.get(index)
        blocks = page["blocks"] if page else []
        chars = int(page["chars"]) if page else 0
        records[index] = {
            "page_idx": index,
            "page": index + 1,
            "native_blocks": blocks,
            "native_chars": chars,
            "native_truncated": bool(page["truncated"]) if page else False,
            "ocr_blocks": [],
            "ocr_chars": 0,
            "ocr_truncated": False,
            "reason": "" if page else "page was not returned by the native pass",
        }
    if processed < total:
        warnings.append(
            f"Page limit reached: only the first {processed} of {total} pages were processed."
        )

    short_pages = [index for index in range(processed) if int(records[index]["native_chars"]) < min_native]
    ocr_candidates: list[int] = []
    if short_pages and not ocr_enabled:
        warnings.append(
            f"{len(short_pages)} page(s) below the native-text threshold were not OCR'd because OCR was not available."
        )
        for index in short_pages:
            records[index]["reason"] = "OCR was not available for this page"
    elif short_pages:
        too_large = 0
        for index in short_pages:
            if pixels[index] > max_pixels:
                too_large += 1
                records[index]["reason"] = "page exceeds the OCR pixel limit"
            else:
                ocr_candidates.append(index)
        if too_large:
            warnings.append(
                f"{too_large} page(s) were not OCR'd because their rendered pixel estimate exceeds the configured limit."
            )
        if len(ocr_candidates) > max_ocr_pages:
            skipped = ocr_candidates[max_ocr_pages:]
            ocr_candidates = ocr_candidates[:max_ocr_pages]
            for index in skipped:
                records[index]["reason"] = "OCR page limit reached"
            warnings.append(
                f"{len(skipped)} page(s) below the native-text threshold were not OCR'd because the OCR page limit was reached."
            )

    ocr_error = ""
    if ocr_candidates:
        models, model_error = _scan_models(request.get("model_dir"))
        if model_error or _models_key(models) != expected_models:
            ocr_error = "model_missing" if model_error == "missing" else "model_mismatch"
            for index in ocr_candidates:
                records[index]["reason"] = "MinerU OCR assets are unavailable or do not match"
            ocr_candidates = []
            warnings.append(
                "MinerU model readiness changed before OCR; OCR was not run and native text was preserved."
            )
    ocr_attempted = bool(ocr_candidates)
    ocr_ok = False
    if ocr_candidates:
        page_range = ",".join(str(index + 1) for index in ocr_candidates)
        if len(page_range.encode("utf-8")) > MAX_PAGE_RANGE_BYTES:
            raise WorkerFailure("invalid_request")
        try:
            ocr_middle = _parse_pass(
                parse_callable,
                input_path,
                tier="basic",
                ocr_mode="ocr",
                page_range=page_range,
            )
            ocr_pages = _extract_pages(
                ocr_middle,
                page_count=total,
                requested=set(ocr_candidates),
                max_chars=max_chars,
                counters=counters,
            )
            ocr_ok = True
        except WorkerFailure as exc:
            ocr_error = exc.reason
            ocr_pages = {}
            warnings.append("The MinerU OCR pass failed; native text was preserved.")
        empty_ocr = 0
        for index in ocr_candidates:
            page = ocr_pages.get(index)
            if page is None:
                records[index]["reason"] = "page was not returned by the OCR pass"
                empty_ocr += 1
                continue
            records[index]["ocr_blocks"] = page["blocks"]
            records[index]["ocr_chars"] = int(page["chars"])
            records[index]["ocr_truncated"] = bool(page["truncated"])
            if int(page["chars"]) <= 0:
                records[index]["reason"] = "MinerU OCR produced no text"
                empty_ocr += 1
            else:
                records[index]["reason"] = ""
        if empty_ocr:
            warnings.append(f"{empty_ocr} OCR page(s) produced no text.")
    pages = [records[index] for index in range(processed)]
    if processed and any(
        not page["native_blocks"] and not page["ocr_blocks"] for page in pages
    ):
        empty_pages = sum(1 for page in pages if not page["native_blocks"] and not page["ocr_blocks"])
        warnings.append(f"{empty_pages} page(s) produced no natural-language text.")
    return {
        "protocol": PROTOCOL_PARSE,
        "ok": True,
        "engine": ENGINE,
        "engine_version": _distribution_versions().get("mineru", ""),
        "python_version": _python_version(),
        "tier_native": "flash",
        "ocr_mode_native": "txt",
        "tier_ocr": "basic",
        "ocr_mode_ocr": "ocr",
        "page_count": total,
        "pages_processed": processed,
        "page_range": f"1-{processed}",
        "ocr_attempted": ocr_attempted,
        "ocr_ok": ocr_ok,
        "ocr_error": ocr_error,
        "warnings": warnings,
        "skipped_blocks": counters,
        "complex_inline_spans": int(counters.get("complex_inline_spans", 0)),
        "pages": pages,
    }


def _probe(request: dict[str, object], work_dir: Path) -> dict[str, object]:
    _configure_environment(work_dir, request)
    _insert_site_packages(_resolve_site_packages(request))
    ocr_enabled = bool(request.get("ocr_enabled", False))
    models, model_error = _scan_models(request.get("model_dir")) if ocr_enabled else ([], "")
    return {
        "protocol": PROTOCOL_PROBE,
        "ok": True,
        **_identity(),
        "models": models,
        "model_error": model_error,
    }


def _write_result(path: Path, payload: dict[str, object], max_bytes: int) -> None:
    protocol = str(payload.get("protocol", PROTOCOL_PARSE))
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if len(encoded) > max_bytes:
        encoded = json.dumps(
            {"protocol": protocol, "ok": False, "reason": "response_too_large"},
            sort_keys=True,
        ).encode("utf-8")
    path.write_bytes(encoded)


def main() -> int:
    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        return 2
    try:
        request = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return 2
    if not isinstance(request, dict) or request.get("protocol") != PROTOCOL_REQUEST:
        return 2
    mode = request.get("mode")
    if mode not in {"parse", "probe"}:
        return 2
    work_dir = request.get("work_dir")
    if not isinstance(work_dir, str):
        return 3
    work_path = Path(work_dir)
    if not work_path.is_absolute() or not work_path.is_dir() or _is_reparse(work_path):
        return 3
    result_path = _valid_work_file(request.get("result"), work_path, "result.json", must_exist=False)
    if result_path is None:
        return 3
    max_bytes = _clamp(request.get("max_response_bytes"), 4_096, MAX_RESPONSE_BYTES, MAX_RESPONSE_BYTES)
    try:
        payload = _parse(request, work_path) if mode == "parse" else _probe(request, work_path)
    except WorkerFailure as exc:
        payload = {
            "protocol": PROTOCOL_PARSE if mode == "parse" else PROTOCOL_PROBE,
            "ok": False,
            "reason": exc.reason,
        }
    except Exception:
        payload = {
            "protocol": PROTOCOL_PARSE if mode == "parse" else PROTOCOL_PROBE,
            "ok": False,
            "reason": "parse_failed" if mode == "parse" else "backend_unavailable",
        }
    try:
        _write_result(result_path, payload, max_bytes)
    except OSError:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
