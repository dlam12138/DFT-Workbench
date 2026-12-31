"""Shared fake Slurm adapter, network guard, and setup helpers for compute tests."""

from __future__ import annotations

import io
import socket
import threading
from pathlib import Path
from typing import Any

import pytest
import tomli_w

from dft_workbench.compute_admin.config import load_compute_config
from dft_workbench.compute_admin.plans import (
    RESULT_FILES,
    PlanResources,
    prepare_plan,
)
from dft_workbench.compute_admin.service import ComputeService
from dft_workbench.core.config import Config

RUN_ID = "0123456789abcdef0123456789abcdef"


class TtyStdin(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _block_remote_network(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect

    def guarded_connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in {"127.0.0.1", "::1", "localhost"}:
            return real_connect(self, address)
        raise AssertionError(f"Unexpected network access to {host!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


class FakeAdapter:
    def __init__(
        self,
        *,
        files: dict[str, bytes] | None = None,
        submit_error: Exception | None = None,
        recover_receipt: dict[str, Any] | None = None,
        submit_receipt: dict[str, Any] | None = None,
        status_value: dict[str, Any] | None = None,
        status_error: Exception | None = None,
        fetch_error: Exception | None = None,
    ) -> None:
        self.files = dict(files or {})
        self.submit_error = submit_error
        self.recover_receipt = recover_receipt
        self.submit_receipt = submit_receipt or {"job_id": "12345", "cluster": None}
        self.status_value = status_value or {
            "state": "running",
            "slurm_state": "RUNNING",
            "exit_code": None,
        }
        self.status_error = status_error
        self.fetch_error = fetch_error
        self.check_outcomes = {"accounting_query": "ok"}
        self.check_calls: list[tuple[str | None, str, str]] = []
        self.submit_calls: list[dict[str, Any]] = []
        self.recover_calls: list[str] = []
        self.status_calls: list[dict[str, Any]] = []
        self.fetch_calls: list[tuple[str, int]] = []
        self.block_submit = False
        self.submit_started = threading.Event()
        self.release_submit = threading.Event()
        self.fetch_barrier: threading.Barrier | None = None

    def check(self, input_dir: str | None, vasp_executable: str, partition: str) -> dict[str, str]:
        self.check_calls.append((input_dir, vasp_executable, partition))
        return dict(self.check_outcomes)

    def submit(self, run_id: str, input_dir: str, script: bytes) -> dict[str, Any]:
        self.submit_calls.append({"run_id": run_id, "input_dir": input_dir, "script": script})
        if self.block_submit:
            self.submit_started.set()
            assert self.release_submit.wait(10)
        if self.submit_error is not None:
            raise self.submit_error
        return dict(self.submit_receipt)

    def recover(self, run_id: str) -> dict[str, Any] | None:
        self.recover_calls.append(run_id)
        return None if self.recover_receipt is None else dict(self.recover_receipt)

    def status(self, run_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        self.status_calls.append({"run_id": run_id, "receipt": dict(receipt)})
        if self.status_error is not None:
            raise self.status_error
        return dict(self.status_value)

    def fetch(self, run_id: str, name: str, limit: int) -> bytes | None:
        self.fetch_calls.append((name, limit))
        if self.fetch_barrier is not None:
            self.fetch_barrier.wait(timeout=10)
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.files.get(name)


def _profile(home: Path) -> dict[str, Any]:
    return {
        "host": "cluster.example.edu",
        "port": 22,
        "user": "researcher",
        "known_hosts": str(home / "known_hosts"),
        "identity_file": str(home / "id_ed25519"),
        "remote_run_root": "/scratch/researcher/dftw",
        "partition": "compute",
        "account": "project-123",
        "vasp_executable": "/opt/vasp/6.5/bin/vasp_std",
        "timeout_seconds": 30,
        "max_result_mib": 256,
        "max_nodes": 8,
        "max_mpi_ranks": 64,
        "max_threads_per_rank": 8,
        "max_memory_mib_per_node": 64_000,
        "max_walltime_min": 1440,
        "input_sets": {"static": "/scratch/researcher/inputs/static"},
    }


def _touch_identity(home: Path) -> None:
    (home / "known_hosts").write_text("example.invalid ssh-ed25519 AAAA\n", encoding="utf-8")
    (home / "id_ed25519").write_text("not-a-real-key\n", encoding="utf-8")


def _write_compute_config(home: Path, profile: dict[str, Any] | None = None, *, extra: dict[str, Any] | None = None) -> None:
    payload: dict[str, Any] = {"schema_version": "1.0", "profiles": {}}
    if profile is not None:
        payload["profiles"]["site"] = profile
    if extra:
        payload.update(extra)
    home.mkdir(parents=True, exist_ok=True)
    (home / "compute.toml").write_text(tomli_w.dumps(payload), encoding="utf-8")


def _write_workbench_config(home: Path, output_root: Path, enabled: tuple[str, ...]) -> None:
    payload = {
        "core": {"enabled_plugins": list(enabled)},
        "security": {"output_root": str(output_root)},
    }
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(tomli_w.dumps(payload), encoding="utf-8")


def _make_environment(
    tmp_path: Path,
    *,
    enabled: tuple[str, ...] = ("compute_jobs",),
    profile_overrides: dict[str, Any] | None = None,
) -> tuple[Config, Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    _touch_identity(home)
    profile = _profile(home)
    if profile_overrides:
        profile.update(profile_overrides)
    _write_compute_config(home, profile)
    output_root = tmp_path / "output"
    _write_workbench_config(home, output_root, enabled)
    return Config.load(home=home), home, output_root


def _resources(**overrides: Any) -> PlanResources:
    values: dict[str, Any] = {
        "nodes": 2,
        "mpi_ranks": 8,
        "threads_per_rank": 2,
        "memory_mib_per_node": 4096,
        "walltime_min": 30,
    }
    values.update(overrides)
    return PlanResources(**values)


def _prepare(
    config: Config,
    *,
    run_id: str | None = None,
    resources: PlanResources | None = None,
    result_set: str = "basic",
):
    compute_config = load_compute_config(config.home)
    profile = compute_config.profiles["site"]
    return prepare_plan(
        output_root=config.security.output_root,
        profile_id="site",
        profile=profile,
        input_set_id="static",
        input_set_path=profile.input_sets["static"],
        resources=resources or _resources(),
        result_set=result_set,
        run_id=run_id,
    )


def _service(config: Config, fake: FakeAdapter) -> ComputeService:
    return ComputeService(config, adapter_factory=lambda profile: fake)


def _approve(service: ComputeService, run_id: str) -> dict[str, Any]:
    preview = service.approval_preview(run_id)
    return service.approve(
        run_id,
        expected_plan_sha256=preview["plan_sha256"],
        expected_script_sha256=preview["script_sha256"],
    )


def _terminal_run(
    config: Config,
    fake: FakeAdapter,
    *,
    run_id: str = RUN_ID,
    resources: PlanResources | None = None,
    result_set: str = "basic",
):
    artifact = _prepare(config, run_id=run_id, resources=resources, result_set=result_set)
    service = _service(config, fake)
    _approve(service, run_id)
    service.submit(run_id)
    fake.status_value = {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    service.sync(run_id)
    return artifact, service


def _complete_files(result_files: tuple[str, ...] = RESULT_FILES) -> dict[str, bytes]:
    return {
        name: b"<modeling/>\n" if name == "vasprun.xml" else f"{name}-fixture\n".encode() * 3
        for name in result_files
    }
