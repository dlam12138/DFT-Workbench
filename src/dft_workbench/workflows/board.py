"""Research task board storage, hash-chained event trail, and verification."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..compute_admin.paths import is_link_like, reject_link_chain
from ..core.config import Config, require_supported_platform
from ..core.errors import ErrorCode, WorkbenchError
from ..core.runtime import Runtime
from ..core.security import canonical_path, is_within, safe_relative_path, sha256_file
from ..core.workspace import WorkspaceRegistry, validate_workspace_id, workspace_registry_lock
from ..workspace_layout.configuration import get_user_workspace_paths
from ..workspace_layout.paths import _ensure_directory, _reject_link_chain, _validate_output_path
from ..workspace_layout.publication import (
    _pin_directory_chain,
    _publish_bytes_no_replace,
    _read_verified_file,
    _remove_owned_temp_file,
    _temporary_file_identity,
)
from .models import (
    RECIPE_DERIVED_INPUTS,
    WORKFLOW_SCHEMA_VERSION,
    ActorKind,
    JudgmentGate,
    ReviewDecision,
    WorkflowEventRecord,
    WorkflowState,
    WorkflowStateRecord,
)
from .policy import cleared_gates_for_manifest, validate_transition

STATE_FILENAME = "workflow_state.json"
EVENTS_FILENAME = "events.jsonl"
RECIPE_DIRNAME = "recipe"
SPEC_RELATIVE = "recipe/spec.json"
SUMMARY_RELATIVE = "recipe/summary.json"
MANIFEST_RELATIVE = "recipe/manifest.json"
STEPS_DIR_RELATIVE = "recipe/steps"

_TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RESERVED_DEVICE_STEMS = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)
_MAX_STATE_BYTES = 1024 * 1024
_MAX_EVENTS_BYTES = 8 * 1024 * 1024
_MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
_LIST_ENTRY_LIMIT = 10_000


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp with second precision."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def validate_task_name(task_name: str) -> str:
    """Validate one single-segment workflow task directory name."""
    if not isinstance(task_name, str) or _TASK_NAME_RE.fullmatch(task_name) is None:
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID,
            "Task name must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}.",
        )
    if task_name in {".", ".."} or task_name.endswith((".", " ")):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Task name is not allowed.")
    stem = task_name.split(".", 1)[0].lower()
    if stem in _RESERVED_DEVICE_STEMS:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Task name collides with a reserved device name.")
    return task_name


def canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    """Serialize a dict deterministically with sorted keys and ASCII escaping."""
    text = json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n"
    return text.encode("utf-8")


def canonical_compact_json(payload: dict[str, Any]) -> str:
    """Serialize a dict as deterministic single-line JSON for hashing/JSONL."""
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def compute_event_sha256(event_without_hash: dict[str, Any]) -> str:
    """Compute the chain digest over an event record excluding ``event_sha256``."""
    return hashlib.sha256(canonical_compact_json(event_without_hash).encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def task_directory(
    config: Config,
    workspace_id: str,
    task_name: str,
    *,
    workspace_registry: WorkspaceRegistry | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Resolve and validate ``<runs_path>/<task_name>`` within ``output_root``."""
    require_supported_platform()
    validate_workspace_id(workspace_id)
    validate_task_name(task_name)
    paths = get_user_workspace_paths(config, workspace_id, workspace_registry=workspace_registry)
    output_root = canonical_path(config.security.output_root)
    runs_root = canonical_path(Path(paths["runs_path"]))
    task_dir = runs_root / task_name
    _validate_output_path(task_dir, output_root)
    if not is_within(runs_root, canonical_path(task_dir)):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Workflow task directory escapes runs_path.")
    return output_root, task_dir, paths


def _read_json_regular(path: Path, allowed_root: Path, *, max_bytes: int, error_code: ErrorCode) -> tuple[dict[str, Any], bytes, str]:
    try:
        content, _size, digest = _read_verified_file(
            path,
            allowed_root=allowed_root,
            max_bytes=max_bytes,
            include_bytes=True,
        )
        data = json.loads(content.decode("utf-8"))
    except WorkbenchError as exc:
        if exc.code == ErrorCode.PATH_SYMLINK_DENIED:
            raise
        raise WorkbenchError(error_code, "A workflow metadata file is unreadable or invalid.") from None
    except (UnicodeError, json.JSONDecodeError, ValueError):
        raise WorkbenchError(error_code, "A workflow metadata file contains invalid JSON.") from None
    if not isinstance(data, dict):
        raise WorkbenchError(error_code, "A workflow metadata file must contain a JSON object.")
    return data, content, digest


