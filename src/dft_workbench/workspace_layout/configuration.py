"""Persist and verify the three-directory user workspace layout."""

from __future__ import annotations

import os
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomli_w

from ..core.config import Config, require_supported_platform
from ..core.errors import ErrorCode, WorkbenchError
from ..core.security import canonical_path, is_within
from ..core.workspace import WorkspaceRegistry, validate_workspace_id, workspace_registry_lock
from .paths import (
    _absolute_path,
    _configured_output_root,
    _ensure_directory,
    _paths_overlap,
    _reject_link_chain,
    _reject_registered_workspace_overlap,
    _require_directory,
    _same_path,
)
from .publication import _remove_owned_temp_file, _temporary_file_identity

_LAYOUTS_FILENAME = "workspace_layouts.toml"
_LAYOUTS_SCHEMA = "1.0"


def init_user_workspace(
    config: Config,
    *,
    workspace_id: str,
    name: str | None = None,
    inbox_root: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Create and register an inbox plus its output-root-backed directories."""
    require_supported_platform()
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


def get_user_workspace_paths(
    config: Config,
    workspace_id: str,
    *,
    workspace_registry: WorkspaceRegistry | None = None,
) -> dict[str, Any]:
    """Read and cross-check a persisted three-directory workspace mapping."""
    require_supported_platform()
    validate_workspace_id(workspace_id)
    registered = workspace_registry.get(workspace_id) if workspace_registry is not None else None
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
        registry = workspace_registry if workspace_registry is not None else WorkspaceRegistry(config)
        if registered is None:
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
    root = Path(__file__).resolve().parents[3] if repo_root is None else _absolute_path(repo_root)
    _reject_link_chain(root)
    if not root.exists() or not root.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A source checkout root is required for the default inbox.")
    return canonical_path(root)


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
    temporary_identity: tuple[int, int, int | None] | None = None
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
            temporary_identity = _temporary_file_identity(handle.fileno())
            handle.write(tomli_w.dumps(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save workspace layout metadata.") from None
    finally:
        if temporary is not None:
            _remove_owned_temp_file(temporary, temporary_identity)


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
