"""Offline tests for the fixed Slurm-over-OpenSSH transport.

Protocol tests inject ``_run_process``.  Integration tests execute the very same
fixed remote scripts with the local Git Bash against synthetic remote
directories and fake ``sbatch``/``squeue``/``sacct`` programs.  No SSH client,
network, Slurm installation or real site is touched.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from dft_workbench.compute_admin import slurm
from dft_workbench.core.errors import WorkbenchError

RUN_ID = "0123456789abcdef0123456789abcdef"
OTHER_RUN_ID = "fedcba9876543210fedcba9876543210"
SH = shutil.which("sh")
SITE_CHECKS = dict.fromkeys(
    (
        "run_root", "input_dir", "INCAR", "POSCAR", "KPOINTS", "POTCAR", "vasp_executable", "bash", "sha256sum",
        "sbatch", "srun", "partition_up", "queue_query", "accounting_query",
    ),
    "ok",
)
SITE_ONLY_CHECKS = {
    name: outcome for name, outcome in SITE_CHECKS.items() if name not in {"input_dir", "INCAR", "POSCAR", "KPOINTS", "POTCAR"}
}


def check_response(checks: dict[str, str]) -> bytes:
    return b"DFTW-SLURM-CHECK-1\nstatus=ok\n" + b"".join(
        f"{key}={value}\n".encode("ascii") for key, value in checks.items()
    )


CHECK_RESPONSE = check_response(SITE_CHECKS)
SITE_ONLY_RESPONSE = check_response(SITE_ONLY_CHECKS)


@dataclass
class Profile:
    host: str
    user: str
    port: int
    known_hosts: Path
    identity_file: Path | None
    remote_run_root: str
    timeout_seconds: int


def make_profile(tmp_path: Path, **overrides: object) -> Profile:
    known_hosts = tmp_path / "ssh config" / "known_hosts"
    known_hosts.parent.mkdir(parents=True, exist_ok=True)
    if not known_hosts.exists():
        known_hosts.write_text("login.example.test ssh-ed25519 AAAATEST\n", encoding="ascii")
    values: dict[str, object] = {
        "host": "login.example.test",
        "user": "alice",
        "port": 2222,
        "known_hosts": known_hosts,
        "identity_file": None,
        "remote_run_root": "/srv/dftw/runs",
        "timeout_seconds": 30,
    }
    values.update(overrides)
    return Profile(**values)  # type: ignore[arg-type]


def serve(monkeypatch: pytest.MonkeyPatch, response: bytes = b"", returncode: int = 0) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def fake_run(
        argv: list[str],
        *,
        payload: bytes | None,
        timeout_seconds: float,
        stdout_limit: int,
        stderr_limit: int = slurm._MAX_STDERR_BYTES,
    ) -> slurm._ProcessResult:
        calls.append(
            {
                "argv": list(argv),
                "payload": payload,
                "timeout_seconds": timeout_seconds,
                "stdout_limit": stdout_limit,
                "stderr_limit": stderr_limit,
            }
        )
        return slurm._ProcessResult(returncode=returncode, stdout=response, stderr_bytes=0)

    monkeypatch.setattr(slurm, "_run_process", fake_run)
    return calls


def submit_response(job_id: str = "7001", cluster: str = "") -> bytes:
    return f"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id={job_id}\ncluster={cluster}\n".encode()


def recover_response(job_id: str = "7001", cluster: str = "") -> bytes:
    return f"DFTW-SLURM-RECOVER-1\nstatus=ok\njob_id={job_id}\ncluster={cluster}\n".encode()


def status_response(source: str, state: str = "", exit_code: str = "") -> bytes:
    return f"DFTW-SLURM-STATUS-1\nstatus=ok\nsource={source}\nstate={state}\nexit_code={exit_code}\n".encode()


def fetch_response(payload: bytes, *, size: int | None = None, digest: str | None = None) -> bytes:
    actual_size = len(payload) if size is None else size
    actual_digest = hashlib.sha256(payload).hexdigest() if digest is None else digest
    return (
        f"DFTW-SLURM-FETCH-1\nstatus=ok\nsize={actual_size}\nsha256={actual_digest}\n--\n".encode() + payload
    )


def failed_response(operation: str, reason: str = "sbatch_failed") -> bytes:
    return f"DFTW-SLURM-{operation}-1\nstatus=failed\nreason={reason}\n".encode()


def remote_parts(call: dict[str, object]) -> list[str]:
    argv = call["argv"]
    assert isinstance(argv, list)
    return shlex.split(argv[-1])


def assert_static_error(excinfo: pytest.ExceptionInfo[WorkbenchError], code: str, message: str) -> None:
    assert excinfo.value.code == code
    assert excinfo.value.message == message
    assert excinfo.value.details == {}


# ---------------------------------------------------------------------------
# SSH argv and profile validation


def test_check_uses_the_fixed_ssh_transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = serve(monkeypatch, CHECK_RESPONSE)
    adapter = slurm.SlurmSSH(make_profile(tmp_path))

    assert adapter.check("/srv/dftw/inputs", "/opt/vasp/vasp_std", "compute") == SITE_CHECKS
    (call,) = calls
    assert remote_parts(call)[4:] == ["/srv/dftw/runs", "/srv/dftw/inputs", "/opt/vasp/vasp_std", "compute", "alice"]
    assert call["payload"] is None
    assert call["stdout_limit"] == slurm._MAX_OPERATION_BYTES
    assert call["timeout_seconds"] == 30


def test_site_only_check_uses_the_fixed_ssh_transport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = "/opt/vasp/vasp_std"
    partition = "compute"
    calls = serve(monkeypatch, SITE_ONLY_RESPONSE)
    adapter = slurm.SlurmSSH(make_profile(tmp_path))

    assert adapter.check(None, launcher, partition) == SITE_ONLY_CHECKS
    (call,) = calls
    assert remote_parts(call)[4:] == ["/srv/dftw/runs", "", launcher, partition, "alice"]
    assert call["payload"] is None
    assert call["stdout_limit"] == slurm._MAX_OPERATION_BYTES
    assert call["timeout_seconds"] == 30


@pytest.mark.parametrize(
    "response",
    [
        CHECK_RESPONSE.replace(b"POTCAR=ok\n", b""),
        CHECK_RESPONSE.replace(b"POTCAR=ok\n", b"POTCAR=skipped\n"),
        CHECK_RESPONSE.replace(b"input_dir=ok\n", b"input_dir=failed\n"),
        CHECK_RESPONSE + b"private=remote-path\n",
    ],
)
def test_check_rejects_invalid_remote_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes
) -> None:
    serve(monkeypatch, response)
    adapter = slurm.SlurmSSH(make_profile(tmp_path))

    with pytest.raises(WorkbenchError) as excinfo:
        adapter.check("/srv/dftw/inputs", "/opt/vasp/vasp_std", "compute")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.parametrize(
    "response",
    [
        SITE_ONLY_RESPONSE.replace(b"bash=ok\n", b""),
        SITE_ONLY_RESPONSE.replace(b"bash=ok\n", b"bash=skipped\n"),
        CHECK_RESPONSE,
    ],
)
def test_site_only_check_requires_exact_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes
) -> None:
    serve(monkeypatch, response)
    adapter = slurm.SlurmSSH(make_profile(tmp_path))

    with pytest.raises(WorkbenchError) as excinfo:
        adapter.check(None, "/opt/vasp/vasp_std", "compute")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


def test_check_rejects_overlapping_directories_without_ssh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = serve(monkeypatch)
    adapter = slurm.SlurmSSH(make_profile(tmp_path))

    with pytest.raises(WorkbenchError) as excinfo:
        adapter.check("/srv/dftw/runs/inputs", "/opt/vasp/vasp_std", "compute")
    assert_static_error(excinfo, "CONFIG_INVALID", "The input and run directories must be separate.")
    assert calls == []


def test_ssh_argv_is_fixed_and_supports_known_hosts_with_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = tmp_path / "ssh keys" / "id ed25519"
    identity.parent.mkdir()
    identity.write_text("PRIVATE KEY\n", encoding="ascii")
    profile = make_profile(
        tmp_path,
        known_hosts=tmp_path / "ssh config" / "known_hosts",
        identity_file=identity,
    )
    calls = serve(monkeypatch, submit_response())
    script = b"#!/bin/sh\nmodule load vasp\nsrun vasp_std\n"
    result = slurm.SlurmSSH(profile).submit(RUN_ID, "/srv/dftw/input", script)

    assert result == {"job_id": "7001", "cluster": None}
    assert len(calls) == 1
    call = calls[0]
    argv = call["argv"]
    assert isinstance(argv, list)
    assert argv[0] == "ssh"
    assert argv[argv.index("-F") + 1] == "none"
    assert "-T" in argv
    assert argv[argv.index("-p") + 1] == "2222"
    assert argv[argv.index("-l") + 1] == "alice"
    options = [argv[index + 1] for index, value in enumerate(argv) if value == "-o"]
    for expected in (
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "ClearAllForwardings=yes",
        "ForwardAgent=no",
        "ForwardX11=no",
        "Tunnel=no",
        "PermitLocalCommand=no",
        "ProxyCommand=none",
        "ProxyJump=none",
        "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no",
        "HostbasedAuthentication=no",
        "PreferredAuthentications=publickey",
        "IdentitiesOnly=yes",
        "UpdateHostKeys=no",
        "GlobalKnownHostsFile=/dev/null",
    ):
        assert expected in options
    assert not any(option.startswith("IdentityAgent=") for option in options)
    known_hosts = next(option for option in options if option.startswith("UserKnownHostsFile="))
    assert known_hosts == f'UserKnownHostsFile="{profile.known_hosts.resolve().as_posix()}"'
    assert " " in known_hosts
    identity_option = next(option for option in options if option.startswith("IdentityFile="))
    assert identity_option == f'IdentityFile="{identity.resolve().as_posix()}"'
    assert argv[-2] == "login.example.test"
    assert call["payload"] == script
    assert call["timeout_seconds"] == 30
    assert call["stdout_limit"] == slurm._MAX_OPERATION_BYTES

    parts = remote_parts(call)
    assert parts[:4] == ["/bin/sh", "-c", slurm._SUBMIT_REMOTE, "dftw-slurm"]
    assert parts[4:] == [
        "/srv/dftw/runs",
        RUN_ID,
        "SUBMIT",
        "/srv/dftw/input",
        hashlib.sha256(script).hexdigest(),
    ]


@pytest.mark.parametrize(
    ("host", "expected"),
    [("2001:db8::1", "2001:db8::1"), ("[2001:db8::1]", "2001:db8::1"), ("::1", "::1")],
)
def test_ssh_argv_accepts_ipv6_literals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, expected: str
) -> None:
    profile = make_profile(tmp_path, host=host)
    calls = serve(monkeypatch, b"DFTW-SLURM-RECOVER-1\nstatus=none\n")
    assert slurm.SlurmSSH(profile).recover(RUN_ID) is None
    argv = calls[0]["argv"]
    assert isinstance(argv, list)
    assert argv[-2] == expected


@pytest.mark.parametrize(
    "overrides",
    [
        {"host": "-oProxyCommand=touch /tmp/pwned"},
        {"host": "login.example.test -p 22"},
        {"host": "user@login.example.test"},
        {"host": "login.example.test\nProxyCommand=x"},
        {"host": "[2001:db8::1"},
        {"host": "2001:db8::zz"},
        {"user": "-alice"},
        {"user": "alice@host"},
        {"user": "alice\nbob"},
        {"port": 0},
        {"port": 65536},
        {"port": True},
        {"timeout_seconds": 0},
        {"timeout_seconds": True},
        {"remote_run_root": "srv/dftw/runs"},
        {"remote_run_root": "/srv/dftw/../runs"},
        {"remote_run_root": "/srv/dftw/runs/"},
        {"remote_run_root": "/"},
        {"identity_file": "relative-key"},
    ],
)
def test_profile_rejects_unsafe_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    calls = serve(monkeypatch)
    profile = make_profile(tmp_path, **overrides)
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(profile)
    assert_static_error(excinfo, "CONFIG_INVALID", slurm._PROFILE_MESSAGE)
    assert calls == []


def test_profile_rejects_missing_known_hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = serve(monkeypatch)
    profile = make_profile(tmp_path, known_hosts=tmp_path / "absent" / "known_hosts")
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(profile)
    assert_static_error(excinfo, "CONFIG_INVALID", slurm._PROFILE_MESSAGE)
    assert calls == []


@pytest.mark.parametrize("filename", ["known%hosts", "known$hosts"])
def test_profile_rejects_ssh_path_expansion_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str
) -> None:
    path = tmp_path / filename
    path.write_text("login.example.test ssh-ed25519 AAAATEST\n", encoding="ascii")
    calls = serve(monkeypatch)
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path, known_hosts=path))
    assert_static_error(excinfo, "CONFIG_INVALID", slurm._PROFILE_MESSAGE)
    assert calls == []


# ---------------------------------------------------------------------------
# submit / recover


@pytest.mark.parametrize("cluster", ["", "alpha", "cluster-1.example"])
def test_submit_returns_strict_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cluster: str) -> None:
    calls = serve(monkeypatch, submit_response("12345", cluster))
    result = slurm.SlurmSSH(make_profile(tmp_path)).submit(RUN_ID, "/srv/dftw/input", b"#!/bin/sh\n")
    assert result == {"job_id": "12345", "cluster": cluster or None}
    assert calls[0]["payload"] == b"#!/bin/sh\n"


@pytest.mark.parametrize(
    "response",
    [
        b"",
        b"12345\n",
        b"DFTW-SLURM-SUBMIT-1\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12x\ncluster=\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=bad cluster\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=a;b\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=all\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=ALL\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=a,b\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=.bad\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=\nreason=x\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\njob_id=12346\ncluster=\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=failed\nreason=Bad-Reason\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=failed\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=unknown\n",
        b"DFTW-SLURM-SUBMIT-1\r\nstatus=ok\r\njob_id=12345\r\ncluster=\r\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njob_id=12345\ncluster=\n\n",
        b"DFTW-SLURM-SUBMIT-1\nstatus=ok\njobid=12345\ncluster=\n",
        b"\xff\xfe",
    ],
)
def test_submit_rejects_malformed_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes
) -> None:
    serve(monkeypatch, response)
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).submit(RUN_ID, "/srv/dftw/input", b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


def test_submit_controlled_failure_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, failed_response("SUBMIT", "sbatch_failed"))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).submit(RUN_ID, "/srv/dftw/input", b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


def test_submit_nonzero_ssh_exit_is_transport_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, submit_response(), returncode=255)
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).submit(RUN_ID, "/srv/dftw/input", b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)


@pytest.mark.parametrize(
    "run_id",
    ["0" * 31, "0" * 33, "A" * 32, "../" + "0" * 29, "", None, 123],
)
def test_submit_rejects_invalid_run_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: object
) -> None:
    calls = serve(monkeypatch, submit_response())
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).submit(run_id, "/srv/dftw/input", b"#!/bin/sh\n")  # type: ignore[arg-type]
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert calls == []


@pytest.mark.parametrize(
    "input_dir",
    [
        "srv/dftw/input",
        "/srv/dftw/../input",
        "/srv/dftw/./input",
        "/srv/dftw/input/",
        "/srv/dftw/runs",
        "/srv/dftw/runs/child",
        "/",
        "",
        "/srv/dftw/input\x00",
        "/srv/dftw/in\nput",
    ],
)
def test_submit_rejects_unsafe_input_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, input_dir: str
) -> None:
    calls = serve(monkeypatch, submit_response())
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).submit(RUN_ID, input_dir, b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert calls == []


@pytest.mark.parametrize(
    "script",
    [b"", b"#!/bin/sh\n\x00", b"x" * (slurm._MAX_SCRIPT_BYTES + 1), "#!/bin/sh\n"],
)
def test_submit_rejects_unsafe_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: object
) -> None:
    calls = serve(monkeypatch, submit_response())
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).submit(RUN_ID, "/srv/dftw/input", script)  # type: ignore[arg-type]
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert calls == []


def test_recover_reads_receipt_or_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = slurm.SlurmSSH(make_profile(tmp_path))
    serve(monkeypatch, recover_response("12345", "alpha"))
    assert server.recover(RUN_ID) == {"job_id": "12345", "cluster": "alpha"}
    serve(monkeypatch, b"DFTW-SLURM-RECOVER-1\nstatus=none\n")
    assert server.recover(RUN_ID) is None
    serve(monkeypatch, failed_response("RECOVER", "receipt_invalid"))
    with pytest.raises(WorkbenchError) as excinfo:
        server.recover(RUN_ID)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)
    serve(monkeypatch, b"DFTW-SLURM-RECOVER-1\nstatus=none\njob_id=1\n")
    with pytest.raises(WorkbenchError) as excinfo:
        server.recover(RUN_ID)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.parametrize("cluster", ["all", "ALL", "a,b", ".bad"])
def test_recover_rejects_ambiguous_cluster_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cluster: str
) -> None:
    serve(monkeypatch, recover_response("12345", cluster))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).recover(RUN_ID)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


# ---------------------------------------------------------------------------
# status


@pytest.mark.parametrize(
    ("state", "expected_state", "expected_slurm"),
    [
        ("PENDING", "queued", "PENDING"),
        ("REQUEUED", "queued", "REQUEUED"),
        ("SPECIAL_EXIT", "queued", "SPECIAL_EXIT"),
        ("RUNNING", "running", "RUNNING"),
        ("CONFIGURING", "running", "CONFIGURING"),
        ("COMPLETING", "running", "COMPLETING"),
        ("SUSPENDED", "running", "SUSPENDED"),
        ("PREEMPTED", "unknown", "PREEMPTED"),
        ("MYSTERY", "unknown", "MYSTERY"),
    ],
)
def test_status_queue_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    expected_state: str,
    expected_slurm: str,
) -> None:
    serve(monkeypatch, status_response("queue", state))
    result = slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "12345", "cluster": None})
    assert result == {"state": expected_state, "slurm_state": expected_slurm, "exit_code": None}


def test_status_pending_timestamps_and_wait_durations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    serve(
        monkeypatch,
        status_response("queue", "PENDING")
        + b"queue_reason=Priority\nsubmitted_at=2026-11-30T06:00:00\n"
        b"eligible_at=2026-11-30T06:15:00\nestimated_start_at=2027-12-01T07:35:20\n",
    )
    result = slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "12345", "cluster": None})
    assert result["state"] == "queued"
    assert result["queue"].summary("2026-12-01T07:52:43+00:00") == {
        "reason": "Priority",
        "submitted_at": "2026-11-30T06:00:00+00:00",
        "eligible_at": "2026-11-30T06:15:00+00:00",
        "estimated_start_at": "2027-12-01T07:35:20+00:00",
        "wait_seconds": 93163,
        "eligible_wait_seconds": 92263,
    }


def test_status_pending_keeps_missing_invalid_and_future_values_distinct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(
        monkeypatch,
        status_response("queue", "PENDING")
        + b"queue_reason=site-internal\nsubmitted_at=2026-11-31T12:00:00\n"
        b"eligible_at=2026-12-02T00:00:00\nestimated_start_at=N/A\n",
    )
    result = slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "12345", "cluster": None})
    assert result["state"] == "queued"
    assert result["queue"].summary("2026-12-01T07:52:43+00:00") == {
        "reason": None,
        "submitted_at": None,
        "eligible_at": "2026-12-02T00:00:00+00:00",
        "estimated_start_at": None,
        "wait_seconds": None,
        "eligible_wait_seconds": None,
    }


@pytest.mark.parametrize(
    ("state", "exit_code", "expected_state", "expected_slurm", "expected_exit"),
    [
        ("COMPLETED", "0:0", "completed", "COMPLETED", "0:0"),
        ("COMPLETED", "1:0", "failed", "COMPLETED", "1:0"),
        ("FAILED", "1:2", "failed", "FAILED", "1:2"),
        ("TIMEOUT", "0:15", "failed", "TIMEOUT", "0:15"),
        ("CANCELLED by 123", "0:15", "failed", "CANCELLED", "0:15"),
        ("OUT_OF_MEMORY", "0:9", "failed", "OUT_OF_MEMORY", "0:9"),
        ("SPECIAL_EXIT", "0:0", "queued", "SPECIAL_EXIT", None),
        ("PREEMPTED", "0:0", "unknown", "PREEMPTED", None),
        ("MYSTERY", "0:0", "unknown", "MYSTERY", None),
    ],
)
def test_status_accounting_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    exit_code: str,
    expected_state: str,
    expected_slurm: str,
    expected_exit: str | None,
) -> None:
    serve(monkeypatch, status_response("accounting", state, exit_code))
    result = slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "12345", "cluster": None})
    assert result == {"state": expected_state, "slurm_state": expected_slurm, "exit_code": expected_exit}


@pytest.mark.parametrize(
    ("receipt_cluster", "expected_argument"),
    [(None, ""), ("alpha", "alpha"), ("cluster-1.example", "cluster-1.example")],
)
def test_status_passes_saved_cluster_to_remote(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    receipt_cluster: str | None,
    expected_argument: str,
) -> None:
    calls = serve(monkeypatch, status_response("queue", "RUNNING"))
    result = slurm.SlurmSSH(make_profile(tmp_path)).status(
        RUN_ID, {"job_id": "12345", "cluster": receipt_cluster}
    )
    assert result == {"state": "running", "slurm_state": "RUNNING", "exit_code": None}
    parts = remote_parts(calls[0])
    assert parts[4:] == ["/srv/dftw/runs", RUN_ID, "STATUS", "12345", expected_argument]


@pytest.mark.parametrize("source", ["none", "ambiguous"])
def test_status_missing_or_ambiguous_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    serve(monkeypatch, status_response(source))
    result = slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "12345", "cluster": None})
    assert result == {"state": "unknown", "slurm_state": None, "exit_code": None}


@pytest.mark.parametrize(
    "response",
    [
        status_response("queue"),
        status_response("queue", "RUN|NING"),
        status_response("queue", "RUNNING", "0"),
        status_response("queue", "RUNNING", "0:0:0"),
        status_response("queue", "RUNNING", "0:0"),
        status_response("queue", "COMPLETED"),
        status_response("queue", "PENDING") + b"queue_reason=Resources\n",
        status_response("accounting", "PENDING", "0:0")
        + b"queue_reason=Priority\nsubmitted_at=\neligible_at=\nestimated_start_at=\n",
        status_response("accounting", "COMPLETED"),
        status_response("accounting", "COMPLETED", "0"),
        status_response("squeue", "RUNNING"),
        b"DFTW-SLURM-STATUS-1\nstatus=ok\nsource=none\nstate=X\nexit_code=\n",
        b"DFTW-SLURM-STATUS-1\nstatus=ok\nsource=none\nstate=\n",
        failed_response("STATUS", "receipt_mismatch"),
    ],
)
def test_status_rejects_inconsistent_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes
) -> None:
    serve(monkeypatch, response)
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "12345", "cluster": None})
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.parametrize(
    "receipt",
    [
        None,
        {},
        {"job_id": "12x"},
        {"job_id": 12345},
        {"job_id": "12345", "cluster": 5},
        {"job_id": "12345", "cluster": "-bad"},
        {"job_id": "12345", "cluster": "bad cluster"},
        {"job_id": "12345", "cluster": "all"},
        {"job_id": "12345", "cluster": "ALL"},
        {"job_id": "12345", "cluster": "a,b"},
        {"job_id": "12345", "cluster": ".bad"},
        {"job_id": "12345", "cluster": "alpha;beta"},
        {"job_id": "12345", "cluster": "alpha --local"},
    ],
)
def test_status_rejects_invalid_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, receipt: object
) -> None:
    calls = serve(monkeypatch, status_response("none"))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, receipt)  # type: ignore[arg-type]
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert calls == []


# ---------------------------------------------------------------------------
# fetch


def test_fetch_returns_verified_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"free  energy   TOTEN  =  -12.345 eV\n"
    calls = serve(monkeypatch, fetch_response(payload))
    result = slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, "OUTCAR", 4096)
    assert result == payload
    assert calls[0]["stdout_limit"] == 4096 + slurm._FETCH_HEADER_ALLOWANCE
    parts = remote_parts(calls[0])
    assert parts[4:] == ["/srv/dftw/runs", RUN_ID, "FETCH", "OUTCAR", "4096"]


def test_fetch_accepts_empty_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, fetch_response(b""))
    assert slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, "INCAR", 10) == b""


@pytest.mark.parametrize("name", ["EIGENVAL", "PROCAR"])
def test_fetch_accepts_band_result_basenames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    payload = f"{name}-fixture\n".encode()
    calls = serve(monkeypatch, fetch_response(payload))
    assert slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, name, 100) == payload
    assert remote_parts(calls[0])[7] == name


@pytest.mark.parametrize("status", ["missing"])
def test_fetch_missing_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    serve(monkeypatch, f"DFTW-SLURM-FETCH-1\nstatus={status}\n".encode())
    assert slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, "CONTCAR", 10) is None


@pytest.mark.parametrize("status", ["invalid", "too_large"])
def test_fetch_controlled_rejections_are_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    serve(monkeypatch, f"DFTW-SLURM-FETCH-1\nstatus={status}\n".encode())
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, "OUTCAR", 10)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.parametrize(
    "response",
    [
        b"",
        b"DFTW-SLURM-FETCH-1\nstatus=ok\nsize=3\nsha256=" + b"0" * 64 + b"\n",
        fetch_response(b"abc", size=2),
        fetch_response(b"abc", size=4),
        fetch_response(b"abc", digest="0" * 64),
        fetch_response(b"abc", digest="A" * 64),
        b"DFTW-SLURM-FETCH-1\nstatus=ok\nsize=3\nsha256=" + b"0" * 64 + b"\n--\nextra",
        b"DFTW-SLURM-FETCH-1\nstatus=ok\nsize=3\n--\nabc",
        b"DFTW-SLURM-FETCH-1\nstatus=failed\nreason=read_failed\n--\n",
        b"DFTW-SLURM-FETCH-1\nstatus=missing\njob_id=1\n",
        b"DFTW-SLURM-FETCH-1\r\nstatus=missing\r\n",
        b"\xff\xfe",
    ],
)
@pytest.mark.parametrize("name", ["OUTCAR", "EIGENVAL", "PROCAR"])
def test_fetch_rejects_corrupt_or_oversized_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: bytes, name: str
) -> None:
    serve(monkeypatch, response)
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, name, 10)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


def test_fetch_rejects_size_above_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"abcdef"
    serve(monkeypatch, fetch_response(payload))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, "OUTCAR", 5)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.parametrize(
    "name",
    ["POTCAR", "CHGCAR", "outcar", "OUTCAR\n", "../OUTCAR", "OUTCAR/..", "PROCAR/..", "", None],
)
def test_fetch_rejects_unlisted_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: object
) -> None:
    calls = serve(monkeypatch, fetch_response(b""))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, name, 10)  # type: ignore[arg-type]
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert calls == []


@pytest.mark.parametrize("limit", [0, -1, True, "10", 1.5, slurm._MAX_FETCH_BYTES + 1])
def test_fetch_rejects_invalid_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: object
) -> None:
    calls = serve(monkeypatch, fetch_response(b""))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).fetch(RUN_ID, "OUTCAR", limit)  # type: ignore[arg-type]
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert calls == []


# ---------------------------------------------------------------------------
# Local process runner: timeout, byte caps, payload delivery


@pytest.mark.subprocess
def test_run_process_delivers_payload() -> None:
    code = "import sys; data = sys.stdin.buffer.read(); sys.stdout.buffer.write(data[::-1])"
    result = slurm._run_process(
        [sys.executable, "-c", code], payload=b"abcdef", timeout_seconds=30, stdout_limit=1024
    )
    assert result.returncode == 0
    assert result.stdout == b"fedcba"
    assert result.stderr_bytes == 0


def test_child_environment_keeps_local_agent_and_strips_askpass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/local-agent.sock")
    monkeypatch.setenv("SSH_AGENT_PID", "4321")
    monkeypatch.setenv("SSH_ASKPASS", "/tmp/askpass")
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "force")
    monkeypatch.setenv("DISPLAY", ":0")
    environment = slurm._child_environment()
    assert environment["SSH_AUTH_SOCK"] == "/tmp/local-agent.sock"
    assert environment["SSH_AGENT_PID"] == "4321"
    assert "SSH_ASKPASS" not in environment
    assert "SSH_ASKPASS_REQUIRE" not in environment
    assert "DISPLAY" not in environment


@pytest.mark.subprocess
def test_run_process_exposes_agent_socket_to_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/local-agent.sock")
    monkeypatch.setenv("SSH_ASKPASS", "sentinel-askpass")
    code = (
        "import os;"
        "print(os.environ.get('SSH_AUTH_SOCK', ''));"
        "print(os.environ.get('SSH_ASKPASS', ''))"
    )
    result = slurm._run_process(
        [sys.executable, "-c", code], payload=None, timeout_seconds=30, stdout_limit=1024
    )
    assert result.stdout.splitlines() == [b"/tmp/local-agent.sock", b""]


@pytest.mark.subprocess
def test_run_process_returns_nonzero_without_echo(tmp_path: Path) -> None:
    code = "import sys; sys.stderr.write('secret-stderr'); sys.exit(7)"
    result = slurm._run_process([sys.executable, "-c", code], payload=None, timeout_seconds=30, stdout_limit=1024)
    assert result.returncode == 7
    assert result.stdout == b""
    assert result.stderr_bytes == len("secret-stderr")


@pytest.mark.subprocess
def test_run_process_enforces_overall_timeout() -> None:
    started = time.monotonic()
    with pytest.raises(WorkbenchError) as excinfo:
        slurm._run_process(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            payload=None,
            timeout_seconds=0.5,
            stdout_limit=1024,
        )
    assert_static_error(excinfo, slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)
    assert time.monotonic() - started < 20


@pytest.mark.subprocess
def test_run_process_terminates_child_on_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = subprocess.Popen
    children = []

    def interruptible_spawn(*args, **kwargs):
        child = spawn(*args, **kwargs)
        children.append(child)
        real_wait = child.wait

        def interrupt_wait(*args, **kwargs):
            child.wait = real_wait
            raise KeyboardInterrupt

        child.wait = interrupt_wait
        return child

    monkeypatch.setattr(subprocess, "Popen", interruptible_spawn)
    try:
        with pytest.raises(KeyboardInterrupt):
            slurm._run_process(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                payload=None,
                timeout_seconds=30,
                stdout_limit=1024,
            )
        child, = children
        assert child.poll() is not None
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


@pytest.mark.subprocess
def test_run_process_caps_stdout_and_hides_content() -> None:
    code = "import sys; sys.stdout.write('sensitive-stdout' * 10000)"
    with pytest.raises(WorkbenchError) as excinfo:
        slurm._run_process([sys.executable, "-c", code], payload=None, timeout_seconds=30, stdout_limit=1024)
    assert_static_error(excinfo, slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)
    assert "sensitive" not in excinfo.value.message


@pytest.mark.subprocess
def test_run_process_caps_stderr_and_hides_content() -> None:
    code = "import sys; sys.stderr.write('sensitive-stderr' * 10000)"
    with pytest.raises(WorkbenchError) as excinfo:
        slurm._run_process(
            [sys.executable, "-c", code],
            payload=None,
            timeout_seconds=30,
            stdout_limit=1024,
            stderr_limit=1024,
        )
    assert_static_error(excinfo, slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)
    assert "sensitive" not in excinfo.value.message


# ---------------------------------------------------------------------------
# Local Git Bash integration against synthetic remote directories

pytest_local = pytest.mark.skipif(SH is None, reason="A POSIX sh (Git Bash) is required for local script tests.")

# The fixed remote programs must scrub every login-environment selector that
# could redirect a scheduler read to a federation or another cluster.
_ENV_GUARD = (
    'if [ -n "${SLURM_CLUSTERS+x}" ] || [ -n "${SACCT_FEDERATION+x}" ] '
    '|| [ -n "${SQUEUE_FEDERATION+x}" ] || [ -n "${SQUEUE_SIBLING+x}" ]; then '
    'printf \'polluted\\n\' > "$DFTW_CLUSTERS_RECORD"; fi\n'
)


def posix_path(path: Path) -> str:
    assert SH is not None
    completed = subprocess.run(
        [SH, "-c", 'cd "$1" && pwd -P', "sh", path.parent.as_posix()],
        capture_output=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.decode("utf-8").strip() + "/" + path.name


def write_tool(bin_path: Path, name: str, body: str) -> None:
    path = bin_path / name
    path.write_bytes(("#!/bin/sh\n" + body).encode("utf-8"))
    path.chmod(0o755)


@dataclass
class LocalEnv:
    base: Path
    root_path: Path
    input_path: Path
    bin_path: Path
    root: str
    input_dir: str
    counter: Path
    ln_record: Path
    squeue_record: Path
    sacct_record: Path
    squeue_args: Path
    sacct_args: Path
    clusters_record: Path
    profile: Profile


@pytest.fixture
def local_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalEnv:
    if SH is None:
        pytest.skip("A POSIX sh (Git Bash) is required for local script tests.")
    base = tmp_path / "remote root with space"
    root_path = base / "runs"
    input_path = base / "inputs"
    bin_path = base / "bin"
    for directory in (root_path, input_path, bin_path):
        directory.mkdir(parents=True)
    input_path.joinpath("INCAR").write_bytes(b"INCAR-INPUT\n")
    input_path.joinpath("POSCAR").write_bytes(b"POSCAR-INPUT\n")
    input_path.joinpath("KPOINTS").write_bytes(b"KPOINTS-INPUT\n")
    input_path.joinpath("POTCAR").write_bytes(b"POTCAR-BODY-MARKER\n")

    root = posix_path(root_path)
    input_dir = posix_path(input_path)
    counter = base / "sbatch.counter"
    counter.write_bytes(b"")
    ln_record = base / "ln.args"
    squeue_record = base / "squeue.called"
    sacct_record = base / "sacct.called"
    squeue_args = base / "squeue.args"
    sacct_args = base / "sacct.args"
    clusters_record = base / "clusters.leak"

    write_tool(
        bin_path,
        "sbatch",
        'printf \'x\\n\' >> "$DFTW_COUNTER"\n'
        'printf \'%s\\n\' "$PWD" > sbatch.cwd\n'
        'printf \'%s\\n\' "$@" > sbatch.args\n'
        'if [ -n "${SBATCH_PARTITION+x}" ]; then printf \'polluted\\n\' > sbatch.polluted; fi\n'
        + _ENV_GUARD
        + 'if [ -n "${DFTW_KEEP+x}" ]; then printf \'kept\\n\' > sbatch.kept; fi\n'
        "printf '%s\\n' '7001'\n",
    )
    real_ln = shutil.which("ln")
    real_ln_posix = posix_path(Path(real_ln)) if real_ln else "/usr/bin/ln"
    write_tool(
        bin_path,
        "ln",
        'printf \'%s\\n\' "$@" > "$DFTW_LN_RECORD"\n'
        f"exec {shlex.quote(real_ln_posix)} \"$@\"\n",
    )
    write_tool(
        bin_path,
        "squeue",
        'printf \'called\\n\' >> "$DFTW_SQUEUE_RECORD"\n'
        'printf \'%s\\n\' "$@" > "$DFTW_SQUEUE_ARGS"\n' + _ENV_GUARD + "exit 0\n",
    )
    write_tool(
        bin_path,
        "sacct",
        'printf \'called\\n\' >> "$DFTW_SACCT_RECORD"\n'
        'printf \'%s\\n\' "$@" > "$DFTW_SACCT_ARGS"\n' + _ENV_GUARD + "exit 0\n",
    )

    monkeypatch.setenv("PATH", str(bin_path) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("DFTW_COUNTER", posix_path(counter))
    monkeypatch.setenv("DFTW_LN_RECORD", posix_path(ln_record))
    monkeypatch.setenv("DFTW_SQUEUE_RECORD", posix_path(squeue_record))
    monkeypatch.setenv("DFTW_SACCT_RECORD", posix_path(sacct_record))
    monkeypatch.setenv("DFTW_SQUEUE_ARGS", posix_path(squeue_args))
    monkeypatch.setenv("DFTW_SACCT_ARGS", posix_path(sacct_args))
    monkeypatch.setenv("DFTW_CLUSTERS_RECORD", posix_path(clusters_record))
    monkeypatch.setenv("DFTW_KEEP", "1")
    monkeypatch.setenv("SBATCH_PARTITION", "must-not-leak")
    monkeypatch.setenv("SLURM_CLUSTERS", "must-not-leak")
    monkeypatch.setenv("SACCT_FEDERATION", "must-not-leak")
    monkeypatch.setenv("SQUEUE_FEDERATION", "must-not-leak")
    monkeypatch.setenv("SQUEUE_SIBLING", "must-not-leak")

    profile = make_profile(tmp_path, remote_run_root=root)
    return LocalEnv(
        base=base,
        root_path=root_path,
        input_path=input_path,
        bin_path=bin_path,
        root=root,
        input_dir=input_dir,
        counter=counter,
        ln_record=ln_record,
        squeue_record=squeue_record,
        sacct_record=sacct_record,
        squeue_args=squeue_args,
        sacct_args=sacct_args,
        clusters_record=clusters_record,
        profile=profile,
    )


class LocalSSH(slurm.SlurmSSH):
    """Runs the produced remote command line with the local POSIX shell."""

    def _execute_remote(self, remote_command: str, *, payload: bytes | None, stdout_limit: int) -> bytes:
        assert SH is not None
        # Git for Windows sh can truncate an escaped multiline argv element.
        # Read the command from a file so stdin remains available for job scripts.
        with TemporaryDirectory(dir=Path(self._settings.known_hosts).parent) as directory:
            command_file = Path(directory) / "remote.sh"
            command_file.write_bytes((remote_command + "\n").encode("utf-8"))
            result = slurm._run_process(
                [SH, command_file.as_posix()],
                payload=payload,
                timeout_seconds=60,
                stdout_limit=stdout_limit,
            )
        if result.returncode != 0:
            raise WorkbenchError(slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)
        return result.stdout


def run_local_submit(env: LocalEnv, script: bytes = b"#!/bin/sh\necho hello\n") -> dict[str, object]:
    return LocalSSH(env.profile).submit(RUN_ID, env.input_dir, script)


@pytest.mark.subprocess
@pytest_local
@pytest.mark.parametrize("include_inputs", [False, True])
def test_local_site_check_is_read_only_and_scopes_scheduler_queries(
    local_env: LocalEnv, monkeypatch: pytest.MonkeyPatch, include_inputs: bool
) -> None:
    env = local_env
    monkeypatch.setenv("SINFO_ALL", "1")
    monkeypatch.setenv("SINFO_FEDERATION", "1")
    write_tool(
        env.bin_path,
        "sinfo",
        'test -z "${SINFO_ALL+x}${SINFO_FEDERATION+x}${SLURM_CLUSTERS+x}" || exit 1\n'
        'test "$*" = "--local --noheader --partition=compute --format=%R|%a" || exit 2\n'
        "printf 'compute|up\\n'\n",
    )
    for name in ("srun", "vasp_std"):
        write_tool(env.bin_path, name, 'echo launched >> "$DFTW_COUNTER"\n')
    inputs = {path.name: path.read_bytes() for path in env.input_path.iterdir()}

    input_dir = env.input_dir if include_inputs else None
    checks = LocalSSH(env.profile).check(input_dir, posix_path(env.bin_path / "vasp_std"), "compute")

    assert checks == (SITE_CHECKS if include_inputs else SITE_ONLY_CHECKS)
    assert scheduler_args(env.squeue_args) == ["--local", "--noheader", "--user=alice", "--format=%i"]
    assert scheduler_args(env.sacct_args) == [
        "--local", "--noheader", "--allocations", "--user=alice", "--starttime=now", "--format=JobIDRaw"
    ]
    assert list(env.root_path.iterdir()) == []
    assert {path.name: path.read_bytes() for path in env.input_path.iterdir()} == inputs
    assert env.counter.read_bytes() == b""
    assert not env.ln_record.exists()
    assert not env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
@pytest.mark.parametrize("missing_directory", [False, True])
def test_local_site_check_reports_independent_failures(local_env: LocalEnv, missing_directory: bool) -> None:
    env = local_env
    write_tool(env.bin_path, "sinfo", "printf 'compute|down\\nother|up\\n'\n")
    configure_sacct(env.bin_path, "printf 'private diagnostic\\n' >&2\nexit 1\n")
    env.input_path.joinpath("KPOINTS").unlink()
    input_dir = env.input_dir + "/missing" if missing_directory else env.input_dir

    checks = LocalSSH(env.profile).check(input_dir, posix_path(env.bin_path / "missing"), "compute")

    assert checks["partition_up"] == "failed"
    assert checks["accounting_query"] == "failed"
    assert checks["queue_query"] == "ok"
    assert checks["vasp_executable"] == "failed"
    if missing_directory:
        assert checks["input_dir"] == "failed"
        assert all(checks[name] == "skipped" for name in ("INCAR", "POSCAR", "KPOINTS", "POTCAR"))
    else:
        assert checks["input_dir"] == "ok"
        assert checks["KPOINTS"] == "failed"
        assert checks["POTCAR"] == "ok"
    assert list(env.root_path.iterdir()) == []
    assert env.counter.read_bytes() == b""


@pytest.mark.subprocess
@pytest_local
def test_local_submit_creates_isolated_run_directory(local_env: LocalEnv) -> None:
    script = b"#!/bin/sh\nmodule load vasp\nsrun vasp_std\n"
    result = run_local_submit(local_env, script)

    assert result == {"job_id": "7001", "cluster": None}
    run_dir = local_env.root_path / RUN_ID
    assert (run_dir / "INCAR").read_bytes() == b"INCAR-INPUT\n"
    assert (run_dir / "POSCAR").read_bytes() == b"POSCAR-INPUT\n"
    assert (run_dir / "KPOINTS").read_bytes() == b"KPOINTS-INPUT\n"
    assert (run_dir / "POTCAR").read_bytes() == b"POTCAR-BODY-MARKER\n"
    assert (run_dir / "job.sh").read_bytes() == script
    assert (run_dir / "submit.receipt").read_bytes() == (
        f"DFTW-SLURM-RECEIPT-1\nrun_id={RUN_ID}\njob_id=7001\ncluster=\n".encode()
    )

    assert (run_dir / "sbatch.cwd").read_text(encoding="utf-8").strip() == f"{local_env.root}/{RUN_ID}"
    arguments = (run_dir / "sbatch.args").read_text(encoding="utf-8").splitlines()
    assert arguments == ["--parsable", "--no-requeue", f"--job-name=dftw-{RUN_ID}", "./job.sh"]
    assert not (run_dir / "sbatch.polluted").exists()
    assert (run_dir / "sbatch.kept").exists()
    assert not local_env.clusters_record.exists()
    assert local_env.counter.read_bytes() == b"x\n"

    link_arguments = local_env.ln_record.read_bytes().decode("utf-8").splitlines()
    assert link_arguments == ["-s", f"{local_env.input_dir}/POTCAR", f"{local_env.root}/{RUN_ID}/POTCAR"]


@pytest.mark.subprocess
@pytest_local
def test_local_recover_reads_only_the_fixed_receipt(local_env: LocalEnv) -> None:
    transport = LocalSSH(local_env.profile)
    run_local_submit(local_env)
    assert transport.recover(RUN_ID) == {"job_id": "7001", "cluster": None}
    assert transport.recover(OTHER_RUN_ID) is None
    assert local_env.counter.read_bytes() == b"x\n"


@pytest.mark.subprocess
@pytest_local
def test_local_second_submit_never_overwrites_or_resubmits(local_env: LocalEnv) -> None:
    transport = LocalSSH(local_env.profile)
    run_local_submit(local_env)
    receipt = (local_env.root_path / RUN_ID / "submit.receipt").read_bytes()
    with pytest.raises(WorkbenchError) as excinfo:
        transport.submit(RUN_ID, local_env.input_dir, b"#!/bin/sh\ndifferent\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)
    assert (local_env.root_path / RUN_ID / "submit.receipt").read_bytes() == receipt
    assert (local_env.root_path / RUN_ID / "job.sh").read_bytes() == b"#!/bin/sh\necho hello\n"
    assert local_env.counter.read_bytes() == b"x\n"


@pytest.mark.subprocess
@pytest_local
def test_local_lost_reply_is_recovered_without_resubmission(local_env: LocalEnv) -> None:
    class DroppingSSH(LocalSSH):
        def _execute_remote(self, remote_command: str, *, payload: bytes | None, stdout_limit: int) -> bytes:
            super()._execute_remote(remote_command, payload=payload, stdout_limit=stdout_limit)
            raise WorkbenchError(slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)

    with pytest.raises(WorkbenchError) as excinfo:
        DroppingSSH(local_env.profile).submit(RUN_ID, local_env.input_dir, b"#!/bin/sh\necho hello\n")
    assert_static_error(excinfo, slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)
    assert local_env.counter.read_bytes() == b"x\n"
    assert LocalSSH(local_env.profile).recover(RUN_ID) == {"job_id": "7001", "cluster": None}
    assert local_env.counter.read_bytes() == b"x\n"


@pytest.mark.subprocess
@pytest_local
def test_local_recover_accepts_only_a_complete_temporary_receipt(local_env: LocalEnv) -> None:
    real_path = os.pathsep.join(
        entry for entry in os.environ.get("PATH", "").split(os.pathsep)
        if Path(entry) != local_env.bin_path
    )
    real_mv = shutil.which("mv", path=real_path)
    real_mv_posix = posix_path(Path(real_mv)) if real_mv else "/usr/bin/mv"
    write_tool(
        local_env.bin_path,
        "mv",
        'case "$2" in */submit.receipt) exit 1 ;; esac\n'
        f'exec {shlex.quote(real_mv_posix)} "$@"\n',
    )
    transport = LocalSSH(local_env.profile)
    with pytest.raises(WorkbenchError) as error:
        run_local_submit(local_env)
    assert error.value.code == slurm.COMPUTE_RESULT_INVALID
    run_dir = local_env.root_path / RUN_ID
    temporary = run_dir / ".submit.receipt.tmp"
    complete = temporary.read_bytes()
    temporary.write_bytes(complete[:-1])
    with pytest.raises(WorkbenchError) as error:
        transport.recover(RUN_ID)
    assert error.value.code == slurm.COMPUTE_RESULT_INVALID
    assert not local_env.squeue_record.exists()
    assert not local_env.sacct_record.exists()

    temporary.write_bytes(complete)
    receipt = transport.recover(RUN_ID)
    assert receipt == {"job_id": "7001", "cluster": None}
    configure_squeue(local_env.bin_path, queue_row("RUNNING"))
    assert transport.status(RUN_ID, receipt)["state"] == "running"
    with pytest.raises(WorkbenchError):
        run_local_submit(local_env)
    assert temporary.read_bytes() == complete
    assert not (run_dir / "submit.receipt").exists()
    assert local_env.counter.read_bytes() == b"x\n"


@pytest.mark.subprocess
@pytest_local
def test_local_truncated_script_is_rejected_before_sbatch(local_env: LocalEnv) -> None:
    class TruncatingSSH(LocalSSH):
        def _execute_remote(self, remote_command: str, *, payload: bytes | None, stdout_limit: int) -> bytes:
            if payload is not None:
                payload = payload[:-4]
            return super()._execute_remote(remote_command, payload=payload, stdout_limit=stdout_limit)

    script = b"#!/bin/sh\necho hello\n"
    with pytest.raises(WorkbenchError) as excinfo:
        TruncatingSSH(local_env.profile).submit(RUN_ID, local_env.input_dir, script)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)

    run_dir = local_env.root_path / RUN_ID
    assert (run_dir / "job.sh").read_bytes() == script[:-4]
    assert not (run_dir / "submit.receipt").exists()
    assert local_env.counter.read_bytes() == b""
    assert not local_env.clusters_record.exists()
    assert LocalSSH(local_env.profile).recover(RUN_ID) is None


def configure_squeue(bin_path: Path, body: str) -> None:
    write_tool(
        bin_path,
        "squeue",
        'printf \'called\\n\' >> "$DFTW_SQUEUE_RECORD"\n'
        'printf \'%s\\n\' "$@" > "$DFTW_SQUEUE_ARGS"\n' + _ENV_GUARD + body,
    )


def queue_row(
    state: str,
    *,
    job_id: str = "7001",
    user: str | None = None,
    name: str = f"dftw-{RUN_ID}",
    submitted_at: str = "",
    eligible_at: str = "",
    estimated_start_at: str = "",
    reason: str = "",
) -> str:
    identity = shlex.join((job_id, state))
    owner = '"$(id -un)"' if user is None else shlex.quote(user)
    details = shlex.join((submitted_at, eligible_at, estimated_start_at, reason, name))
    return f"printf '%s|%s|%s|%s|%s|%s|%s|%s|end\\n' {identity} {owner} {details}\n"


def configure_sacct(bin_path: Path, body: str) -> None:
    write_tool(
        bin_path,
        "sacct",
        'printf \'called\\n\' >> "$DFTW_SACCT_RECORD"\n'
        'printf \'%s\\n\' "$@" > "$DFTW_SACCT_ARGS"\n' + _ENV_GUARD + body,
    )


def configure_scheduler_scope(
    bin_path: Path,
    name: str,
    *,
    required_arg: str | None = None,
    excluded_arg: str | None = None,
    body: str,
) -> None:
    """Emit fake rows only when the fixed cluster scope is (not) present.

    The fake program represents the same job ID/user/job name on a different
    cluster: rows appear only if the adapter queries outside the saved scope.
    """
    if (required_arg is None) == (excluded_arg is None):
        raise ValueError("exactly one of required_arg and excluded_arg is required")
    upper = name.upper()
    matched = 0 if required_arg is not None else 1
    lines = [
        f'printf \'called\\n\' >> "$DFTW_{upper}_RECORD"\n',
        f'printf \'%s\\n\' "$@" > "$DFTW_{upper}_ARGS"\n',
        _ENV_GUARD,
        f"matched={matched}\n",
        'for arg in "$@"; do\n',
    ]
    if required_arg is not None:
        lines.append(f'    if [ "$arg" = {shlex.quote(required_arg)} ]; then matched=1; fi\n')
    else:
        assert excluded_arg is not None
        lines.append(f'    if [ "$arg" = {shlex.quote(excluded_arg)} ]; then matched=0; fi\n')
    lines.extend(
        [
            "done\n",
            'if [ "$matched" -eq 1 ]; then\n',
            body if body.endswith("\n") else body + "\n",
            "fi\n",
        ]
    )
    write_tool(bin_path, name, "".join(lines))


def scheduler_args(path: Path) -> list[str]:
    assert path.exists()
    return path.read_text(encoding="utf-8").splitlines()


def assert_scheduler_scope(arguments: list[str], cluster: str | None) -> None:
    clusters = [argument for argument in arguments if argument.startswith("--clusters=")]
    if cluster is None:
        assert "--local" in arguments
        assert clusters == []
    else:
        assert f"--clusters={cluster}" in arguments
        assert "--local" not in arguments
        assert clusters == [f"--clusters={cluster}"]


def write_status_receipt(env: LocalEnv, cluster: str, job_id: str = "7001") -> None:
    run_dir = env.root_path / RUN_ID
    run_dir.mkdir(exist_ok=True)
    (run_dir / "submit.receipt").write_bytes(
        f"DFTW-SLURM-RECEIPT-1\nrun_id={RUN_ID}\njob_id={job_id}\ncluster={cluster}\n".encode()
    )


@pytest.mark.subprocess
@pytest_local
def test_local_status_queue_match(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, queue_row("RUNNING"))
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "running", "slurm_state": "RUNNING", "exit_code": None}
    assert not local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
@pytest.mark.parametrize(
    ("reason", "safe_reason"),
    [
        ("Priority", "Priority"),
        ("ReqNodeNotAvail,UnavailableNodes:private-node", "ReqNodeNotAvail"),
        ("private site message", ""),
    ],
)
def test_local_status_pending_emits_only_bounded_queue_fields(
    local_env: LocalEnv, reason: str, safe_reason: str
) -> None:
    write_status_receipt(local_env, "alpha")
    configure_squeue(
        local_env.bin_path,
        '[ "$TZ" = UTC ] && [ "$SLURM_TIME_FORMAT" = standard ] || exit 1\n'
        + queue_row(
            "PENDING", reason=reason, submitted_at="2026-11-30T06:22:12",
            eligible_at="N/A", estimated_start_at="private timestamp",
        ),
    )
    transport = LocalSSH(local_env.profile)
    response = transport._call(
        slurm._STATUS_REMOTE, [local_env.profile.remote_run_root, RUN_ID, "STATUS", "7001", "alpha"],
        stdout_limit=slurm._MAX_OPERATION_BYTES,
    )
    assert response == status_response("queue", "PENDING") + (
        f"queue_reason={safe_reason}\nsubmitted_at=2026-11-30T06:22:12\neligible_at=\nestimated_start_at=\n".encode()
    )
    assert scheduler_args(local_env.squeue_args) == [
        "--noheader", "--clusters=alpha", "--jobs=7001",
        "--Format=JobArrayId:0|,State:0|,UserName:0|,SubmitTime:0|,EligibleTime:0|,StartTime:0|,Reason:0|,Name:0|end",
    ]
    assert local_env.squeue_record.read_bytes().splitlines() == [b"called"]
    assert not local_env.sacct_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_terminal_queue_defers_to_accounting(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, queue_row("COMPLETED"))
    configure_sacct(
        local_env.bin_path,
        f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n'
        f'printf \'%s.batch|COMPLETED|0:0|%s|batch\\n\' \'7001\' "$(id -un)"\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    assert local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_terminal_queue_without_accounting_is_unknown(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, queue_row("FAILED"))
    configure_sacct(local_env.bin_path, "exit 0\n")
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "unknown", "slurm_state": None, "exit_code": None}
    assert local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_accounting_command_failure_has_a_retryable_status_code(local_env: LocalEnv) -> None:
    receipt = run_local_submit(local_env)
    configure_squeue(local_env.bin_path, "exit 0\n")
    configure_sacct(local_env.bin_path, "exit 1\n")
    transport = LocalSSH(local_env.profile)
    with pytest.raises(WorkbenchError) as error:
        transport.status(RUN_ID, receipt)
    assert error.value.code == "COMPUTE_STATUS_UNAVAILABLE"
    configure_sacct(
        local_env.bin_path,
        f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    assert transport.status(RUN_ID, receipt)["state"] == "completed"
    assert local_env.counter.read_bytes() == b"x\n"


@pytest.mark.subprocess
@pytest_local
def test_local_status_squeue_nonzero_falls_back_to_accounting(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, "exit 1\n")
    configure_sacct(
        local_env.bin_path,
        f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n'
        f'printf \'%s.batch|COMPLETED|0:0|%s|batch\\n\' \'7001\' "$(id -un)"\n'
        f'printf \'%s.extern|COMPLETED|0:0|%s|extern\\n\' \'7001\' "$(id -un)"\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    assert local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_saved_cluster_filters_both_queries(local_env: LocalEnv) -> None:
    write_status_receipt(local_env, "alpha")
    configure_scheduler_scope(
        local_env.bin_path,
        "squeue",
        required_arg="--clusters=alpha",
        body=queue_row("COMPLETED"),
    )
    configure_scheduler_scope(
        local_env.bin_path,
        "sacct",
        required_arg="--clusters=alpha",
        body=f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": "alpha"})
    assert result == {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    assert_scheduler_scope(scheduler_args(local_env.squeue_args), "alpha")
    assert_scheduler_scope(scheduler_args(local_env.sacct_args), "alpha")
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_saved_cluster_never_queries_another_scope(local_env: LocalEnv) -> None:
    # Both fake programs contain a same-ID/user/name row that is emitted only
    # when the adapter queries outside the saved cluster.  An unknown result
    # proves there is no fallback to the login node or an all-cluster query.
    write_status_receipt(local_env, "alpha")
    configure_scheduler_scope(
        local_env.bin_path,
        "squeue",
        excluded_arg="--clusters=alpha",
        body=queue_row("COMPLETED"),
    )
    configure_scheduler_scope(
        local_env.bin_path,
        "sacct",
        excluded_arg="--clusters=alpha",
        body=f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": "alpha"})
    assert result == {"state": "unknown", "slurm_state": None, "exit_code": None}
    assert_scheduler_scope(scheduler_args(local_env.squeue_args), "alpha")
    assert_scheduler_scope(scheduler_args(local_env.sacct_args), "alpha")
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_terminal_queue_never_queries_another_scope(local_env: LocalEnv) -> None:
    write_status_receipt(local_env, "alpha")
    configure_scheduler_scope(
        local_env.bin_path,
        "squeue",
        required_arg="--clusters=alpha",
        body=queue_row("COMPLETED"),
    )
    configure_scheduler_scope(
        local_env.bin_path,
        "sacct",
        excluded_arg="--clusters=alpha",
        body=f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": "alpha"})
    assert result == {"state": "unknown", "slurm_state": None, "exit_code": None}
    assert_scheduler_scope(scheduler_args(local_env.squeue_args), "alpha")
    assert_scheduler_scope(scheduler_args(local_env.sacct_args), "alpha")
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_without_cluster_uses_local_for_both_queries(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_scheduler_scope(
        local_env.bin_path,
        "squeue",
        required_arg="--local",
        body=queue_row("COMPLETED"),
    )
    configure_scheduler_scope(
        local_env.bin_path,
        "sacct",
        required_arg="--local",
        body=f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    assert_scheduler_scope(scheduler_args(local_env.squeue_args), None)
    assert_scheduler_scope(scheduler_args(local_env.sacct_args), None)
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_without_cluster_never_queries_all(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_scheduler_scope(
        local_env.bin_path,
        "squeue",
        excluded_arg="--local",
        body=queue_row("COMPLETED"),
    )
    configure_scheduler_scope(
        local_env.bin_path,
        "sacct",
        excluded_arg="--local",
        body=f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "unknown", "slurm_state": None, "exit_code": None}
    assert_scheduler_scope(scheduler_args(local_env.squeue_args), None)
    assert_scheduler_scope(scheduler_args(local_env.sacct_args), None)
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_squeue_nonzero_uses_saved_cluster_for_accounting(local_env: LocalEnv) -> None:
    write_status_receipt(local_env, "alpha")
    configure_scheduler_scope(
        local_env.bin_path, "squeue", required_arg="--clusters=alpha", body="exit 1\n"
    )
    configure_scheduler_scope(
        local_env.bin_path,
        "sacct",
        required_arg="--clusters=alpha",
        body=f'printf \'%s|COMPLETED|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": "alpha"})
    assert result == {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    assert_scheduler_scope(scheduler_args(local_env.squeue_args), "alpha")
    assert_scheduler_scope(scheduler_args(local_env.sacct_args), "alpha")
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_special_exit_queue_stays_nonterminal(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, queue_row("SPECIAL_EXIT"))
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "queued", "slurm_state": "SPECIAL_EXIT", "exit_code": None}
    assert not local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_special_exit_accounting_stays_nonterminal(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, "exit 0\n")
    configure_sacct(
        local_env.bin_path,
        f'printf \'%s|SPECIAL_EXIT|0:0|%s|dftw-%s\\n\' \'7001\' "$(id -un)" \'{RUN_ID}\'\n',
    )
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "queued", "slurm_state": "SPECIAL_EXIT", "exit_code": None}
    assert local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_wrong_owner_or_duplicate_is_unknown(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, queue_row("PENDING", user="someoneelse", reason="Priority"))
    assert LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None}) == {
        "state": "unknown",
        "slurm_state": None,
        "exit_code": None,
    }
    assert not local_env.sacct_record.exists()
    assert not local_env.clusters_record.exists()

    configure_squeue(
        local_env.bin_path, queue_row("RUNNING") + queue_row("PENDING", reason="Priority"),
    )
    assert LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None}) == {
        "state": "unknown",
        "slurm_state": None,
        "exit_code": None,
    }


@pytest.mark.subprocess
@pytest_local
@pytest.mark.parametrize(
    "row", [queue_row("PENDING", job_id="7001_0"), queue_row("PENDING", name=f"dftw-{RUN_ID}|extra")]
)
def test_local_status_rejects_nonmatching_queue_identity(local_env: LocalEnv, row: str) -> None:
    write_status_receipt(local_env, "")
    configure_squeue(local_env.bin_path, row)
    assert LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None}) == {
        "state": "unknown",
        "slurm_state": None,
        "exit_code": None,
    }
    assert not local_env.sacct_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_no_records_is_unknown(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    configure_squeue(local_env.bin_path, "exit 0\n")
    configure_sacct(local_env.bin_path, "exit 0\n")
    assert LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None}) == {
        "state": "unknown",
        "slurm_state": None,
        "exit_code": None,
    }
    assert not local_env.clusters_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_without_receipt_queries_nothing(local_env: LocalEnv) -> None:
    (local_env.root_path / RUN_ID).mkdir()
    result = LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert result == {"state": "unknown", "slurm_state": None, "exit_code": None}
    assert not local_env.squeue_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_receipt_mismatch_is_rejected(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    with pytest.raises(WorkbenchError) as excinfo:
        LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "9999", "cluster": None})
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.subprocess
@pytest_local
def test_local_status_receipt_cluster_mismatch_is_rejected(local_env: LocalEnv) -> None:
    write_status_receipt(local_env, "alpha")
    with pytest.raises(WorkbenchError) as excinfo:
        LocalSSH(local_env.profile).status(RUN_ID, {"job_id": "7001", "cluster": "beta"})
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)
    assert not local_env.squeue_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_status_all_cluster_is_rejected_before_query(
    local_env: LocalEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_status_receipt(local_env, "alpha")
    transport = LocalSSH(local_env.profile)
    with pytest.raises(WorkbenchError) as excinfo:
        transport.status(RUN_ID, {"job_id": "7001", "cluster": "all"})
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert not local_env.squeue_record.exists()

    # Defense in depth: even if Python-side validation were bypassed, the
    # fixed remote program must reject the reserved selector before a query.
    monkeypatch.setattr(slurm, "_require_receipt", lambda receipt: ("7001", "all"))
    with pytest.raises(WorkbenchError) as excinfo:
        transport.status(RUN_ID, {"job_id": "7001", "cluster": "alpha"})
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)
    assert not local_env.squeue_record.exists()


@pytest.mark.subprocess
@pytest_local
def test_local_recover_rejects_all_cluster_receipt(local_env: LocalEnv) -> None:
    write_status_receipt(local_env, "all")
    with pytest.raises(WorkbenchError) as excinfo:
        LocalSSH(local_env.profile).recover(RUN_ID)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.subprocess
@pytest_local
def test_local_submit_rejects_all_cluster_receipt(local_env: LocalEnv) -> None:
    write_tool(local_env.bin_path, "sbatch", "printf '%s\\n' '7001;all'\n")
    with pytest.raises(WorkbenchError) as excinfo:
        run_local_submit(local_env)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)
    assert not (local_env.root_path / RUN_ID / "submit.receipt").exists()


@pytest.mark.subprocess
@pytest_local
def test_local_corrupt_receipt_is_rejected(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    (local_env.root_path / RUN_ID / "submit.receipt").write_bytes(b"not a receipt\n")
    with pytest.raises(WorkbenchError) as excinfo:
        LocalSSH(local_env.profile).recover(RUN_ID)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.subprocess
@pytest_local
def test_local_fetch_reads_only_fixed_result_names(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    run_dir = local_env.root_path / RUN_ID
    payload = b"free  energy   TOTEN  =  -12.345 eV\n"
    doscar_payload = b"2 2 1\nsynthetic DOSCAR\n"
    eigenval_payload = b"EIGENVAL synthetic\n"
    procar_payload = b"PROCAR synthetic\n"
    (run_dir / "OUTCAR").write_bytes(payload)
    (run_dir / "DOSCAR").write_bytes(doscar_payload)
    (run_dir / "EIGENVAL").write_bytes(eigenval_payload)
    (run_dir / "PROCAR").write_bytes(procar_payload)
    transport = LocalSSH(local_env.profile)

    assert transport.fetch(RUN_ID, "OUTCAR", 4096) == payload
    assert transport.fetch(RUN_ID, "DOSCAR", 4096) == doscar_payload
    assert transport.fetch(RUN_ID, "EIGENVAL", 4096) == eigenval_payload
    assert transport.fetch(RUN_ID, "PROCAR", 4096) == procar_payload
    assert transport.fetch(RUN_ID, "CONTCAR", 4096) is None
    with pytest.raises(WorkbenchError) as excinfo:
        transport.fetch(RUN_ID, "POTCAR", 4096)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    with pytest.raises(WorkbenchError) as excinfo:
        transport.fetch(RUN_ID, "OUTCAR", 4)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.subprocess
@pytest_local
@pytest.mark.parametrize("name", ["POTCAR", "../OUTCAR", "PROCAR/.."])
def test_local_fetch_bash_case_rejects_unlisted_names(local_env: LocalEnv, name: str) -> None:
    run_local_submit(local_env)
    transport = LocalSSH(local_env.profile)
    response = transport._call(
        slurm._FETCH_REMOTE,
        [local_env.root, RUN_ID, "FETCH", name, "10"],
        stdout_limit=slurm._MAX_OPERATION_BYTES,
    )
    with pytest.raises(WorkbenchError) as excinfo:
        slurm._parse_fetch(response, 10)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.subprocess
@pytest_local
def test_local_fetch_missing_is_none(local_env: LocalEnv) -> None:
    run_local_submit(local_env)
    assert LocalSSH(local_env.profile).fetch(RUN_ID, "OSZICAR", 10) is None


@pytest.mark.subprocess
@pytest_local
def test_local_remote_root_missing_and_input_missing_are_rejected(local_env: LocalEnv) -> None:
    missing_root = local_env.root + "/absent"
    profile = make_profile(local_env.base, remote_run_root=missing_root)
    with pytest.raises(WorkbenchError) as excinfo:
        LocalSSH(profile).submit(RUN_ID, local_env.input_dir, b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)

    missing_input = local_env.input_dir + "/absent"
    with pytest.raises(WorkbenchError) as excinfo:
        LocalSSH(local_env.profile).submit(RUN_ID, missing_input, b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)
    assert not (local_env.root_path / RUN_ID).exists()


@pytest.mark.subprocess
@pytest_local
def test_local_malicious_paths_are_rejected_before_execution(local_env: LocalEnv) -> None:
    transport = LocalSSH(local_env.profile)
    with pytest.raises(WorkbenchError) as excinfo:
        transport.submit(RUN_ID, local_env.root, b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    with pytest.raises(WorkbenchError) as excinfo:
        transport.submit(RUN_ID, local_env.root + "/" + RUN_ID, b"#!/bin/sh\n")
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._ARGUMENT_MESSAGE)
    assert not local_env.counter.exists() or local_env.counter.read_bytes() == b""


# ---------------------------------------------------------------------------
# ADR 0031: Slurm site runtime adaptation (protocol + local POSIX shell)
# ---------------------------------------------------------------------------


@dataclass
class RuntimeProfile(Profile):
    mpi_launcher: str = "srun"
    env_setup_script: str | None = None
    accounting_mode: str = "sacct"


@pytest.mark.parametrize(
    "overrides",
    [
        {"mpi_launcher": "mpiexec"},
        {"mpi_launcher": ["mpirun"]},
        {"env_setup_script": "relative/setvars.sh"},
        {"env_setup_script": "/opt/bad path/setvars.sh"},
        {"accounting_mode": "outcar"},
        {"accounting_mode": {}},
    ],
)
def test_validate_profile_rejects_bad_runtime_adaptation(tmp_path: Path, overrides: dict[str, object]) -> None:
    base = make_profile(tmp_path)
    profile = RuntimeProfile(
        host=base.host,
        user=base.user,
        port=base.port,
        known_hosts=base.known_hosts,
        identity_file=base.identity_file,
        remote_run_root=base.remote_run_root,
        timeout_seconds=base.timeout_seconds,
        **overrides,  # type: ignore[arg-type]
    )
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(profile)
    assert_static_error(excinfo, "CONFIG_INVALID", slurm._PROFILE_MESSAGE)


@pytest.mark.parametrize("source", ["scontrol", "marker"])
def test_default_sacct_mode_rejects_scontrol_and_marker_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    serve(monkeypatch, status_response(source, "COMPLETED", "0:0"))
    with pytest.raises(WorkbenchError) as excinfo:
        slurm.SlurmSSH(make_profile(tmp_path)).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.parametrize(
    ("source", "slurm_state", "exit_code", "expected_state"),
    [
        ("scontrol", "COMPLETED", "0:0", "completed"),
        ("scontrol", "FAILED", "1:0", "failed"),
        ("scontrol", "TIMEOUT", "0:15", "failed"),
        ("scontrol", "OUT_OF_MEMORY", "0:9", "failed"),
        ("marker", "COMPLETED", "0:0", "completed"),
        ("marker", "FAILED", "139:0", "failed"),
    ],
)
def test_scontrol_marker_mode_accepts_and_maps_sources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    slurm_state: str,
    exit_code: str,
    expected_state: str,
) -> None:
    base = make_profile(tmp_path)
    profile = RuntimeProfile(
        host=base.host,
        user=base.user,
        port=base.port,
        known_hosts=base.known_hosts,
        identity_file=base.identity_file,
        remote_run_root=base.remote_run_root,
        timeout_seconds=base.timeout_seconds,
        accounting_mode="scontrol_marker",
    )
    serve(monkeypatch, status_response(source, slurm_state, exit_code))
    observed = slurm.SlurmSSH(profile).status(RUN_ID, {"job_id": "7001", "cluster": None})
    assert observed == {"state": expected_state, "slurm_state": slurm_state, "exit_code": exit_code}


def _runtime_local_profile(
    local_env: LocalEnv,
    *,
    mpi_launcher: str = "srun",
    env_setup_script: str | None = None,
    accounting_mode: str = "sacct",
) -> RuntimeProfile:
    base = local_env.profile
    return RuntimeProfile(
        host=base.host,
        user=base.user,
        port=base.port,
        known_hosts=base.known_hosts,
        identity_file=base.identity_file,
        remote_run_root=base.remote_run_root,
        timeout_seconds=base.timeout_seconds,
        mpi_launcher=mpi_launcher,
        env_setup_script=env_setup_script,
        accounting_mode=accounting_mode,
    )


def _write_scontrol(bin_path: Path, body: str) -> None:
    write_tool(bin_path, "scontrol", body)


@pytest.mark.subprocess
@pytest_local
def test_local_site_check_mpirun_env_setup_and_scontrol_marker(local_env: LocalEnv) -> None:
    env = local_env
    write_tool(env.bin_path, "sinfo", "printf 'compute|up\\n'\n")
    write_tool(env.bin_path, "scontrol", "exit 0\n")
    for name in ("vasp_std",):
        write_tool(env.bin_path, name, 'echo launched >> "$DFTW_COUNTER"\n')

    env_dir = env.base.parent / "oneapi"
    env_dir.mkdir()
    mpirun_dir = env_dir / "mpi-bin"
    mpirun_dir.mkdir()
    write_tool(mpirun_dir, "mpirun", 'echo launched >> "$DFTW_COUNTER"\n')
    env_script = env_dir / "setvars.sh"
    # Reference an unset variable to prove set +u is active, and emit noise to ensure check stdout stays clean.
    env_script.write_bytes(
        (
            "echo ':: initializing oneAPI environment ...'\n"
            '_probe="${DFTW_DEFINITELY_UNSET_VAR}"\n'
            f'export PATH="{posix_path(mpirun_dir)}:$PATH"\n'
        ).encode()
    )
    env_script_posix = posix_path(env_script)
    profile = _runtime_local_profile(
        env,
        mpi_launcher="mpirun",
        env_setup_script=env_script_posix,
        accounting_mode="scontrol_marker",
    )
    checks = LocalSSH(profile).check(None, posix_path(env.bin_path / "vasp_std"), "compute")
    assert checks == {
        "run_root": "ok",
        "vasp_executable": "ok",
        "env_setup_script": "ok",
        "bash": "ok",
        "sha256sum": "ok",
        "sbatch": "ok",
        "mpirun": "ok",
        "partition_up": "ok",
        "queue_query": "ok",
        "scontrol": "ok",
    }
    assert env.counter.read_bytes() == b""

    # Symlinked env_setup_script must fail both checks without running.
    link_script = env_dir / "setvars-link.sh"
    link_script.symlink_to(env_script)
    bad_profile = _runtime_local_profile(
        env,
        mpi_launcher="mpirun",
        env_setup_script=posix_path(link_script),
        accounting_mode="scontrol_marker",
    )
    bad_checks = LocalSSH(bad_profile).check(None, posix_path(env.bin_path / "vasp_std"), "compute")
    assert bad_checks["env_setup_script"] == "failed"
    assert bad_checks["mpirun"] == "failed"

    # Missing mpirun and scontrol must report failed independently.
    missing_script = env_dir / "empty-env.sh"
    missing_script.write_bytes(b"export DFTW_EMPTY_ENV=1\n")
    (env.bin_path / "scontrol").unlink()
    miss_profile = _runtime_local_profile(
        env,
        mpi_launcher="mpirun",
        env_setup_script=posix_path(missing_script),
        accounting_mode="scontrol_marker",
    )
    miss_checks = LocalSSH(miss_profile).check(None, posix_path(env.bin_path / "vasp_std"), "compute")
    assert miss_checks["env_setup_script"] == "ok"
    assert miss_checks["mpirun"] == "failed"
    assert miss_checks["scontrol"] == "failed"


@pytest.mark.subprocess
@pytest_local
def test_local_status_scontrol_marker_matrix(local_env: LocalEnv) -> None:
    env = local_env
    run_local_submit(env)
    run_dir = env.root_path / RUN_ID
    me = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    profile = _runtime_local_profile(env, accounting_mode="scontrol_marker")
    transport = LocalSSH(profile)
    receipt = {"job_id": "7001", "cluster": None}

    def write_marker(exit_code: str, *, run_id: str = RUN_ID, job_id: str = "7001") -> None:
        (run_dir / "dftw.exit").write_bytes(
            f"DFTW-SLURM-EXIT-1\nrun_id={run_id}\njob_id={job_id}\nexit_code={exit_code}\n".encode("ascii")
        )

    # 1. Terminal states via scontrol --local
    for st, ec, expected in (
        ("COMPLETED", "0:0", "completed"),
        ("TIMEOUT", "0:15", "failed"),
        ("OUT_OF_MEMORY", "0:9", "failed"),
        ("FAILED", "2:0", "failed"),
    ):
        _write_scontrol(
            env.bin_path,
            'test "$1" = "--local" && test "$2" = "show" && test "$3" = "job" && test "$4" = "-o" && test "$5" = "7001" || exit 9\n'
            f"printf 'JobId=7001 JobName=dftw-{RUN_ID} UserId={me}(1000) JobState={st} ExitCode={ec}\\n'\n",
        )
        assert transport.status(RUN_ID, receipt) == {"state": expected, "slurm_state": st, "exit_code": ec}

    # 2. Named cluster uses singular --cluster=<name>
    _write_scontrol(
        env.bin_path,
        'test "$1" = "--cluster=lab" && test "$5" = "7001" || exit 9\n'
        f"printf 'JobId=7001 JobName=dftw-{RUN_ID} UserId={me}(1000) JobState=COMPLETED ExitCode=0:0\\n'\n",
    )
    (run_dir / "submit.receipt").write_bytes(
        f"DFTW-SLURM-RECEIPT-1\nrun_id={RUN_ID}\njob_id=7001\ncluster=lab\n".encode("ascii")
    )
    assert transport.status(RUN_ID, {"job_id": "7001", "cluster": "lab"}) == {
        "state": "completed",
        "slurm_state": "COMPLETED",
        "exit_code": "0:0",
    }
    (run_dir / "submit.receipt").write_bytes(
        f"DFTW-SLURM-RECEIPT-1\nrun_id={RUN_ID}\njob_id=7001\ncluster=\n".encode("ascii")
    )

    # 3. Non-terminal state via scontrol maps to running/queue
    _write_scontrol(
        env.bin_path,
        f"printf 'JobId=7001 JobName=dftw-{RUN_ID} UserId={me}(1000) JobState=COMPLETING ExitCode=0:0\\n'\n",
    )
    assert transport.status(RUN_ID, receipt) == {"state": "running", "slurm_state": "COMPLETING", "exit_code": None}

    # 4. Foreign UserId or JobName -> unknown (ambiguous)
    _write_scontrol(
        env.bin_path,
        f"printf 'JobId=7001 JobName=dftw-{RUN_ID} UserId=other(2000) JobState=COMPLETED ExitCode=0:0\\n'\n",
    )
    assert transport.status(RUN_ID, receipt) == {"state": "unknown", "slurm_state": None, "exit_code": None}

    # 5. scontrol COMPLETED 0:0 contradicted by marker 1:0 -> unknown (ambiguous)
    _write_scontrol(
        env.bin_path,
        f"printf 'JobId=7001 JobName=dftw-{RUN_ID} UserId={me}(1000) JobState=COMPLETED ExitCode=0:0\\n'\n",
    )
    write_marker("1:0")
    assert transport.status(RUN_ID, receipt) == {"state": "unknown", "slurm_state": None, "exit_code": None}

    # 6. scontrol purged after MinJobAge -> fallback to valid marker
    _write_scontrol(env.bin_path, "exit 1\n")
    write_marker("0:0")
    assert transport.status(RUN_ID, receipt) == {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    write_marker("139:0")
    assert transport.status(RUN_ID, receipt) == {"state": "failed", "slurm_state": "FAILED", "exit_code": "139:0"}

    # 7. Purged and missing marker -> unknown
    (run_dir / "dftw.exit").unlink()
    assert transport.status(RUN_ID, receipt) == {"state": "unknown", "slurm_state": None, "exit_code": None}

    # 8. Malformed, truncated, wrong-identity, and symlinked markers -> COMPUTE_RESULT_INVALID
    bad_markers = [
        f"DFTW-SLURM-EXIT-1\nrun_id={OTHER_RUN_ID}\njob_id=7001\nexit_code=0:0\n".encode("ascii"),
        f"DFTW-SLURM-EXIT-1\nrun_id={RUN_ID}\njob_id=9999\nexit_code=0:0\n".encode("ascii"),
        f"DFTW-SLURM-EXIT-1\nrun_id={RUN_ID}\njob_id=7001\nexit_code=0:0".encode("ascii"),
        f"DFTW-SLURM-EXIT-1\nrun_id={RUN_ID}\njob_id=7001\nexit_code=:0\n".encode("ascii"),
        f"DFTW-SLURM-EXIT-1\nrun_id={RUN_ID}\njob_id=7001\nexit_code=0:\n".encode("ascii"),
        f"DFTW-SLURM-EXIT-1\nrun_id={RUN_ID}\njob_id=7001\nexit_code=0:0:0\n".encode("ascii"),
        b"not a marker\n",
    ]
    for raw in bad_markers:
        (run_dir / "dftw.exit").write_bytes(raw)
        with pytest.raises(WorkbenchError) as excinfo:
            transport.status(RUN_ID, receipt)
        assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)

    target = run_dir / "real.exit"
    target.write_bytes(f"DFTW-SLURM-EXIT-1\nrun_id={RUN_ID}\njob_id=7001\nexit_code=0:0\n".encode("ascii"))
    (run_dir / "dftw.exit").unlink()
    (run_dir / "dftw.exit").symlink_to(target)
    with pytest.raises(WorkbenchError) as excinfo:
        transport.status(RUN_ID, receipt)
    assert_static_error(excinfo, slurm.COMPUTE_RESULT_INVALID, slurm._RESULT_INVALID_MESSAGE)


@pytest.mark.subprocess
@pytest_local
def test_local_rendered_script_writes_valid_marker_for_status(local_env: LocalEnv) -> None:
    from dft_workbench.compute_admin.config import ComputeProfile
    from dft_workbench.compute_admin.plans import PlanResources, render_script

    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required to execute rendered Slurm script.")
    env = local_env
    run_local_submit(env)
    run_dir = env.root_path / RUN_ID
    env_dir = env.base.parent / "oneapi-exec"
    env_dir.mkdir()
    mpirun_dir = env_dir / "mpi"
    mpirun_dir.mkdir()
    fake_vasp = env_dir / "vasp_std"
    fake_vasp.write_bytes(b'#!/bin/bash\nexit "${DFTW_FAKE_VASP_RC:-0}"\n')
    fake_vasp.chmod(0o755)
    write_tool(
        mpirun_dir,
        "mpirun",
        'test "$1" = "-np" && test "$2" = "2" || exit 9\nshift 2\nexec "$@"\n',
    )
    env_script = env_dir / "setvars.sh"
    env_script.write_bytes(
        (
            '_ignored="${DFTW_UNSET_IN_SETVARS}"\n'
            f'export PATH="{posix_path(mpirun_dir)}:$PATH"\n'
            "cd /tmp\n"
        ).encode()
    )
    compute_profile = ComputeProfile.model_validate(
        {
            "host": "login.example.test",
            "user": "alice",
            "known_hosts": str(env.profile.known_hosts),
            "remote_run_root": posix_path(env_dir),
            "partition": "compute",
            "vasp_executable": posix_path(fake_vasp),
            "mpi_launcher": "mpirun",
            "env_setup_script": posix_path(env_script),
            "stack_limit": 8192,
            "accounting_mode": "scontrol_marker",
        }
    )
    resources = PlanResources(nodes=1, mpi_ranks=2, threads_per_rank=1, memory_mib_per_node=1024, walltime_min=10)
    script_bytes = render_script(compute_profile, resources, RUN_ID)
    script_path = run_dir / "job.sh"
    script_path.write_bytes(script_bytes)
    _write_scontrol(env.bin_path, "exit 1\n")
    transport = LocalSSH(_runtime_local_profile(env, mpi_launcher="mpirun", env_setup_script=posix_path(env_script), accounting_mode="scontrol_marker"))

    for rc, expected_state, expected_exit in ((0, "completed", "0:0"), (2, "failed", "2:0")):
        completed = subprocess.run(
            [bash, str(script_path)],
            cwd=run_dir,
            env={**os.environ, "SLURM_JOB_ID": "7001", "DFTW_FAKE_VASP_RC": str(rc)},
            capture_output=True,
            timeout=30,
        )
        assert completed.returncode == rc, completed.stderr
        assert (run_dir / "dftw.exit").is_file()
        assert not (run_dir / ".dftw.exit.tmp").exists()
        assert transport.status(RUN_ID, {"job_id": "7001", "cluster": None}) == {
            "state": expected_state,
            "slurm_state": expected_state.upper(),
            "exit_code": expected_exit,
        }
