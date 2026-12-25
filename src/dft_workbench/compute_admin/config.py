"""Trusted local ``compute.toml`` profiles and their public projection.

The configuration is deliberately strict: absolute local identity paths,
absolute and normalized remote paths, a numeric port, and bounded resource
limits. Parsing failures never include user-supplied values in the public
message, because the file contains host names and local key paths.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..core.errors import ErrorCode, WorkbenchError
from ..core.security import canonical_path

COMPUTE_CONFIG_FILENAME = "compute.toml"
CONFIG_MAX_BYTES = 1_048_576

ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
_ID_RE = re.compile(ID_PATTERN)
_HOST_RE = re.compile(r"^[A-Za-z0-9:][A-Za-z0-9._:%-]{0,252}$")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
_REMOTE_PATH_RE = re.compile(r"^/[A-Za-z0-9._+@%=:,-]+(?:/[A-Za-z0-9._+@%=:,-]+)*$")

MAX_NODES = 64
MAX_MPI_RANKS = 4096
MAX_THREADS_PER_RANK = 256
MAX_MEMORY_MIB_PER_NODE = 4_194_304
MAX_WALLTIME_MIN = 525_600
MAX_RESULT_MIB = 8192
MIN_STACK_LIMIT_KIB = 8192
MAX_STACK_LIMIT_KIB = 67_108_864


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _validate_remote_path(value: str) -> str:
    if not isinstance(value, str) or _REMOTE_PATH_RE.fullmatch(value) is None:
        raise ValueError("remote path must be absolute and normalized")
    if any(part in {".", ".."} for part in value.split("/")):
        raise ValueError("remote path must be absolute and normalized")
    if str(PurePosixPath(value)) != value:
        raise ValueError("remote path must be absolute and normalized")
    return value


def _validate_token(value: str) -> str:
    if not isinstance(value, str) or _ACCOUNT_RE.fullmatch(value) is None:
        raise ValueError("slurm token is invalid")
    return value


def validate_input_set(name: str, path: str) -> None:
    if _ID_RE.fullmatch(name) is None:
        raise ValueError("input set name is invalid")
    _validate_remote_path(path)


def validate_potcar_library(name: str, path: str) -> None:
    if _ID_RE.fullmatch(name) is None:
        raise ValueError("potcar library name is invalid")
    _validate_remote_path(path)


class ComputeProfile(StrictModel):
    """One registered Slurm-over-SSH site.

    ``SlurmSSH`` consumes the ``host``/``port``/``user``/``known_hosts``/
    ``identity_file``/``remote_run_root``/``timeout_seconds`` attributes.
    """

    host: str
    port: int = Field(default=22, ge=1, le=65535, strict=True)
    user: str
    known_hosts: Path
    identity_file: Path | None = None
    remote_run_root: str
    partition: str
    account: str | None = None
    vasp_executable: str
    timeout_seconds: int = Field(default=120, ge=1, le=3600, strict=True)
    max_result_mib: int = Field(default=256, ge=1, le=MAX_RESULT_MIB, strict=True)
    max_nodes: int = Field(default=8, ge=1, le=MAX_NODES, strict=True)
    max_mpi_ranks: int = Field(default=64, ge=1, le=MAX_MPI_RANKS, strict=True)
    max_threads_per_rank: int = Field(default=8, ge=1, le=MAX_THREADS_PER_RANK, strict=True)
    max_memory_mib_per_node: int = Field(
        default=64_000, ge=1, le=MAX_MEMORY_MIB_PER_NODE, strict=True
    )
    max_walltime_min: int = Field(default=1440, ge=1, le=MAX_WALLTIME_MIN, strict=True)
    mpi_launcher: Literal["srun", "mpirun"] = "srun"
    env_setup_script: str | None = None
    stack_limit: Literal["unlimited"] | int | None = None
    accounting_mode: Literal["sacct", "scontrol_marker"] = "sacct"
    input_sets: dict[str, str] = Field(default_factory=dict)
    potcar_libraries: dict[str, str] = Field(default_factory=dict)

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        if not isinstance(value, str) or _HOST_RE.fullmatch(value) is None:
            raise ValueError("host is invalid")
        return value

    @field_validator("user", "partition")
    @classmethod
    def _token(cls, value: str) -> str:
        return _validate_token(value)

    @field_validator("account")
    @classmethod
    def _account(cls, value: str | None) -> str | None:
        return None if value is None else _validate_token(value)

    @field_validator("remote_run_root", "vasp_executable")
    @classmethod
    def _remote_path(cls, value: str) -> str:
        return _validate_remote_path(value)

    @field_validator("env_setup_script")
    @classmethod
    def _env_setup_script(cls, value: str | None) -> str | None:
        return None if value is None else _validate_remote_path(value)

    @field_validator("stack_limit", mode="before")
    @classmethod
    def _stack_limit(cls, value: Any) -> Literal["unlimited"] | int | None:
        if value is None or value == "unlimited":
            return value
        if type(value) is int and MIN_STACK_LIMIT_KIB <= value <= MAX_STACK_LIMIT_KIB:
            return value
        raise ValueError("stack limit must be 'unlimited' or an integer KiB within bounds")

    @field_validator("known_hosts", "identity_file")
    @classmethod
    def _local_path(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        try:
            path = value.expanduser()
            if path.is_absolute():
                return canonical_path(path)
        except (OSError, RuntimeError, ValueError):
            raise ValueError("local identity path could not be resolved") from None
        raise ValueError("local identity path must be absolute")

    @field_validator("input_sets")
    @classmethod
    def _input_sets(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 128:
            raise ValueError("too many input sets")
        for name, path in value.items():
            validate_input_set(name, path)
        return dict(value)

    @field_validator("potcar_libraries")
    @classmethod
    def _potcar_libraries(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 32:
            raise ValueError("too many potcar libraries")
        for name, path in value.items():
            validate_potcar_library(name, path)
        return dict(value)

    @property
    def max_result_bytes(self) -> int:
        return self.max_result_mib * 1024 * 1024


class ComputeConfig(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    profiles: dict[str, ComputeProfile] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _profile_names(self) -> ComputeConfig:
        if len(self.profiles) > 128:
            raise ValueError("too many profiles")
        for name in self.profiles:
            if _ID_RE.fullmatch(name) is None:
                raise ValueError("profile name is invalid")
        return self


def compute_config_path(home: Path) -> Path:
    return canonical_path(home) / COMPUTE_CONFIG_FILENAME


@dataclass(frozen=True)
class ComputeConfigSnapshot:
    config: ComputeConfig
    revision: str | None

    def require_revision(self, expected: str | None) -> None:
        if self.revision != expected:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "compute.toml changed. Reload the server settings.")


def _read_config_bytes(path: Path) -> bytes | None:
    try:
        with path.open("rb") as handle:
            content = handle.read(CONFIG_MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The compute configuration is unreadable.") from None
    if len(content) > CONFIG_MAX_BYTES:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The compute configuration is too large.")
    return content


def load_compute_config_snapshot(home: Path) -> ComputeConfigSnapshot:
    content = _read_config_bytes(compute_config_path(home))
    if content is None:
        return ComputeConfigSnapshot(ComputeConfig(), None)
    try:
        raw = tomllib.loads(content.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        raise WorkbenchError(
            ErrorCode.CONFIG_INVALID, "The compute configuration is unreadable or invalid TOML."
        ) from None
    try:
        config = ComputeConfig.model_validate(raw)
    except ValidationError:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The compute configuration is invalid.") from None
    return ComputeConfigSnapshot(config, hashlib.sha256(content).hexdigest())


def load_compute_profile_local_paths(
    home: Path, *, expected_revision: str | None = None
) -> dict[str, tuple[Path, Path | None]]:
    """Return configured local paths before Pydantic resolves link aliases.

    Callers must first validate the same file with ``load_compute_config_snapshot``.
    This read-only projection lets local diagnostics reject a configured symlink or
    junction even though ``ComputeProfile`` stores its canonical target path.
    """
    content = _read_config_bytes(compute_config_path(home))
    if content is None:
        if expected_revision is not None:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The compute configuration changed during diagnostics.")
        return {}
    revision = hashlib.sha256(content).hexdigest()
    if expected_revision is not None and revision != expected_revision:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The compute configuration changed during diagnostics.")
    try:
        raw = tomllib.loads(content.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        raise WorkbenchError(
            ErrorCode.CONFIG_INVALID, "The compute configuration is unreadable or invalid TOML."
        ) from None
    profiles = raw.get("profiles") if isinstance(raw, dict) else None
    if not isinstance(profiles, dict):
        return {}
    result: dict[str, tuple[Path, Path | None]] = {}
    for profile_id, profile in profiles.items():
        if not isinstance(profile_id, str) or not isinstance(profile, dict):
            continue
        known_hosts = profile.get("known_hosts")
        identity_file = profile.get("identity_file")
        if not isinstance(known_hosts, str):
            continue
        result[profile_id] = (
            Path(known_hosts).expanduser(),
            Path(identity_file).expanduser() if isinstance(identity_file, str) else None,
        )
    return result


def load_compute_config(home: Path) -> ComputeConfig:
    """Load and validate ``compute.toml``; a missing file means no profiles."""
    return load_compute_config_snapshot(home).config


@contextmanager
def _config_write_lock(path: Path) -> Iterator[None]:
    # Keep the same lock inode across writers. The OS releases the lock on close.
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(".compute-config.lock")
    if lock_path.is_symlink() or getattr(lock_path, "is_junction", lambda: False)():
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Compute config lock must not be a link.")
    with lock_path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Another process is saving compute.toml.") from None
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                with suppress(OSError):
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                with suppress(OSError):
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def save_compute_config(
    home: Path, config: ComputeConfig, *, expected_revision: str | None
) -> ComputeConfigSnapshot:
    """Atomically publish settings if the configuration still matches the editor's snapshot."""
    path = compute_config_path(home)
    content = tomli_w.dumps(config.model_dump(mode="json", exclude_none=True, exclude_unset=True)).encode("utf-8")
    if len(content) > CONFIG_MAX_BYTES:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The compute configuration is too large.")
    temporary = None
    try:
        with _config_write_lock(path):
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".compute-", suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            load_compute_config_snapshot(home).require_revision(expected_revision)
            os.replace(temporary, path)
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save compute.toml.") from None
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
    return ComputeConfigSnapshot(config, hashlib.sha256(content).hexdigest())


