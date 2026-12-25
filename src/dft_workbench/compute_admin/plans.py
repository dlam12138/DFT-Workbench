"""Offline Slurm plan generation and strict plan loading.

The generated ``run.sh`` is a fixed template. Model input supplies only bounded
integers and registered aliases; there is no command, environment, argv, or
template override. The exact script bytes hashed here are the bytes later
approved and handed to the SSH adapter.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field, ValidationError, field_validator, model_validator

from ..core.errors import ErrorCode, WorkbenchError
from ..core.runtime import WORKBENCH_VERSION
from .config import (
    ID_PATTERN,
    MAX_MEMORY_MIB_PER_NODE,
    MAX_MPI_RANKS,
    MAX_NODES,
    MAX_THREADS_PER_RANK,
    MAX_WALLTIME_MIN,
    ComputeProfile,
    StrictModel,
    config_digest,
    derived_config_digest,
)
from .paths import is_link_like, plan_relative_path, plans_root, reject_link_chain

RUN_ID_PATTERN = r"^[0-9a-f]{32}$"
_RUN_ID_RE = re.compile(RUN_ID_PATTERN)
_SHA_RE = r"^[0-9a-f]{64}$"
PLAN_MAX_BYTES = 262_144
SCRIPT_MAX_BYTES = 65_536
# The SSH transport accepts one fetch request up to this many bytes. Aggregates
# may be configured larger, so every per-file request must be capped here too.
TRANSPORT_MAX_FILE_BYTES = 512 * 1024 * 1024

RESULT_FILES: tuple[str, ...] = (
    "INCAR",
    "POSCAR",
    "KPOINTS",
    "CONTCAR",
    "OUTCAR",
    "OSZICAR",
    "vasprun.xml",
)
DOS_RESULT_FILES: tuple[str, ...] = (*RESULT_FILES, "DOSCAR")
BAND_RESULT_FILES: tuple[str, ...] = (*RESULT_FILES, "EIGENVAL", "PROCAR")
RESULT_SET_FILES: dict[str, tuple[str, ...]] = {
    "basic": RESULT_FILES,
    "dos": DOS_RESULT_FILES,
    "band": BAND_RESULT_FILES,
}
RESULT_SET_SCHEMA_VERSION: dict[str, str] = {
    "basic": "1.0",
    "dos": "2.0",
    "band": "3.0",
}
SCHEMA_VERSION_RESULT_SET: dict[str, str] = {
    schema_version: result_set for result_set, schema_version in RESULT_SET_SCHEMA_VERSION.items()
}


def result_set_for_schema(schema_version: str, result_set: str | None = None) -> str:
    if schema_version == "4.0":
        if not isinstance(result_set, str) or result_set not in RESULT_SET_FILES:
            raise ValueError("Schema 4.0 requires an explicit valid result set.")
        return result_set
    try:
        return SCHEMA_VERSION_RESULT_SET[schema_version]
    except (KeyError, TypeError):
        raise ValueError("Unsupported compute result schema version.") from None


def result_files_for_schema(schema_version: str, result_set: str | None = None) -> tuple[str, ...]:
    return RESULT_SET_FILES[result_set_for_schema(schema_version, result_set)]


class DerivedPlanBinding(StrictModel):
    workspace_id: str = Field(pattern=ID_PATTERN)
    task_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    case_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,47}$")
    spec_sha256: str = Field(pattern=_SHA_RE)
    workflow_manifest_sha256: str = Field(pattern=_SHA_RE)
    input_manifest_relative_path: str = Field(min_length=1, max_length=256)
    input_manifest_sha256: str = Field(pattern=_SHA_RE)
    potcar_library_id: str = Field(pattern=ID_PATTERN)
    ordered_potcar_sequence: list[str] = Field(min_length=1, max_length=32)
    incar_sha256: str = Field(pattern=_SHA_RE)
    poscar_sha256: str = Field(pattern=_SHA_RE)
    kpoints_sha256: str = Field(pattern=_SHA_RE)


class PlanResources(StrictModel):
    nodes: int = Field(ge=1, le=MAX_NODES, strict=True)
    mpi_ranks: int = Field(ge=1, le=MAX_MPI_RANKS, strict=True)
    threads_per_rank: int = Field(ge=1, le=MAX_THREADS_PER_RANK, strict=True)
    memory_mib_per_node: int = Field(ge=1, le=MAX_MEMORY_MIB_PER_NODE, strict=True)
    walltime_min: int = Field(ge=1, le=MAX_WALLTIME_MIN, strict=True)


_SOURCE_STATES = Literal[
    "planned",
    "approved",
    "submitting",
    "submitted",
    "queued",
    "running",
    "failed",
    "unknown",
]


class ReassignmentLineage(StrictModel):
    source_run_id: str = Field(pattern=RUN_ID_PATTERN)
    source_profile_id: str = Field(pattern=ID_PATTERN)
    source_input_set_id: str = Field(pattern=ID_PATTERN)
    source_plan_sha256: str = Field(pattern=_SHA_RE)
    source_state: _SOURCE_STATES
    source_slurm_state: str | None = Field(default=None, min_length=1, max_length=64)
    source_exit_code: str | None = Field(default=None, pattern=r"^[0-9]{1,10}:[0-9]{1,10}$")
    allow_active_source: bool = False
    potcar_checked: bool = False
    site_checked: bool = False
    reassigned_at: str = Field(min_length=20, max_length=40)

    @field_validator("source_slurm_state")
    @classmethod
    def _validate_slurm_state(cls, value: str | None) -> str | None:
        if value is not None and any(ord(ch) < 32 or ord(ch) > 126 for ch in value):
            raise ValueError("source_slurm_state must be printable ASCII")
        return value


class ComputePlan(StrictModel):
    schema_version: Literal["1.0", "2.0", "3.0", "4.0"] = "1.0"
    run_id: str = Field(pattern=RUN_ID_PATTERN)
    workbench_version: str
    created_at: str = Field(min_length=20, max_length=40)
    profile_id: str = Field(pattern=ID_PATTERN)
    input_set_id: str = Field(pattern=ID_PATTERN)
    input_set_path_sha256: str = Field(pattern=_SHA_RE)
    config_digest: str = Field(pattern=_SHA_RE)
    resources: PlanResources
    job_name: str = Field(pattern=r"^dftw-[0-9a-f]{32}$")
    script_sha256: str = Field(pattern=_SHA_RE)
    result_files: list[str]
    result_set: Literal["basic", "dos", "band"] | None = None
    derived_input: DerivedPlanBinding | None = None
    reassigned_from: ReassignmentLineage | None = None

    @model_validator(mode="after")
    def _fixed_bindings(self) -> ComputePlan:
        if self.job_name != f"dftw-{self.run_id}":
            raise ValueError("job name must be derived from the run id")
        if self.reassigned_from is not None and self.reassigned_from.source_run_id == self.run_id:
            raise ValueError("reassigned_from.source_run_id must differ from run_id")
        if self.schema_version == "4.0":
            if self.derived_input is None or self.result_set is None:
                raise ValueError("schema 4.0 requires derived_input and result_set")
            if self.input_set_id != self.derived_input.potcar_library_id:
                raise ValueError("schema 4.0 input_set_id must match derived_input.potcar_library_id")
            expected = result_files_for_schema(self.schema_version, self.result_set)
        else:
            if self.derived_input is not None or self.result_set is not None:
                raise ValueError("derived_input and result_set are only valid for schema 4.0")
            expected = result_files_for_schema(self.schema_version)
        if self.result_files != list(expected):
            raise ValueError("result file set does not match the plan schema")
        return self


@dataclass(frozen=True)
class PlanArtifact:
    plan: ComputePlan
    plan_bytes: bytes
    script_bytes: bytes
    plan_path: Path
    script_path: Path

    @property
    def run_id(self) -> str:
        return self.plan.run_id

    @property
    def plan_sha256(self) -> str:
        return sha256_bytes(self.plan_bytes)

    @property
    def script_sha256(self) -> str:
        return sha256_bytes(self.script_bytes)


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def validate_resources(profile: ComputeProfile, resources: PlanResources) -> None:
    """Re-check plan resources against the current profile limits."""
    if (
        resources.nodes > profile.max_nodes
        or resources.mpi_ranks > profile.max_mpi_ranks
        or resources.threads_per_rank > profile.max_threads_per_rank
        or resources.memory_mib_per_node > profile.max_memory_mib_per_node
        or resources.walltime_min > profile.max_walltime_min
        or resources.mpi_ranks < resources.nodes
    ):
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID,
            "The requested compute resources are invalid or exceed the configured limits.",
        )


def render_script(profile: ComputeProfile, resources: PlanResources, run_id: str) -> bytes:
    """Render the fixed Slurm template; only typed values are interpolated."""
    lines = [
        "#!/bin/bash",
        "# Generated by DFT Workbench. Fixed template; regenerate instead of editing.",
        f"#SBATCH --job-name=dftw-{run_id}",
        f"#SBATCH --nodes={resources.nodes}",
        f"#SBATCH --ntasks={resources.mpi_ranks}",
        f"#SBATCH --cpus-per-task={resources.threads_per_rank}",
        f"#SBATCH --mem={resources.memory_mib_per_node}M",
        f"#SBATCH --time={resources.walltime_min}",
        "#SBATCH --no-requeue",
        f"#SBATCH --partition={profile.partition}",
    ]
    if profile.account is not None:
        lines.append(f"#SBATCH --account={profile.account}")
    lines.extend(
        [
            "#SBATCH --output=slurm-%j.out",
            "#SBATCH --error=slurm-%j.err",
            "set -euo pipefail",
            f"export OMP_NUM_THREADS={resources.threads_per_rank}",
        ]
    )
    if profile.env_setup_script is not None:
        lines.extend(
            [
                "dftw_run_dir=$PWD",
                "set +u",
                "unset SETVARS_COMPLETED",
                f'source "{profile.env_setup_script}"',
                "set -u",
                'cd "$dftw_run_dir"',
            ]
        )
    if profile.stack_limit is not None:
        lines.append(f"ulimit -S -s {profile.stack_limit}")
    if profile.mpi_launcher == "srun":
        launch_cmd = (
            f'srun --ntasks={resources.mpi_ranks} --cpus-per-task={resources.threads_per_rank} '
            f'--exact "{profile.vasp_executable}"'
        )
    else:
        launch_cmd = f'mpirun -np {resources.mpi_ranks} "{profile.vasp_executable}"'
    if profile.accounting_mode == "sacct":
        lines.extend([launch_cmd, ""])
    else:
        lines.extend(
            [
                "set +e",
                launch_cmd,
                "dftw_rc=$?",
                "set -e",
                (
                    f"printf 'DFTW-SLURM-EXIT-1\\nrun_id={run_id}\\njob_id=%s\\nexit_code=%d:0\\n' "
                    '"${SLURM_JOB_ID:-}" "$dftw_rc" > .dftw.exit.tmp'
                ),
                "mv .dftw.exit.tmp dftw.exit",
                'exit "$dftw_rc"',
                "",
            ]
        )
    return "\n".join(lines).encode("utf-8")


def _write_exclusive(path: Path, content: bytes) -> None:
    try:
        with path.open("xb") as handle:
            handle.write(content)
    except FileExistsError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A compute plan file already exists.") from None
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write the compute plan.") from None


def _serialize_plan(plan: ComputePlan) -> bytes:
    dumped = plan.model_dump(mode="json")
    if plan.schema_version != "4.0":
        dumped.pop("result_set", None)
        dumped.pop("derived_input", None)
    if plan.reassigned_from is None:
        dumped.pop("reassigned_from", None)
    return (json.dumps(dumped, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def prepare_plan(
    *,
    output_root: Path,
    profile_id: str,
    profile: ComputeProfile,
    input_set_id: str,
    input_set_path: str,
    resources: PlanResources,
    result_set: Literal["basic", "dos", "band"] = "basic",
    run_id: str | None = None,
    reassigned_from: ReassignmentLineage | None = None,
) -> PlanArtifact:
    """Write ``run.sh`` and ``plan.json`` in a new exclusive plan directory."""
    if run_id is None:
        run_id = uuid4().hex
    if _RUN_ID_RE.fullmatch(run_id) is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The run id is invalid.")
    if not isinstance(result_set, str) or result_set not in RESULT_SET_FILES:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The requested result set is invalid.")
    validate_resources(profile, resources)
    script = render_script(profile, resources, run_id)
    script_sha256 = sha256_bytes(script)
    plan = ComputePlan(
        schema_version=RESULT_SET_SCHEMA_VERSION[result_set],
        run_id=run_id,
        workbench_version=WORKBENCH_VERSION,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        profile_id=profile_id,
        input_set_id=input_set_id,
        input_set_path_sha256=sha256_bytes(input_set_path.encode("utf-8")),
        config_digest=config_digest(profile, input_set_id),
        resources=resources,
        job_name=f"dftw-{run_id}",
        script_sha256=script_sha256,
        result_files=list(RESULT_SET_FILES[result_set]),
        reassigned_from=reassigned_from,
    )
    plan_bytes = _serialize_plan(plan)

    return _persist_plan(output_root, plan, plan_bytes, script)


def prepare_derived_plan(
    *,
    output_root: Path,
    profile_id: str,
    profile: ComputeProfile,
    potcar_library_id: str,
    potcar_library_path: str,
    resources: PlanResources,
    derived_input: DerivedPlanBinding,
    result_set: Literal["basic", "dos", "band"] = "basic",
    run_id: str | None = None,
    reassigned_from: ReassignmentLineage | None = None,
) -> PlanArtifact:
    """Write a schema-4.0 derived-input ``plan.json`` and ``run.sh`` in an exclusive plan directory."""
    if run_id is None:
        run_id = uuid4().hex
    if _RUN_ID_RE.fullmatch(run_id) is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The run id is invalid.")
    if not isinstance(result_set, str) or result_set not in RESULT_SET_FILES:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The requested result set is invalid.")
    validate_resources(profile, resources)
    script = render_script(profile, resources, run_id)
    script_sha256 = sha256_bytes(script)
    plan = ComputePlan(
        schema_version="4.0",
        run_id=run_id,
        workbench_version=WORKBENCH_VERSION,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        profile_id=profile_id,
        input_set_id=potcar_library_id,
        input_set_path_sha256=sha256_bytes(potcar_library_path.encode("utf-8")),
        config_digest=derived_config_digest(profile, potcar_library_id),
        resources=resources,
        job_name=f"dftw-{run_id}",
        script_sha256=script_sha256,
        result_files=list(RESULT_SET_FILES[result_set]),
        result_set=result_set,
        derived_input=derived_input,
        reassigned_from=reassigned_from,
    )
    plan_bytes = _serialize_plan(plan)
    return _persist_plan(output_root, plan, plan_bytes, script)


def cleanup_uncommitted_plan(artifact: PlanArtifact) -> None:
    """Remove a newly written plan directory only if its bytes are unchanged."""
    for path, content in ((artifact.script_path, artifact.script_bytes), (artifact.plan_path, artifact.plan_bytes)):
        try:
            if not is_link_like(path) and path.is_file() and _read_bounded(path, len(content)) == content:
                path.unlink()
        except (OSError, WorkbenchError):
            pass
    try:
        artifact.plan_path.parent.rmdir()
    except OSError:
        pass


def _persist_plan(output_root: Path, plan: ComputePlan, plan_bytes: bytes, script: bytes) -> PlanArtifact:
    run_id = plan.run_id
    root = plans_root(output_root)
    plan_dir = root / run_id
    try:
        plan_dir.mkdir()
    except FileExistsError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A compute plan with this run id already exists.") from None
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create the compute plan directory.") from None

    script_path = plan_dir / "run.sh"
    plan_path = plan_dir / "plan.json"
    # Byte equality against the content this call intended to write is the only
    # thing cleanup may delete; a concurrently replaced file is left in place.
    created: list[tuple[Path, bytes]] = [(script_path, script), (plan_path, plan_bytes)]
    try:
        _write_exclusive(script_path, script)
        _write_exclusive(plan_path, plan_bytes)
        try:
            os.chmod(script_path, 0o755)
        except OSError:
            pass
    except WorkbenchError:
        # Remove only files whose bytes are still exactly the ones written by
        # this call. A concurrent replacement is left untouched.
        for path, content in created:
            try:
                if not is_link_like(path) and path.is_file() and _read_bounded(path, len(content)) == content:
                    path.unlink()
            except (OSError, WorkbenchError):
                pass
        try:
            plan_dir.rmdir()
        except OSError:
            pass
        raise
    return PlanArtifact(
        plan=plan,
        plan_bytes=plan_bytes,
        script_bytes=script,
        plan_path=plan_path,
        script_path=script_path,
    )


def _read_bounded(path: Path, limit: int) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise WorkbenchError(
            ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is unreadable or has changed."
        ) from None
    if len(data) > limit:
        raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is invalid or has changed.")
    return data


def load_plan(output_root: Path, run_id: str) -> PlanArtifact:
    """Load and verify a plan; any inconsistency is a plan-change failure."""
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The run id is invalid.")
    root = plans_root(output_root, create=False)
    plan_dir = root / run_id
    try:
        reject_link_chain(root, plan_dir)
    except WorkbenchError as exc:
        if exc.code == ErrorCode.PATH_SYMLINK_DENIED:
            raise
        raise WorkbenchError(ErrorCode.COMPUTE_JOB_NOT_FOUND, "No compute plan exists for this run.") from None
    if not plan_dir.is_dir():
        raise WorkbenchError(ErrorCode.COMPUTE_JOB_NOT_FOUND, "No compute plan exists for this run.")
    plan_path = plan_dir / "plan.json"
    script_path = plan_dir / "run.sh"
    if is_link_like(plan_path) or is_link_like(script_path):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Compute plan files must not use links.")
    if not plan_path.is_file() or not script_path.is_file():
        raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is incomplete or has changed.")
    plan_bytes = _read_bounded(plan_path, PLAN_MAX_BYTES)
    script_bytes = _read_bounded(script_path, SCRIPT_MAX_BYTES)
    try:
        raw = json.loads(plan_bytes.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is invalid or has changed.") from None
    if not isinstance(raw, dict):
        raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is invalid or has changed.")
    try:
        plan = ComputePlan.model_validate(raw)
    except ValidationError:
        raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is invalid or has changed.") from None
    if plan.run_id != run_id or sha256_bytes(script_bytes) != plan.script_sha256:
        raise WorkbenchError(ErrorCode.COMPUTE_PLAN_CHANGED, "The compute plan is invalid or has changed.")
    return PlanArtifact(
        plan=plan,
        plan_bytes=plan_bytes,
        script_bytes=script_bytes,
        plan_path=plan_path,
        script_path=script_path,
    )


def plan_paths(plan: ComputePlan) -> tuple[str, str]:
    return plan_relative_path(plan.run_id, "plan.json"), plan_relative_path(plan.run_id, "run.sh")