def read_workflow_state(
    config: Config,
    workspace_id: str,
    task_name: str,
    *,
    workspace_registry: WorkspaceRegistry | None = None,
) -> WorkflowStateRecord:
    """Load and validate ``workflow_state.json`` for one task."""
    output_root, task_dir, _paths = task_directory(
        config,
        workspace_id,
        task_name,
        workspace_registry=workspace_registry,
    )
    state_path = task_dir / STATE_FILENAME
    _validate_output_path(state_path, output_root)
    if not state_path.exists():
        raise WorkbenchError(ErrorCode.WORKFLOW_NOT_FOUND, "Workflow task was not found.")
    data, _raw, _digest = _read_json_regular(
        state_path,
        output_root,
        max_bytes=_MAX_STATE_BYTES,
        error_code=ErrorCode.WORKFLOW_STATE_INVALID,
    )
    try:
        state = WorkflowStateRecord.model_validate(data)
    except ValidationError:
        raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow state failed schema validation.") from None
    if state.workspace_id != workspace_id or state.task_name != task_name:
        raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow state identity does not match task location.")
    return state


def _parse_and_verify_events(
    events_path: Path,
    allowed_root: Path,
    *,
    error_code: ErrorCode,
) -> list[WorkflowEventRecord]:
    _validate_output_path(events_path, allowed_root)
    if not events_path.exists():
        raise WorkbenchError(error_code, "Workflow event log is missing.")
    try:
        raw, _size, _digest = _read_verified_file(
            events_path,
            allowed_root=allowed_root,
            max_bytes=_MAX_EVENTS_BYTES,
            include_bytes=True,
        )
        text = raw.decode("utf-8")
    except WorkbenchError as exc:
        if exc.code == ErrorCode.PATH_SYMLINK_DENIED:
            raise
        raise WorkbenchError(error_code, "Workflow event log is unreadable.") from None
    except UnicodeError:
        raise WorkbenchError(error_code, "Workflow event log is not valid UTF-8.") from None

    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise WorkbenchError(error_code, "Workflow event log is empty.")

    events: list[WorkflowEventRecord] = []
    expected_prev: str | None = None
    for expected_seq, line in enumerate(lines, start=1):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            raise WorkbenchError(error_code, "Workflow event log contains malformed JSON.") from None
        if not isinstance(payload, dict):
            raise WorkbenchError(error_code, "Workflow event entry must be a JSON object.")
        try:
            record = WorkflowEventRecord.model_validate(payload)
        except ValidationError:
            raise WorkbenchError(error_code, "Workflow event entry failed schema validation.") from None
        if record.seq != expected_seq:
            raise WorkbenchError(error_code, "Workflow event sequence numbers are not contiguous.")
        if record.prev_event_sha256 != expected_prev:
            raise WorkbenchError(error_code, "Workflow event hash chain link is broken.")
        without_hash = {key: value for key, value in payload.items() if key != "event_sha256"}
        recomputed = compute_event_sha256(without_hash)
        if record.event_sha256 != recomputed:
            raise WorkbenchError(error_code, "Workflow event hash verification failed.")
        expected_prev = record.event_sha256
        events.append(record)
    return events


def read_workflow_events(
    config: Config,
    workspace_id: str,
    task_name: str,
    *,
    workspace_registry: WorkspaceRegistry | None = None,
) -> list[WorkflowEventRecord]:
    """Read and hash-verify ``events.jsonl`` for one task."""
    output_root, task_dir, _paths = task_directory(
        config,
        workspace_id,
        task_name,
        workspace_registry=workspace_registry,
    )
    return _parse_and_verify_events(task_dir / EVENTS_FILENAME, output_root, error_code=ErrorCode.WORKFLOW_STATE_INVALID)


