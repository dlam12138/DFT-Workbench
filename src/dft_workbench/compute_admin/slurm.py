"""Fixed Slurm-over-OpenSSH transport for VASP job administration.

The adapter never invokes a local shell: ``ssh`` receives a pre-built argv and a
single remote command string.  Remote work is limited to one fixed POSIX ``sh``
program per operation, with every value delivered as a positional parameter
quoted by :func:`shlex.join`.  No model-supplied host, command, option or
arbitrary path reaches the local or the remote shell.

Submission, receipt recovery, state queries and result reads are deliberately
separate.  A lost SSH reply never means "not submitted" and is never retried
here: the caller keeps an unknown state and may only inspect the remote receipt
with :meth:`SlurmSSH.recover`.

Scheduler reads are bound to the cluster saved in the submit receipt.  A named
cluster is passed to both reads; without one, only the login node's local
cluster is queried.  A missing record on the bound cluster is never resolved by
falling back to another cluster.
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import os
import re
import shlex
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from dft_workbench.core.errors import ErrorCode, WorkbenchError

from .slurm_scripts import (
    _CHECK_REMOTE as _CHECK_REMOTE,
)
from .slurm_scripts import (
    _COMMON_REMOTE as _COMMON_REMOTE,
)
from .slurm_scripts import (
    _FETCH_REMOTE as _FETCH_REMOTE,
)
from .slurm_scripts import (
    _PENDING_REASONS as _PENDING_REASONS,
)
from .slurm_scripts import (
    _POTCAR_CHECK_REMOTE as _POTCAR_CHECK_REMOTE,
)
from .slurm_scripts import (
    _QUEUE_FORMAT as _QUEUE_FORMAT,
)
from .slurm_scripts import (
    _RECOVER_REMOTE as _RECOVER_REMOTE,
)
from .slurm_scripts import (
    _STATUS_REMOTE as _STATUS_REMOTE,
)
from .slurm_scripts import (
    _SUBMIT_DERIVED_REMOTE as _SUBMIT_DERIVED_REMOTE,
)
from .slurm_scripts import (
    _SUBMIT_REMOTE as _SUBMIT_REMOTE,
)

COMPUTE_SSH_FAILED = "COMPUTE_SSH_FAILED"
COMPUTE_RESULT_INVALID = "COMPUTE_RESULT_INVALID"

_SSH_FAILED_MESSAGE = "The SSH transport failed; remote acceptance is unknown."
_RESULT_INVALID_MESSAGE = "The remote Slurm response was invalid."
_ARGUMENT_MESSAGE = "The Slurm SSH request is invalid."
_PROFILE_MESSAGE = "The Slurm SSH profile is invalid."

RESULT_BASENAMES = frozenset(
    {
        "INCAR",
        "POSCAR",
        "KPOINTS",
        "CONTCAR",
        "OUTCAR",
        "OSZICAR",
        "vasprun.xml",
        "DOSCAR",
        "EIGENVAL",
        "PROCAR",
    }
)

_MAX_SCRIPT_BYTES = 1024 * 1024
_MAX_DERIVED_PAYLOAD_BYTES = 4 * 1024 * 1024
_MAX_POTCAR_CHECK_STDOUT = 32 * 1024
_MAX_OPERATION_BYTES = 8 * 1024
_FETCH_HEADER_ALLOWANCE = 64 * 1024
_MAX_FETCH_BYTES = 512 * 1024 * 1024
_MAX_STDERR_BYTES = 64 * 1024
_MAX_PROFILE_TIMEOUT = 7200

_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
_ENV_PATH_RE = re.compile(r"^/[A-Za-z0-9._+@%=:,-]+(?:/[A-Za-z0-9._+@%=:,-]+)*$")
_POTCAR_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_JOB_ID_RE = re.compile(r"^[0-9]{1,20}$")
_CLUSTER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_STATE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]{0,39}$")
_EXIT_CODE_RE = re.compile(r"^[0-9]{1,10}:[0-9]{1,10}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_QUEUE_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")

_PENDING_FIELDS = {"queue_reason", "submitted_at", "eligible_at", "estimated_start_at"}

_CHECK_INPUTS = ("INCAR", "POSCAR", "KPOINTS", "POTCAR")
_CHECK_SITE_FIELDS = (
    "run_root", "vasp_executable", "bash", "sha256sum", "sbatch",
    "srun", "partition_up", "queue_query", "accounting_query",
)
_CHECK_FIELDS = ("run_root", "input_dir", *_CHECK_INPUTS, *_CHECK_SITE_FIELDS[1:])
_CHECK_OUTCOMES = {"ok", "failed"}

# SPECIAL_EXIT is a Slurm job flag equivalent to REQUEUED, not a terminal
# state; mapping it to queued keeps result fetching locked until accounting
# records a real terminal state.  See
# https://slurm.schedmd.com/job_state_codes.html
_QUEUED_STATES = frozenset({"PENDING", "REQUEUED", "REQUEUE_FED", "REQUEUE_HOLD", "SPECIAL_EXIT"})
_ACTIVE_STATES = frozenset(
    {"RUNNING", "CONFIGURING", "COMPLETING", "SUSPENDED", "RESIZING", "SIGNALING", "STAGE_OUT", "STOPPED"}
)
_FAILED_STATES = frozenset(
    {"FAILED", "CANCELLED", "TIMEOUT", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "OUT_OF_MEMORY", "REVOKED"}
)


class SlurmProfile(Protocol):
    """Shape of the trusted configuration entry consumed by :class:`SlurmSSH`."""

    host: str
    user: str
    port: int
    known_hosts: Path
    identity_file: Path | None
    remote_run_root: str
    timeout_seconds: int


@dataclass(frozen=True)
class QueueObservation:
    """The parsed fields from an identity-matched pending queue row."""

    reason: str | None
    submitted_at: datetime | None
    eligible_at: datetime | None
    estimated_start_at: datetime | None

    def summary(self, observed_at: str) -> dict[str, Any]:
        observed = datetime.fromisoformat(observed_at)
        return {
            "reason": self.reason,
            "submitted_at": self.submitted_at.isoformat() if self.submitted_at is not None else None,
            "eligible_at": self.eligible_at.isoformat() if self.eligible_at is not None else None,
            "estimated_start_at": self.estimated_start_at.isoformat() if self.estimated_start_at is not None else None,
            "wait_seconds": _elapsed_seconds(observed, self.submitted_at),
            "eligible_wait_seconds": _elapsed_seconds(observed, self.eligible_at),
        }


def _elapsed_seconds(observed: datetime, start: datetime | None) -> int | None:
    if start is None or start > observed:
        return None
    return int((observed - start).total_seconds())


@dataclass(frozen=True)
class _Settings:
    host: str
    user: str
    port: int
    known_hosts: str
    identity_file: str | None
    remote_run_root: str
    timeout_seconds: int
    mpi_launcher: str = "srun"
    env_setup_script: str | None = None
    accounting_mode: str = "sacct"


@dataclass(frozen=True)
class _ProcessResult:
    returncode: int
    stdout: bytes
    stderr_bytes: int


class SlurmSSH:
    """One profile's fixed OpenSSH + Slurm transport.

    ``submit`` is intentionally not idempotent: it creates its remote run
    directory exclusively and never removes or reuses partial state.  Callers
    must treat every exception from ``submit`` as "acceptance unknown" and use
    ``recover`` instead of sending the script again.
    """

    def __init__(self, profile: SlurmProfile) -> None:
        self._settings = _validate_profile(profile)

    # -- public operations -------------------------------------------------

    def check(self, input_dir: str | None, vasp_executable: str, partition: str) -> dict[str, str]:
        """Check the login node and, when selected, the input directory."""
        root = self._settings.remote_run_root
        input_path = ""
        if input_dir is not None:
            input_path = _validate_remote_path(input_dir, profile_error=True)
        vasp = _validate_remote_path(vasp_executable, profile_error=True)
        if input_path and _paths_overlap(root, input_path):
            raise WorkbenchError("CONFIG_INVALID", "The input and run directories must be separate.")
        if not isinstance(partition, str) or not _NAME_RE.fullmatch(partition):
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        check_list = ["run_root"]
        if input_path:
            check_list.extend(["input_dir", *_CHECK_INPUTS])
        check_list.append("vasp_executable")
        if self._settings.env_setup_script is not None:
            check_list.append("env_setup_script")
        check_list.extend(["bash", "sha256sum", "sbatch"])
        check_list.append("mpirun" if self._settings.mpi_launcher == "mpirun" else "srun")
        check_list.extend(["partition_up", "queue_query"])
        check_list.append("scontrol" if self._settings.accounting_mode == "scontrol_marker" else "accounting_query")
        check_names = tuple(check_list)
        keys = {"status", *check_names}
        args = [root, input_path, vasp, partition, self._settings.user]
        if (
            self._settings.mpi_launcher != "srun"
            or self._settings.env_setup_script is not None
            or self._settings.accounting_mode != "sacct"
        ):
            args.extend(
                [
                    self._settings.mpi_launcher,
                    self._settings.env_setup_script or "",
                    self._settings.accounting_mode,
                ]
            )
        stdout = self._call(
            _CHECK_REMOTE,
            args,
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        fields = _parse_fields(stdout, "CHECK", keys)
        _require_exact_keys(fields, keys)
        if fields["status"] != "ok":
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        input_outcomes = {"skipped"} if fields.get("input_dir") == "failed" else _CHECK_OUTCOMES
        for name in check_names:
            outcomes = input_outcomes if name in _CHECK_INPUTS else _CHECK_OUTCOMES
            if fields[name] not in outcomes:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        return {name: fields[name] for name in check_names}

    def check_potcar(self, library_dir: str, aliases: Sequence[str]) -> dict[str, Any]:
        """Read-only check of site POTCAR library aliases; returns bounded header metadata only."""
        lib = _validate_remote_path(library_dir, profile_error=True)
        if _paths_overlap(self._settings.remote_run_root, lib):
            raise WorkbenchError("CONFIG_INVALID", "The POTCAR library and run directories must be separate.")
        clean_aliases = _validate_potcar_aliases(aliases, unique=True)
        allowed = {"status", "lib", *(f"alias_{i}" for i in range(1, len(clean_aliases) + 1))}
        stdout = self._call(
            _POTCAR_CHECK_REMOTE,
            [self._settings.remote_run_root, lib, ",".join(clean_aliases)],
            stdout_limit=_MAX_POTCAR_CHECK_STDOUT,
        )
        fields = _parse_fields(stdout, "POTCAR-CHECK", allowed)
        _require_success_or_fail(fields)
        lib_state = fields.get("lib")
        if lib_state == "failed":
            _require_exact_keys(fields, {"status", "lib"})
            return {
                "ok": False,
                "library_ok": False,
                "aliases": {alias: {"status": "skipped", "reason": "lib_invalid"} for alias in clean_aliases},
            }
        if lib_state != "ok":
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        _require_exact_keys(fields, allowed)
        results: dict[str, Any] = {}
        all_ok = True
        for idx, alias in enumerate(clean_aliases, start=1):
            raw_entry = fields[f"alias_{idx}"]
            parts = raw_entry.split("|")
            if len(parts) < 3 or parts[0] != alias:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
            if parts[1] == "failed":
                if len(parts) != 3 or not _REASON_RE.fullmatch(parts[2]):
                    raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
                results[alias] = {"status": "failed", "reason": parts[2]}
                all_ok = False
                continue
            if parts[1] != "ok" or len(parts) != 6:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
            meta = _parse_potcar_meta_parts(alias, parts[2], parts[3], parts[4], parts[5])
            results[alias] = {"status": "ok", **meta}
        return {"ok": all_ok, "library_ok": True, "aliases": results}

    def submit_derived(
        self,
        run_id: str,
        library_dir: str,
        potcar_sequence: Sequence[str],
        incar: bytes,
        poscar: bytes,
        kpoints: bytes,
        script: bytes,
    ) -> dict[str, Any]:
        """Submit derived inputs and assemble POTCAR strictly on the remote site."""
        run = _require_run_id(run_id)
        lib = _validate_remote_path(library_dir)
        if _paths_overlap(self._settings.remote_run_root, lib):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        clean_seq = _validate_potcar_aliases(potcar_sequence, unique=False)
        items = (incar, poscar, kpoints, script)
        total_bytes = sum(len(data) if isinstance(data, bytes) else 0 for data in items)
        if total_bytes > _MAX_DERIVED_PAYLOAD_BYTES:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        args: list[str] = [self._settings.remote_run_root, run, "SUBMIT-DERIVED", lib, ",".join(clean_seq)]
        for data in items:
            clean = _require_lf_payload(data)
            args.append(str(clean.count(b"\n")))
            args.append(hashlib.sha256(clean).hexdigest())
        payload = b"".join(items)
        allowed = {
            "status",
            "job_id",
            "cluster",
            "potcar_sha256",
            "potcar_segments",
            *(f"segment_{i}" for i in range(1, len(clean_seq) + 1)),
        }
        stdout = self._call(
            _SUBMIT_DERIVED_REMOTE,
            args,
            payload=payload,
            stdout_limit=_MAX_POTCAR_CHECK_STDOUT,
        )
        fields = _parse_fields(stdout, "SUBMIT-DERIVED", allowed | {"reason"})
        _require_success_or_fail(fields)
        _require_exact_keys(fields, allowed)
        job_id = _require_job_id(fields["job_id"])
        cluster = _optional_cluster(fields["cluster"])
        potcar_sha = fields["potcar_sha256"]
        if not _SHA256_RE.fullmatch(potcar_sha) or fields["potcar_segments"] != str(len(clean_seq)):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        segments: list[dict[str, Any]] = []
        for idx, expected_alias in enumerate(clean_seq, start=1):
            parts = fields[f"segment_{idx}"].split("|")
            if len(parts) != 5 or parts[0] != expected_alias:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
            segments.append(_parse_potcar_meta_parts(expected_alias, parts[1], parts[2], parts[3], parts[4]))
        return {
            "job_id": job_id,
            "cluster": cluster,
            "potcar_metadata": {
                "potcar_sha256": potcar_sha,
                "segments": segments,
            },
        }

    def submit(self, run_id: str, input_dir: str, script: bytes) -> dict[str, Any]:
        run = _require_run_id(run_id)
        input_path = _validate_remote_path(input_dir)
        if _paths_overlap(self._settings.remote_run_root, input_path):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        payload = _require_script(script)
        script_sha = hashlib.sha256(payload).hexdigest()
        stdout = self._call(
            _SUBMIT_REMOTE,
            [self._settings.remote_run_root, run, "SUBMIT", input_path, script_sha],
            payload=payload,
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        fields = _parse_fields(stdout, "SUBMIT", {"status", "job_id", "cluster", "reason"})
        _require_success_or_fail(fields)
        _require_exact_keys(fields, {"status", "job_id", "cluster"})
        job_id = _require_job_id(fields["job_id"])
        cluster = _optional_cluster(fields["cluster"])
        return {"job_id": job_id, "cluster": cluster}

    def recover(self, run_id: str) -> dict[str, Any] | None:
        run = _require_run_id(run_id)
        stdout = self._call(
            _RECOVER_REMOTE,
            [self._settings.remote_run_root, run, "RECOVER"],
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        fields = _parse_fields(stdout, "RECOVER", {"status", "job_id", "cluster", "reason"})
        status = fields["status"]
        if status == "failed":
            _require_failed_shape(fields)
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if status == "none":
            _require_exact_keys(fields, {"status"})
            return None
        if status != "ok":
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        _require_exact_keys(fields, {"status", "job_id", "cluster"})
        return {"job_id": _require_job_id(fields["job_id"]), "cluster": _optional_cluster(fields["cluster"])}

    def status(self, run_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        run = _require_run_id(run_id)
        job_id, cluster = _require_receipt(receipt)
        args = [self._settings.remote_run_root, run, "STATUS", job_id, cluster]
        if self._settings.accounting_mode != "sacct":
            args.append(self._settings.accounting_mode)
        stdout = self._call(
            _STATUS_REMOTE,
            args,
            stdout_limit=_MAX_OPERATION_BYTES,
        )
        base_fields = {"status", "source", "state", "exit_code"}
        fields = _parse_fields(stdout, "STATUS", base_fields | _PENDING_FIELDS | {"reason"})
        if fields["status"] == "failed":
            _require_failed_shape(fields)
            if fields["reason"] == "sacct_failed":
                raise WorkbenchError(
                    ErrorCode.COMPUTE_STATUS_UNAVAILABLE, "Slurm accounting is temporarily unavailable."
                )
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if fields["status"] != "ok":
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        has_pending_fields = not _PENDING_FIELDS.isdisjoint(fields)
        _require_exact_keys(fields, base_fields | _PENDING_FIELDS if has_pending_fields else base_fields)
        source = fields["source"]
        allowed_sources = (
            {"queue", "scontrol", "marker", "none", "ambiguous"}
            if self._settings.accounting_mode == "scontrol_marker"
            else {"queue", "accounting", "none", "ambiguous"}
        )
        if source not in allowed_sources:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if has_pending_fields and (source != "queue" or fields["state"] != "PENDING"):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if source in {"none", "ambiguous"}:
            if fields["state"] or fields["exit_code"]:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
            return {"state": "unknown", "slurm_state": None, "exit_code": None}
        state = fields["state"]
        exit_code = fields["exit_code"]
        if not _STATE_RE.fullmatch(state):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if source == "queue":
            if exit_code:
                raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        elif not _EXIT_CODE_RE.fullmatch(exit_code):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        result = _map_state(state, exit_code or None)
        if source == "queue" and result["state"] in {"completed", "failed"}:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if has_pending_fields:
            queue_reason = fields["queue_reason"]
            result["queue"] = QueueObservation(
                reason=queue_reason if queue_reason in _PENDING_REASONS else None,
                submitted_at=_queue_timestamp(fields["submitted_at"]),
                eligible_at=_queue_timestamp(fields["eligible_at"]),
                estimated_start_at=_queue_timestamp(fields["estimated_start_at"]),
            )
        return result

    def fetch(self, run_id: str, name: str, limit: int) -> bytes | None:
        run = _require_run_id(run_id)
        if not isinstance(name, str) or name not in RESULT_BASENAMES:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        if type(limit) is not int or not 1 <= limit <= _MAX_FETCH_BYTES:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        stdout = self._call(
            _FETCH_REMOTE,
            [self._settings.remote_run_root, run, "FETCH", name, str(limit)],
            stdout_limit=limit + _FETCH_HEADER_ALLOWANCE,
        )
        return _parse_fetch(stdout, limit)

    # -- transport ---------------------------------------------------------

    def _call(
        self,
        script: str,
        arguments: Sequence[str],
        *,
        payload: bytes | None = None,
        stdout_limit: int,
    ) -> bytes:
        remote_command = shlex.join(["/bin/sh", "-c", script, "dftw-slurm", *arguments])
        return self._execute_remote(remote_command, payload=payload, stdout_limit=stdout_limit)

    def _execute_remote(self, remote_command: str, *, payload: bytes | None, stdout_limit: int) -> bytes:
        """Run one fixed remote command; overridden only by offline tests."""

        argv = self._ssh_argv(remote_command)
        result = _run_process(
            argv,
            payload=payload,
            timeout_seconds=self._settings.timeout_seconds,
            stdout_limit=stdout_limit,
        )
        if result.returncode != 0:
            raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE)
        return result.stdout

    def _ssh_argv(self, remote_command: str) -> list[str]:
        settings = self._settings
        argv = [
            "ssh",
            "-F",
            "none",
            "-T",
            "-p",
            str(settings.port),
            "-l",
            settings.user,
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            _ssh_config_value("UserKnownHostsFile", settings.known_hosts),
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ForwardX11=no",
            "-o",
            "Tunnel=no",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ProxyCommand=none",
            "-o",
            "ProxyJump=none",
            "-o",
            "PasswordAuthentication=no",
            "-o",
            "KbdInteractiveAuthentication=no",
            "-o",
            "HostbasedAuthentication=no",
            "-o",
            "PreferredAuthentications=publickey",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "ConnectionAttempts=1",
            "-o",
            f"ConnectTimeout={min(settings.timeout_seconds, 30)}",
        ]
        if settings.identity_file is not None:
            argv += ["-o", _ssh_config_value("IdentityFile", settings.identity_file)]
        argv += [settings.host, remote_command]
        return argv


# ---------------------------------------------------------------------------
# Profile and argument validation


def _validate_profile(profile: object) -> _Settings:
    try:
        host = profile.host  # type: ignore[attr-defined]
        user = profile.user  # type: ignore[attr-defined]
        port = profile.port  # type: ignore[attr-defined]
        known_hosts = profile.known_hosts  # type: ignore[attr-defined]
        identity_file = profile.identity_file  # type: ignore[attr-defined]
        remote_run_root = profile.remote_run_root  # type: ignore[attr-defined]
        timeout_seconds = profile.timeout_seconds  # type: ignore[attr-defined]
    except AttributeError:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None

    host = _validate_host(host)
    if not isinstance(user, str) or not _NAME_RE.fullmatch(user):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    if type(port) is not int or not 1 <= port <= 65535:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= _MAX_PROFILE_TIMEOUT:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    mpi_launcher = getattr(profile, "mpi_launcher", "srun")
    env_setup_script = getattr(profile, "env_setup_script", None)
    accounting_mode = getattr(profile, "accounting_mode", "sacct")
    if not isinstance(mpi_launcher, str) or mpi_launcher not in {"srun", "mpirun"}:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    if not isinstance(accounting_mode, str) or accounting_mode not in {"sacct", "scontrol_marker"}:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    clean_env_setup = (
        None if env_setup_script is None else _validate_remote_path(env_setup_script, profile_error=True)
    )
    if clean_env_setup is not None and _ENV_PATH_RE.fullmatch(clean_env_setup) is None:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    root = _validate_remote_path(remote_run_root, profile_error=True)
    known_hosts_path = _require_ssh_file(known_hosts)
    identity_path = None if identity_file is None else _require_ssh_file(identity_file)
    return _Settings(
        host=host,
        user=user,
        port=port,
        known_hosts=known_hosts_path,
        identity_file=identity_path,
        remote_run_root=root,
        timeout_seconds=timeout_seconds,
        mpi_launcher=mpi_launcher,
        env_setup_script=clean_env_setup,
        accounting_mode=accounting_mode,
    )


def _validate_host(value: object) -> str:
    """Accept a DNS name, IPv4 literal or canonical IPv6 literal.

    Bracketed IPv6 is normalized to the bare literal OpenSSH resolves.  A
    leading ``-`` and every option-like string are rejected.
    """

    if not isinstance(value, str) or not 1 <= len(value) <= 260 or _has_control(value):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    candidate = value
    if candidate.startswith("[") or candidate.endswith("]"):
        if len(candidate) < 3 or not candidate.startswith("[") or not candidate.endswith("]"):
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        candidate = candidate[1:-1]
        if "[" in candidate or "]" in candidate:
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        try:
            ipaddress.IPv6Address(candidate)
        except ValueError:
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
        return candidate
    if _HOST_RE.fullmatch(candidate):
        return candidate
    try:
        ipaddress.IPv6Address(candidate)
    except ValueError:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
    return candidate


def _require_ssh_file(value: object) -> str:
    if isinstance(value, bool):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    try:
        path = Path(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
    try:
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
        text = path.resolve().as_posix()
    except OSError:
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE) from None
    if not text or '"' in text or "%" in text or "\\" in text or "$" in text or _has_control(text):
        raise WorkbenchError("CONFIG_INVALID", _PROFILE_MESSAGE)
    return text


def _validate_remote_path(value: object, *, profile_error: bool = False) -> str:
    code = "CONFIG_INVALID" if profile_error else COMPUTE_RESULT_INVALID
    message = _PROFILE_MESSAGE if profile_error else _ARGUMENT_MESSAGE

    def invalid() -> WorkbenchError:
        return WorkbenchError(code, message)

    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        raise invalid()
    if not value.startswith("/") or value == "/" or value.endswith("/") or _has_control(value):
        raise invalid()
    components = value.split("/")[1:]
    if any(component in {"", ".", ".."} for component in components):
        raise invalid()
    return value


def _has_control(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def _paths_overlap(first: str, second: str) -> bool:
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def _require_run_id(value: object) -> str:
    if not isinstance(value, str) or not _RUN_ID_RE.fullmatch(value):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return value


def _require_job_id(value: object) -> str:
    if not isinstance(value, str) or not _JOB_ID_RE.fullmatch(value):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return value


def _cluster_is_all(value: str) -> bool:
    # Slurm reserves the literal "all" for an all-cluster query; a saved
    # receipt must never select that ambiguous scope.
    return value.casefold() == "all"


def _optional_cluster(value: str) -> str | None:
    if value == "":
        return None
    if not _CLUSTER_RE.fullmatch(value) or _cluster_is_all(value):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return value


def _require_script(value: object) -> bytes:
    if not isinstance(value, bytes) or not value or len(value) > _MAX_SCRIPT_BYTES or b"\x00" in value:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return value


def _require_lf_payload(value: object) -> bytes:
    if (
        not isinstance(value, bytes)
        or not value
        or len(value) > _MAX_SCRIPT_BYTES
        or b"\x00" in value
        or b"\r" in value
        or not value.endswith(b"\n")
    ):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    try:
        value.decode("utf-8")
    except UnicodeDecodeError:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE) from None
    return value


def _validate_potcar_aliases(aliases: Sequence[str], *, unique: bool) -> list[str]:
    if not isinstance(aliases, Sequence) or isinstance(aliases, (str, bytes)) or not 1 <= len(aliases) <= 32:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    cleaned: list[str] = []
    for alias in aliases:
        if (
            not isinstance(alias, str)
            or _POTCAR_ALIAS_RE.fullmatch(alias) is None
            or alias.startswith(".")
            or ".." in alias
        ):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
        cleaned.append(alias)
    if unique and len(set(cleaned)) != len(cleaned):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return cleaned


def _parse_potcar_meta_parts(alias: str, sha: str, enmax_text: str, titel: str, vrhfin: str) -> dict[str, Any]:
    if not _SHA256_RE.fullmatch(sha):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if not 1 <= len(enmax_text) <= 32:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    try:
        enmax = float(enmax_text)
    except ValueError:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE) from None
    if not math.isfinite(enmax) or enmax <= 0.0:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    for text, max_len, allow_empty in ((titel, 96, False), (vrhfin, 64, True)):
        if (not allow_empty and not text) or len(text) > max_len:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        if any(ord(ch) < 0x20 or ord(ch) > 0x7E or ch in {"|", "="} for ch in text):
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return {
        "alias": alias,
        "sha256": sha,
        "enmax": enmax,
        "titel": titel,
        "vrhfin": vrhfin or None,
    }


def _require_receipt(receipt: object) -> tuple[str, str]:
    if not isinstance(receipt, dict):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    job_id = receipt.get("job_id")
    if not isinstance(job_id, str) or not _JOB_ID_RE.fullmatch(job_id):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    cluster = receipt.get("cluster")
    if cluster is None:
        cluster_text = ""
    elif (
        isinstance(cluster, str)
        and _CLUSTER_RE.fullmatch(cluster)
        and not _cluster_is_all(cluster)
    ):
        cluster_text = cluster
    else:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _ARGUMENT_MESSAGE)
    return job_id, cluster_text


def _require_exact_keys(fields: dict[str, str], expected: set[str]) -> None:
    if set(fields) != expected:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


def _require_success_or_fail(fields: dict[str, str]) -> None:
    status = fields["status"]
    if status == "failed":
        _require_failed_shape(fields)
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if status != "ok":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


def _require_failed_shape(fields: dict[str, str]) -> None:
    _require_exact_keys(fields, {"status", "reason"})
    reason = fields["reason"]
    if not _REASON_RE.fullmatch(reason):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


# ---------------------------------------------------------------------------
# Response parsing


def _queue_timestamp(value: str) -> datetime | None:
    if _QUEUE_TIME_RE.fullmatch(value) is None:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=UTC)
    except ValueError:
        return None


def _parse_fields(stdout: bytes, operation: str, allowed: set[str]) -> dict[str, str]:
    try:
        text = stdout.decode("ascii")
    except UnicodeDecodeError:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE) from None
    if "\r" in text or "\x00" in text or not text.endswith("\n"):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    lines = text[:-1].split("\n")
    marker = f"DFTW-SLURM-{operation}-1"
    if not lines or lines[0] != marker:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    fields: dict[str, str] = {}
    for line in lines[1:]:
        key, separator, value = line.partition("=")
        if not separator or not key or key in fields or key not in allowed or "=" in value:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        fields[key] = value
    if "status" not in fields:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return fields


def _parse_fetch(stdout: bytes, limit: int) -> bytes | None:
    marker = b"DFTW-SLURM-FETCH-1\n"
    head, separator, payload = stdout.partition(b"\n--\n")
    if not stdout.startswith(marker):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    try:
        header_text = head.decode("ascii")
    except UnicodeDecodeError:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE) from None
    if "\r" in header_text or "\x00" in header_text:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if header_text.endswith("\n"):
        header_text = header_text[:-1]
    lines = header_text.split("\n")
    if lines[0] != "DFTW-SLURM-FETCH-1":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    fields: dict[str, str] = {}
    for line in lines[1:]:
        key, delimiter, value = line.partition("=")
        if not delimiter or not key or key in fields or "=" in value:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        fields[key] = value
    status = fields.get("status")
    if status == "missing":
        _fetch_keys(fields, {"status"})
        if separator:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        return None
    if status in {"invalid", "too_large"}:
        _fetch_keys(fields, {"status"})
        if separator:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if status == "failed":
        _fetch_keys(fields, {"status", "reason"})
        if not _REASON_RE.fullmatch(fields["reason"]) or separator:
            raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if status != "ok":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    _fetch_keys(fields, {"status", "size", "sha256"})
    if separator != b"\n--\n":
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    size_text = fields["size"]
    digest = fields["sha256"]
    if not size_text.isdigit() or int(size_text) > limit:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if not _SHA256_RE.fullmatch(digest):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if len(payload) != int(size_text):
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    if hashlib.sha256(payload).hexdigest() != digest:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)
    return payload


def _fetch_keys(fields: dict[str, str], expected: set[str]) -> None:
    if set(fields) != expected:
        raise WorkbenchError(COMPUTE_RESULT_INVALID, _RESULT_INVALID_MESSAGE)


def _map_state(state: str, exit_code: str | None) -> dict[str, Any]:
    base = state.split(" ", 1)[0]
    if base in _QUEUED_STATES:
        return {"state": "queued", "slurm_state": base, "exit_code": None}
    if base in _ACTIVE_STATES:
        return {"state": "running", "slurm_state": base, "exit_code": None}
    if base == "COMPLETED":
        mapped = "completed" if exit_code in {None, "0:0"} else "failed"
        return {"state": mapped, "slurm_state": base, "exit_code": exit_code}
    if base in _FAILED_STATES:
        return {"state": "failed", "slurm_state": base, "exit_code": exit_code}
    return {"state": "unknown", "slurm_state": base, "exit_code": None}


# ---------------------------------------------------------------------------
# Local process execution


def _run_process(
    argv: Sequence[str],
    *,
    payload: bytes | None,
    timeout_seconds: float,
    stdout_limit: int,
    stderr_limit: int = _MAX_STDERR_BYTES,
) -> _ProcessResult:
    """Run a fixed argv without a local shell, bounded in time and bytes.

    stderr is counted but never retained or surfaced; callers only receive a
    static error message.
    """

    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=_child_environment(),
        )
    except (OSError, ValueError):
        raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE) from None

    deadline = time.monotonic() + timeout_seconds
    overflow = threading.Event()
    stdout_chunks: list[bytes] = []
    stderr_count = 0

    def terminate() -> None:
        try:
            process.kill()
        except OSError:
            pass

    def read_stream(stream: Any, limit: int, chunks: list[bytes] | None) -> int:
        total = 0
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    overflow.set()
                    terminate()
                    break
                if chunks is not None:
                    chunks.append(chunk)
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass
        return total

    def write_payload() -> None:
        try:
            if process.stdin is not None:
                process.stdin.write(payload or b"")
                process.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    def count_stderr() -> None:
        nonlocal stderr_count
        stderr_count = read_stream(process.stderr, stderr_limit, None)  # type: ignore[arg-type]

    threads: list[threading.Thread] = [
        threading.Thread(target=read_stream, args=(process.stdout, stdout_limit, stdout_chunks), daemon=True),
        threading.Thread(target=count_stderr, daemon=True),
    ]
    if payload is not None:
        threads.append(threading.Thread(target=write_payload, daemon=True))
    timed_out = False
    try:
        for thread in threads:
            thread.start()
        process.wait(timeout=max(0.001, deadline - time.monotonic()))
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        if isinstance(exc, KeyboardInterrupt):
            raise
        timed_out = True

    for thread in threads:
        thread.join(timeout=5)
    if any(thread.is_alive() for thread in threads):
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE)

    if timed_out or overflow.is_set():
        raise WorkbenchError(COMPUTE_SSH_FAILED, _SSH_FAILED_MESSAGE)
    return _ProcessResult(returncode=process.returncode, stdout=b"".join(stdout_chunks), stderr_bytes=stderr_count)


def _ssh_config_value(keyword: str, value: str) -> str:
    return f'{keyword}="{value}"'


def _child_environment() -> dict[str, str]:
    """Keep the local agent socket, but never a GUI askpass or X display.

    ``IdentitiesOnly=yes`` plus the registered ``IdentityFile`` restricts which
    agent key can sign; ``ForwardAgent=no`` keeps the agent off the remote host.
    """

    environment = dict(os.environ)
    for name in ("SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "DISPLAY"):
        environment.pop(name, None)
    return environment
