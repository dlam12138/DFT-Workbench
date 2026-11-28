"""Trusted local management for isolated user workspace directories."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomli_w
from pydantic import ValidationError

from .core.config import Config, require_windows_platform
from .core.errors import ErrorCode, WorkbenchError
from .core.security import canonical_path, is_within, safe_relative_path, sha256_file
from .core.workspace import WorkspaceRegistry, validate_workspace_id, workspace_registry_lock

_LAYOUTS_FILENAME = "workspace_layouts.toml"
_LAYOUTS_SCHEMA = "1.0"
_TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_COLLECTION_FILES = 128
_COPY_CHUNK_SIZE = 1024 * 1024
_MAX_COLLECTION_MANIFEST_BYTES = 1024 * 1024

_FILE_LIST_DIRECTORY = 0x00000001
_DELETE = 0x00010000
_FILE_READ_ATTRIBUTES = 0x00000080
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_EXISTING = 3
_FILE_DISPOSITION_INFO_CLASS = 4
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _ByHandleFileInformation(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", _FileTime),
        ("ftLastAccessTime", _FileTime),
        ("ftLastWriteTime", _FileTime),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


class _FileDispositionInfo(ctypes.Structure):
    _fields_ = [("DeleteFile", ctypes.c_ubyte)]


def _windows_file_api() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ByHandleFileInformation),
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _temporary_file_windows_identity(file_descriptor: int) -> tuple[int, int, int]:
    import msvcrt

    handle = wintypes.HANDLE(msvcrt.get_osfhandle(file_descriptor))
    information = _ByHandleFileInformation()
    if not _windows_file_api().GetFileInformationByHandle(handle, ctypes.byref(information)):
        raise OSError(ctypes.get_last_error(), "Could not inspect a temporary collection file.")
    return (
        information.dwVolumeSerialNumber,
        information.nFileIndexHigh,
        information.nFileIndexLow,
    )


def init_user_workspace(
    config: Config,
    *,
    workspace_id: str,
    name: str | None = None,
    inbox_root: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Create and register an inbox plus its output-root-backed directories."""
    require_windows_platform()
    validate_workspace_id(workspace_id)
    if name is not None and not isinstance(name, str):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace name must be 1-128 characters.")
    clean_name = name.strip() if isinstance(name, str) else workspace_id
    if not clean_name or len(clean_name) > 128:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace name must be 1-128 characters.")

    paths, default_checkout = _proposed_paths(config, workspace_id, inbox_root, repo_root)
    _validate_layout_paths(config, paths, default_checkout=default_checkout, repo_root=repo_root)

    with workspace_registry_lock(config.home):
        # Recheck after acquiring the registry lock so a concurrent process cannot
        # redirect a path between validation and directory creation.
        paths, default_checkout = _proposed_paths(config, workspace_id, inbox_root, repo_root)
        _validate_layout_paths(config, paths, default_checkout=default_checkout, repo_root=repo_root)
        layouts = _read_layouts(config)
        existing = layouts.get(workspace_id)
        if existing is not None and not _record_matches_paths(existing, paths):
            raise WorkbenchError(ErrorCode.WORKSPACE_EXISTS, "Workspace ID already maps to different directories.")
        _reject_layout_path_collisions(layouts, workspace_id, paths)

        registry = WorkspaceRegistry(config)
        registered = {item.workspace_id: item.root for item in registry.list(include_roots=True)}
        inbox_path = paths["inbox"]
        for existing_id, existing_root in registered.items():
            if existing_id == workspace_id and not _same_path(Path(existing_root or ""), inbox_path):
                raise WorkbenchError(ErrorCode.WORKSPACE_EXISTS, "Workspace ID is already registered elsewhere.")
            if existing_id != workspace_id and _paths_overlap(Path(existing_root or ""), inbox_path):
                raise WorkbenchError(ErrorCode.WORKSPACE_EXISTS, "This inbox is already registered.")

        _reject_registered_workspace_overlap(
            (paths["runs"], paths["deliverables"]),
            (Path(root) for root in registered.values()),
        )

        for directory in (paths["inbox"], paths["runs"], paths["deliverables"]):
            _ensure_directory(directory, allowed_root=paths["output_root"] if directory != paths["inbox"] else None)

        # The registry is published before the layout record. If the process is
        # interrupted between writes, a retry can safely finish the mapping.
        if workspace_id not in registered:
            info = registry.add(name=clean_name, path=paths["inbox"], workspace_id=workspace_id)
            clean_name = info.name
        elif existing is not None:
            clean_name = existing["name"]
        else:
            clean_name = registry.get(workspace_id).name

        created_at = existing.get("created_at") if existing is not None else datetime.now(UTC).isoformat(timespec="seconds")
        layouts[workspace_id] = {
            "workspace_id": workspace_id,
            "name": clean_name,
            "inbox_path": str(paths["inbox"]),
            "runs_path": str(paths["runs"]),
            "deliverables_path": str(paths["deliverables"]),
            "created_at": created_at,
        }
        _write_layouts(config, layouts)

    return get_user_workspace_paths(config, workspace_id)