def _atomic_write_state(state_path: Path, payload: bytes, *, allowed_root: Path) -> None:
    temporary: Path | None = None
    temporary_file_identity: tuple[int, int, int | None] | None = None
    try:
        with _pin_directory_chain(allowed_root, state_path.parent):
            _validate_output_path(state_path, allowed_root)
            if state_path.exists():
                current = os.stat(state_path, follow_symlinks=False)
                if not stat.S_ISREG(current.st_mode):
                    raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow state path is not a regular file.")
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=state_path.parent,
                prefix=f".{state_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                temporary_file_identity = _temporary_file_identity(handle.fileno())
                _validate_output_path(temporary, allowed_root)
                if handle.write(payload) != len(payload):
                    raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write workflow state.")
                handle.flush()
                os.fsync(handle.fileno())
            _validate_output_path(temporary, allowed_root)
            _validate_output_path(state_path, allowed_root)
            os.replace(temporary, state_path)
            temporary = None
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not persist workflow state.") from None
    finally:
        if temporary is not None:
            _remove_owned_temp_file(temporary, temporary_file_identity)


def _append_event_line(events_path: Path, line_bytes: bytes, *, allowed_root: Path) -> None:
    try:
        with _pin_directory_chain(allowed_root, events_path.parent):
            _validate_output_path(events_path, allowed_root)
            if events_path.exists():
                info = os.stat(events_path, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow event log is not a regular file.")
                if info.st_size + len(line_bytes) > _MAX_EVENTS_BYTES:
                    raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Workflow event log exceeds size limit.")
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            if hasattr(os, "O_BINARY"):
                flags |= os.O_BINARY
            fd = os.open(events_path, flags, 0o600)
            try:
                written = 0
                while written < len(line_bytes):
                    chunk = os.write(fd, line_bytes[written:])
                    if chunk <= 0:
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not append workflow event.")
                    written += chunk
                os.fsync(fd)
            finally:
                os.close(fd)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not append workflow event.") from None


def publish_recipe_artifact(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    relative_path: str,
    payload: bytes,
) -> tuple[str, str]:
    """Publish one immutable recipe artifact under ``runs/<task>/recipe/...``."""
    output_root, task_dir, _paths = task_directory(config, workspace_id, task_name)
    rel = safe_relative_path(relative_path)
    if not rel.parts or rel.parts[0] != RECIPE_DIRNAME:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Recipe artifacts must reside under recipe/.")
    destination = task_dir.joinpath(*rel.parts)
    _validate_output_path(destination, output_root)
    _ensure_directory(destination.parent, allowed_root=output_root)
    _publish_bytes_no_replace(destination, payload, allowed_root=output_root)
    task_relative = rel.as_posix()
    return task_relative, sha256_bytes(payload)


def append_event_and_save_state(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    previous_state: WorkflowStateRecord | None,
    next_state: WorkflowStateRecord,
    event_type: str,
    actor_kind: ActorKind,
    step_id: str | None = None,
    command: str | None = None,
    status: str | None = None,
    artifact_sha256: str | None = None,
    gate: JudgmentGate | None = None,
    decision: ReviewDecision | None = None,
    note: str | None = None,
) -> tuple[WorkflowStateRecord, WorkflowEventRecord]:
    """Validate transition, append a hash-chained event, and atomically save state."""
    from_state = previous_state.state if previous_state is not None else None
    validate_transition(from_state, next_state.state, actor_kind=actor_kind)

    output_root, task_dir, _paths = task_directory(config, workspace_id, task_name)
    with workspace_registry_lock(config.home):
        _ensure_directory(task_dir, allowed_root=output_root)
        prev_seq = previous_state.last_event_seq if previous_state is not None else 0
        prev_hash = previous_state.last_event_sha256 if previous_state is not None else None
        now = utc_now()
        event_body: dict[str, Any] = {
            "schema_version": WORKFLOW_SCHEMA_VERSION,
            "seq": prev_seq + 1,
            "ts": now,
            "event_type": event_type,
            "actor_kind": actor_kind.value,
            "from_state": from_state.value if from_state is not None else None,
            "to_state": next_state.state.value,
            "spec_sha256": next_state.spec_sha256,
            "step_id": step_id,
            "command": command,
            "status": status,
            "artifact_sha256": artifact_sha256,
            "gate": gate.value if gate is not None else None,
            "decision": decision.value if decision is not None else None,
            "note": note,
            "prev_event_sha256": prev_hash,
        }
        event_hash = compute_event_sha256(event_body)
        event = WorkflowEventRecord.model_validate({**event_body, "event_sha256": event_hash})
        updated_state = next_state.model_copy(
            update={
                "updated_at": now,
                "last_event_seq": event.seq,
                "last_event_sha256": event.event_sha256,
            }
        )
        _append_event_line(
            task_dir / EVENTS_FILENAME,
            (canonical_compact_json(event.model_dump(mode="json")) + "\n").encode("utf-8"),
            allowed_root=output_root,
        )
        _atomic_write_state(
            task_dir / STATE_FILENAME,
            canonical_json_bytes(updated_state.model_dump(mode="json")),
            allowed_root=output_root,
        )
        return updated_state, event


def list_workflow_tasks(
    config: Config,
    workspace_id: str,
    *,
    workspace_registry: WorkspaceRegistry | None = None,
) -> dict[str, Any]:
    """Enumerate workflow task boards under ``runs/`` without mutating anything."""
    require_supported_platform()
    validate_workspace_id(workspace_id)
    paths = get_user_workspace_paths(config, workspace_id, workspace_registry=workspace_registry)
    output_root = canonical_path(config.security.output_root)
    runs_root = canonical_path(Path(paths["runs_path"]))
    _validate_output_path(runs_root, output_root)
    result: dict[str, Any] = {
        "ok": True,
        "workspace_id": workspace_id,
        "tasks": [],
        "issues": [],
    }
    try:
        entries = list(os.scandir(runs_root))
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not enumerate workflow task directories.") from None
    if len(entries) > _LIST_ENTRY_LIMIT:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Workflow task directory entry limit exceeded.",
            details={"limit": _LIST_ENTRY_LIMIT},
        )
    for entry in sorted(entries, key=lambda item: item.name):
        name = entry.name
        try:
            validate_task_name(name)
        except WorkbenchError:
            continue
        candidate = runs_root / name
        if is_link_like(candidate):
            result["issues"].append({"task_name": name, "code": ErrorCode.PATH_SYMLINK_DENIED.value})
            continue
        try:
            if not stat.S_ISDIR(entry.stat(follow_symlinks=False).st_mode):
                continue
        except OSError:
            result["issues"].append({"task_name": name, "code": ErrorCode.FILE_UNREADABLE.value})
            continue
        state_path = candidate / STATE_FILENAME
        if not state_path.exists():
            # Plain workspace-collect archive directories without a workflow board are skipped.
            continue
        try:
            state = read_workflow_state(config, workspace_id, name, workspace_registry=workspace_registry)
            result["tasks"].append(
                {
                    "task_name": state.task_name,
                    "recipe_name": state.recipe_name,
                    "recipe_version": state.recipe_version,
                    "state": state.state.value,
                    "execution_status": state.execution_status,
                    "require_approval": state.require_approval,
                    "spec_sha256": state.spec_sha256,
                    "manifest_sha256": state.manifest_sha256,
                    "visual_reviewed": state.visual_reviewed,
                    "pending_gates": [gate.value for gate in state.pending_gates],
                    "updated_at": state.updated_at,
                    "last_event_seq": state.last_event_seq,
                }
            )
        except WorkbenchError as exc:
            result["issues"].append({"task_name": name, "code": exc.code})
    return result