def profile_or_error(config: ComputeConfig, profile_id: str) -> ComputeProfile:
    profile = config.profiles.get(profile_id) if isinstance(profile_id, str) else None
    if profile is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown compute profile.")
    return profile


def input_set_or_error(profile: ComputeProfile, input_set_id: str) -> str:
    path = profile.input_sets.get(input_set_id) if isinstance(input_set_id, str) else None
    if path is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown compute input set.")
    return path


def potcar_library_or_error(profile: ComputeProfile, library_id: str) -> str:
    path = profile.potcar_libraries.get(library_id) if isinstance(library_id, str) else None
    if path is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown compute POTCAR library.")
    return path


def _add_runtime_snapshot_fields(snapshot: dict[str, Any], profile: ComputeProfile) -> dict[str, Any]:
    # Preserve byte-identical digests for legacy profiles using default runtime settings.
    if profile.mpi_launcher != "srun":
        snapshot["mpi_launcher"] = profile.mpi_launcher
    if profile.env_setup_script is not None:
        snapshot["env_setup_script"] = profile.env_setup_script
    if profile.stack_limit is not None:
        snapshot["stack_limit"] = profile.stack_limit
    if profile.accounting_mode != "sacct":
        snapshot["accounting_mode"] = profile.accounting_mode
    return snapshot