def get_user_workspace_paths(config: Config, workspace_id: str) -> dict[str, Any]:
    """Read and cross-check a persisted three-directory workspace mapping."""
    require_windows_platform()
    validate_workspace_id(workspace_id)
    record = _read_layouts(config).get(workspace_id)
    if record is None:
        raise WorkbenchError(ErrorCode.WORKSPACE_NOT_FOUND, "User workspace layout was not found.")
    if record.get("workspace_id") != workspace_id:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace layout ID does not match its record.")

    try:
        inbox = _stored_absolute_path(record.get("inbox_path"))
        runs = _stored_absolute_path(record.get("runs_path"))
        deliverables = _stored_absolute_path(record.get("deliverables_path"))
    except (TypeError, ValueError):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace layout paths are malformed.") from None

    expected_runs = canonical_path(config.security.output_root / "user-workspace" / workspace_id / "runs")
    expected_deliverables = canonical_path(
        config.security.output_root / "user-workspace" / workspace_id / "deliverables"
    )
    if not _same_path(runs, expected_runs) or not _same_path(deliverables, expected_deliverables):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Derived workspace paths do not match output_root.")
    _validate_layout_paths(
        config,
        {"inbox": inbox, "runs": runs, "deliverables": deliverables, "output_root": config.security.output_root},
        default_checkout=False,
    )
    try:
        registry = WorkspaceRegistry(config)
        registered = registry.get(workspace_id)
    except WorkbenchError:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace inbox is not registered.") from None
    if not _same_path(registered.root, inbox):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Registered workspace root disagrees with its layout.")
    _reject_registered_workspace_overlap(
        (runs, deliverables),
        (Path(item.root or "") for item in registry.list(include_roots=True)),
    )
    for directory in (inbox, runs, deliverables):
        _require_directory(directory, allowed_root=config.security.output_root if directory != inbox else None)

    relative_runs = Path(os.path.relpath(runs, config.security.output_root)).as_posix()
    relative_deliverables = Path(os.path.relpath(deliverables, config.security.output_root)).as_posix()
    return {
        "schema_version": _LAYOUTS_SCHEMA,
        "workspace_id": workspace_id,
        "name": record["name"],
        "inbox_path": str(inbox),
        "runs_path": str(runs),
        "deliverables_path": str(deliverables),
        "runs_relative": relative_runs,
        "deliverables_relative": relative_deliverables,
        "created_at": record["created_at"],
    }