def _check_artifact_digest(
    task_dir: Path,
    allowed_root: Path,
    relative_path: str,
    expected_sha256: str,
    expected_size: int | None = None,
) -> None:
    rel = safe_relative_path(relative_path)
    path = task_dir.joinpath(*rel.parts)
    try:
        _validate_output_path(path, allowed_root)
        reject_link_chain(allowed_root, path)
        _read_verified_file(
            path,
            allowed_root=allowed_root,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            max_bytes=_MAX_ARTIFACT_BYTES,
            include_bytes=False,
        )
    except WorkbenchError:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Workflow artifact integrity check failed.",
            details={"artifact": rel.as_posix()},
        ) from None


def _verify_external_manifests(
    runtime: Runtime,
    output_root: Path,
    state: WorkflowStateRecord,
) -> tuple[int, int]:
    export_checked = 0
    for entry in state.exported_manifests:
        manifest_rel = entry.get("manifest_path")
        expected_sha = entry.get("manifest_sha256")
        if not isinstance(manifest_rel, str) or not isinstance(expected_sha, str) or _SHA256_RE.fullmatch(expected_sha) is None:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "Recorded export manifest metadata is malformed.",
            )
        rel = safe_relative_path(manifest_rel)
        manifest_file = output_root.joinpath(*rel.parts)
        _validate_output_path(manifest_file, output_root)
        if not manifest_file.is_file() or sha256_file(manifest_file) != expected_sha:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "An exported manifest changed or is missing.",
                details={"manifest_path": rel.as_posix()},
            )
        envelope = runtime.call("data_export.validate", {"manifest_path": rel.as_posix()})
        if envelope.status.value in {"invalid", "error"} or not isinstance(envelope.data, dict) or envelope.data.get("verified") is not True:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "An exported dataset failed independent validation.",
                details={"manifest_path": rel.as_posix()},
            )
        if sha256_file(manifest_file) != expected_sha:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "An exported manifest changed during validation.",
                details={"manifest_path": rel.as_posix()},
            )
        export_checked += 1

    sumo_checked = 0
    for entry in state.sumo_manifests:
        manifest_rel = entry.get("manifest_path")
        expected_sha = entry.get("manifest_sha256")
        if not isinstance(manifest_rel, str) or not isinstance(expected_sha, str) or _SHA256_RE.fullmatch(expected_sha) is None:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "Recorded Sumo manifest metadata is malformed.",
            )
        rel = safe_relative_path(manifest_rel)
        manifest_file = output_root.joinpath(*rel.parts)
        _validate_output_path(manifest_file, output_root)
        if not manifest_file.is_file() or sha256_file(manifest_file) != expected_sha:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "A Sumo manifest changed or is missing.",
                details={"manifest_path": rel.as_posix()},
            )
        envelope = runtime.call("sumo.validate", {"manifest_path": rel.as_posix()})
        if envelope.status.value in {"invalid", "error"} or not isinstance(envelope.data, dict) or envelope.data.get("verified") is not True:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "A Sumo plot manifest failed independent validation.",
                details={"manifest_path": rel.as_posix()},
            )
        if sha256_file(manifest_file) != expected_sha:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "A Sumo manifest changed during validation.",
                details={"manifest_path": rel.as_posix()},
            )
        sumo_checked += 1

    return export_checked, sumo_checked


