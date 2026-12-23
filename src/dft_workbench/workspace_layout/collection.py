"""Verify and collect Slurm archives and Sumo deliverables."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..core.config import Config, require_supported_platform
from ..core.errors import ErrorCode, WorkbenchError
from ..core.security import canonical_path, is_within, safe_relative_path, sha256_file
from ..core.workspace import WorkspaceRegistry, validate_workspace_id, workspace_registry_lock
from .configuration import _LAYOUTS_SCHEMA, get_user_workspace_paths
from .paths import (
    _ensure_directory,
    _path_chain_within,
    _paths_overlap,
    _reject_link_chain,
    _reject_registered_workspace_overlap,
    _require_directory,
    _same_path,
    _validate_output_path,
)
from .publication import (
    _preflight_existing_file,
    _publish_bytes_no_replace,
    _publish_copy_no_replace,
    _read_verified_file,
)

_TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_COLLECTION_FILES = 128
_MAX_COLLECTION_MANIFEST_BYTES = 1024 * 1024


def collect_slurm_run(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    run_id: str,
    compute_service: Any | None = None,
) -> dict[str, Any]:
    """Archive a locally verified Slurm plan and its published result files."""
    require_supported_platform()
    validate_workspace_id(workspace_id)
    _validate_task_name(task_name)
    _validate_run_id(run_id)
    paths = get_user_workspace_paths(config, workspace_id)

    if compute_service is None:
        from ..compute_admin.service import ComputeService

        compute_service = ComputeService(config)
    summary = compute_service.verify_published_result(run_id)
    if not isinstance(summary, dict) or summary.get("run_id") != run_id:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result did not verify for this run.")

    from ..compute_admin.plans import load_plan

    artifact = load_plan(config.security.output_root, run_id)
    if summary.get("plan_sha256") != artifact.plan_sha256 or summary.get("schema_version") != artifact.plan.schema_version:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified plan summary is inconsistent.")

    output_root = canonical_path(config.security.output_root)
    plan_dir = _checked_summary_directory(output_root, summary.get("plan_dir"))
    result_dir = _checked_summary_directory(output_root, summary.get("result_dir"))
    if not _same_path(plan_dir, artifact.plan_path.parent):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified plan directory is inconsistent.")
    from ..compute_admin.paths import COMPUTE_DIR, RESULTS_DIR

    expected_result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / run_id
    if not _same_path(result_dir, expected_result_dir):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified result directory is inconsistent.")

    manifest_path = _checked_summary_file(output_root, summary.get("manifest_path"))
    if not _same_path(manifest_path, result_dir / "manifest.json"):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified result manifest path is inconsistent.")
    result_manifest = _read_json_file(manifest_path, config.security.max_file_size_bytes)
    from ..compute_admin.service import ResultManifest

    try:
        normalized_manifest = ResultManifest.model_validate(result_manifest)
    except ValidationError:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result manifest is invalid.") from None
    result_manifest["schema_version"] = normalized_manifest.schema_version
    result_files = _validated_compute_files(summary, result_manifest, run_id)

    sources: list[dict[str, Any]] = []
    plan_json = _checked_source_file(plan_dir / "plan.json")
    run_script = _checked_source_file(plan_dir / "run.sh")
    _verify_source_hash(plan_json, artifact.plan_sha256, None, ErrorCode.COMPUTE_RESULT_INVALID)
    _verify_source_hash(run_script, artifact.script_sha256, None, ErrorCode.COMPUTE_RESULT_INVALID)
    sources.extend(
        [
            _collection_source(output_root, plan_json, "plan/plan.json", artifact.plan_sha256),
            _collection_source(output_root, run_script, "plan/run.sh", artifact.script_sha256),
        ]
    )

    manifest_size = manifest_path.stat().st_size
    manifest_hash = sha256_file(manifest_path)
    sources.append(_collection_source(output_root, manifest_path, "result/manifest.json", manifest_hash, manifest_size))
    for item in result_files:
        source = _checked_source_file(result_dir.joinpath(*safe_relative_path(item["name"]).parts))
        sources.append(
            _collection_source(
                output_root,
                source,
                f"result/{item['name']}",
                item["sha256"],
                item["size_bytes"],
            )
        )

    target_root = Path(paths["runs_path"]) / task_name / run_id
    return _collect_file_set(
        config=config,
        protected_roots=(Path(paths["runs_path"]), Path(paths["deliverables_path"]), target_root),
        target_root=target_root,
        workspace_id=workspace_id,
        task_name=task_name,
        source_key="source_run_id",
        source_value=run_id,
        collected_at_key="archived_at",
        sources=sources,
    )


def collect_sumo_deliverable(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    manifest_path: str,
    runtime: Any | None = None,
) -> dict[str, Any]:
    """Collect Sumo outputs only after public manifest validation succeeds."""
    require_supported_platform()
    validate_workspace_id(workspace_id)
    _validate_task_name(task_name)
    paths = get_user_workspace_paths(config, workspace_id)
    relative_manifest = safe_relative_path(manifest_path).as_posix()
    output_root = canonical_path(config.security.output_root)
    source_manifest = _checked_root_file(output_root, relative_manifest, config.security.max_file_size_bytes)
    manifest_digest = sha256_file(source_manifest)

    validator = runtime
    if validator is None:
        from ..core.runtime import Runtime

        validator = Runtime(config)
    if hasattr(validator, "call"):
        validation = validator.call("sumo.validate", {"manifest_path": relative_manifest})
    elif callable(validator):
        validation = validator(relative_manifest)
    else:
        raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo validation is unavailable.")
    validation_data = _validation_data(validation)
    if validation_data.get("verified") is not True:
        raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo output did not pass validation.")

    # Validate the manifest and every output again locally. This binds the copy
    # to the checked bytes even when a test or trusted caller injects a validator.
    if sha256_file(source_manifest) != manifest_digest:
        raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo manifest changed during validation.")
    manifest = _read_json_file(source_manifest, config.security.max_file_size_bytes)
    output_files = manifest.get("output_files") if isinstance(manifest, dict) else None
    if not isinstance(output_files, list) or not 1 <= len(output_files) <= _MAX_COLLECTION_FILES:
        raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo manifest output list is invalid.")
    if manifest.get("validation_path") not in [item.get("relative_path") for item in output_files if isinstance(item, dict)]:
        raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo manifest has no declared validation output.")

    seen_sources: set[str] = set()
    sources: list[dict[str, Any]] = []
    for item in output_files:
        if not isinstance(item, dict):
            raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo manifest output entry is invalid.")
        source_relative = item.get("relative_path")
        size_bytes = item.get("size_bytes")
        digest = item.get("sha256")
        if (
            not isinstance(source_relative, str)
            or type(size_bytes) is not int
            or size_bytes <= 0
            or not isinstance(digest, str)
            or _SHA256_RE.fullmatch(digest) is None
        ):
            raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo manifest output entry is malformed.")
        source_relative = safe_relative_path(source_relative).as_posix()
        if source_relative in seen_sources:
            raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo manifest repeats an output path.")
        seen_sources.add(source_relative)
        source = _checked_root_file(output_root, source_relative, config.security.max_file_size_bytes)
        if not is_within(source_manifest.parent, source):
            raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo output is outside its run directory.")
        destination_relative = Path(os.path.relpath(source, source_manifest.parent)).as_posix()
        destination_path = safe_relative_path(destination_relative)
        if destination_path.as_posix().casefold() == "collection_manifest.json":
            raise WorkbenchError(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo output uses a reserved collection filename.")
        _verify_source_hash(source, digest, size_bytes, ErrorCode.PLOT_VERIFICATION_FAILED)
        sources.append(_collection_source(output_root, source, destination_relative, digest, size_bytes))

    target_root = Path(paths["deliverables_path"]) / task_name
    return _collect_file_set(
        config=config,
        protected_roots=(Path(paths["runs_path"]), Path(paths["deliverables_path"]), target_root),
        target_root=target_root,
        workspace_id=workspace_id,
        task_name=task_name,
        source_key="source_manifest_path",
        source_value=relative_manifest,
        collected_at_key="collected_at",
        source_manifest_sha256=manifest_digest,
        sources=sources,
    )


def _validate_task_name(task_name: str) -> str:
    if not isinstance(task_name, str) or _TASK_NAME_RE.fullmatch(task_name) is None or task_name.endswith("."):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Task name must be a safe single path component.")
    safe_relative_path(task_name)
    return task_name


def _validate_run_id(run_id: str) -> str:
    from ..compute_admin.plans import RUN_ID_PATTERN

    if not isinstance(run_id, str) or re.fullmatch(RUN_ID_PATTERN, run_id) is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "run_id is invalid.")
    safe_relative_path(run_id)
    return run_id


def _checked_summary_directory(root: Path, value: Any) -> Path:
    path = _checked_summary_path(root, value)
    _require_directory(path)
    return path


def _checked_summary_file(root: Path, value: Any) -> Path:
    path = _checked_summary_path(root, value)
    if not path.is_file():
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A verified result file is unavailable.")
    return path


def _checked_summary_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified result path is malformed.")
    raw_path = Path(value)
    if not raw_path.is_absolute():
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified result path is malformed.")
    _reject_link_chain(raw_path)
    path = canonical_path(raw_path)
    if not is_within(root, path):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "The verified result path is outside output_root.")
    return path


def _checked_source_file(path: Path) -> Path:
    _reject_link_chain(path)
    if not path.is_file():
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A verified source file is unavailable.")
    return canonical_path(path)


def _validated_compute_files(summary: dict[str, Any], manifest: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
    if manifest.get("run_id") != run_id or manifest.get("schema_version") != summary.get("schema_version"):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result manifest is inconsistent.")
    summary_files = summary.get("files")
    manifest_files = manifest.get("files")
    if not isinstance(summary_files, list) or not isinstance(manifest_files, list) or len(summary_files) != len(manifest_files):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result file list is inconsistent.")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for summary_item, manifest_item in zip(summary_files, manifest_files, strict=True):
        if not isinstance(summary_item, dict) or not isinstance(manifest_item, dict):
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result file list is malformed.")
        name = summary_item.get("name")
        digest = summary_item.get("sha256")
        size_bytes = summary_item.get("size_bytes")
        if (
            not isinstance(name, str)
            or type(size_bytes) is not int
            or size_bytes < 0
            or not isinstance(digest, str)
            or _SHA256_RE.fullmatch(digest) is None
            or manifest_item != {"name": name, "sha256": digest, "size_bytes": size_bytes}
        ):
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result file record is invalid.")
        relative = safe_relative_path(name).as_posix()
        if relative in seen or relative.casefold() == "manifest.json":
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result repeats a reserved file path.")
        seen.add(relative)
        result.append({"name": relative, "sha256": digest, "size_bytes": size_bytes})
    return result


def _read_json_file(path: Path, max_bytes: int) -> dict[str, Any]:
    try:
        if path.stat().st_size > max_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "A manifest exceeds the configured file size limit.")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except WorkbenchError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A verified manifest is unreadable.") from None
    if not isinstance(payload, dict):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A verified manifest is malformed.")
    return payload


def _verify_source_hash(path: Path, digest: str, size_bytes: int | None, error_code: ErrorCode) -> None:
    try:
        stat = path.stat()
        actual_hash = sha256_file(path)
    except OSError:
        raise WorkbenchError(error_code, "A verified source file is unreadable.") from None
    if (size_bytes is not None and stat.st_size != size_bytes) or actual_hash != digest:
        raise WorkbenchError(error_code, "A verified source file changed after validation.")


def _collection_source(
    root: Path,
    source: Path,
    destination_relative: str,
    digest: str,
    size_bytes: int | None = None,
) -> dict[str, Any]:
    relative = Path(os.path.relpath(source, root)).as_posix()
    relative = safe_relative_path(relative).as_posix()
    destination = safe_relative_path(destination_relative).as_posix()
    if destination.casefold() == "collection_manifest.json":
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A source file uses a reserved collection filename.")
    _verify_source_hash(source, digest, size_bytes, ErrorCode.COMPUTE_RESULT_INVALID)
    stat = source.stat()
    return {
        "source_relative_path": relative,
        "relative_path": destination,
        "size_bytes": stat.st_size,
        "sha256": digest,
        "source_path": source,
    }


def _collect_file_set(
    *,
    config: Config,
    protected_roots: tuple[Path, ...],
    target_root: Path,
    workspace_id: str,
    task_name: str,
    source_key: str,
    source_value: str,
    collected_at_key: str,
    sources: list[dict[str, Any]],
    source_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    output_root = canonical_path(config.security.output_root)
    with workspace_registry_lock(config.home):
        target_branch = next(
            (root for root in protected_roots if _paths_overlap(root, target_root) and is_within(root, target_root)),
            None,
        )
        if target_branch is None:
            raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection target is outside its workspace directory.")
        protected_paths = list(protected_roots) + _path_chain_within(target_root, target_branch)
        registry = WorkspaceRegistry(config)
        _reject_registered_workspace_overlap(
            protected_paths,
            (Path(item.root or "") for item in registry.list(include_roots=True)),
        )
        _validate_output_path(target_root, output_root)
        _ensure_directory(target_root, allowed_root=output_root)
        collection_path = target_root / "collection_manifest.json"
        base_record: dict[str, Any] = {
            "schema_version": _LAYOUTS_SCHEMA,
            "workspace_id": workspace_id,
            "task_name": task_name,
            source_key: source_value,
            "files": [
                {key: item[key] for key in ("source_relative_path", "relative_path", "size_bytes", "sha256")}
                for item in sources
            ],
        }
        if source_manifest_sha256 is not None:
            base_record["source_manifest_sha256"] = source_manifest_sha256

        existing_manifest = _read_existing_collection_manifest(collection_path, output_root)
        if existing_manifest is not None:
            existing, existing_bytes, existing_size, existing_digest = existing_manifest
            comparable = {key: value for key, value in existing.items() if key != collected_at_key}
            if comparable != base_record or not isinstance(existing.get(collected_at_key), str):
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A different collection manifest already exists.")
            collection_record = existing
        else:
            existing_size = None
            existing_digest = None
            collection_record = {
                **base_record,
                collected_at_key: datetime.now(UTC).isoformat(timespec="seconds"),
            }

        destinations: list[tuple[Path, dict[str, Any]]] = []
        for item in sources:
            destination_relative = safe_relative_path(item["relative_path"])
            destination = target_root.joinpath(*destination_relative.parts)
            _validate_output_path(destination, output_root)
            if not is_within(target_root, canonical_path(destination)):
                raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection destination escapes its task directory.")
            _preflight_existing_file(
                destination,
                item["size_bytes"],
                item["sha256"],
                allowed_root=output_root,
            )
            destinations.append((destination, item))
        if existing_manifest is not None:
            _preflight_existing_file(
                collection_path,
                existing_size,
                existing_digest,
                allowed_root=output_root,
            )

        for destination, item in destinations:
            _validate_output_path(destination.parent, output_root)
            _ensure_directory(destination.parent, allowed_root=output_root)
            _publish_copy_no_replace(
                item["source_path"],
                destination,
                expected_size=item["size_bytes"],
                expected_sha256=item["sha256"],
                allowed_root=output_root,
            )

        if existing_manifest is None:
            encoded = (json.dumps(collection_record, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
            _publish_bytes_no_replace(collection_path, encoded, allowed_root=output_root)
        else:
            _publish_bytes_no_replace(collection_path, existing_bytes, allowed_root=output_root)
    return {
        "workspace_id": workspace_id,
        "task_name": task_name,
        "collection_path": str(target_root),
        "collection_manifest_path": str(collection_path),
        "files": collection_record["files"],
        "collected_at": collection_record[collected_at_key],
    }


def _read_existing_collection_manifest(
    path: Path, allowed_root: Path
) -> tuple[dict[str, Any], bytes, int, str] | None:
    _validate_output_path(path, allowed_root)
    if not path.exists():
        return None
    try:
        content, size, digest = _read_verified_file(
            path,
            allowed_root=allowed_root,
            max_bytes=_MAX_COLLECTION_MANIFEST_BYTES,
            include_bytes=True,
        )
        data = json.loads(content.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An unreadable collection manifest already exists.") from None
    if not isinstance(data, dict):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An invalid collection manifest already exists.")
    return data, content, size, digest


def _checked_root_file(root: Path, relative: str, max_file_size_bytes: int) -> Path:
    relative_path = safe_relative_path(relative)
    candidate = root.joinpath(*relative_path.parts)
    _reject_link_chain(candidate)
    resolved = canonical_path(candidate)
    if not is_within(root, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A manifest path escapes output_root.")
    if not resolved.exists() or not resolved.is_file():
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "A required manifest file is unavailable.")
    if resolved.stat().st_size > max_file_size_bytes:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "A manifest file exceeds the configured size limit.")
    return resolved


def _validation_data(validation: Any) -> dict[str, Any]:
    status = getattr(validation, "status", None)
    if hasattr(status, "value"):
        status = status.value
    if status in {"invalid", "error"}:
        return {}
    data = getattr(validation, "data", None)
    if data is None and isinstance(validation, dict):
        data = validation.get("data", validation)
        status = validation.get("status")
        if status in {"invalid", "error"}:
            return {}
    return data if isinstance(data, dict) else {}