def collect_slurm_run(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    run_id: str,
    compute_service: Any | None = None,
) -> dict[str, Any]:
    """Archive a locally verified Slurm plan and its published result files."""
    require_windows_platform()
    validate_workspace_id(workspace_id)
    _validate_task_name(task_name)
    _validate_run_id(run_id)
    paths = get_user_workspace_paths(config, workspace_id)

    if compute_service is None:
        from .compute_admin.service import ComputeService

        compute_service = ComputeService(config)
    summary = compute_service.verify_published_result(run_id)
    if not isinstance(summary, dict) or summary.get("run_id") != run_id:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The published result did not verify for this run.")

    from .compute_admin.plans import load_plan

    artifact = load_plan(config.security.output_root, run_id)
    if summary.get("plan_sha256") != artifact.plan_sha256 or summary.get("schema_version") != artifact.plan.schema_version:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified plan summary is inconsistent.")

    output_root = canonical_path(config.security.output_root)
    plan_dir = _checked_summary_directory(output_root, summary.get("plan_dir"))
    result_dir = _checked_summary_directory(output_root, summary.get("result_dir"))
    if not _same_path(plan_dir, artifact.plan_path.parent):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified plan directory is inconsistent.")
    from .compute_admin.paths import COMPUTE_DIR, RESULTS_DIR

    expected_result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / run_id
    if not _same_path(result_dir, expected_result_dir):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified result directory is inconsistent.")

    manifest_path = _checked_summary_file(output_root, summary.get("manifest_path"))
    if not _same_path(manifest_path, result_dir / "manifest.json"):
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The verified result manifest path is inconsistent.")
    result_manifest = _read_json_file(manifest_path, config.security.max_file_size_bytes)
    from .compute_admin.service import ResultManifest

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
    require_windows_platform()
    validate_workspace_id(workspace_id)
    _validate_task_name(task_name)
    paths = get_user_workspace_paths(config, workspace_id)
    relative_manifest = safe_relative_path(manifest_path).as_posix()
    output_root = canonical_path(config.security.output_root)
    source_manifest = _checked_root_file(output_root, relative_manifest, config.security.max_file_size_bytes)
    manifest_digest = sha256_file(source_manifest)

    validator = runtime
    if validator is None:
        from .core.runtime import Runtime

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


def _proposed_paths(
    config: Config,
    workspace_id: str,
    inbox_root: Path | None,
    repo_root: Path | None,
) -> tuple[dict[str, Path], bool]:
    output_root = canonical_path(config.security.output_root)
    if inbox_root is None:
        root = _repo_root(repo_root)
        inbox = root / "user-workspace" / workspace_id / "inbox"
        default_checkout = True
    else:
        root = _absolute_path(inbox_root)
        inbox = root / workspace_id / "inbox"
        default_checkout = False
    return (
        {
            "inbox": canonical_path(inbox),
            "runs": canonical_path(output_root / "user-workspace" / workspace_id / "runs"),
            "deliverables": canonical_path(output_root / "user-workspace" / workspace_id / "deliverables"),
            "output_root": output_root,
            "inbox_root": canonical_path(root),
        },
        default_checkout,
    )


def _repo_root(repo_root: Path | None) -> Path:
    root = Path(__file__).resolve().parents[2] if repo_root is None else _absolute_path(repo_root)
    _reject_link_chain(root)
    if not root.exists() or not root.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A source checkout root is required for the default inbox.")
    return canonical_path(root)