def derived_profile_snapshot(
    profile: ComputeProfile, potcar_library_id: str, potcar_library_path: str
) -> dict[str, Any]:
    """The exact profile/POTCAR-library fields a schema-4.0 plan and approval bind to."""
    return _add_runtime_snapshot_fields(
        {
            "account": profile.account,
            "host": profile.host,
            "identity_file": None if profile.identity_file is None else str(profile.identity_file),
            "known_hosts": str(profile.known_hosts),
            "max_memory_mib_per_node": profile.max_memory_mib_per_node,
            "max_mpi_ranks": profile.max_mpi_ranks,
            "max_nodes": profile.max_nodes,
            "max_result_mib": profile.max_result_mib,
            "max_threads_per_rank": profile.max_threads_per_rank,
            "max_walltime_min": profile.max_walltime_min,
            "partition": profile.partition,
            "port": profile.port,
            "potcar_library_id": potcar_library_id,
            "potcar_library_path": potcar_library_path,
            "remote_run_root": profile.remote_run_root,
            "timeout_seconds": profile.timeout_seconds,
            "user": profile.user,
            "vasp_executable": profile.vasp_executable,
        },
        profile,
    )


def derived_config_digest(profile: ComputeProfile, potcar_library_id: str) -> str:
    potcar_library_path = potcar_library_or_error(profile, potcar_library_id)
    snapshot = derived_profile_snapshot(profile, potcar_library_id, potcar_library_path)
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def profile_snapshot(profile: ComputeProfile, input_set_id: str, input_set_path: str) -> dict[str, Any]:
    """The exact profile/input fields an approval and plan are bound to."""
    return _add_runtime_snapshot_fields(
        {
            "account": profile.account,
            "host": profile.host,
            "identity_file": None if profile.identity_file is None else str(profile.identity_file),
            "input_set_id": input_set_id,
            "input_set_path": input_set_path,
            "known_hosts": str(profile.known_hosts),
            "max_memory_mib_per_node": profile.max_memory_mib_per_node,
            "max_mpi_ranks": profile.max_mpi_ranks,
            "max_nodes": profile.max_nodes,
            "max_result_mib": profile.max_result_mib,
            "max_threads_per_rank": profile.max_threads_per_rank,
            "max_walltime_min": profile.max_walltime_min,
            "partition": profile.partition,
            "port": profile.port,
            "remote_run_root": profile.remote_run_root,
            "timeout_seconds": profile.timeout_seconds,
            "user": profile.user,
            "vasp_executable": profile.vasp_executable,
        },
        profile,
    )


