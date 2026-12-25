"""Trusted local orchestration for site checks and Slurm jobs.

No function in this module is registered as a model tool. The ``compute_jobs``
plugin uses only :mod:`plans` and :mod:`ledger` for offline reads. Site checks use
the registered profile and input set. Remote operations on a job re-validate
the exact plan/script bytes and the current profile digest before sending.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import Field, ValidationError, model_validator

from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError
from ..core.runtime import WORKBENCH_VERSION
from ..core.security import rename_directory_no_replace, safe_relative_path, sha256_file
from .config import (
    ID_PATTERN,
    ComputeProfile,
    StrictModel,
    config_digest,
    derived_config_digest,
    input_set_or_error,
    load_compute_config,
    load_compute_config_snapshot,
    potcar_library_or_error,
    profile_or_error,
)
from .ledger import ApprovalRecord, ComputeLedger, JobRecord, ReassignmentRecord, utc_now
from .paths import (
    is_link_like,
    plan_relative_path,
    reject_link_chain,
    require_allowed_result,
    result_relative_path,
    results_root,
    staging_root,
)
from .plans import (
    RESULT_FILES,
    RUN_ID_PATTERN,
    TRANSPORT_MAX_FILE_BYTES,
    DerivedPlanBinding,
    PlanArtifact,
    PlanResources,
    ReassignmentLineage,
    cleanup_uncommitted_plan,
    load_plan,
    prepare_derived_plan,
    prepare_plan,
    render_script,
    result_files_for_schema,
    result_set_for_schema,
    sha256_bytes,
    validate_resources,
)
from .slurm import QueueObservation

_SHA_RE = r"^[0-9a-f]{64}$"
_JOB_ID_RE = re.compile(r"^[0-9]{1,20}$")
_CLUSTER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_EXIT_CODE_RE = re.compile(r"^[0-9]{1,3}:[0-9]{1,3}$")
_SCHEDULER_STATES = {"queued", "running", "completed", "failed", "unknown"}
_TERMINAL_STATES = {"completed", "failed"}
_ACTIVE_REASSIGN_STATES = {"submitting", "submitted", "queued", "running", "unknown"}
_REASON_MAX_CHARS = 200
_RESOURCE_KEYS = frozenset({"nodes", "mpi_ranks", "threads_per_rank", "memory_mib_per_node", "walltime_min"})
_QUEUE_REMINDER_THRESHOLDS = ((24 * 60 * 60, "review_queue"), (2 * 60 * 60, "check_queue"))
_MAX_WATCH_RUNS = 20
_WatchStage = Literal["query", "fetch"]
_PLAN_CHANGED = "The compute plan is invalid or has changed."
_MANIFEST_MAX_BYTES = 65_536
_rename_directory_no_replace = rename_directory_no_replace


class SlurmAdapter(Protocol):
    def check(self, input_dir: str | None, vasp_executable: str, partition: str) -> dict[str, str]: ...

    def check_potcar(self, library_dir: str, aliases: Sequence[str]) -> dict[str, Any]: ...

    def submit(self, run_id: str, input_dir: str, script: bytes) -> dict[str, Any]: ...

    def submit_derived(
        self,
        run_id: str,
        library_dir: str,
        potcar_sequence: Sequence[str],
        incar: bytes,
        poscar: bytes,
        kpoints: bytes,
        script: bytes,
    ) -> dict[str, Any]: ...

    def recover(self, run_id: str) -> dict[str, Any] | None: ...

    def status(self, run_id: str, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def fetch(self, run_id: str, name: str, limit: int) -> bytes | None: ...


def default_adapter_factory(profile: ComputeProfile) -> SlurmAdapter:
    from .slurm import SlurmSSH

    return SlurmSSH(profile)


class ResultFile(StrictModel):
    name: str
    sha256: str = Field(pattern=_SHA_RE)
    size_bytes: int = Field(ge=0)


class ResultManifest(StrictModel):
    schema_version: Literal["1.0", "2.0", "3.0", "4.0"] = "1.0"
    run_id: str = Field(pattern=RUN_ID_PATTERN)
    profile_id: str = Field(pattern=ID_PATTERN)
    input_set_id: str = Field(pattern=ID_PATTERN)
    job_id: str = Field(pattern=r"^[0-9]{1,32}$")
    cluster: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    state: Literal["completed", "failed"]
    slurm_state: str | None = None
    exit_code: str | None = Field(default=None, pattern=r"^[0-9]{1,3}:[0-9]{1,3}$")
    observed_at: str = Field(min_length=20, max_length=40)
    fetched_at: str = Field(min_length=20, max_length=40)
    status: Literal["complete", "partial"]
    plan_sha256: str = Field(pattern=_SHA_RE)
    config_digest: str = Field(pattern=_SHA_RE)
    workbench_version: str
    files: list[ResultFile]
    missing_files: list[str]
    unfetched_files: list[str] = Field(default_factory=list)
    total_bytes: int = Field(ge=0)
    result_set: Literal["basic", "dos", "band"] | None = None
    potcar_metadata: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _consistent_file_set(self) -> ResultManifest:
        names = [item.name for item in self.files]
        groups = (names, self.missing_files, self.unfetched_files)
        if any(len(group) != len(set(group)) for group in groups):
            raise ValueError("duplicate result file")
        if (
            set(names) & set(self.missing_files)
            or set(names) & set(self.unfetched_files)
            or set(self.missing_files) & set(self.unfetched_files)
        ):
            raise ValueError("a result file is in more than one state")
        if self.schema_version == "4.0":
            if self.result_set is None:
                raise ValueError("schema 4.0 manifest requires result_set")
            if self.potcar_metadata is not None:
                _validate_potcar_metadata(self.potcar_metadata, error_code=None)
            expected = result_files_for_schema(self.schema_version, self.result_set)
        else:
            if self.result_set is not None or self.potcar_metadata is not None:
                raise ValueError("result_set and potcar_metadata are only valid for schema 4.0")
            expected = result_files_for_schema(self.schema_version)
        if set(names) | set(self.missing_files) | set(self.unfetched_files) != set(expected):
            raise ValueError("result file set does not match the manifest schema")
        if self.schema_version in {"3.0", "4.0"}:
            expected_position = {name: index for index, name in enumerate(expected)}
            for group in groups:
                positions = [expected_position[name] for name in group]
                if positions != sorted(positions):
                    raise ValueError("result files are not in the schema order")
        if self.status == "complete" and (self.missing_files or self.unfetched_files):
            raise ValueError("complete result has unretrieved files")
        if self.status == "partial" and not (self.missing_files or self.unfetched_files):
            raise ValueError("partial result has no unretrieved files")
        if self.total_bytes != sum(item.size_bytes for item in self.files):
            raise ValueError("result byte total is inconsistent")
        return self


def _validate_potcar_metadata(value: Any, *, error_code: ErrorCode | None = ErrorCode.COMPUTE_SSH_FAILED) -> dict[str, Any]:
    def fail() -> None:
        if error_code is None:
            raise ValueError("invalid potcar_metadata")
        raise WorkbenchError(error_code, "The remote POTCAR metadata is invalid.")

    if not isinstance(value, dict) or set(value) != {"potcar_sha256", "segments"}:
        fail()
    potcar_sha = value["potcar_sha256"]
    segments = value["segments"]
    if not isinstance(potcar_sha, str) or re.fullmatch(_SHA_RE, potcar_sha) is None:
        fail()
    if not isinstance(segments, list) or not 1 <= len(segments) <= 32:
        fail()
    cleaned_segments: list[dict[str, Any]] = []
    for seg in segments:
        if not isinstance(seg, dict) or set(seg) != {"alias", "sha256", "enmax", "titel", "vrhfin"}:
            fail()
        alias = seg["alias"]
        sha = seg["sha256"]
        enmax = seg["enmax"]
        titel = seg["titel"]
        vrhfin = seg["vrhfin"]
        if not isinstance(alias, str) or re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$", alias) is None or ".." in alias:
            fail()
        if not isinstance(sha, str) or re.fullmatch(_SHA_RE, sha) is None:
            fail()
        if isinstance(enmax, bool) or not isinstance(enmax, (int, float)) or not math.isfinite(float(enmax)) or float(enmax) <= 0.0:
            fail()
        if not isinstance(titel, str) or not 1 <= len(titel) <= 96 or any(ord(ch) < 0x20 or ord(ch) > 0x7E or ch in {"|", "="} for ch in titel):
            fail()
        if vrhfin is not None and (
            not isinstance(vrhfin, str) or not 1 <= len(vrhfin) <= 64 or any(ord(ch) < 0x20 or ord(ch) > 0x7E or ch in {"|", "="} for ch in vrhfin)
        ):
            fail()
        cleaned_segments.append(
            {
                "alias": alias,
                "sha256": sha,
                "enmax": float(enmax),
                "titel": titel,
                "vrhfin": vrhfin,
            }
        )
    return {"potcar_sha256": potcar_sha, "segments": cleaned_segments}


def _validate_receipt(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {"job_id", "cluster", "potcar_metadata"}:
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler receipt is invalid.")
    job_id = value.get("job_id")
    cluster = value.get("cluster")
    if not isinstance(job_id, str) or _JOB_ID_RE.fullmatch(job_id) is None:
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler receipt is invalid.")
    if cluster is not None and (not isinstance(cluster, str) or _CLUSTER_RE.fullmatch(cluster) is None):
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler receipt is invalid.")
    receipt: dict[str, Any] = {"job_id": job_id, "cluster": cluster}
    if "potcar_metadata" in value and value["potcar_metadata"] is not None:
        receipt["potcar_metadata"] = _validate_potcar_metadata(value["potcar_metadata"])
    return receipt


def _validate_scheduler_state(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or any(ord(char) < 32 or ord(char) > 126 for char in value):
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler response is invalid.")
    return value


def _validate_status(value: Any) -> dict[str, Any]:
    fields = {"state", "slurm_state", "exit_code"}
    if not isinstance(value, dict) or not fields <= value.keys() <= fields | {"queue"}:
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler response is invalid.")
    state = value.get("state")
    if state not in _SCHEDULER_STATES:
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler response is invalid.")
    slurm_state = _validate_scheduler_state(value.get("slurm_state"))
    exit_code = value.get("exit_code")
    if exit_code is not None and (not isinstance(exit_code, str) or _EXIT_CODE_RE.fullmatch(exit_code) is None):
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler response is invalid.")
    status = {"state": state, "slurm_state": slurm_state, "exit_code": exit_code}
    if "queue" in value:
        snapshot = value["queue"]
        if state != "queued" or slurm_state != "PENDING" or exit_code is not None or not isinstance(
            snapshot, QueueObservation
        ):
            raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The scheduler response is invalid.")
        status["queue"] = snapshot
    return status


def _read_bounded(path: Path, limit: int) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result manifest is unreadable.") from None
    if len(data) > limit:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result manifest is invalid.")
    return data


@dataclass
class _WatchedRun:
    run_id: str
    observation: dict[str, Any] | None = None
    reminders: list[dict[str, Any]] = field(default_factory=list)
    last_threshold: int = 0
    result: dict[str, Any] | None = None
    error: WorkbenchError | None = None
    failures: int = 0
    finished: bool = False

    @property
    def terminal(self) -> bool:
        return self.observation is not None and self.observation["state"] in _TERMINAL_STATES

    def record_observation(self, observation: dict[str, Any]) -> dict[str, Any] | None:
        self.observation = observation
        eligible_wait = observation.get("queue", {}).get("eligible_wait_seconds")
        if eligible_wait is None:
            return None
        for threshold, action in _QUEUE_REMINDER_THRESHOLDS:
            if self.last_threshold < threshold <= eligible_wait:
                reminder = {
                    "action": action,
                    "observed_at": observation["observed_at"],
                    "eligible_wait_seconds": eligible_wait,
                }
                self.last_threshold = threshold
                self.reminders.append(reminder)
                return reminder
        return None

    def summary(self) -> dict[str, Any]:
        if self.error is not None:
            outcome = "error"
        else:
            outcome = "terminal" if self.terminal else "timeout"
        return {
            "outcome": outcome,
            "observation": self.observation,
            "reminders": self.reminders,
            "result": self.result,
        }


def require_completed_result(summary: dict[str, Any] | None, run_id: str) -> None:
    if summary is None or (summary["state"], summary["slurm_state"], summary["exit_code"]) != (
        "completed", "COMPLETED", "0:0",
    ):
        raise WorkbenchError(
            ErrorCode.COMPUTE_RESULT_INVALID,
            "Scan analysis requires a verified result with COMPLETED and exit code 0:0.",
            details={"run_id": run_id},
        )


def scan_archive_projection(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        **{key: summary[key] for key in (
            "run_id", "profile_id", "job_id", "cluster", "slurm_state", "exit_code",
            "plan_sha256", "config_digest", "manifest_relative_path",
        )},
        "files": [item for item in summary["files"] if item["name"] in RESULT_FILES],
    }


def _validate_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    if not isinstance(reason, str):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The reassignment reason must be a string.")
    cleaned = reason.strip()
    if not cleaned:
        return None
    if len(cleaned) > _REASON_MAX_CHARS or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID,
            f"The reassignment reason must be at most {_REASON_MAX_CHARS} printable characters.",
        )
    return cleaned


class ComputeService:
    def __init__(
        self,
        config: Config,
        *,
        adapter_factory: Callable[[ComputeProfile], SlurmAdapter] | None = None,
    ) -> None:
        self.config = config
        self._adapter_factory = adapter_factory or default_adapter_factory
        self._ledger: ComputeLedger | None = None

    @property
    def ledger(self) -> ComputeLedger:
        if self._ledger is None:
            self._ledger = ComputeLedger(self.config.home)
        return self._ledger

    def _compute_config(self):
        return load_compute_config(self.config.home)

    def check(
        self, profile_id: str, input_set_id: str | None = None, *, expected_revision: str | None = None
    ) -> dict[str, Any]:
        snapshot = load_compute_config_snapshot(self.config.home)
        if expected_revision is not None:
            snapshot.require_revision(expected_revision)
        profile = profile_or_error(snapshot.config, profile_id)
        input_dir = input_set_or_error(profile, input_set_id) if input_set_id is not None else None
        self._ensure_identity_files(profile)
        try:
            checks = self._adapter(profile).check(input_dir, profile.vasp_executable, profile.partition)
        except WorkbenchError as exc:
            if exc.code == ErrorCode.COMPUTE_SSH_FAILED:
                raise WorkbenchError(exc.code, "Could not check the configured Slurm site over SSH.") from None
            raise
        return {
            "ok": all(outcome == "ok" for outcome in checks.values()),
            "profile_id": profile_id,
            "input_set_id": input_set_id,
            "checks": checks,
        }

    def check_potcar(
        self,
        profile_id: str,
        potcar_library_id: str,
        aliases: Sequence[str],
        *,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        """Read-only remote check of site POTCAR library aliases; returns metadata and SHA-256 only."""
        snapshot = load_compute_config_snapshot(self.config.home)
        if expected_revision is not None:
            snapshot.require_revision(expected_revision)
        profile = profile_or_error(snapshot.config, profile_id)
        library_dir = potcar_library_or_error(profile, potcar_library_id)
        self._ensure_identity_files(profile)
        try:
            result = self._adapter(profile).check_potcar(library_dir, aliases)
        except WorkbenchError as exc:
            if exc.code == ErrorCode.COMPUTE_SSH_FAILED:
                raise WorkbenchError(exc.code, "Could not check the configured POTCAR library over SSH.") from None
            raise
        return {
            "ok": bool(result["ok"]),
            "profile_id": profile_id,
            "potcar_library_id": potcar_library_id,
            "library_ok": bool(result["library_ok"]),
            "aliases": result["aliases"],
        }

    def prepare_derived_plans(
        self,
        *,
        workspace_id: str,
        task_name: str,
        profile_id: str,
        potcar_library_id: str,
        resources: dict[str, int],
        result_set: Literal["basic", "dos", "band"] = "basic",
        case_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Create schema-4.0 compute plans from an archived and verified ``derived_inputs`` workflow."""
        from ..workflows.board import read_workflow_state, task_directory, verify_workflow_task
        from ..workflows.models import RECIPE_DERIVED_INPUTS, WorkflowState

        state = read_workflow_state(self.config, workspace_id, task_name)
        if state.recipe_name != RECIPE_DERIVED_INPUTS:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_STATE_INVALID,
                "prepare-derived requires a workflow task using recipe derived_inputs.",
            )
        if state.state in {WorkflowState.pending_approval, WorkflowState.pending_review}:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
                f"Workflow task {task_name} must be approved, reviewed, and archived before preparing compute plans.",
            )
        if state.state != WorkflowState.archived:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_STATE_INVALID,
                f"Cannot prepare compute plans from workflow task in state {state.state.value}.",
            )
        verified = verify_workflow_task(self.config, workspace_id, task_name)
        if not verified.get("verified") or state.manifest_sha256 is None or state.derived_bundle_manifest is None:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                "Derived input workflow failed verification.",
            )

        compute_config = self._compute_config()
        profile = profile_or_error(compute_config, profile_id)
        library_path = potcar_library_or_error(profile, potcar_library_id)
        plan_resources = PlanResources(**resources)
        validate_resources(profile, plan_resources)

        _output_root, task_dir, _paths = task_directory(self.config, workspace_id, task_name)
        bundle_rel = str(state.derived_bundle_manifest["relative_path"])
        bundle_path = task_dir / Path(*safe_relative_path(bundle_rel).parts)
        bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        all_cases = bundle.get("cases") or []
        by_id = {entry["case_id"]: entry for entry in all_cases}
        if case_ids is not None:
            selected_ids = list(case_ids)
            if not 1 <= len(selected_ids) <= 20 or len(set(selected_ids)) != len(selected_ids):
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Provide 1 to 20 distinct case IDs.")
            unknown = [cid for cid in selected_ids if cid not in by_id]
            if unknown:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Unknown derived case ID(s): {', '.join(unknown)}.")
        else:
            selected_ids = [entry["case_id"] for entry in all_cases]
            if not 1 <= len(selected_ids) <= 20:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Derived bundle must contain 1 to 20 cases.")

        plans_out: list[dict[str, Any]] = []
        run_ids: list[str] = []
        for cid in selected_ids:
            entry = by_id[cid]
            case_dir = task_dir / Path(*safe_relative_path(entry["relative_dir"]).parts)
            if any(p.name.lower() == "potcar" or p.name.lower().startswith("potcar.") for p in case_dir.iterdir()):
                raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "Forbidden local POTCAR file found in derived case.")
            im_rel = str(entry["manifest_relative_path"])
            im_path = task_dir / Path(*safe_relative_path(im_rel).parts)
            im_bytes = im_path.read_bytes()
            im_sha = sha256_bytes(im_bytes)
            if im_sha != entry["manifest_sha256"]:
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived input manifest changed.")
            im = json.loads(im_bytes.decode("utf-8"))
            potcar_binding = im.get("potcar_binding") or {}
            if potcar_binding.get("potcar_file_present") is not False:
                raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "Derived input manifest violates potcar_file_present=false.")
            file_hashes = {item["name"]: item["sha256"] for item in im.get("files") or []}
            for fname in ("INCAR", "POSCAR", "KPOINTS"):
                fpath = case_dir / fname
                if is_link_like(fpath) or not fpath.is_file() or sha256_file(fpath) != file_hashes.get(fname):
                    raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, f"Derived input {fname} failed verification.")
            binding = DerivedPlanBinding(
                workspace_id=workspace_id,
                task_name=task_name,
                case_id=cid,
                spec_sha256=state.spec_sha256,
                workflow_manifest_sha256=state.manifest_sha256,
                input_manifest_relative_path=im_rel,
                input_manifest_sha256=im_sha,
                potcar_library_id=potcar_library_id,
                ordered_potcar_sequence=list(potcar_binding["ordered_potcar_sequence"]),
                incar_sha256=file_hashes["INCAR"],
                poscar_sha256=file_hashes["POSCAR"],
                kpoints_sha256=file_hashes["KPOINTS"],
            )
            artifact = prepare_derived_plan(
                output_root=self.config.security.output_root,
                profile_id=profile_id,
                profile=profile,
                potcar_library_id=potcar_library_id,
                potcar_library_path=library_path,
                resources=plan_resources,
                derived_input=binding,
                result_set=result_set,
            )
            run_ids.append(artifact.run_id)
            plans_out.append(
                {
                    "run_id": artifact.run_id,
                    "case_id": cid,
                    "schema_version": artifact.plan.schema_version,
                    "result_set": result_set,
                    "plan_path": plan_relative_path(artifact.run_id, "plan.json"),
                    "script_path": plan_relative_path(artifact.run_id, "run.sh"),
                    "plan_sha256": artifact.plan_sha256,
                    "script_sha256": artifact.script_sha256,
                    "ordered_potcar_sequence": list(binding.ordered_potcar_sequence),
                }
            )
        return {
            "ok": True,
            "workspace_id": workspace_id,
            "task_name": task_name,
            "profile_id": profile_id,
            "potcar_library_id": potcar_library_id,
            "result_set": result_set,
            "run_ids": run_ids,
            "plans": plans_out,
        }

    def reassign(
        self,
        source_run_id: str,
        *,
        target_profile_id: str,
        input_set_id: str | None = None,
        potcar_library_id: str | None = None,
        resources: dict[str, int] | None = None,
        result_set: Literal["basic", "dos", "band"] | None = None,
        reason: str | None = None,
        allow_active_source: bool = False,
        check_site: bool = False,
        check_potcar: bool = False,
        new_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a new unapproved plan bound to a target site from an immutable source plan."""
        if (
            type(allow_active_source) is not bool
            or type(check_site) is not bool
            or type(check_potcar) is not bool
        ):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Reassignment boolean flags are invalid.")
        clean_reason = _validate_reason(reason)
        if result_set is not None and (not isinstance(result_set, str) or result_set not in {"basic", "dos", "band"}):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The requested result set is invalid.")
        if new_run_id is not None and (
            not isinstance(new_run_id, str)
            or re.fullmatch(RUN_ID_PATTERN, new_run_id) is None
            or new_run_id == source_run_id
        ):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The new run id is invalid.")

        # Load the frozen source plan directly so deleted/edited source profiles never block reassignment.
        source_artifact = load_plan(self.config.security.output_root, source_run_id)
        source_plan = source_artifact.plan

        ro_ledger = ComputeLedger(self.config.home, read_only=True)
        source_job = ro_ledger.get_job(source_run_id)
        source_approval = ro_ledger.get_approval(source_run_id)
        if source_job is not None and source_job.profile_id != source_plan.profile_id:
            raise WorkbenchError(
                ErrorCode.COMPUTE_PLAN_CHANGED,
                "The local job record does not match the compute plan.",
            )

        source_receipt: dict[str, Any] | None = None
        if source_job is not None:
            source_state = source_job.state
            source_slurm_state = source_job.slurm_state
            source_exit_code = source_job.exit_code
            source_receipt = source_job.receipt
        elif source_approval is not None:
            source_state = "unknown" if source_approval[1] else "approved"
            source_slurm_state = None
            source_exit_code = None
        else:
            source_state = "planned"
            source_slurm_state = None
            source_exit_code = None

        if source_state == "completed":
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID,
                "Completed runs cannot be reassigned.",
                details={"source_run_id": source_run_id, "source_state": "completed"},
            )
        if source_state in _ACTIVE_REASSIGN_STATES and not allow_active_source:
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID,
                "Source run may still be active or unverified; verify terminal state or pass --allow-active-source.",
                details={
                    "source_run_id": source_run_id,
                    "source_state": source_state,
                    "requires_flag": "--allow-active-source",
                },
            )

        compute_config = self._compute_config()
        target_profile = profile_or_error(compute_config, target_profile_id)
        is_derived = source_plan.schema_version == "4.0"

        target_lib_path: str | None = None
        target_input_path: str | None = None
        if is_derived:
            assert source_plan.derived_input is not None
            if input_set_id is not None:
                raise WorkbenchError(
                    ErrorCode.ARGUMENT_INVALID,
                    "Use --potcar-library instead of --input-set when reassigning a schema-4.0 plan.",
                )
            resolved_potcar_lib = (
                potcar_library_id
                if potcar_library_id is not None
                else source_plan.derived_input.potcar_library_id
            )
            target_lib_path = potcar_library_or_error(target_profile, resolved_potcar_lib)
            target_input_id = resolved_potcar_lib
            target_digest = derived_config_digest(target_profile, resolved_potcar_lib)
        else:
            if potcar_library_id is not None or check_potcar:
                raise WorkbenchError(
                    ErrorCode.ARGUMENT_INVALID,
                    "--potcar-library and --check-potcar apply only to schema-4.0 derived plans.",
                )
            resolved_input_set = input_set_id if input_set_id is not None else source_plan.input_set_id
            target_input_path = input_set_or_error(target_profile, resolved_input_set)
            target_input_id = resolved_input_set
            target_digest = config_digest(target_profile, resolved_input_set)

        merged_resources = source_plan.resources.model_dump(mode="json")
        if resources is not None:
            if not isinstance(resources, dict) or set(resources) - _RESOURCE_KEYS:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown resource override field.")
            for key, value in resources.items():
                if value is not None:
                    merged_resources[key] = value
        try:
            target_resources = PlanResources(**merged_resources)
        except ValidationError:
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID,
                "The requested compute resources are invalid or exceed the configured limits.",
            ) from None
        validate_resources(target_profile, target_resources)

        source_result_set = result_set_for_schema(source_plan.schema_version, source_plan.result_set)
        target_result_set = result_set if result_set is not None else source_result_set

        if (
            target_profile_id == source_plan.profile_id
            and source_state in {"planned", "approved"}
            and target_input_id == source_plan.input_set_id
            and target_resources == source_plan.resources
            and target_result_set == source_result_set
            and target_digest == source_plan.config_digest
        ):
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID,
                "Reassignment target and parameters match the unsubmitted source plan; nothing changed.",
            )

        if is_derived:
            self._read_verified_derived_inputs(source_artifact)

        warnings: list[str] = []
        site_check_result: dict[str, Any] | None = None
        potcar_check_result: dict[str, Any] | None = None

        if check_site:
            site_check_result = self.check(target_profile_id, None if is_derived else target_input_id)
            if not site_check_result["ok"]:
                failed_checks = sorted(
                    name for name, outcome in site_check_result["checks"].items() if outcome != "ok"
                )
                raise WorkbenchError(
                    ErrorCode.COMPUTE_RESULT_INVALID,
                    "Target site preflight check failed; no reassignment plan was created.",
                    details={"profile_id": target_profile_id, "failed_checks": failed_checks},
                )

        if check_potcar and is_derived:
            assert source_plan.derived_input is not None
            unique_aliases = list(dict.fromkeys(source_plan.derived_input.ordered_potcar_sequence))
            potcar_check_result = self.check_potcar(target_profile_id, target_input_id, unique_aliases)
            if not potcar_check_result["ok"]:
                failed_aliases = sorted(
                    alias
                    for alias, info in potcar_check_result["aliases"].items()
                    if info.get("status") != "ok"
                )
                raise WorkbenchError(
                    ErrorCode.COMPUTE_RESULT_INVALID,
                    "Target POTCAR library check failed; no reassignment plan was created.",
                    details={
                        "profile_id": target_profile_id,
                        "potcar_library_id": target_input_id,
                        "library_ok": potcar_check_result["library_ok"],
                        "failed_aliases": failed_aliases,
                    },
                )
            source_meta = (
                source_receipt.get("potcar_metadata")
                if isinstance(source_receipt, dict)
                else None
            )
            if isinstance(source_meta, dict) and isinstance(source_meta.get("segments"), list):
                source_by_alias: dict[str, dict[str, Any]] = {}
                for seg in source_meta["segments"]:
                    if isinstance(seg, dict) and isinstance(seg.get("alias"), str):
                        source_by_alias.setdefault(seg["alias"], seg)
                for alias in unique_aliases:
                    src_seg = source_by_alias.get(alias)
                    tgt_info = potcar_check_result["aliases"].get(alias)
                    if src_seg is None or not isinstance(tgt_info, dict):
                        continue
                    diffs: list[str] = []
                    if src_seg.get("titel") != tgt_info.get("titel"):
                        diffs.append("titel")
                    if src_seg.get("sha256") != tgt_info.get("sha256"):
                        diffs.append("sha256")
                    if diffs:
                        warnings.append(
                            f"POTCAR alias {alias} differs from source receipt ({', '.join(diffs)}); "
                            "verify cross-site pseudopotential equivalence before approving."
                        )

        reassigned_at = utc_now()
        lineage = ReassignmentLineage(
            source_run_id=source_run_id,
            source_profile_id=source_plan.profile_id,
            source_input_set_id=source_plan.input_set_id,
            source_plan_sha256=source_artifact.plan_sha256,
            source_state=source_state,
            source_slurm_state=source_slurm_state,
            source_exit_code=source_exit_code,
            allow_active_source=allow_active_source and source_state in _ACTIVE_REASSIGN_STATES,
            potcar_checked=potcar_check_result is not None,
            site_checked=site_check_result is not None,
            reassigned_at=reassigned_at,
        )

        if is_derived:
            assert source_plan.derived_input is not None and target_lib_path is not None
            new_binding = source_plan.derived_input.model_copy(update={"potcar_library_id": target_input_id})
            new_artifact = prepare_derived_plan(
                output_root=self.config.security.output_root,
                profile_id=target_profile_id,
                profile=target_profile,
                potcar_library_id=target_input_id,
                potcar_library_path=target_lib_path,
                resources=target_resources,
                derived_input=new_binding,
                result_set=target_result_set,
                run_id=new_run_id,
                reassigned_from=lineage,
            )
        else:
            assert target_input_path is not None
            new_artifact = prepare_plan(
                output_root=self.config.security.output_root,
                profile_id=target_profile_id,
                profile=target_profile,
                input_set_id=target_input_id,
                input_set_path=target_input_path,
                resources=target_resources,
                result_set=target_result_set,
                run_id=new_run_id,
                reassigned_from=lineage,
            )

        record = ReassignmentRecord(
            new_run_id=new_artifact.run_id,
            source_run_id=source_run_id,
            source_profile_id=source_plan.profile_id,
            target_profile_id=target_profile_id,
            source_state=source_state,
            allow_active_source=lineage.allow_active_source,
            reason=clean_reason,
            created_at=reassigned_at,
        )
        try:
            self.ledger.record_reassignment(record)
        except Exception:
            cleanup_uncommitted_plan(new_artifact)
            raise

        if lineage.allow_active_source:
            warnings.append(
                f"Source run {source_run_id} was in state '{source_state}' and was NOT automatically cancelled; "
                "verify or cancel it manually on the original site to avoid duplicate runs."
            )
        elif source_state == "approved":
            warnings.append(
                f"Source run {source_run_id} still has an unconsumed local approval on '{source_plan.profile_id}'; "
                "avoid submitting the superseded run."
            )

        result: dict[str, Any] = {
            "ok": True,
            "source_run_id": source_run_id,
            "run_id": new_artifact.run_id,
            "profile_id": new_artifact.plan.profile_id,
            "input_set_id": new_artifact.plan.input_set_id,
            "schema_version": new_artifact.plan.schema_version,
            "result_set": target_result_set,
            "result_files": list(new_artifact.plan.result_files),
            "resources": new_artifact.plan.resources.model_dump(mode="json"),
            "job_name": new_artifact.plan.job_name,
            "plan_path": plan_relative_path(new_artifact.run_id, "plan.json"),
            "script_path": plan_relative_path(new_artifact.run_id, "run.sh"),
            "plan_sha256": new_artifact.plan_sha256,
            "script_sha256": new_artifact.script_sha256,
            "config_digest": new_artifact.plan.config_digest,
            "approval_required": True,
            "reassigned_from": lineage.model_dump(mode="json"),
            "reason": clean_reason,
            "warnings": warnings,
        }
        if new_artifact.plan.derived_input is not None:
            result["derived_input"] = new_artifact.plan.derived_input.model_dump(mode="json")
        if site_check_result is not None:
            result["site_check"] = site_check_result
        if potcar_check_result is not None:
            result["potcar_check"] = potcar_check_result
        return result

    def _plan_context(self, run_id: str) -> tuple[PlanArtifact, ComputeProfile, str]:
        artifact = load_plan(self.config.security.output_root, run_id)
        compute_config = self._compute_config()
        profile = compute_config.profiles.get(artifact.plan.profile_id)
        if profile is None:
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
        try:
            if artifact.plan.schema_version == "4.0":
                assert artifact.plan.derived_input is not None
                lib_id = artifact.plan.derived_input.potcar_library_id
                input_path = potcar_library_or_error(profile, lib_id)
                if derived_config_digest(profile, lib_id) != artifact.plan.config_digest:
                    raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
            else:
                input_path = input_set_or_error(profile, artifact.plan.input_set_id)
                if config_digest(profile, artifact.plan.input_set_id) != artifact.plan.config_digest:
                    raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
            if sha256_bytes(input_path.encode("utf-8")) != artifact.plan.input_set_path_sha256:
                raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
            validate_resources(profile, artifact.plan.resources)
        except WorkbenchError as exc:
            if exc.code == ErrorCode.COMPUTE_PLAN_CHANGED:
                raise
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED) from None
        expected_script = render_script(profile, artifact.plan.resources, run_id)
        if expected_script != artifact.script_bytes:
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
        return artifact, profile, input_path

    def _read_verified_derived_inputs(self, artifact: PlanArtifact) -> tuple[bytes, bytes, bytes]:
        from ..workflows.board import task_directory

        binding = artifact.plan.derived_input
        assert binding is not None
        output_root, task_dir, _paths = task_directory(self.config, binding.workspace_id, binding.task_name)
        im_rel = safe_relative_path(binding.input_manifest_relative_path)
        im_path = task_dir.joinpath(*im_rel.parts)
        case_dir = im_path.parent
        reject_link_chain(output_root, case_dir)
        if not case_dir.is_dir():
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
        if any(p.name.lower() == "potcar" or p.name.lower().startswith("potcar.") for p in case_dir.iterdir()):
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
        if is_link_like(im_path) or not im_path.is_file() or sha256_file(im_path) != binding.input_manifest_sha256:
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
        loaded: dict[str, bytes] = {}
        expected_map = {
            "INCAR": binding.incar_sha256,
            "POSCAR": binding.poscar_sha256,
            "KPOINTS": binding.kpoints_sha256,
        }
        for name, expected_sha in expected_map.items():
            fpath = case_dir / name
            if is_link_like(fpath) or not fpath.is_file():
                raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
            data = fpath.read_bytes()
            if sha256_bytes(data) != expected_sha:
                raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
            loaded[name] = data
        return loaded["INCAR"], loaded["POSCAR"], loaded["KPOINTS"]

    def approval_preview(self, run_id: str) -> dict[str, Any]:
        artifact, profile, _input_path = self._plan_context(run_id)
        try:
            script = artifact.script_bytes.decode("utf-8")
        except UnicodeError:
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED) from None
        preview: dict[str, Any] = {
            "run_id": artifact.run_id,
            "profile_id": artifact.plan.profile_id,
            "input_set_id": artifact.plan.input_set_id,
            "schema_version": artifact.plan.schema_version,
            "result_set": result_set_for_schema(artifact.plan.schema_version, artifact.plan.result_set),
            "result_files": list(artifact.plan.result_files),
            "result_limits": {
                "max_file_bytes": TRANSPORT_MAX_FILE_BYTES,
                "max_total_bytes": profile.max_result_bytes,
            },
            "resources": artifact.plan.resources.model_dump(mode="json"),
            "job_name": artifact.plan.job_name,
            "plan_path": plan_relative_path(artifact.run_id, "plan.json"),
            "script_path": plan_relative_path(artifact.run_id, "run.sh"),
            "plan_sha256": artifact.plan_sha256,
            "script_sha256": artifact.script_sha256,
            "config_digest": artifact.plan.config_digest,
            "script": script,
        }
        if artifact.plan.derived_input is not None:
            preview["derived_input"] = artifact.plan.derived_input.model_dump(mode="json")
        if artifact.plan.reassigned_from is not None:
            preview["reassigned_from"] = artifact.plan.reassigned_from.model_dump(mode="json")
            reassignment = ComputeLedger(self.config.home, read_only=True).get_reassignment(run_id)
            if reassignment is not None and reassignment.reason is not None:
                preview["reassignment_reason"] = reassignment.reason
        return preview

    def approve(
        self,
        run_id: str,
        *,
        expected_plan_sha256: str,
        expected_script_sha256: str,
    ) -> dict[str, Any]:
        artifact, _profile, _input_path = self._plan_context(run_id)
        if (
            artifact.plan_sha256 != expected_plan_sha256
            or artifact.script_sha256 != expected_script_sha256
        ):
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)
        approved_at = utc_now()
        record = ApprovalRecord(
            run_id=artifact.run_id,
            profile_id=artifact.plan.profile_id,
            input_set_id=artifact.plan.input_set_id,
            script_sha256=artifact.script_sha256,
            plan_sha256=artifact.plan_sha256,
            config_digest=artifact.plan.config_digest,
            resources=artifact.plan.resources,
            approved_at=approved_at,
        )
        if not self.ledger.record_approval(record):
            raise WorkbenchError(
                ErrorCode.COMPUTE_APPROVAL_REQUIRED,
                "This run already has a consumed approval and cannot be approved again.",
            )
        return {
            "run_id": artifact.run_id,
            "approved_at": approved_at,
            "plan_sha256": artifact.plan_sha256,
            "script_sha256": artifact.script_sha256,
        }

    def _verify_approval(self, approval: ApprovalRecord, artifact: PlanArtifact) -> None:
        if (
            approval.run_id != artifact.run_id
            or approval.profile_id != artifact.plan.profile_id
            or approval.input_set_id != artifact.plan.input_set_id
            or approval.script_sha256 != artifact.script_sha256
            or approval.plan_sha256 != artifact.plan_sha256
            or approval.config_digest != artifact.plan.config_digest
            or approval.resources != artifact.plan.resources
        ):
            raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, _PLAN_CHANGED)

    def _ensure_identity_files(self, profile: ComputeProfile) -> None:
        for path, label in (
            (profile.known_hosts, "known-hosts"),
            (profile.identity_file, "identity"),
        ):
            if path is None:
                continue
            try:
                available = path.is_file()
            except OSError:
                available = False
            if not available:
                raise WorkbenchError(
                    ErrorCode.CONFIG_INVALID, f"The configured SSH {label} file is unavailable."
                )

    def _adapter(self, profile: ComputeProfile) -> SlurmAdapter:
        try:
            return self._adapter_factory(profile)
        except WorkbenchError:
            raise
        except Exception:
            raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The SSH adapter is unavailable.") from None

    @staticmethod
    def _status_summary(job: JobRecord) -> dict[str, Any]:
        return {
            "run_id": job.run_id,
            "state": job.state,
            "slurm_state": job.slurm_state,
            "exit_code": job.exit_code,
            "observed_at": job.observed_at,
        }

    @staticmethod
    def _submit_summary(job: JobRecord) -> dict[str, Any]:
        receipt = job.receipt or {}
        summary: dict[str, Any] = {
            "run_id": job.run_id,
            "state": job.state,
            "job_id": receipt.get("job_id"),
            "cluster": receipt.get("cluster"),
            "slurm_state": job.slurm_state,
            "exit_code": job.exit_code,
            "observed_at": job.observed_at,
        }
        if "potcar_metadata" in receipt:
            summary["potcar_metadata"] = receipt["potcar_metadata"]
        return summary

    def submit(self, run_id: str) -> dict[str, Any]:
        artifact, profile, input_path = self._plan_context(run_id)
        stored = self.ledger.get_approval(run_id)
        if stored is None:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run requires a local approval.")
        approval, consumed = stored
        if consumed:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run was already submitted.")
        job = self.ledger.get_job(run_id)
        if job is not None and job.state != "approved":
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run was already submitted.")
        self._verify_approval(approval, artifact)
        derived_files: tuple[bytes, bytes, bytes] | None = None
        if artifact.plan.schema_version == "4.0":
            derived_files = self._read_verified_derived_inputs(artifact)
        self._ensure_identity_files(profile)
        adapter = self._adapter(profile)
        if self.ledger.claim_submission(run_id, approval) is None:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run was already submitted.")
        try:
            if derived_files is not None:
                assert artifact.plan.derived_input is not None
                incar, poscar, kpoints = derived_files
                receipt_value = adapter.submit_derived(
                    run_id,
                    input_path,
                    artifact.plan.derived_input.ordered_potcar_sequence,
                    incar,
                    poscar,
                    kpoints,
                    artifact.script_bytes,
                )
                receipt = _validate_receipt(receipt_value)
                meta = receipt.get("potcar_metadata")
                expected_seq = artifact.plan.derived_input.ordered_potcar_sequence
                if meta is None or [seg["alias"] for seg in meta["segments"]] != expected_seq:
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Remote POTCAR metadata does not match plan.")
            else:
                receipt_value = adapter.submit(run_id, input_path, artifact.script_bytes)
                receipt = _validate_receipt(receipt_value)
        except Exception:
            job = self.ledger.mark_unknown(run_id, ErrorCode.COMPUTE_SSH_FAILED, utc_now())
            if job.state in _TERMINAL_STATES:
                return self._submit_summary(job)
            raise WorkbenchError(
                ErrorCode.COMPUTE_SSH_FAILED,
                "The submission outcome is unknown; no automatic retry will occur. Run sync to recover.",
            ) from None
        job = self.ledger.mark_submitted(run_id, receipt, utc_now())
        return self._submit_summary(job)

    def sync(self, run_id: str) -> dict[str, Any]:
        _artifact, profile, _input_path = self._plan_context(run_id)
        job = self.ledger.get_job(run_id)
        if job is None:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run has no recorded submission.")
        if job.state == "approved" and job.receipt is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "This run has not been submitted.")
        if job.state in _TERMINAL_STATES and job.receipt is not None:
            return self._status_summary(job)
        self._ensure_identity_files(profile)
        adapter = self._adapter(profile)
        receipt = job.receipt
        if receipt is None:
            if job.state not in {"submitting", "unknown", "submitted"}:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "This run is not awaiting scheduler recovery.")
            try:
                recovered = adapter.recover(run_id)
            except WorkbenchError:
                raise
            except Exception:
                raise WorkbenchError(
                    ErrorCode.COMPUTE_SSH_FAILED, "The SSH query failed; the recorded state is preserved."
                ) from None
            if recovered is None:
                job = self.ledger.mark_unknown(run_id, None, utc_now())
                return self._status_summary(job)
            try:
                receipt = _validate_receipt(recovered)
            except WorkbenchError:
                job = self.ledger.mark_unknown(run_id, ErrorCode.COMPUTE_SSH_FAILED, utc_now())
                if job.state in _TERMINAL_STATES:
                    return self._status_summary(job)
                raise
            job = self.ledger.mark_submitted(run_id, receipt, utc_now())
            if job.state in _TERMINAL_STATES:
                return self._status_summary(job)
        try:
            status = _validate_status(adapter.status(run_id, receipt))
        except WorkbenchError:
            raise
        except Exception:
            raise WorkbenchError(
                ErrorCode.COMPUTE_SSH_FAILED, "The SSH query failed; the recorded state is preserved."
            ) from None
        observed_at = utc_now()
        job = self.ledger.update_status(
            run_id,
            status["state"],
            status["slurm_state"],
            status["exit_code"],
            observed_at,
        )
        result = self._status_summary(job)
        if "queue" in status and job.state == "queued" and job.slurm_state == "PENDING":
            result["queue"] = status["queue"].summary(observed_at)
        return result

    def watch(
        self,
        run_id: str,
        *,
        interval_seconds: int,
        timeout_minutes: int,
        fetch_results: bool = False,
        on_observation: Callable[[dict[str, Any], dict[str, Any] | None], None] | None = None,
        on_retry: Callable[[], None] | None = None,
        on_fetch_retry: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Follow one submitted run using the existing sync and fetch gates."""
        def notify_retry(_run_id: str, stage: _WatchStage) -> None:
            notify = on_retry if stage == "query" else on_fetch_retry
            if notify is not None:
                notify()

        run, = self._watch_runs(
            (run_id,),
            interval_seconds=interval_seconds,
            timeout_minutes=timeout_minutes,
            fetch_results=fetch_results,
            on_observation=on_observation,
            on_retry=notify_retry,
        )
        if run.error is not None:
            raise run.error
        return run.summary()

    def watch_many(
        self,
        run_ids: Sequence[str],
        *,
        interval_seconds: int,
        timeout_minutes: int,
        fetch_results: bool = False,
        on_observation: Callable[[dict[str, Any], dict[str, Any] | None], None] | None = None,
        on_retry: Callable[[str, _WatchStage], None] | None = None,
    ) -> dict[str, Any]:
        """Follow an explicit group of runs in one foreground watch window."""
        if not 2 <= len(run_ids) <= _MAX_WATCH_RUNS:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Provide 2 to {_MAX_WATCH_RUNS} run IDs.")
        if any(not isinstance(run_id, str) or not re.fullmatch(RUN_ID_PATTERN, run_id) for run_id in run_ids):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Each run ID must be 32 lowercase hexadecimal characters.")
        if len(set(run_ids)) != len(run_ids):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Run IDs must be distinct.")

        runs = self._watch_runs(
            run_ids,
            interval_seconds=interval_seconds,
            timeout_minutes=timeout_minutes,
            fetch_results=fetch_results,
            on_observation=on_observation,
            on_retry=on_retry,
        )
        summaries = [
            {
                "run_id": run.run_id,
                **run.summary(),
                "error": run.error.as_public_dict() if run.error is not None else None,
            }
            for run in runs
        ]
        outcomes = {summary["outcome"] for summary in summaries}
        if "error" in outcomes:
            outcome = "error"
        else:
            outcome = "timeout" if "timeout" in outcomes else "terminal"
        return {"outcome": outcome, "runs": summaries}

    def _watch_runs(
        self,
        run_ids: Sequence[str],
        *,
        interval_seconds: int,
        timeout_minutes: int,
        fetch_results: bool,
        on_observation: Callable[[dict[str, Any], dict[str, Any] | None], None] | None,
        on_retry: Callable[[str, _WatchStage], None] | None,
    ) -> list[_WatchedRun]:
        if type(interval_seconds) is not int or interval_seconds < 60:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The watch interval must be at least 60 seconds.")
        if type(timeout_minutes) is not int or not 1 <= timeout_minutes <= 10_080:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The watch timeout must be 1 to 10080 minutes.")

        deadline = time.monotonic() + timeout_minutes * 60

        def attempt(run: _WatchedRun, stage: _WatchStage) -> dict[str, Any] | None:
            operation = self.sync if stage == "query" else self.fetch
            try:
                result = operation(run.run_id)
            except WorkbenchError as exc:
                # Keep the public failure without retaining the transfer traceback and its buffers.
                run.error = WorkbenchError(exc.code, exc.message, details=exc.details)
                run.failures += 1
                retryable = exc.code == ErrorCode.COMPUTE_SSH_FAILED or (
                    stage == "query" and exc.code == ErrorCode.COMPUTE_STATUS_UNAVAILABLE
                )
                run.finished = (
                    not retryable
                    or run.failures >= 3
                    or interval_seconds >= deadline - time.monotonic()
                )
                if not run.finished and on_retry is not None:
                    on_retry(run.run_id, stage)
                return None
            run.error = None
            run.failures = 0
            return result

        runs = [_WatchedRun(run_id) for run_id in run_ids]
        pending = runs
        while pending:
            for run in pending:
                if time.monotonic() >= deadline:
                    return runs
                if not run.terminal:
                    observation = attempt(run, "query")
                    if observation is None:
                        continue
                    reminder = run.record_observation(observation)
                    if on_observation is not None:
                        on_observation(observation, reminder)
                    if not run.terminal:
                        continue
                if fetch_results:
                    run.result = attempt(run, "fetch")
                    if run.result is None:
                        continue
                run.finished = True

            pending = [run for run in pending if not run.finished]
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0:
                break
            time.sleep(min(interval_seconds, remaining))
        return runs

    def fetch(self, run_id: str) -> dict[str, Any]:
        artifact, profile, _input_path = self._plan_context(run_id)
        job = self.ledger.get_job(run_id)
        if job is None or job.receipt is None or job.state not in _TERMINAL_STATES:
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID, "fetch requires a confirmed terminal job state."
            )
        stored = self.ledger.get_approval(run_id)
        if stored is None:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run has no recorded approval.")
        approval, consumed = stored
        if not consumed:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run has not consumed its approval.")
        self._verify_approval(approval, artifact)
        root = results_root(self.config.security.output_root)
        target = root / run_id
        if target.exists():
            summary = self._verify_result(root, target, artifact, job)
            # A prior publication may have failed after the artifacts were
            # verified but before the ledger was updated. Re-verifying an
            # existing result makes the local status converge without network.
            self.ledger.record_result(job.run_id, summary, utc_now())
            return summary
        self._ensure_identity_files(profile)
        adapter = self._adapter(profile)
        return self._download(adapter, profile, artifact, job)

    def verify_published_result(self, run_id: str) -> dict[str, Any]:
        """Verify one already-published result using only local read access."""
        artifact = load_plan(self.config.security.output_root, run_id)
        ledger = ComputeLedger(self.config.home, read_only=True)
        job = ledger.get_job(run_id)
        if (
            job is None
            or job.run_id != run_id
            or job.profile_id != artifact.plan.profile_id
            or job.state not in _TERMINAL_STATES
            or job.receipt is None
        ):
            raise WorkbenchError(
                ErrorCode.COMPUTE_RESULT_INVALID,
                "The published result has no matching terminal job record.",
            )
        try:
            receipt = _validate_receipt(job.receipt)
        except WorkbenchError:
            raise WorkbenchError(
                ErrorCode.COMPUTE_RESULT_INVALID,
                "The published result has no valid local job receipt.",
            ) from None

        stored = ledger.get_approval(run_id)
        if stored is None:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run has no recorded approval.")
        approval, consumed = stored
        if not consumed:
            raise WorkbenchError(ErrorCode.COMPUTE_APPROVAL_REQUIRED, "This run has not consumed its approval.")
        self._verify_approval(approval, artifact)

        root = results_root(self.config.security.output_root, create=False)
        result_dir = root / run_id
        summary = self._verify_result(root, result_dir, artifact, job)
        relative_manifest_path = summary["manifest_path"]
        summary.update(
            {
                "profile_id": artifact.plan.profile_id,
                "input_set_id": artifact.plan.input_set_id,
                "job_id": receipt["job_id"],
                "cluster": receipt.get("cluster"),
                "schema_version": artifact.plan.schema_version,
                "result_set": result_set_for_schema(artifact.plan.schema_version, artifact.plan.result_set),
                "plan_sha256": artifact.plan_sha256,
                "config_digest": artifact.plan.config_digest,
                "plan_dir": str(artifact.plan_path.parent),
                "result_dir": str(result_dir),
                "manifest_path": str(result_dir / "manifest.json"),
                "manifest_relative_path": relative_manifest_path,
            }
        )
        return summary

    def verify_scan_input(self, run_id: str) -> dict[str, Any]:
        """Check one allowed, successfully completed scan input without writes."""
        require_allowed_result(self.config, run_id)
        summary = self.verify_published_result(run_id)
        require_completed_result(summary, run_id)
        return summary

    def _download(
        self,
        adapter: SlurmAdapter,
        profile: ComputeProfile,
        artifact: PlanArtifact,
        job: JobRecord,
    ) -> dict[str, Any]:
        root = staging_root(self.config.security.output_root)
        staging = root / f"{job.run_id}-{uuid4().hex}"
        try:
            staging.mkdir()
        except FileExistsError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create a result staging directory.") from None
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create a result staging directory.") from None
        try:
            files: list[ResultFile] = []
            missing: list[str] = []
            unfetched: list[str] = []
            remaining = profile.max_result_bytes
            result_files = artifact.plan.result_files
            for index, name in enumerate(result_files):
                if remaining <= 0:
                    # The aggregate quota is exhausted, so these files were
                    # never probed. They are distinct from confirmed absence
                    # and must not be recorded as missing remote files.
                    unfetched.extend(result_files[index:])
                    break
                request_limit = min(remaining, TRANSPORT_MAX_FILE_BYTES)
                try:
                    data = adapter.fetch(job.run_id, name, request_limit)
                except WorkbenchError:
                    raise
                except Exception:
                    raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "The result transfer failed.") from None
                if data is None:
                    missing.append(name)
                    continue
                if not isinstance(data, bytes) or len(data) > request_limit:
                    raise WorkbenchError(
                        ErrorCode.COMPUTE_RESULT_INVALID,
                        "The transferred result is invalid or exceeds the configured limit.",
                    )
                target = staging / name
                try:
                    with target.open("xb") as handle:
                        handle.write(data)
                except OSError:
                    raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write a result file.") from None
                digest = sha256_bytes(data)
                try:
                    readback = sha256_file(target)
                except WorkbenchError:
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result read-back failed.") from None
                if readback != digest or target.stat().st_size != len(data):
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result read-back failed.")
                files.append(ResultFile(name=name, sha256=digest, size_bytes=len(data)))
                remaining -= len(data)
            if not files:
                raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "No allowed result files were available.")
            manifest = ResultManifest(
                schema_version=artifact.plan.schema_version,
                run_id=job.run_id,
                profile_id=artifact.plan.profile_id,
                input_set_id=artifact.plan.input_set_id,
                job_id=job.receipt["job_id"],
                cluster=job.receipt.get("cluster"),
                state=job.state,
                slurm_state=job.slurm_state,
                exit_code=job.exit_code,
                observed_at=job.observed_at or utc_now(),
                fetched_at=utc_now(),
                status="partial" if (missing or unfetched) else "complete",
                plan_sha256=artifact.plan_sha256,
                config_digest=artifact.plan.config_digest,
                workbench_version=WORKBENCH_VERSION,
                files=files,
                missing_files=missing,
                unfetched_files=unfetched,
                total_bytes=sum(item.size_bytes for item in files),
                result_set=artifact.plan.result_set if artifact.plan.schema_version == "4.0" else None,
                potcar_metadata=(
                    job.receipt.get("potcar_metadata") if artifact.plan.schema_version == "4.0" and job.receipt else None
                ),
            )
            dumped_manifest = manifest.model_dump(mode="json")
            if manifest.schema_version != "4.0":
                dumped_manifest.pop("result_set", None)
                dumped_manifest.pop("potcar_metadata", None)
            manifest_bytes = (
                json.dumps(dumped_manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            ).encode("utf-8")
            manifest_path = staging / "manifest.json"
            try:
                with manifest_path.open("xb") as handle:
                    handle.write(manifest_bytes)
            except OSError:
                raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write the result manifest.") from None
            try:
                if sha256_file(manifest_path) != sha256_bytes(manifest_bytes):
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result manifest read-back failed.")
            except WorkbenchError:
                raise
            self._verify_result(root, staging, artifact, job, manifest=manifest)
            destination_root = results_root(self.config.security.output_root)
            destination = destination_root / job.run_id
            return self._publish_verified_directory(
                staging, destination_root, destination, artifact, job
            )
        except BaseException:
            self._cleanup(staging)
            raise

    def _publish_verified_directory(
        self,
        staging: Path,
        destination_root: Path,
        destination: Path,
        artifact: PlanArtifact,
        job: JobRecord,
    ) -> dict[str, Any]:
        """Publish the verified staging directory with one no-replace rename.

        The destination contains a complete manifest before it becomes visible.
        A process stop before the rename cannot leave an incomplete final
        directory; it leaves only an unreferenced staging directory.
        """
        try:
            _rename_directory_no_replace(staging, destination)
        except FileExistsError:
            self._cleanup(staging)
            summary = self._verify_result(destination_root, destination, artifact, job)
            self.ledger.record_result(job.run_id, summary, utc_now())
            return summary
        except OSError:
            raise WorkbenchError(
                ErrorCode.CONFIG_WRITE_FAILED, "Could not publish the result directory."
            ) from None
        summary = self._verify_result(destination_root, destination, artifact, job)
        self.ledger.record_result(job.run_id, summary, utc_now())
        return summary

    @staticmethod
    def _cleanup(path: Path) -> None:
        if is_link_like(path):
            return
        try:
            shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass

    def _verify_result(
        self,
        root: Path,
        directory: Path,
        artifact: PlanArtifact,
        job: JobRecord,
        *,
        manifest: ResultManifest | None = None,
    ) -> dict[str, Any]:
        if is_link_like(directory):
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Result paths must not use links.")
        if not directory.is_dir():
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result directory is invalid.")
        reject_link_chain(root, directory)
        if manifest is None:
            manifest_path = directory / "manifest.json"
            if is_link_like(manifest_path):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Result paths must not use links.")
            if not manifest_path.is_file():
                raise WorkbenchError(
                    ErrorCode.COMPUTE_RESULT_INVALID, "The published result has no verifiable manifest."
                )
            raw = _read_bounded(manifest_path, _MANIFEST_MAX_BYTES)
            try:
                manifest = ResultManifest.model_validate_json(raw)
            except ValidationError:
                raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result manifest is invalid.") from None
        if (
            manifest.run_id != job.run_id
            or manifest.schema_version != artifact.plan.schema_version
            or manifest.result_set != artifact.plan.result_set
            or (
                set(item.name for item in manifest.files)
                | set(manifest.missing_files)
                | set(manifest.unfetched_files)
            )
            != set(artifact.plan.result_files)
            or manifest.job_id != job.receipt["job_id"]
            or manifest.cluster != job.receipt.get("cluster")
            or manifest.plan_sha256 != artifact.plan_sha256
            or manifest.config_digest != artifact.plan.config_digest
            or manifest.profile_id != artifact.plan.profile_id
            or manifest.input_set_id != artifact.plan.input_set_id
            or manifest.state != job.state
            or manifest.slurm_state != job.slurm_state
            or manifest.exit_code != job.exit_code
        ):
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "The result manifest is not bound to this job.")
        for item in manifest.files:
            path = directory / item.name
            if is_link_like(path):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Result paths must not use links.")
            if not path.is_file():
                raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A published result file is missing.")
            try:
                if path.stat().st_size != item.size_bytes or sha256_file(path) != item.sha256:
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A published result file failed verification.")
            except WorkbenchError:
                raise
            except OSError:
                raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A published result file is unreadable.") from None
        summary_out: dict[str, Any] = {
            "run_id": manifest.run_id,
            "result_path": result_relative_path(manifest.run_id),
            "manifest_path": result_relative_path(manifest.run_id, "manifest.json"),
            "schema_version": manifest.schema_version,
            "result_set": result_set_for_schema(manifest.schema_version, manifest.result_set),
            "status": manifest.status,
            "state": manifest.state,
            "slurm_state": manifest.slurm_state,
            "exit_code": manifest.exit_code,
            "observed_at": manifest.observed_at,
            "total_bytes": manifest.total_bytes,
            "files": [
                {"name": item.name, "sha256": item.sha256, "size_bytes": item.size_bytes}
                for item in manifest.files
            ],
            "missing_files": list(manifest.missing_files),
            "unfetched_files": list(manifest.unfetched_files),
        }
        if manifest.schema_version == "4.0" and manifest.potcar_metadata is not None:
            summary_out["potcar_metadata"] = manifest.potcar_metadata
        return summary_out
