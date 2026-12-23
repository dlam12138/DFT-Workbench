"""Optional MinerU 4.2.3 PDF adapter.

The trusted local configuration selects this backend only for PDFs. The parent
never imports the upstream SDK: it starts the fixed worker in the configured
isolated interpreter, contains it in a Windows job, and exchanges one bounded
request file through stdin plus one bounded private result file.

Identity has two independent parts: the fixed engine (MinerU version, Python,
installed distributions, fixed local/CPU/ONNX configuration) and the local
model payload declared by a workspace manifest. A valid engine with missing or
changed model files continues native-only and reports the partial state. An
engine mismatch or an unavailable worker disables the backend; the adapter never
falls back to the legacy RapidOCR path.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import uuid
from pathlib import Path
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.process import create_process_containment
from ...core.security import is_os_root_alias, sha256_file
from .chunking import Block
from .mineru_worker import (
    DOCVORTEX_VERSION,
    ENGINE,
    ENGINE_CONFIG,
    ENGINE_VERSION,
    OCR_RENDER_DPI,
    PROTOCOL_PARSE,
    PROTOCOL_PROBE,
    PROTOCOL_REQUEST,
)
from .parsers import ParsedDocument, _looks_like_table_of_contents, _useful_ocr_line
from .text import normalize_text, sha256_text

MINERU_PARSER_NAME = "mineru"
MINERU_PARSER_VERSION = ENGINE_VERSION
MINERU_POLICY_VERSION = "mineru-1.0.0"
MINERU_CHUNKER_MODE = "page-bound-1.0.0"
PROBE_TIMEOUT_SECONDS = 180
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_INPUT_BYTES = 512 * 1024 * 1024
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_SHA_RE = re.compile(r"[0-9a-f]{64}")


def _is_reparse(path: Path) -> bool:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _valid_file(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute() or not path.is_file() or _is_reparse(path):
        return None
    return path


def _valid_dir(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute() or not path.is_dir() or _is_reparse(path):
        return None
    return path


def _valid_interpreter(value: object) -> Path | None:
    if os.name == "nt":
        return _valid_file(value)
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if not path.is_absolute():
        return None
    parent = path.parent
    for item in (parent, *parent.parents):
        if item != parent and is_os_root_alias(item):
            continue
        if _is_reparse(item):
            return None
    if not parent.is_dir():
        return None
    try:
        target_stat = path.stat(follow_symlinks=True)
        if not stat.S_ISREG(target_stat.st_mode):
            return None
        if not path.resolve(strict=True).is_file():
            return None
        return parent.resolve(strict=True) / path.name
    except OSError:
        return None


def _clamp(value: object, low: int, high: int, default: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _actual_sha(actual: dict[str, Any]) -> str:
    return sha256_text(json.dumps(actual, sort_keys=True, ensure_ascii=False))[:16]


def _normalize_models(value: object) -> list[dict[str, Any]] | None:
    if not isinstance(value, list) or len(value) > 512:
        return None
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        digest = item.get("sha256")
        size = item.get("bytes")
        if not isinstance(name, str) or not name.startswith("MinerU-4_models_onnx/"):
            return None
        if "\\" in name or ".." in name.split("/") or any(ord(char) < 32 for char in name):
            return None
        if not isinstance(digest, str) or not _SHA_RE.fullmatch(digest):
            return None
        if type(size) is not int or size <= 0:
            return None
        if name in seen:
            return None
        seen.add(name)
        models.append({"name": name, "sha256": digest, "bytes": size})
    models.sort(key=lambda item: item["name"])
    return models


def _model_key(models: list[dict[str, Any]]) -> list[tuple[str, str, int]]:
    return sorted((str(item["name"]), str(item["sha256"]), int(item["bytes"])) for item in models)


def _actual_from_probe(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], str] | None:
    engine_version = payload.get("engine_version")
    python_version = payload.get("python_version")
    dependencies = payload.get("dependencies")
    config = payload.get("config")
    model_error = payload.get("model_error", "")
    if payload.get("engine") != ENGINE or not isinstance(engine_version, str) or not engine_version:
        return None
    if not isinstance(python_version, str) or not python_version:
        return None
    if not isinstance(dependencies, dict) or not dependencies or "mineru" not in dependencies:
        return None
    normalized_dependencies: dict[str, str] = {}
    for name, version in dependencies.items():
        if not isinstance(name, str) or not isinstance(version, str):
            return None
        normalized_dependencies[name] = version
    if config != ENGINE_CONFIG:
        return None
    models = _normalize_models(payload.get("models"))
    if models is None or not isinstance(model_error, str):
        return None
    actual = {
        "engine": ENGINE,
        "engine_version": engine_version,
        "python_version": python_version,
        "dependencies": normalized_dependencies,
        "config": dict(ENGINE_CONFIG),
        "models": models,
    }
    return actual, models, model_error


def _expected_from_manifest(manifest: object) -> dict[str, Any] | None:
    if not isinstance(manifest, dict):
        return None
    if manifest.get("schema_version") != "1.0" or manifest.get("engine") != ENGINE:
        return None
    if manifest.get("engine_version") != ENGINE_VERSION:
        return None
    python_version = manifest.get("python_version")
    dependencies = manifest.get("dependencies")
    config = manifest.get("config")
    models = _normalize_models(manifest.get("models"))
    if not isinstance(python_version, str) or not python_version:
        return None
    if not isinstance(dependencies, dict) or not dependencies:
        return None
    normalized_dependencies: dict[str, str] = {}
    for name, version in dependencies.items():
        if not isinstance(name, str) or not isinstance(version, str):
            return None
        normalized_dependencies[name] = version
    if (
        normalized_dependencies.get("mineru") != ENGINE_VERSION
        or normalized_dependencies.get("docvortex") != DOCVORTEX_VERSION
    ):
        return None
    if config != ENGINE_CONFIG or models is None:
        return None
    return {
        "engine": ENGINE,
        "engine_version": ENGINE_VERSION,
        "python_version": python_version,
        "dependencies": normalized_dependencies,
        "config": dict(ENGINE_CONFIG),
        "models": models,
    }


def _unavailable(error: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "sha": "unavailable",
        "model_status": "disabled",
        "ocr_effective": False,
        "error": error,
        "actual": {},
        "expected": {},
    }


def _model_status(
    *,
    ocr_enabled: bool,
    models: list[dict[str, Any]],
    model_error: str,
    expected_models: list[dict[str, Any]],
) -> str:
    if not ocr_enabled:
        return "disabled"
    if model_error == "missing":
        return "model_missing"
    if model_error:
        return "model_mismatch"
    if not models:
        return "model_missing"
    if _model_key(models) != _model_key(expected_models):
        return "model_mismatch"
    return "verified"


def _worker_environment(interpreter: Path, job_dir: Path) -> dict[str, str]:
    home = job_dir / "home"
    temporary = job_dir / "tmp"
    caches = {
        "HF_HOME": home / "hf",
        "HUGGINGFACE_HUB_CACHE": home / "hf" / "hub",
        "TRANSFORMERS_CACHE": home / "hf" / "transformers",
        "MODELSCOPE_CACHE": home / "modelscope",
        "TORCH_HOME": home / "torch",
    }
    for directory in (home, temporary, home / "mineru", *caches.values()):
        directory.mkdir(parents=True, exist_ok=True)
    common = {
        "HOME": str(home),
        "TEMP": str(temporary),
        "TMP": str(temporary),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONHASHSEED": "0",
        "MINERU_MODEL_SOURCE": "local",
        "MINERU_MODEL_SMALL_BACKEND": "onnx",
        "MINERU_MODEL_ONNX_DEVICE": "cpu",
        "MINERU_DEVICE_MODE": "cpu",
        "MINERU_TELEMETRY_DISABLED": "1",
        "MINERU_HOME": str(home / "mineru"),
        "MINERU_PROCESSING_WINDOW_SIZE": "1",
        "MINERU_PDF_RENDER_THREADS": "1",
        "MINERU_INTRA_OP_NUM_THREADS": "2",
        "MINERU_INTER_OP_NUM_THREADS": "1",
        "DO_NOT_TRACK": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
        "MODELSCOPE_OFFLINE": "1",
        "OMP_NUM_THREADS": "2",
        "OPENBLAS_NUM_THREADS": "1",
        **{name: str(value) for name, value in caches.items()},
    }
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        system_drive = os.environ.get("SystemDrive", "C:")
        env = {
            "PATH": os.pathsep.join((str(interpreter.parent), str(Path(system_root) / "System32"))),
            "SystemRoot": system_root,
            "SystemDrive": system_drive,
            "WINDIR": system_root,
            "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(home / "AppData" / "Local"),
            **common,
        }
        for directory in (home / "AppData" / "Roaming", home / "AppData" / "Local"):
            directory.mkdir(parents=True, exist_ok=True)
        if "COMSPEC" in os.environ:
            env["COMSPEC"] = os.environ["COMSPEC"]
        return env

    path_entries = [str(interpreter.parent), "/usr/bin", "/bin"]
    xdg_config = home / ".config"
    xdg_cache = home / ".cache"
    xdg_data = home / ".local" / "share"
    for directory in (xdg_config, xdg_cache, xdg_data):
        directory.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": os.pathsep.join(dict.fromkeys(path_entries)),
        "TMPDIR": str(temporary),
        "XDG_CONFIG_HOME": str(xdg_config),
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_DATA_HOME": str(xdg_data),
        **common,
    }


def _read_result(path: Path, protocol: str, max_bytes: int) -> dict[str, Any] | None:
    try:
        if _is_reparse(path) or not path.is_file() or path.stat().st_size > max_bytes:
            return None
        payload = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("protocol") != protocol:
        return None
    return payload


def _run_worker(
    interpreter: Path,
    request: dict[str, Any],
    *,
    work_root: Path,
    timeout_seconds: int,
    input_source: Path | None = None,
    source_sha256: str = "",
    source_bytes: int = 0,
) -> dict[str, Any] | None:
    """Run one fixed worker and return its bounded, protocol-checked payload."""
    try:
        work_root.mkdir(parents=True, exist_ok=True)
        if _is_reparse(work_root):
            return None
        job_dir = work_root / f"job-{uuid.uuid4().hex}"
        job_dir.mkdir()
    except OSError:
        return None
    result_path = job_dir / "result.json"
    try:
        result_path.touch(exist_ok=False)
    except OSError:
        shutil.rmtree(job_dir, ignore_errors=True)
        return None
    payload = dict(request)
    payload["work_dir"] = str(job_dir)
    payload["result"] = str(result_path)
    payload["max_response_bytes"] = MAX_RESPONSE_BYTES
    job = None
    process = None
    try:
        if input_source is not None:
            destination = job_dir / "input.pdf"
            try:
                if _is_reparse(input_source) or not input_source.is_file():
                    return None
                if input_source.stat().st_size != source_bytes or source_bytes <= 0:
                    return None
                with input_source.open("rb") as source, destination.open("xb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
                if destination.stat().st_size != source_bytes or sha256_file(destination) != source_sha256:
                    return None
            except OSError:
                return None
            payload["input"] = str(destination)
            payload["source_sha256"] = source_sha256
            payload["source_bytes"] = source_bytes
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        worker = Path(__file__).with_name("mineru_worker.py")
        env = _worker_environment(interpreter, job_dir)
        try:
            job = create_process_containment()
            process = subprocess.Popen(
                [str(interpreter), "-I", "-B", str(worker)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(job_dir),
                env=env,
                **job.spawn_kwargs(),
            )
        except OSError:
            return None
        try:
            job.assign(process.pid)
        except OSError:
            try:
                process.kill()
                process.wait(timeout=5)
            except OSError:
                pass
            return None
        try:
            process.communicate(input=encoded, timeout=max(5, timeout_seconds))
        except subprocess.TimeoutExpired:
            try:
                job.terminate()
            except OSError:
                pass
            try:
                process.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                except OSError:
                    pass
            return None
        if process.returncode != 0:
            return None
        result_protocol = PROTOCOL_PARSE if payload.get("mode") == "parse" else PROTOCOL_PROBE
        return _read_result(result_path, result_protocol, MAX_RESPONSE_BYTES)
    finally:
        if job is not None:
            try:
                job.close()
            except OSError:
                pass
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        shutil.rmtree(job_dir, ignore_errors=True)


def load_mineru_identity(
    *,
    interpreter: str,
    site_packages: str,
    model_dir: str,
    ocr_enabled: bool,
    manifest: object,
    manifest_error: str,
    work_root: Path,
) -> dict[str, Any]:
    """Probe the isolated interpreter and compare it with the trusted manifest."""
    executable = _valid_interpreter(interpreter)
    if executable is None:
        return _unavailable("MinerU interpreter is missing")
    if site_packages and _valid_dir(site_packages) is None:
        return _unavailable("MinerU site-packages is invalid")
    expected = _expected_from_manifest(manifest)
    if expected is None:
        return _unavailable(manifest_error or "MinerU engine manifest is invalid")
    if ocr_enabled:
        if not isinstance(model_dir, str) or not model_dir.strip() or not Path(model_dir).is_absolute():
            return _unavailable("MinerU model directory is not configured")
    request = {
        "protocol": PROTOCOL_REQUEST,
        "mode": "probe",
        "site_packages": site_packages,
        "model_dir": model_dir,
        "ocr_enabled": bool(ocr_enabled),
    }
    payload = _run_worker(
        executable,
        request,
        work_root=work_root,
        timeout_seconds=PROBE_TIMEOUT_SECONDS,
    )
    if payload is None:
        return _unavailable("MinerU identity probe failed")
    if not payload.get("ok"):
        return _unavailable("MinerU identity probe is unavailable")
    parsed = _actual_from_probe(payload)
    if parsed is None:
        return _unavailable("MinerU identity probe returned an invalid result")
    actual, models, model_error = parsed
    actual_sha = _actual_sha(actual)
    model_status = _model_status(
        ocr_enabled=bool(ocr_enabled),
        models=models,
        model_error=model_error,
        expected_models=expected["models"],
    )
    engine_matches = all(
        actual.get(key) == expected.get(key)
        for key in ("engine_version", "python_version", "dependencies", "config")
    )
    if not engine_matches:
        return {
            "status": "mismatch",
            "sha": f"mismatch:{actual_sha}",
            "model_status": model_status,
            "ocr_effective": False,
            "error": "The installed MinerU engine does not match the trusted manifest.",
            "actual": actual,
            "expected": expected,
        }
    if model_status in {"model_missing", "model_mismatch"}:
        error = (
            "MinerU model assets are missing; OCR is not available for this backend."
            if model_status == "model_missing"
            else "MinerU model assets do not match the trusted manifest; OCR is not available."
        )
        return {
            "status": model_status,
            "sha": actual_sha,
            "model_status": model_status,
            "ocr_effective": False,
            "error": error,
            "actual": actual,
            "expected": expected,
        }
    return {
        "status": "verified",
        "sha": actual_sha,
        "model_status": model_status,
        "ocr_effective": bool(ocr_enabled) and model_status == "verified",
        "error": "",
        "actual": actual,
        "expected": expected,
    }


def mineru_policy_fingerprint(options: dict[str, Any], identity: dict[str, Any]) -> str:
    """Identity of the MinerU PDF extraction policy, including actual models."""
    actual = identity.get("actual") if isinstance(identity.get("actual"), dict) else {}
    models = _normalize_models(actual.get("models")) or []
    dependencies = actual.get("dependencies") if isinstance(actual.get("dependencies"), dict) else {}
    config = actual.get("config") if isinstance(actual.get("config"), dict) else {}
    payload = {
        "policy": MINERU_POLICY_VERSION,
        "engine": ENGINE,
        "engine_version": str(actual.get("engine_version", "")),
        "python_version": str(actual.get("python_version", "")),
        "dependencies": dependencies,
        "config": config,
        "chunker": MINERU_CHUNKER_MODE,
        "page_boundaries": True,
        "pdf_max_pages": _clamp(options.get("pdf_max_pages", 400), 1, 20_000, 400),
        "ocr_enabled": bool(options.get("ocr_enabled", False)),
        "ocr_effective": bool(identity.get("ocr_effective", False)),
        "ocr_min_native_chars": _clamp(options.get("ocr_min_native_chars", 40), 0, 100_000, 40),
        "ocr_max_pages": _clamp(options.get("ocr_max_pages", 12), 0, 2_000, 12),
        "ocr_max_chars_per_page": _clamp(options.get("ocr_max_chars_per_page", 8000), 100, 100_000, 8_000),
        "ocr_max_render_pixels": _clamp(
            options.get("ocr_max_render_pixels", 40_000_000), 100_000, 80_000_000, 40_000_000
        ),
        "ocr_dpi": OCR_RENDER_DPI,
        "tier_native": "flash",
        "ocr_mode_native": "txt",
        "tier_ocr": "basic",
        "ocr_mode_ocr": "ocr",
        "image_analysis": False,
        "page_semantics": "one_based_page_idx_plus_1",
        "model_status": str(identity.get("model_status", "disabled")),
        "identity_status": str(identity.get("status", "unavailable")),
        "identity_sha": str(identity.get("sha", "unavailable")),
        "models": models,
    }
    return sha256_text(json.dumps(payload, sort_keys=True, ensure_ascii=False))[:16]


def _raise_for_worker_reason(reason: str) -> None:
    if reason == "ocr_failed":
        raise WorkbenchError(ErrorCode.KNOWLEDGE_OCR_FAILED, "MinerU OCR failed and produced no usable text.")
    if reason in {"parse_failed", "invalid_output", "response_too_large"}:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The PDF could not be parsed with MinerU.")
    raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The MinerU PDF backend is unavailable.")


def _validate_page(payload: object, *, processed: int, total: int) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    page_idx = payload.get("page_idx")
    if type(page_idx) is not int or not 0 <= page_idx < processed or page_idx >= total:
        return None
    if payload.get("page") != page_idx + 1:
        return None
    for key in ("native_chars", "ocr_chars"):
        if type(payload.get(key)) is not int or payload[key] < 0:
            return None
    for key in ("native_truncated", "ocr_truncated"):
        if type(payload.get(key)) is not bool:
            return None
    if not isinstance(payload.get("reason"), str) or len(payload["reason"]) > 500:
        return None
    for key in ("native_blocks", "ocr_blocks"):
        blocks = payload.get(key)
        if not isinstance(blocks, list) or len(blocks) > 5_000:
            return None
        for block in blocks:
            if not isinstance(block, dict):
                return None
            if block.get("kind") not in {"paragraph", "heading"}:
                return None
            text = block.get("text")
            if not isinstance(text, str) or not text or len(text) > 100_000:
                return None
            level = block.get("level")
            if level is not None and (type(level) is not int or not 1 <= level <= 6):
                return None
    return payload


def _validated_parse_payload(payload: dict[str, Any], actual: dict[str, Any]) -> tuple[int, int, list[dict[str, Any]]]:
    if payload.get("engine_version") != actual.get("engine_version"):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The MinerU worker identity changed.")
    total = payload.get("page_count")
    processed = payload.get("pages_processed")
    if type(total) is not int or not 1 <= total <= 1_000_000:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The MinerU worker returned invalid page metadata.")
    if type(processed) is not int or not 1 <= processed <= total:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The MinerU worker returned invalid page metadata.")
    pages = payload.get("pages")
    if not isinstance(pages, list) or len(pages) != processed:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The MinerU worker returned invalid page metadata.")
    checked = [_validate_page(page, processed=processed, total=total) for page in pages]
    if any(page is None for page in checked) or len({page["page_idx"] for page in checked}) != processed:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The MinerU worker returned invalid page metadata.")
    if {page["page_idx"] for page in checked} != set(range(processed)):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PARSE_FAILED, "The MinerU worker returned invalid page numbers.")
    return total, processed, sorted(checked, key=lambda item: item["page_idx"])


def _block_list(
    blocks: list[dict[str, Any]],
    *,
    method: str,
    page: int,
    engine: str,
    engine_version: str,
    dropped_toc: list[int],
    dropped_ocr_symbols: list[int],
) -> list[Block]:
    result: list[Block] = []
    for item in blocks:
        text = normalize_text(str(item.get("text", "")))
        if not text:
            continue
        if _looks_like_table_of_contents(text):
            dropped_toc[0] += 1
            continue
        if method == "ocr" and not _useful_ocr_line(text):
            dropped_ocr_symbols[0] += 1
            continue
        kind = str(item.get("kind", "paragraph"))
        level = int(item.get("level") or 0) if kind == "heading" else 0
        block = Block(kind=kind, text=text, level=level, page=page)
        block.meta["extraction"] = {
            "method": method,
            "page": page,
            "engine": engine,
            "engine_version": engine_version,
            "confidence": None,
            "tier": "flash" if method == "native" else "basic",
        }
        result.append(block)
    return result


def _parse_warnings(
    payload: dict[str, Any],
    *,
    identity: dict[str, Any],
    ocr_pages: int,
    dropped_toc: int,
    dropped_ocr_symbols: int,
    skipped: dict[str, int],
) -> list[str]:
    raw_warnings = payload.get("warnings")
    warnings = (
        [item[:500] for item in raw_warnings if isinstance(item, str)][:64]
        if isinstance(raw_warnings, list)
        else []
    )
    if identity.get("status") == "model_missing":
        warnings.append(
            "MinerU model assets are missing; only native PDF text was indexed and OCR was not attempted."
        )
    elif identity.get("status") == "model_mismatch":
        warnings.append(
            "MinerU model assets do not match the trusted manifest; only native PDF text was indexed."
        )
    if ocr_pages:
        warnings.append(
            f"{ocr_pages} page(s) were OCR'd by MinerU. OCR misreads formulas, subscripts, signs and numbers; "
            "verify any equation or parameter value against the original PDF."
        )
    if dropped_toc:
        warnings.append(f"{dropped_toc} table-of-contents line(s) were dropped as navigation, not evidence.")
    if dropped_ocr_symbols:
        warnings.append(
            f"{dropped_ocr_symbols} isolated OCR symbol line(s) were dropped; formulas are not reliably OCR'd."
        )
    complex_blocks = sum(
        int(skipped.get(key, 0) or 0)
        for key in ("image_blocks", "table_blocks", "chart_blocks", "equation_blocks", "code_blocks")
    )
    complex_inline = int(payload.get("complex_inline_spans", 0) or 0)
    if complex_blocks or complex_inline:
        warnings.append(
            f"{complex_blocks} complex block(s) and {complex_inline} inline formula/code span(s) were counted "
            "but not converted into trusted body text; images, tables, formulas and code are not indexed as prose."
        )
    if payload.get("ocr_error") in {"model_missing", "model_mismatch"}:
        warnings.append("The MinerU OCR model check failed at parse time; native text was preserved.")
    elif payload.get("ocr_attempted") and not payload.get("ocr_ok"):
        warnings.append("The MinerU OCR pass failed; native text was preserved.")
    return warnings


def parse_pdf_mineru(
    path: Path,
    *,
    options: dict[str, Any],
    identity: dict[str, Any],
    fallback_title: str = "",
    content_sha256: str = "",
    work_root: Path,
) -> ParsedDocument:
    """Parse one PDF through the fixed MinerU worker.

    Native ``flash``/``txt`` text is always kept. Only pages below the native
    threshold enter the single ``basic``/``ocr`` pass, with page/char/pixel
    limits and explicit partial results. No legacy OCR worker is involved.
    """
    interpreter = _valid_interpreter(str(options.get("pdf_python_executable", "") or ""))
    if interpreter is None:
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE,
            "No MinerU interpreter is configured; set plugins.knowledge.pdf_python_executable locally.",
        )
    status = str(identity.get("status", "unavailable"))
    if status not in {"verified", "model_missing", "model_mismatch"}:
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE,
            "The configured MinerU engine or model identity is not available; the PDF was not parsed.",
        )
    actual = identity.get("actual")
    if not isinstance(actual, dict) or not actual:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The MinerU identity is incomplete.")
    site_packages = str(options.get("mineru_site_packages", "") or "")
    if site_packages and _valid_dir(site_packages) is None:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The MinerU site-packages path is invalid.")
    model_dir = str(options.get("mineru_model_dir", "") or "")
    try:
        size = path.stat().st_size
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "The staged PDF could not be read.") from None
    if size <= 0 or size > MAX_INPUT_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The PDF exceeds the MinerU input limit.")
    digest = sha256_file(path)
    if content_sha256 and digest != content_sha256:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The staged PDF changed before parsing.")
    if not _SHA_RE.fullmatch(digest):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The staged PDF hash is invalid.")
    models = actual.get("models") if isinstance(actual.get("models"), list) else []
    request = {
        "protocol": PROTOCOL_REQUEST,
        "mode": "parse",
        "site_packages": site_packages,
        "model_dir": model_dir,
        "expected_identity": {
            "engine_version": actual.get("engine_version", ""),
            "python_version": actual.get("python_version", ""),
            "dependencies": actual.get("dependencies", {}),
            "config": actual.get("config", {}),
        },
        "expected_models": models,
        "page_count_limit": _clamp(options.get("pdf_max_pages", 400), 1, 20_000, 400),
        "ocr_enabled": bool(identity.get("ocr_effective", False)),
        "min_native_chars": _clamp(options.get("ocr_min_native_chars", 40), 0, 100_000, 40),
        "max_ocr_pages": _clamp(options.get("ocr_max_pages", 12), 0, 2_000, 12),
        "max_chars_per_page": _clamp(options.get("ocr_max_chars_per_page", 8000), 100, 100_000, 8_000),
        "max_pixels": _clamp(options.get("ocr_max_render_pixels", 40_000_000), 100_000, 80_000_000, 40_000_000),
    }
    timeout = _clamp(options.get("mineru_timeout_seconds", 600), 30, 1_800, 600)
    payload = _run_worker(
        interpreter,
        request,
        work_root=work_root,
        timeout_seconds=timeout,
        input_source=path,
        source_sha256=digest,
        source_bytes=size,
    )
    if payload is None:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, "The MinerU worker could not complete.")
    if not payload.get("ok"):
        _raise_for_worker_reason(str(payload.get("reason", "")))
    total, _processed, pages = _validated_parse_payload(payload, actual)

    dropped_toc = [0]
    dropped_ocr_symbols = [0]
    blocks: list[Block] = []
    page_meta: list[dict[str, Any]] = []
    for page in pages:
        number = int(page["page_idx"]) + 1
        native = _block_list(
            page["native_blocks"],
            method="native",
            page=number,
            engine="native",
            engine_version="",
            dropped_toc=dropped_toc,
            dropped_ocr_symbols=dropped_ocr_symbols,
        )
        ocr = _block_list(
            page["ocr_blocks"],
            method="ocr",
            page=number,
            engine=ENGINE,
            engine_version=ENGINE_VERSION,
            dropped_toc=dropped_toc,
            dropped_ocr_symbols=dropped_ocr_symbols,
        )
        blocks.extend(native)
        blocks.extend(ocr)
        if native and ocr:
            method = "native+ocr"
        elif ocr:
            method = "ocr"
        elif native:
            method = "native"
        else:
            method = "none"
        reason = str(page.get("reason", ""))
        if method == "none" and not reason:
            reason = "no natural-language text was extracted"
        page_meta.append(
            {
                "page": number,
                "method": method,
                "native_chars": int(page["native_chars"]),
                "ocr_chars": int(page["ocr_chars"]),
                "confidence": None,
                "engine": "native" if method in {"native", "none"} else ENGINE,
                "engine_version": "" if method in {"native", "none"} else ENGINE_VERSION,
                "image": "",
                "reason": reason,
                "truncated": bool(page["native_truncated"] or page["ocr_truncated"]),
                "indexed": method != "none",
            }
        )
    indexed_pages = sum(1 for page in page_meta if page["method"] != "none")
    ocr_pages = sum(1 for page in page_meta if page["method"] in {"ocr", "native+ocr"})
    ocr_error = str(payload.get("ocr_error", ""))
    if not blocks:
        model_status = ocr_error if ocr_error in {"model_missing", "model_mismatch"} else status
        if model_status == "model_missing":
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE,
                "This PDF has no readable native text and the local MinerU OCR models are missing.",
            )
        if model_status == "model_mismatch":
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_OCR_MODEL_MISMATCH,
                "This PDF has no readable native text and the local MinerU OCR models do not match.",
            )
        if bool(options.get("ocr_enabled", False)) and not bool(identity.get("ocr_effective", False)):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE,
                "This PDF has no readable native text and MinerU OCR is not available.",
            )
        if payload.get("ocr_attempted") and not payload.get("ocr_ok"):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_OCR_FAILED,
                "This PDF has no readable native text and MinerU OCR produced nothing usable.",
            )
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_PARSE_FAILED,
            "No natural-language text was extracted by MinerU; this PDF is not indexed as text.",
        )
    skipped = payload.get("skipped_blocks") if isinstance(payload.get("skipped_blocks"), dict) else {}
    warnings = _parse_warnings(
        payload,
        identity=identity,
        ocr_pages=ocr_pages,
        dropped_toc=dropped_toc[0],
        dropped_ocr_symbols=dropped_ocr_symbols[0],
        skipped={str(key): int(value) for key, value in skipped.items() if type(value) is int},
    )
    title = ""
    for block in blocks:
        if block.kind == "heading":
            if block.level == 1:
                title = block.text
                break
            if not title:
                title = block.text
    mineru_metadata = {
        "engine": ENGINE,
        "engine_version": str(actual.get("engine_version", "")),
        "python_version": str(actual.get("python_version", "")),
        "dependencies": actual.get("dependencies", {}),
        "config": actual.get("config", {}),
        "identity_status": status,
        "identity_sha": str(identity.get("sha", "")),
        "model_status": str(identity.get("model_status", "")),
        "models": models,
        "page_count": total,
        "pages_processed": len(pages),
        "page_range": str(payload.get("page_range", "")),
        "ocr_attempted": bool(payload.get("ocr_attempted", False)),
        "ocr_ok": bool(payload.get("ocr_ok", False)),
        "ocr_error": ocr_error,
        "tier_native": "flash",
        "ocr_mode_native": "txt",
        "tier_ocr": "basic",
        "ocr_mode_ocr": "ocr",
        "image_analysis": False,
        "skipped_blocks": skipped,
        "complex_inline_spans": int(payload.get("complex_inline_spans", 0) or 0),
    }
    return ParsedDocument(
        title=fallback_title or title or "untitled",
        blocks=blocks,
        warnings=warnings,
        parser_name=MINERU_PARSER_NAME,
        parser_version=MINERU_PARSER_VERSION,
        page_count=total,
        pages=page_meta,
        metadata={
            "pdf_backend": ENGINE,
            "engine_version": MINERU_PARSER_VERSION,
            "indexed_pages": str(indexed_pages),
            "ocr_pages": str(ocr_pages),
            "ocr_engine": ENGINE,
            "ocr_engine_version": MINERU_PARSER_VERSION,
            "ocr_models": json.dumps(models, ensure_ascii=False, sort_keys=True),
            "mineru": json.dumps(mineru_metadata, ensure_ascii=False, sort_keys=True),
        },
    )