def config_digest(profile: ComputeProfile, input_set_id: str) -> str:
    input_set_path = input_set_or_error(profile, input_set_id)
    snapshot = profile_snapshot(profile, input_set_id, input_set_path)
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def public_profile(profile_id: str, profile: ComputeProfile) -> dict[str, Any]:
    """Model-safe projection: IDs, aliases, and limits only."""
    return {
        "profile_id": profile_id,
        "input_sets": sorted(profile.input_sets),
        "potcar_libraries": sorted(profile.potcar_libraries),
        "limits": {
            "max_nodes": profile.max_nodes,
            "max_mpi_ranks": profile.max_mpi_ranks,
            "max_threads_per_rank": profile.max_threads_per_rank,
            "max_memory_mib_per_node": profile.max_memory_mib_per_node,
            "max_walltime_min": profile.max_walltime_min,
            "timeout_seconds": profile.timeout_seconds,
            "max_result_mib": profile.max_result_mib,
        },
    }


_TEMPLATE = """\
# DFT Workbench compute profiles (trusted local configuration).
#
# This file is read only by the local compute workflow. The model-facing
# compute_jobs tools return profile IDs, input-set aliases, and limits only.
# Approval and submission are local CLI operations.
#
# Fill in at least one [profiles.<id>] table. Local identity paths must be
# absolute. Remote paths must be absolute POSIX paths without spaces. Register
# only server-prepared input directories that the compute account can read.
schema_version = "1.0"

[profiles]

# [profiles.example]
# host = "cluster.example.edu"
# port = 22
# user = "researcher"
# known_hosts = "C:/Users/researcher/.ssh/known_hosts"
# identity_file = "C:/Users/researcher/.ssh/id_ed25519"
# remote_run_root = "/scratch/researcher/dftw"
# partition = "compute"
# account = "project-123"
# vasp_executable = "/opt/vasp/6.5/bin/vasp_std"
# timeout_seconds = 120
# max_result_mib = 256
# max_nodes = 8
# max_mpi_ranks = 64
# max_threads_per_rank = 8
# max_memory_mib_per_node = 64000
# max_walltime_min = 1440
# Optional site runtime adaptation (ADR 0031):
# mpi_launcher = "srun"            # "srun" (default) or "mpirun"
# env_setup_script = "/opt/intel/oneapi/setvars.sh"
# stack_limit = 102400             # "unlimited" or integer KiB (8192..67108864)
# accounting_mode = "sacct"        # "sacct" (default) or "scontrol_marker"
#
# [profiles.example.input_sets]
# static = "/scratch/researcher/inputs/static"
#
# [profiles.example.potcar_libraries]
# paw_pbe = "/opt/vasp/potpaw_PBE"
"""


def create_compute_template(home: Path) -> Path:
    """Create ``<home>/compute.toml`` exclusively; never overwrite one."""
    path = compute_config_path(home)
    try:
        with _config_write_lock(path):
            with path.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(_TEMPLATE)
    except FileExistsError:
        raise WorkbenchError(
            ErrorCode.OUTPUT_EXISTS, "compute.toml already exists and was not modified."
        ) from None
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write compute.toml.") from None
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path