def _absolute_path(value: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace roots must be absolute paths without traversal.")
    _reject_link_chain(path)
    return canonical_path(path)


def _configured_output_root(config: Config) -> Path:
    security = config.raw.get("security", {})
    raw = security.get("output_root", "") if isinstance(security, dict) else ""
    if not isinstance(raw, str) or not raw.strip():
        return canonical_path(config.security.output_root)
    raw_path = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
    if not raw_path.is_absolute():
        raw_path = config.home / raw_path
    _reject_link_chain(raw_path)
    return canonical_path(raw_path)


def _validate_layout_paths(
    config: Config,
    paths: dict[str, Path],
    *,
    default_checkout: bool,
    repo_root: Path | None = None,
) -> None:
    output_root = paths["output_root"]
    inbox = paths["inbox"]
    _reject_link_chain(_configured_output_root(config))
    for key in ("inbox", "runs", "deliverables", "output_root"):
        _reject_link_chain(paths[key])
    if _paths_overlap(output_root, inbox):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Inbox and output_root must be physically separate.")
    if config.security.allowed_roots and not any(is_within(root, inbox) for root in config.security.allowed_roots):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Inbox is outside configured allowed_roots.")
    if default_checkout:
        root = _repo_root(repo_root)
        ignore_file = root / ".gitignore"
        _reject_link_chain(ignore_file)
        try:
            ignore_lines = ignore_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The source checkout must ignore user-workspace/.") from None
        if not any(line.strip() in {"user-workspace/", "/user-workspace/"} for line in ignore_lines):
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The source checkout must ignore user-workspace/.")


def _read_layouts(config: Config) -> dict[str, dict[str, Any]]:
    path = config.home / _LAYOUTS_FILENAME
    _reject_link_chain(path)
    if not path.exists():
        return {}
    if not path.is_file():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace layout metadata is not a file.")
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace layout metadata is unreadable.") from None
    if payload.get("schema_version") != _LAYOUTS_SCHEMA or not isinstance(payload.get("workspaces"), dict):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace layout metadata is malformed.")
    records = payload["workspaces"]
    for key, record in records.items():
        if (
            not isinstance(key, str)
            or not isinstance(record, dict)
            or record.get("workspace_id") != key
            or not isinstance(record.get("name"), str)
            or not record["name"]
            or not isinstance(record.get("created_at"), str)
            or not record["created_at"]
            or any(not isinstance(record.get(field), str) for field in ("inbox_path", "runs_path", "deliverables_path"))
        ):
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace layout record is malformed.")
        validate_workspace_id(key)
    return records


def _write_layouts(config: Config, layouts: dict[str, dict[str, Any]]) -> None:
    config.ensure_home()
    path = config.home / _LAYOUTS_FILENAME
    _reject_link_chain(path)
    payload = {
        "schema_version": _LAYOUTS_SCHEMA,
        "workspaces": {key: layouts[key] for key in sorted(layouts)},
    }
    temporary: Path | None = None
    temporary_windows_identity: tuple[int, int, int] | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=".workspace-layouts-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            temporary_windows_identity = _temporary_file_windows_identity(handle.fileno())
            handle.write(tomli_w.dumps(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save workspace layout metadata.") from None
    finally:
        if temporary is not None:
            _remove_owned_temp_file(temporary, temporary_windows_identity)


def _record_matches_paths(record: dict[str, Any], paths: dict[str, Path]) -> bool:
    try:
        return all(
            _same_path(_stored_absolute_path(record[field]), paths[key])
            for field, key in (
                ("inbox_path", "inbox"),
                ("runs_path", "runs"),
                ("deliverables_path", "deliverables"),
            )
        )
    except (TypeError, ValueError):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace layout paths are malformed.") from None


def _reject_layout_path_collisions(
    layouts: dict[str, dict[str, Any]], workspace_id: str, paths: dict[str, Path]
) -> None:
    proposed = [paths[key] for key in ("inbox", "runs", "deliverables")]
    for other_id, record in layouts.items():
        if other_id == workspace_id:
            continue
        existing = [_stored_absolute_path(record[key]) for key in ("inbox_path", "runs_path", "deliverables_path")]
        if any(_paths_overlap(left, right) for left in proposed for right in existing):
            raise WorkbenchError(ErrorCode.WORKSPACE_EXISTS, "A workspace directory is already assigned to another ID.")


def _stored_absolute_path(value: Any) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError
    path = Path(value)
    if not path.is_absolute():
        raise ValueError
    _reject_link_chain(path)
    return canonical_path(path)


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(canonical_path(left))) == os.path.normcase(str(canonical_path(right)))


def _paths_overlap(left: Path, right: Path) -> bool:
    return is_within(left, right) or is_within(right, left)


def _reject_registered_workspace_overlap(
    candidate_paths: tuple[Path, ...] | list[Path], registered_roots: Any
) -> None:
    for registered_root in registered_roots:
        root = Path(registered_root)
        if any(_paths_overlap(root, candidate) for candidate in candidate_paths):
            raise WorkbenchError(
                ErrorCode.WORKSPACE_INVALID,
                "Derived workspace paths must not overlap a registered source workspace.",
            )


def _path_chain_within(path: Path, root: Path) -> list[Path]:
    canonical_root = canonical_path(root)
    current = canonical_path(path)
    if not is_within(canonical_root, current):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection path is outside output_root.")
    chain = [current]
    while not _same_path(current, canonical_root):
        parent = current.parent
        if _same_path(parent, current):
            raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection path is outside output_root.")
        current = parent
        chain.append(current)
    return chain


def _validate_output_path(path: Path, allowed_root: Path) -> Path:
    _reject_link_chain(allowed_root)
    _reject_link_chain(path)
    root = canonical_path(allowed_root)
    resolved = canonical_path(path)
    if not is_within(root, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection path is outside output_root.")
    return resolved


def _reject_link_chain(path: Path) -> None:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = candidate.absolute()
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        if part in {"", "."}:
            continue
        current = current / part
        try:
            if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Workspace paths must not use links or junctions.")
        except OSError:
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Workspace paths must not use links or junctions.") from None


def _ensure_directory(path: Path, *, allowed_root: Path | None = None) -> None:
    candidate = Path(path)
    canonical_root = canonical_path(allowed_root) if allowed_root is not None else None
    if allowed_root is not None:
        _validate_output_path(candidate, allowed_root)
    else:
        _reject_link_chain(candidate)
    missing: list[Path] = []
    current = candidate
    while not current.exists():
        if current.parent == current:
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace directory path is unavailable.")
        missing.append(current)
        current = current.parent
        if canonical_root is not None and is_within(canonical_root, current):
            _validate_output_path(current, allowed_root)
        else:
            _reject_link_chain(current)
    if canonical_root is not None and is_within(canonical_root, current):
        _validate_output_path(current, allowed_root)
    else:
        _reject_link_chain(current)
    if not current.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace directory path is not a directory.")
    for directory in reversed(missing):
        parent = directory.parent
        if canonical_root is not None and is_within(canonical_root, directory):
            if _same_path(directory, canonical_root):
                _reject_link_chain(parent)
            else:
                _validate_output_path(parent, allowed_root)
            _validate_output_path(directory, allowed_root)
        else:
            _reject_link_chain(parent)
            _reject_link_chain(directory)
        try:
            directory.mkdir()
        except FileExistsError:
            pass
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create a workspace directory.") from None
        if canonical_root is not None and is_within(canonical_root, directory):
            _validate_output_path(directory, allowed_root)
        else:
            _reject_link_chain(directory)
        if not directory.is_dir():
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace directory path is not a directory.")


def _require_directory(path: Path, *, allowed_root: Path | None = None) -> None:
    if allowed_root is not None:
        _validate_output_path(path, allowed_root)
    else:
        _reject_link_chain(path)
    if not path.exists() or not path.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A configured workspace directory is unavailable.")


def _validate_task_name(task_name: str) -> str:
    if not isinstance(task_name, str) or _TASK_NAME_RE.fullmatch(task_name) is None or task_name.endswith("."):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Task name must be a safe single path component.")
    safe_relative_path(task_name)
    return task_name


def _validate_run_id(run_id: str) -> str:
    from .compute_admin.plans import RUN_ID_PATTERN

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


def _preflight_existing_file(
    path: Path,
    expected_size: int | None,
    expected_sha256: str | None,
    *,
    allowed_root: Path,
) -> tuple[int, int, int] | None:
    _validate_output_path(path, allowed_root)
    if not path.exists():
        return None
    identity = _read_verified_file(
        path,
        allowed_root=allowed_root,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
    )
    _validate_output_path(path, allowed_root)
    try:
        current = os.stat(path, follow_symlinks=False)
    except OSError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed after verification.") from None
    if not stat.S_ISREG(current.st_mode) or _file_identity(current) != identity:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed after verification.")
    return identity


@contextmanager
def _pin_directory_chain(root: Path, directory: Path) -> Iterator[None]:
    """Hold Windows handles that prevent replacement of each output directory."""
    require_windows_platform()
    root_text = os.path.abspath(os.fspath(root))
    directory_text = os.path.abspath(os.fspath(directory))
    try:
        common = os.path.commonpath((root_text, directory_text))
    except ValueError:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection directory is outside output_root.") from None
    if os.path.normcase(common) != os.path.normcase(root_text):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection directory is outside output_root.")

    relative = os.path.relpath(directory_text, root_text)
    parts = () if relative == os.curdir else Path(relative).parts
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection directory is outside output_root.")
    directories = [Path(root_text)]
    for part in parts:
        directories.append(directories[-1] / part)

    kernel32 = _windows_file_api()
    invalid_handle = ctypes.c_void_p(-1).value
    handles: list[int] = []
    try:
        for path in directories:
            handle = kernel32.CreateFileW(
                str(path),
                # FILE_LIST_DIRECTORY is required for the directory rename share check.
                _FILE_LIST_DIRECTORY,
                # Deliberately omit FILE_SHARE_DELETE while publication is in progress.
                _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                None,
                _OPEN_EXISTING,
                _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            if handle is None or handle == invalid_handle:
                raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not secure a collection directory.")
            handles.append(handle)
            information = _ByHandleFileInformation()
            if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
                raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not inspect a collection directory.")
            attributes = information.dwFileAttributes
            if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Collection directories must not be links.")
            if not attributes & _FILE_ATTRIBUTE_DIRECTORY:
                raise WorkbenchError(ErrorCode.PATH_INVALID, "A collection path component is not a directory.")
        yield
    finally:
        for handle in reversed(handles):
            kernel32.CloseHandle(handle)


def _mark_file_for_deletion(kernel32: Any, handle: int) -> None:
    disposition = _FileDispositionInfo(1)
    kernel32.SetFileInformationByHandle(
        handle,
        _FILE_DISPOSITION_INFO_CLASS,
        ctypes.byref(disposition),
        ctypes.sizeof(disposition),
    )


def _remove_owned_temp_file(path: Path, expected_identity: tuple[int, int, int] | None) -> None:
    if expected_identity is None:
        return
    try:
        kernel32 = _windows_file_api()
        handle = kernel32.CreateFileW(
            str(path),
            _DELETE | _FILE_READ_ATTRIBUTES,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
    except OSError:
        return
    invalid_handle = ctypes.c_void_p(-1).value
    if handle is None or handle == invalid_handle:
        return
    try:
        information = _ByHandleFileInformation()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
            return
        attributes = information.dwFileAttributes
        if attributes & (_FILE_ATTRIBUTE_DIRECTORY | _FILE_ATTRIBUTE_REPARSE_POINT):
            return
        identity = (
            information.dwVolumeSerialNumber,
            information.nFileIndexHigh,
            information.nFileIndexLow,
        )
        if identity == expected_identity:
            _mark_file_for_deletion(kernel32, handle)
    except OSError:
        pass
    finally:
        kernel32.CloseHandle(handle)


def _publish_copy_no_replace(
    source: Path,
    destination: Path,
    *,
    expected_size: int,
    expected_sha256: str,
    allowed_root: Path,
) -> None:
    temporary: Path | None = None
    temporary_identity: tuple[int, int] | None = None
    temporary_windows_identity: tuple[int, int, int] | None = None
    try:
        with _pin_directory_chain(allowed_root, destination.parent):
            try:
                existing_identity = _preflight_existing_file(
                    destination,
                    expected_size,
                    expected_sha256,
                    allowed_root=allowed_root,
                )
                if existing_identity is not None:
                    return
                _validate_output_path(destination.parent, allowed_root)
                _reject_link_chain(source)
                source_path_stat = os.stat(source, follow_symlinks=False)
                if not stat.S_ISREG(source_path_stat.st_mode):
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A source file is not a regular file.")
                with source.open("rb") as source_handle:
                    source_open_stat = os.fstat(source_handle.fileno())
                    if _file_identity(source_open_stat) != _file_identity(source_path_stat):
                        raise WorkbenchError(
                            ErrorCode.COMPUTE_RESULT_INVALID,
                            "A source file changed while it was being collected.",
                        )
                    _validate_output_path(destination.parent, allowed_root)
                    with tempfile.NamedTemporaryFile(
                        mode="wb", dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False
                    ) as target_handle:
                        temporary = Path(target_handle.name)
                        temporary_windows_identity = _temporary_file_windows_identity(target_handle.fileno())
                        temporary_stat = os.fstat(target_handle.fileno())
                        if not stat.S_ISREG(temporary_stat.st_mode):
                            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file is invalid.")
                        temporary_identity = (temporary_stat.st_dev, temporary_stat.st_ino)
                        _validate_output_path(destination.parent, allowed_root)
                        _validate_output_path(temporary, allowed_root)
                        digest = hashlib.sha256()
                        written = 0
                        while True:
                            remaining = expected_size - written
                            chunk = source_handle.read(min(_COPY_CHUNK_SIZE, remaining + 1))
                            if not chunk:
                                break
                            if written + len(chunk) > expected_size:
                                raise WorkbenchError(
                                    ErrorCode.COMPUTE_RESULT_INVALID,
                                    "A source file grew beyond its verified size while it was being collected.",
                                )
                            _validate_output_path(temporary, allowed_root)
                            _validate_output_path(destination.parent, allowed_root)
                            if target_handle.write(chunk) != len(chunk):
                                raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write a collection file.")
                            digest.update(chunk)
                            written += len(chunk)
                        source_final_stat = os.fstat(source_handle.fileno())
                        if _file_identity(source_final_stat) != _file_identity(source_open_stat):
                            raise WorkbenchError(
                                ErrorCode.COMPUTE_RESULT_INVALID,
                                "A source file changed while it was being collected.",
                            )
                        _validate_output_path(temporary, allowed_root)
                        _validate_output_path(destination.parent, allowed_root)
                        if written != expected_size or digest.hexdigest() != expected_sha256:
                            raise WorkbenchError(
                                ErrorCode.COMPUTE_RESULT_INVALID,
                                "A source file changed while it was being collected.",
                            )
                        target_handle.flush()
                        os.fsync(target_handle.fileno())
                        temporary_final = os.fstat(target_handle.fileno())
                        if (
                            (temporary_final.st_dev, temporary_final.st_ino) != temporary_identity
                            or temporary_final.st_size != expected_size
                        ):
                            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file changed.")
                _validate_output_path(temporary, allowed_root)
                _validate_output_path(destination.parent, allowed_root)
                _link_temp_no_replace(
                    temporary,
                    destination,
                    expected_size,
                    expected_sha256,
                    allowed_root=allowed_root,
                    expected_temporary_identity=temporary_identity,
                    expected_temporary_windows_identity=temporary_windows_identity,
                )
            finally:
                if temporary is not None:
                    _remove_owned_temp_file(temporary, temporary_windows_identity)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not publish a collection file.") from None


def _publish_bytes_no_replace(destination: Path, data: bytes, *, allowed_root: Path) -> None:
    digest = hashlib.sha256(data).hexdigest()
    temporary: Path | None = None
    temporary_identity: tuple[int, int] | None = None
    temporary_windows_identity: tuple[int, int, int] | None = None
    try:
        with _pin_directory_chain(allowed_root, destination.parent):
            try:
                existing_identity = _preflight_existing_file(destination, len(data), digest, allowed_root=allowed_root)
                if existing_identity is not None:
                    return
                _validate_output_path(destination.parent, allowed_root)
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False
                ) as handle:
                    temporary = Path(handle.name)
                    temporary_windows_identity = _temporary_file_windows_identity(handle.fileno())
                    temporary_stat = os.fstat(handle.fileno())
                    if not stat.S_ISREG(temporary_stat.st_mode):
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file is invalid.")
                    temporary_identity = (temporary_stat.st_dev, temporary_stat.st_ino)
                    _validate_output_path(destination.parent, allowed_root)
                    _validate_output_path(temporary, allowed_root)
                    if handle.write(data) != len(data):
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write a collection manifest.")
                    _validate_output_path(temporary, allowed_root)
                    _validate_output_path(destination.parent, allowed_root)
                    handle.flush()
                    os.fsync(handle.fileno())
                    temporary_final = os.fstat(handle.fileno())
                    if (
                        (temporary_final.st_dev, temporary_final.st_ino) != temporary_identity
                        or temporary_final.st_size != len(data)
                    ):
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file changed.")
                _validate_output_path(temporary, allowed_root)
                _validate_output_path(destination.parent, allowed_root)
                _link_temp_no_replace(
                    temporary,
                    destination,
                    len(data),
                    digest,
                    allowed_root=allowed_root,
                    expected_temporary_identity=temporary_identity,
                    expected_temporary_windows_identity=temporary_windows_identity,
                )
            finally:
                if temporary is not None:
                    _remove_owned_temp_file(temporary, temporary_windows_identity)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not publish a collection manifest.") from None


def _link_temp_no_replace(
    temporary: Path,
    destination: Path,
    expected_size: int,
    expected_sha256: str,
    *,
    allowed_root: Path,
    expected_temporary_identity: tuple[int, int] | None = None,
    expected_temporary_windows_identity: tuple[int, int, int],
) -> None:
    with ExitStack() as stack:
        pinned: set[str] = set()
        for directory in (temporary.parent, destination.parent):
            key = os.path.normcase(os.path.abspath(directory))
            if key not in pinned:
                stack.enter_context(_pin_directory_chain(allowed_root, directory))
                pinned.add(key)

        _validate_output_path(temporary, allowed_root)
        _validate_output_path(destination.parent, allowed_root)
        temporary_stat = os.stat(temporary, follow_symlinks=False)
        temporary_key = (temporary_stat.st_dev, temporary_stat.st_ino)
        if (
            not stat.S_ISREG(temporary_stat.st_mode)
            or temporary_stat.st_size != expected_size
            or (expected_temporary_identity is not None and temporary_key != expected_temporary_identity)
        ):
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file is invalid.")
        try:
            _validate_output_path(temporary, allowed_root)
            _validate_output_path(destination.parent, allowed_root)
            os.link(temporary, destination)
        except FileExistsError:
            existing_identity = _preflight_existing_file(
                destination,
                expected_size,
                expected_sha256,
                allowed_root=allowed_root,
            )
            if existing_identity is None:
                raise WorkbenchError(
                    ErrorCode.OUTPUT_EXISTS,
                    "A collection destination changed during publication.",
                ) from None
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "No-replace collection publication is unavailable.") from None
        else:
            try:
                _validate_output_path(destination, allowed_root)
                _validate_output_path(temporary, allowed_root)
                published_stat = _read_verified_file(
                    destination,
                    allowed_root=allowed_root,
                    expected_size=expected_size,
                    expected_sha256=expected_sha256,
                )
                if published_stat != _file_identity(temporary_stat):
                    raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed during publication.")
            except WorkbenchError:
                _unlink_published_file_if_same(destination, expected_temporary_windows_identity)
                raise


def _file_identity(file_stat: os.stat_result) -> tuple[int, int, int]:
    return file_stat.st_dev, file_stat.st_ino, file_stat.st_size


def _unlink_published_file_if_same(path: Path, expected_identity: tuple[int, int, int]) -> None:
    _remove_owned_temp_file(path, expected_identity)


def _read_verified_file(
    path: Path,
    *,
    allowed_root: Path,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    max_bytes: int | None = None,
    include_bytes: bool = False,
) -> tuple[bytes, int, str] | tuple[int, int, int]:
    """Read and validate one stable regular-file handle under output_root."""
    try:
        _validate_output_path(path, allowed_root)
        path_before = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(path_before.st_mode):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination is not a regular file.")
        if expected_size is not None and path_before.st_size != expected_size:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A different file already exists at a collection destination.")
        if max_bytes is not None and path_before.st_size > max_bytes:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An existing collection manifest is too large.")
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or _file_identity(opened) != _file_identity(path_before):
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed while being opened.")
            while True:
                remaining = expected_size - size if expected_size is not None else None
                read_size = min(_COPY_CHUNK_SIZE, remaining + 1) if remaining is not None else _COPY_CHUNK_SIZE
                chunk = handle.read(read_size)
                if not chunk:
                    break
                size += len(chunk)
                if (expected_size is not None and size > expected_size) or (max_bytes is not None and size > max_bytes):
                    raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed while being read.")
                digest.update(chunk)
                if include_bytes:
                    chunks.append(chunk)
            opened_after = os.fstat(handle.fileno())
        _validate_output_path(path, allowed_root)
        path_after = os.stat(path, follow_symlinks=False)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination is unavailable or changed.") from None
    actual_digest = digest.hexdigest()
    if (
        _file_identity(opened) != _file_identity(opened_after)
        or _file_identity(opened_after) != _file_identity(path_after)
        or size != opened_after.st_size
        or (expected_size is not None and size != expected_size)
        or (expected_sha256 is not None and actual_digest != expected_sha256)
    ):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A different file exists at a collection destination.")
    if include_bytes:
        return b"".join(chunks), size, actual_digest
    return _file_identity(opened_after)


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