def verify_workflow_task(
    config: Config,
    workspace_id: str,
    task_name: str,
    *,
    verify_exports: bool = False,
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    """Independently verify state, hash-chained events, artifacts, approvals, and reviews."""
    output_root, task_dir, _paths = task_directory(config, workspace_id, task_name)
    _reject_link_chain(task_dir)
    state = read_workflow_state(config, workspace_id, task_name)

    # 1. Specification integrity
    _check_artifact_digest(task_dir, output_root, SPEC_RELATIVE, state.spec_sha256)

    # 2. Event hash chain integrity and state agreement
    events = _parse_and_verify_events(
        task_dir / EVENTS_FILENAME,
        output_root,
        error_code=ErrorCode.WORKFLOW_VERIFICATION_FAILED,
    )
    if state.last_event_seq != events[-1].seq or state.last_event_sha256 != events[-1].event_sha256:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Workflow state does not match the tail of the event log.",
        )
    if events[-1].to_state != state.state:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Workflow state disagrees with the latest event transition.",
        )
    if any(event.spec_sha256 != state.spec_sha256 for event in events):
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Workflow event log contains a mismatched specification digest.",
        )

    # 3. Step artifacts
    verified_steps = 0
    for step in state.steps:
        if step.artifact_relative_path is not None:
            if step.artifact_sha256 is None:
                raise WorkbenchError(
                    ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                    "A workflow step references an artifact without a digest.",
                    details={"step_id": step.step_id},
                )
            _check_artifact_digest(task_dir, output_root, step.artifact_relative_path, step.artifact_sha256)
            verified_steps += 1

    # 4. Recipe manifest and all declared files
    manifest_files_checked = 0
    if state.manifest_relative_path is not None or state.manifest_sha256 is not None:
        if state.manifest_relative_path != MANIFEST_RELATIVE or state.manifest_sha256 is None:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "Workflow manifest reference is inconsistent.",
            )
        _check_artifact_digest(task_dir, output_root, MANIFEST_RELATIVE, state.manifest_sha256)
        manifest_data, _raw, manifest_digest = _read_json_regular(
            task_dir / Path(*safe_relative_path(MANIFEST_RELATIVE).parts),
            output_root,
            max_bytes=_MAX_STATE_BYTES,
            error_code=ErrorCode.WORKFLOW_VERIFICATION_FAILED,
        )
        if manifest_digest != state.manifest_sha256:
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Workflow manifest digest changed.")
        if (
            manifest_data.get("schema_version") != WORKFLOW_SCHEMA_VERSION
            or manifest_data.get("recipe_name") != state.recipe_name
            or manifest_data.get("recipe_version") != state.recipe_version
            or manifest_data.get("spec_sha256") != state.spec_sha256
        ):
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Workflow manifest metadata mismatch.")
        files = manifest_data.get("files")
        if not isinstance(files, list) or not files:
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Workflow manifest declares no files.")
        for item in files:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("relative_path"), str)
                or type(item.get("size_bytes")) is not int
                or item["size_bytes"] < 0
                or not isinstance(item.get("sha256"), str)
                or _SHA256_RE.fullmatch(item["sha256"]) is None
            ):
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Workflow manifest file entry is invalid.")
            _check_artifact_digest(
                task_dir,
                output_root,
                item["relative_path"],
                item["sha256"],
                item["size_bytes"],
            )
            manifest_files_checked += 1

    # 5. Approval and review gate bindings
    if state.approval is not None:
        if state.approval.spec_sha256 != state.spec_sha256:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "Recorded approval does not match the workflow specification digest.",
            )
        if state.approval.actor_kind != ActorKind.trusted_local_human:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "Recorded approval lacks trusted local human authority.",
            )
    elif state.require_approval and state.state in {
        WorkflowState.approved,
        WorkflowState.running,
        WorkflowState.pending_review,
        WorkflowState.archived,
    }:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Workflow entered execution without a recorded approval.",
        )

    if state.visual_reviewed:
        if state.manifest_sha256 is None:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "visual_reviewed cannot be true without a bound recipe manifest.",
            )
        cleared = cleared_gates_for_manifest(state, state.manifest_sha256)
        if JudgmentGate.visual_review not in cleared:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "visual_reviewed is true without a matching visual_review decision.",
            )

    if state.state == WorkflowState.archived and state.pending_gates:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Archived workflow still lists pending judgment gates.",
        )

    derived_cases_verified = 0
    if state.recipe_name == RECIPE_DERIVED_INPUTS:
        if state.state == WorkflowState.archived:
            if state.manifest_sha256 is None:
                raise WorkbenchError(
                    ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                    "Archived derived_inputs workflow is missing a bound recipe manifest.",
                )
            cleared = cleared_gates_for_manifest(state, state.manifest_sha256)
            if JudgmentGate.input_review not in cleared:
                raise WorkbenchError(
                    ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                    "Archived derived_inputs workflow is missing a bound input_review decision.",
                )
        if state.derived_bundle_manifest is not None:
            from .derived_inputs import verify_derived_inputs_bundle

            bundle_rel = state.derived_bundle_manifest.get("relative_path")
            bundle_sha = state.derived_bundle_manifest.get("sha256")
            if not isinstance(bundle_rel, str) or not isinstance(bundle_sha, str) or _SHA256_RE.fullmatch(bundle_sha) is None:
                raise WorkbenchError(
                    ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                    "Derived bundle manifest reference is malformed.",
                )
            derived_cases_verified = verify_derived_inputs_bundle(
                task_dir,
                output_root,
                expected_spec_sha256=state.spec_sha256,
                expected_bundle_rel=bundle_rel,
                expected_bundle_sha256=bundle_sha,
            )

    # 6. Optional independent validation of exported and Sumo manifests
    export_checked = 0
    sumo_checked = 0
    if verify_exports:
        validator = runtime if runtime is not None else Runtime(config)
        export_checked, sumo_checked = _verify_external_manifests(validator, output_root, state)

    return {
        "ok": True,
        "verified": True,
        "workspace_id": workspace_id,
        "task_name": task_name,
        "recipe_name": state.recipe_name,
        "recipe_version": state.recipe_version,
        "state": state.state.value,
        "execution_status": state.execution_status,
        "visual_reviewed": state.visual_reviewed,
        "events_verified": len(events),
        "steps_verified": verified_steps,
        "manifest_files_verified": manifest_files_checked,
        "derived_cases_verified": derived_cases_verified,
        "exports_verified": export_checked,
        "sumo_manifests_verified": sumo_checked,
        "spec_sha256": state.spec_sha256,
        "manifest_sha256": state.manifest_sha256,
    }
