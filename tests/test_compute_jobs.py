"""Offline tests for the trusted compute workflow and the model-facing plugin.

No test starts SSH, resolves a cluster, or touches a real site. A fake adapter
stands in for ``SlurmSSH`` and ordinary sockets are blocked outside localhost.
"""

from __future__ import annotations

import io
import json
import os
import socket
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
import tomli_w

from dft_workbench import Workbench
from dft_workbench.compute_admin import ledger as ledger_module
from dft_workbench.compute_admin import paths as paths_module
from dft_workbench.compute_admin import plans as plans_module
from dft_workbench.compute_admin import service as service_module
from dft_workbench.compute_admin.config import (
    config_digest,
    create_compute_template,
    load_compute_config,
    public_profile,
)
from dft_workbench.compute_admin.ledger import LEDGER_FILENAME, ComputeLedger, utc_now
from dft_workbench.compute_admin.paths import COMPUTE_DIR, PLANS_DIR, RESULTS_DIR, STAGING_DIR
from dft_workbench.compute_admin.plans import (
    BAND_RESULT_FILES,
    DOS_RESULT_FILES,
    RESULT_FILES,
    TRANSPORT_MAX_FILE_BYTES,
    PlanResources,
    load_plan,
    prepare_plan,
    sha256_bytes,
)
from dft_workbench.compute_admin.service import ComputeService, ResultManifest
from dft_workbench.core.config import Config
from dft_workbench.core.errors import INVALID_ERROR_CODES, ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.interfaces import cli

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
        self.check_calls: list[tuple[str, str, str]] = []
        self.submit_calls: list[dict[str, Any]] = []
        self.recover_calls: list[str] = []
        self.status_calls: list[dict[str, Any]] = []
        self.fetch_calls: list[tuple[str, int]] = []
        self.block_submit = False
        self.submit_started = threading.Event()
        self.release_submit = threading.Event()
        self.fetch_barrier: threading.Barrier | None = None

    def check(self, input_dir: str, vasp_executable: str, partition: str) -> dict[str, str]:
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
    return {name: f"{name}-fixture\n".encode() * 3 for name in result_files}


# ---------------------------------------------------------------------------
# Configuration and plan artifacts
# ---------------------------------------------------------------------------


def test_compute_template_is_created_exclusively(tmp_path: Path) -> None:
    home = tmp_path / "home"
    path = create_compute_template(home)
    original = path.read_bytes()
    assert path == home / "compute.toml"
    parsed = __import__("tomllib").loads(original.decode("utf-8"))
    assert parsed["schema_version"] == "1.0"
    assert parsed["profiles"] == {}
    with pytest.raises(WorkbenchError) as exc:
        create_compute_template(home)
    assert exc.value.code == ErrorCode.OUTPUT_EXISTS
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda p: p.update({"host": ""}), id="empty-host"),
        pytest.param(lambda p: p.update({"port": 0}), id="port-zero"),
        pytest.param(lambda p: p.update({"port": "22"}), id="port-string"),
        pytest.param(lambda p: p.update({"known_hosts": "relative/known_hosts"}), id="relative-known-hosts"),
        pytest.param(lambda p: p.update({"identity_file": "relative/id"}), id="relative-identity"),
        pytest.param(lambda p: p.update({"remote_run_root": "scratch/dftw"}), id="relative-remote-root"),
        pytest.param(lambda p: p.update({"remote_run_root": "/scratch/../etc"}), id="dotdot-remote-root"),
        pytest.param(lambda p: p.update({"vasp_executable": "/opt/vasp/../vasp"}), id="dotdot-executable"),
        pytest.param(lambda p: p.update({"partition": "bad partition"}), id="bad-partition"),
        pytest.param(lambda p: p.update({"password": "secret"}), id="unknown-field"),
        pytest.param(lambda p: p.update({"input_sets": {"Bad Alias": "/scratch/a"}}), id="bad-alias"),
        pytest.param(lambda p: p.update({"input_sets": {"static": "/scratch/../a"}}), id="dotdot-alias"),
        pytest.param(lambda p: p.update({"max_result_mib": 0}), id="result-limit"),
        pytest.param(lambda p: p.update({"timeout_seconds": 10_000}), id="timeout-limit"),
    ],
)
def test_compute_config_rejects_invalid_profiles(tmp_path: Path, mutate: Any) -> None:
    home = tmp_path / "home"
    home.mkdir()
    profile = _profile(home)
    mutate(profile)
    _write_compute_config(home, profile)
    with pytest.raises(WorkbenchError) as exc:
        load_compute_config(home)
    assert exc.value.code == ErrorCode.CONFIG_INVALID
    assert "cluster.example.edu" not in exc.value.message


def test_compute_config_rejects_unknown_top_level_and_invalid_toml(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _write_compute_config(home, _profile(home), extra={"unexpected": True})
    with pytest.raises(WorkbenchError) as exc:
        load_compute_config(home)
    assert exc.value.code == ErrorCode.CONFIG_INVALID

    (home / "compute.toml").write_text("this is not = [valid toml", encoding="utf-8")
    with pytest.raises(WorkbenchError) as exc:
        load_compute_config(home)
    assert exc.value.code == ErrorCode.CONFIG_INVALID


def test_missing_compute_config_means_no_profiles(tmp_path: Path) -> None:
    config = load_compute_config(tmp_path / "empty-home")
    assert config.profiles == {}


def test_public_profile_exposes_only_aliases_and_limits(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    profile = load_compute_config(config.home).profiles["site"]
    projected = public_profile("site", profile)
    rendered = json.dumps(projected)
    assert projected["profile_id"] == "site"
    assert projected["input_sets"] == ["static"]
    assert set(projected["limits"]) == {
        "max_nodes",
        "max_mpi_ranks",
        "max_threads_per_rank",
        "max_memory_mib_per_node",
        "max_walltime_min",
        "timeout_seconds",
        "max_result_mib",
    }
    for secret in (
        "cluster.example.edu",
        "researcher",
        str(config.home / "known_hosts"),
        str(config.home / "id_ed25519"),
        "/scratch/researcher",
        "/opt/vasp",
        "project-123",
        "compute",
    ):
        assert secret not in rendered


def test_plan_is_offline_and_has_fixed_directives(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    profile = load_compute_config(config.home).profiles["site"]
    artifact = _prepare(config, run_id=RUN_ID)
    script = artifact.script_bytes.decode("utf-8")
    plan = artifact.plan

    assert plan.run_id == RUN_ID
    assert plan.job_name == f"dftw-{RUN_ID}"
    assert plan.input_set_path_sha256 == sha256_bytes(profile.input_sets["static"].encode())
    assert plan.config_digest == config_digest(profile, "static")
    assert plan.script_sha256 == sha256_bytes(artifact.script_bytes)
    assert plan.script_sha256 == "61a00d1551171942dae04f2a9fa80fe4ea8ff31e46cf65fe483e22f9fadf784d"
    assert plan.schema_version == "1.0"
    assert plan.result_files == list(RESULT_FILES)
    assert "result_set" not in json.loads(artifact.plan_bytes)
    assert "#SBATCH --job-name=dftw-" + RUN_ID in script
    assert "#SBATCH --nodes=2" in script
    assert "#SBATCH --ntasks=8" in script
    assert "#SBATCH --cpus-per-task=2" in script
    assert "#SBATCH --mem=4096M" in script
    assert "#SBATCH --time=30" in script
    assert "#SBATCH --no-requeue" in script
    assert "#SBATCH --partition=compute" in script
    assert "#SBATCH --account=project-123" in script
    assert "export OMP_NUM_THREADS=2" in script
    assert script.count("srun ") == 1
    assert '--exact "/opt/vasp/6.5/bin/vasp_std"' in script
    assert (output_root / COMPUTE_DIR / PLANS_DIR / RUN_ID / "run.sh").is_file()
    assert (output_root / COMPUTE_DIR / PLANS_DIR / RUN_ID / "plan.json").is_file()
    assert load_plan(output_root, RUN_ID).script_bytes == artifact.script_bytes


def test_dos_plan_uses_v2_and_binds_doscar_after_basic_files(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID, result_set="dos")
    profile = load_compute_config(config.home).profiles["site"]

    assert artifact.plan.schema_version == "2.0"
    assert artifact.plan.result_files == list(DOS_RESULT_FILES)
    assert artifact.script_sha256 == sha256_bytes(
        plans_module.render_script(profile, artifact.plan.resources, RUN_ID)
    )
    assert artifact.script_sha256 == "61a00d1551171942dae04f2a9fa80fe4ea8ff31e46cf65fe483e22f9fadf784d"
    assert load_plan(output_root, RUN_ID).plan.result_files == list(DOS_RESULT_FILES)
    assert load_plan(output_root, RUN_ID).plan.schema_version == "2.0"


def test_band_plan_uses_v3_and_binds_eigenval_and_procar_after_basic_files(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID, result_set="band")
    profile = load_compute_config(config.home).profiles["site"]

    assert artifact.plan.schema_version == "3.0"
    assert artifact.plan.result_files == list(BAND_RESULT_FILES)
    assert len(BAND_RESULT_FILES) == 9
    assert BAND_RESULT_FILES[-2:] == ("EIGENVAL", "PROCAR")
    assert artifact.script_sha256 == "61a00d1551171942dae04f2a9fa80fe4ea8ff31e46cf65fe483e22f9fadf784d"
    assert artifact.script_sha256 == sha256_bytes(
        plans_module.render_script(profile, artifact.plan.resources, RUN_ID)
    )
    loaded = load_plan(output_root, RUN_ID)
    assert loaded.plan.result_files == list(BAND_RESULT_FILES)
    assert loaded.plan.schema_version == "3.0"


def test_legacy_basic_plan_without_schema_version_remains_loadable(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID)
    fake = FakeAdapter(files=_complete_files())
    service = _service(config, fake)
    raw = json.loads(artifact.plan_path.read_bytes())
    raw.pop("schema_version")
    legacy_bytes = (json.dumps(raw, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    artifact.plan_path.write_bytes(legacy_bytes)

    loaded = load_plan(output_root, RUN_ID)
    assert loaded.plan.schema_version == "1.0"
    assert loaded.plan.result_files == list(RESULT_FILES)
    assert loaded.plan_bytes == legacy_bytes
    assert loaded.script_bytes == artifact.script_bytes
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    fake.status_value = {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
    service.sync(RUN_ID)
    assert service.fetch(RUN_ID)["status"] == "complete"


@pytest.mark.parametrize("mutation", ["reorder", "add", "remove"])
def test_band_plan_rejects_noncanonical_result_files(
    tmp_path: Path, mutation: str
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID, result_set="band")
    raw = json.loads(artifact.plan_path.read_bytes())
    if mutation == "reorder":
        raw["result_files"][0], raw["result_files"][1] = (
            raw["result_files"][1],
            raw["result_files"][0],
        )
    elif mutation == "add":
        raw["result_files"].append("CHGCAR")
    else:
        raw["result_files"].pop()
    artifact.plan_path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(WorkbenchError) as exc:
        load_plan(output_root, RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED


def test_prepare_rejects_resources_above_profile_limits(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    with pytest.raises(WorkbenchError) as exc:
        _prepare(config, resources=_resources(memory_mib_per_node=64_001))
    assert exc.value.code == ErrorCode.ARGUMENT_INVALID


def test_prepare_rejects_an_unknown_result_set(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    with pytest.raises(WorkbenchError) as exc:
        _prepare(config, result_set="all")
    assert exc.value.code == ErrorCode.ARGUMENT_INVALID


def test_plan_link_and_size_guards(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID)
    plan_dir = output_root / COMPUTE_DIR / PLANS_DIR / RUN_ID

    artifact.plan_path.write_bytes(artifact.plan_path.read_bytes() + b" " * 300_000)
    with pytest.raises(WorkbenchError) as exc:
        load_plan(output_root, RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED

    # A fresh plan for the symlink checks.
    (plan_dir / "plan.json").unlink()
    (plan_dir / "run.sh").unlink()
    plan_dir.rmdir()
    _prepare(config, run_id="f" * 32)
    link_path = plan_dir.parent / ("f" * 32) / "run.sh"
    try:
        link_path.unlink()
        os.symlink(plan_dir.parent / ("f" * 32) / "plan.json", link_path)
    except OSError:
        pytest.skip("This platform does not allow unprivileged symlink creation.")
    with pytest.raises(WorkbenchError) as exc:
        load_plan(output_root, "f" * 32)
    assert exc.value.code == ErrorCode.PATH_SYMLINK_DENIED

    try:
        link_path.unlink()
        os.symlink(plan_dir.parent / ("f" * 32) / "missing-target", link_path)
    except OSError:
        pytest.skip("This platform does not allow unprivileged symlink creation.")
    with pytest.raises(WorkbenchError) as exc:
        load_plan(output_root, "f" * 32)
    assert exc.value.code == ErrorCode.PATH_SYMLINK_DENIED


def test_load_plan_rejects_link_like_plan_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    _prepare(config, run_id=RUN_ID)
    original = plans_module.is_link_like

    def link_like_script(path: Path) -> bool:
        return path.name == "run.sh" or original(path)

    monkeypatch.setattr(plans_module, "is_link_like", link_like_script)
    with pytest.raises(WorkbenchError) as exc:
        load_plan(output_root, RUN_ID)
    assert exc.value.code == ErrorCode.PATH_SYMLINK_DENIED


def test_prepare_cleanup_never_deletes_replaced_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    original = plans_module._write_exclusive
    plan_dir = output_root / COMPUTE_DIR / PLANS_DIR / RUN_ID

    def failing_write(path: Path, content: bytes) -> None:
        original(path, content)
        if path.name == "plan.json":
            (plan_dir / "run.sh").write_text("replaced by another writer\n", encoding="utf-8")
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "forced plan write failure")

    monkeypatch.setattr(plans_module, "_write_exclusive", failing_write)
    with pytest.raises(WorkbenchError) as exc:
        _prepare(config, run_id=RUN_ID)
    assert exc.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert (plan_dir / "run.sh").read_text(encoding="utf-8") == "replaced by another writer\n"
    assert not (plan_dir / "plan.json").exists()


# ---------------------------------------------------------------------------
# Plugin registration and default-disabled behavior
# ---------------------------------------------------------------------------


def test_compute_plugin_is_disabled_by_default(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _write_workbench_config(home, tmp_path / "output", ())
    runtime = Runtime(Config.load(home=home))
    statuses = {item["name"]: item for item in runtime.plugin_statuses()}
    assert statuses["compute_jobs"]["status"] == "disabled"
    assert not any(tool["name"].startswith("compute_jobs_") for tool in runtime.list_tools())
    result = runtime.call("compute_jobs.profiles", {})
    assert result.status.value != "ok"


def test_compute_plugin_exposes_exactly_three_tools(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    runtime = Runtime(config)
    tool_names = {tool["name"] for tool in runtime.list_tools() if tool["name"].startswith("compute_jobs_")}
    assert tool_names == {"compute_jobs_profiles", "compute_jobs_prepare", "compute_jobs_status"}

    prepare = runtime.registry.get_tool_for_command("compute_jobs.prepare")
    assert prepare is not None
    assert prepare.declaration["required"] == [
        "profile_id",
        "input_set_id",
        "memory_mib_per_node",
        "walltime_min",
    ]
    schema = prepare.input_schema()
    assert schema["required"] == prepare.declaration["required"]
    assert schema["properties"]["nodes"]["default"] == 1
    assert schema["properties"]["mpi_ranks"]["default"] == 1
    assert schema["properties"]["threads_per_rank"]["default"] == 1
    assert runtime.registry.get_tool_for_mcp("compute_jobs_prepare").command_name == "compute_jobs.prepare"
    assert runtime.registry.get_tool_for_mcp("compute_jobs_status").command_name == "compute_jobs.status"


def test_plugin_prepare_and_status_are_local_and_model_safe(tmp_path: Path) -> None:
    config, home, output_root = _make_environment(tmp_path)
    runtime = Runtime(config)
    profiles = runtime.call("compute_jobs.profiles", {})
    assert profiles.status.value == "ok"
    rendered = json.dumps(profiles.to_jsonable())
    for secret in ("cluster.example.edu", "researcher", "/scratch/researcher", "/opt/vasp", "project-123"):
        assert secret not in rendered

    missing = runtime.call("compute_jobs.prepare", {"profile_id": "site", "input_set_id": "static"})
    assert missing.status.value == "invalid"
    assert not any((output_root / COMPUTE_DIR / PLANS_DIR).glob("*")) if (output_root / COMPUTE_DIR / PLANS_DIR).exists() else True

    prepared = runtime.call(
        "compute_jobs.prepare",
        {
            "profile_id": "site",
            "input_set_id": "static",
            "nodes": 1,
            "mpi_ranks": 4,
            "threads_per_rank": 1,
            "memory_mib_per_node": 2048,
            "walltime_min": 15,
        },
    )
    assert prepared.status.value == "ok"
    data = prepared.data
    assert data["approval_required"] is True
    assert data["plan_path"] == f"{COMPUTE_DIR}/{PLANS_DIR}/{data['run_id']}/plan.json"
    assert data["script_path"] == f"{COMPUTE_DIR}/{PLANS_DIR}/{data['run_id']}/run.sh"
    assert (output_root / data["plan_path"]).is_file()
    assert (output_root / data["script_path"]).is_file()

    status = runtime.call("compute_jobs.status", {"run_id": data["run_id"]})
    assert status.status.value == "ok"
    assert status.data["state"] == "planned"
    assert status.data["approval_state"] == "required"
    assert status.data["schema_version"] == "1.0"
    assert status.data["result_set"] == "basic"
    assert status.data["local_only"] is True
    assert status.data["config_matches_plan"] is True
    # A status read must not initialize or rewrite the ledger even when a plan exists.
    assert not (home / LEDGER_FILENAME).exists()
    rendered_status = json.dumps(status.to_jsonable())
    for secret in ("cluster.example.edu", "researcher", "/scratch/researcher", "/opt/vasp", "project-123"):
        assert secret not in rendered_status


def test_plugin_prepare_and_status_report_band_result_set(tmp_path: Path) -> None:
    config, _home, _output_root = _make_environment(tmp_path)
    runtime = Runtime(config)
    prepared = runtime.call(
        "compute_jobs.prepare",
        {
            "profile_id": "site",
            "input_set_id": "static",
            "nodes": 1,
            "mpi_ranks": 1,
            "threads_per_rank": 1,
            "memory_mib_per_node": 1024,
            "walltime_min": 10,
            "result_set": "band",
        },
    )
    assert prepared.status.value == "ok"
    assert prepared.data["schema_version"] == "3.0"
    assert prepared.data["result_set"] == "band"
    assert prepared.data["result_files"] == list(BAND_RESULT_FILES)

    status = runtime.call("compute_jobs.status", {"run_id": prepared.data["run_id"]})
    assert status.status.value == "ok"
    assert status.data["schema_version"] == "3.0"
    assert status.data["result_set"] == "band"
    assert status.data["result_files"] == list(BAND_RESULT_FILES)


def test_status_does_not_create_the_output_root_for_a_missing_run(tmp_path: Path) -> None:
    config, home, output_root = _make_environment(tmp_path)
    assert not output_root.exists()

    result = Runtime(config).call("compute_jobs.status", {"run_id": RUN_ID})
    assert result.status.value != "ok"
    assert [error.code for error in result.errors] == [ErrorCode.COMPUTE_JOB_NOT_FOUND.value]
    assert not output_root.exists()
    assert not (home / LEDGER_FILENAME).exists()


def test_load_plan_does_not_create_the_output_root(tmp_path: Path) -> None:
    output_root = tmp_path / "missing-output"
    with pytest.raises(WorkbenchError) as exc:
        load_plan(output_root, RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_JOB_NOT_FOUND
    assert not output_root.exists()


def test_read_only_ledger_does_not_create_a_missing_home(tmp_path: Path) -> None:
    home = tmp_path / "absent-home"
    ledger = ComputeLedger(home, read_only=True)
    assert ledger.get_job(RUN_ID) is None
    assert ledger.get_approval(RUN_ID) is None
    assert not home.exists()


def test_read_only_ledger_sees_new_local_writes(tmp_path: Path) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    _artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    first = ComputeLedger(home, read_only=True).get_job(RUN_ID)
    assert first is not None and first.result is None

    service.ledger.record_result(RUN_ID, {"marker": "live"}, utc_now())
    second = ComputeLedger(home, read_only=True).get_job(RUN_ID)
    assert second is not None and second.result == {"marker": "live"}


def test_read_only_ledger_observes_latest_committed_data_with_an_active_writer(
    tmp_path: Path,
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    _artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    ledger_path = home / LEDGER_FILENAME
    # This also covers an existing WAL ledger written by an earlier candidate.
    raw = sqlite3.connect(ledger_path, isolation_level=None)
    try:
        raw.execute("PRAGMA journal_mode=WAL")
    finally:
        raw.close()

    read_only = ComputeLedger(home, read_only=True)
    before = read_only.get_job(RUN_ID)
    assert before is not None and before.result is None

    writer = sqlite3.connect(ledger_path, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "UPDATE jobs SET result_json=? WHERE run_id=?",
            ('{"marker":"uncommitted"}', RUN_ID),
        )
        # Normal read-only locking must not expose an uncommitted value.
        assert read_only.get_job(RUN_ID).result is None
        writer.execute("COMMIT")
        # The same read-only path sees the latest committed value while the
        # writer connection (and its WAL) remains open.
        after = read_only.get_job(RUN_ID)
        assert after is not None and after.result == {"marker": "uncommitted"}
    finally:
        writer.close()


def test_status_reads_the_ledger_without_initializing_or_rewriting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    _artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    ledger_path = home / LEDGER_FILENAME
    assert ledger_path.is_file()
    raw = sqlite3.connect(ledger_path)
    try:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    finally:
        raw.close()
    before_bytes = ledger_path.read_bytes()
    before_stat = ledger_path.stat()
    before_sidecars = sorted(
        path.name for path in home.iterdir() if path.name.startswith(LEDGER_FILENAME)
    )
    chmod_calls: list[Path] = []
    real_chmod = os.chmod

    def recording_chmod(path: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        chmod_calls.append(Path(path))
        real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(ledger_module.os, "chmod", recording_chmod)
    read_only = ComputeLedger(home, read_only=True)
    job = read_only.get_job(RUN_ID)
    approval = read_only.get_approval(RUN_ID)
    status = Runtime(config).call("compute_jobs.status", {"run_id": RUN_ID})

    assert status.status.value == "ok"
    assert status.data["state"] == "completed"
    assert job is not None and job.state == "completed"
    assert approval is not None and approval[1] is True
    assert chmod_calls == []
    assert ledger_path.read_bytes() == before_bytes
    after_stat = ledger_path.stat()
    assert (after_stat.st_size, after_stat.st_mtime_ns) == (
        before_stat.st_size,
        before_stat.st_mtime_ns,
    )
    assert sorted(
        path.name for path in home.iterdir() if path.name.startswith(LEDGER_FILENAME)
    ) == before_sidecars


# ---------------------------------------------------------------------------
# Approval and submission
# ---------------------------------------------------------------------------


def test_submit_requires_a_recorded_approval(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_APPROVAL_REQUIRED
    assert fake.submit_calls == []


def test_approve_binds_the_exact_previewed_plan_and_script(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    artifact = _prepare(config, run_id=RUN_ID)
    preview = service.approval_preview(RUN_ID)
    assert preview["script"].encode("utf-8") == artifact.script_bytes
    assert preview["schema_version"] == "1.0"
    assert preview["result_set"] == "basic"
    assert preview["result_files"] == list(RESULT_FILES)
    assert preview["result_limits"] == {
        "max_file_bytes": TRANSPORT_MAX_FILE_BYTES,
        "max_total_bytes": load_compute_config(config.home).profiles["site"].max_result_bytes,
    }
    assert preview["plan_sha256"] == artifact.plan_sha256
    assert preview["script_sha256"] == artifact.script_sha256

    artifact.plan_path.write_bytes(artifact.plan_path.read_bytes() + b"\n")
    with pytest.raises(WorkbenchError) as exc:
        service.approve(
            RUN_ID,
            expected_plan_sha256=preview["plan_sha256"],
            expected_script_sha256=preview["script_sha256"],
        )
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert service.ledger.get_approval(RUN_ID) is None
    assert fake.submit_calls == []


def test_submit_transfers_the_exact_approved_bytes(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    artifact = _prepare(config, run_id=RUN_ID)
    preview = service.approval_preview(RUN_ID)
    _approve(service, RUN_ID)

    result = service.submit(RUN_ID)
    assert result["state"] == "submitted"
    assert result["job_id"] == "12345"
    assert len(fake.submit_calls) == 1
    sent = fake.submit_calls[0]
    assert sent["run_id"] == RUN_ID
    assert sent["input_dir"] == "/scratch/researcher/inputs/static"
    assert sent["script"] == artifact.script_bytes
    assert sent["script"].decode("utf-8") == preview["script"]
    assert sha256_bytes(sent["script"]) == preview["script_sha256"]

    job = service.ledger.get_job(RUN_ID)
    assert job is not None
    assert job.state == "submitted"
    assert job.receipt == {"job_id": "12345", "cluster": None}
    approval = service.ledger.get_approval(RUN_ID)
    assert approval is not None and approval[1] is True


@pytest.mark.parametrize("tamper", ["config", "script", "resources"])
def test_tampering_sends_zero_times(tmp_path: Path, tamper: str) -> None:
    config, home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    artifact = _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)

    if tamper == "config":
        profile = _profile(home)
        profile["partition"] = "other"
        _write_compute_config(home, profile)
    elif tamper == "script":
        artifact.script_path.write_bytes(artifact.script_bytes + b"# tampered\n")
    else:
        raw = json.loads(artifact.plan_path.read_text(encoding="utf-8"))
        raw["resources"]["memory_mib_per_node"] = 64_001
        artifact.plan_path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert fake.submit_calls == []
    approval = service.ledger.get_approval(RUN_ID)
    assert approval is not None and approval[1] is False


def test_approved_band_plan_file_reordering_blocks_submit(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    artifact = _prepare(config, run_id=RUN_ID, result_set="band")
    _approve(service, RUN_ID)
    raw = json.loads(artifact.plan_path.read_bytes())
    raw["result_files"][0], raw["result_files"][-1] = (
        raw["result_files"][-1],
        raw["result_files"][0],
    )
    artifact.plan_path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert fake.submit_calls == []


def test_two_concurrent_submits_only_send_once(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    fake.block_submit = True
    service_one = _service(config, fake)
    service_two = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service_one, RUN_ID)

    failures: list[BaseException] = []

    def first_submit() -> None:
        try:
            service_one.submit(RUN_ID)
        except BaseException as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    thread = threading.Thread(target=first_submit)
    thread.start()
    try:
        assert fake.submit_started.wait(10)
        with pytest.raises(WorkbenchError) as exc:
            service_two.submit(RUN_ID)
        assert exc.value.code == ErrorCode.COMPUTE_APPROVAL_REQUIRED
        assert len(fake.submit_calls) == 1
    finally:
        fake.release_submit.set()
        thread.join(10)
    assert not thread.is_alive()
    assert failures == []
    assert len(fake.submit_calls) == 1


def test_lost_receipt_is_not_resent_and_sync_recovers(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(
        submit_error=RuntimeError("connection lost"),
        recover_receipt={"job_id": "777", "cluster": "alpha"},
        status_value={"state": "running", "slurm_state": "RUNNING", "exit_code": None},
    )
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)

    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_SSH_FAILED
    assert len(fake.submit_calls) == 1
    job = service.ledger.get_job(RUN_ID)
    assert job is not None and job.state == "unknown" and job.receipt is None
    approval = service.ledger.get_approval(RUN_ID)
    assert approval is not None and approval[1] is True

    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_APPROVAL_REQUIRED
    assert len(fake.submit_calls) == 1

    result = service.sync(RUN_ID)
    assert result["state"] == "running"
    assert fake.recover_calls == [RUN_ID]
    assert len(fake.status_calls) == 1
    job = service.ledger.get_job(RUN_ID)
    assert job is not None
    assert job.state == "running"
    assert job.receipt == {"job_id": "777", "cluster": "alpha"}

    service.sync(RUN_ID)
    assert fake.recover_calls == [RUN_ID]
    assert len(fake.status_calls) == 2


def test_sync_without_a_receipt_reports_unknown_without_resending(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(submit_error=RuntimeError("connection lost"), recover_receipt=None)
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    with pytest.raises(WorkbenchError):
        service.submit(RUN_ID)

    result = service.sync(RUN_ID)
    assert result["state"] == "unknown"
    assert result["slurm_state"] is None
    assert result["exit_code"] is None
    assert fake.recover_calls == [RUN_ID]
    assert fake.status_calls == []
    assert len(fake.submit_calls) == 1

    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_APPROVAL_REQUIRED
    assert len(fake.submit_calls) == 1


def test_sync_preserves_the_last_observation_on_failure(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    artifact = _prepare(config, run_id=RUN_ID)
    service = _service(config, fake)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    assert service.sync(RUN_ID)["state"] == "running"
    before = service.ledger.get_job(RUN_ID)
    assert before is not None and before.observed_at is not None

    fake.status_error = RuntimeError("ssh down")
    with pytest.raises(WorkbenchError) as exc:
        service.sync(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_SSH_FAILED
    after = service.ledger.get_job(RUN_ID)
    assert after is not None
    assert after.state == "running"
    assert after.slurm_state == "RUNNING"
    assert after.observed_at == before.observed_at
    assert artifact.script_path.is_file()


def test_invalid_receipt_is_never_bound(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(submit_receipt={"job_id": "not-a-job", "cluster": None})
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_SSH_FAILED
    job = service.ledger.get_job(RUN_ID)
    assert job is not None and job.state == "unknown" and job.receipt is None


def test_claim_consumes_only_the_validated_approval(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    service = _service(config, FakeAdapter())
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    ledger = service.ledger
    stored = ledger.get_approval(RUN_ID)
    assert stored is not None
    original, consumed = stored
    assert consumed is False
    replacement = original.model_copy(update={"approved_at": "2030-01-01T00:00:00+00:00"})
    assert ledger.record_approval(replacement) is True

    with pytest.raises(WorkbenchError) as exc:
        ledger.claim_submission(RUN_ID, original)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    current = ledger.get_approval(RUN_ID)
    assert current is not None and current[0] == replacement and current[1] is False

    assert ledger.claim_submission(RUN_ID, replacement) == replacement
    later = ledger.get_approval(RUN_ID)
    assert later is not None and later[1] is True
    assert ledger.claim_submission(RUN_ID, replacement) is None


def test_submit_never_sends_if_the_approval_is_swapped_after_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    ledger = service.ledger
    real_get = ledger.get_approval
    swapped = False

    def racing_get(run_id: str):
        nonlocal swapped
        stored = real_get(run_id)
        if stored is not None and not swapped:
            swapped = True
            record, consumed = stored
            assert consumed is False
            assert ledger.record_approval(
                record.model_copy(update={"approved_at": "2030-01-01T00:00:00+00:00"})
            )
        return stored

    monkeypatch.setattr(ledger, "get_approval", racing_get)
    with pytest.raises(WorkbenchError) as exc:
        service.submit(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert fake.submit_calls == []
    current = ledger.get_approval(RUN_ID)
    assert current is not None and current[1] is False
    job = ledger.get_job(RUN_ID)
    assert job is not None and job.state == "approved"


def test_terminal_state_is_immutable_to_late_updates(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    before = service.ledger.get_job(RUN_ID)
    assert before is not None
    assert before.state == "completed"
    original_receipt = dict(before.receipt or {})
    late = "2030-01-01T00:00:00+00:00"

    after_submit = service.ledger.mark_submitted(RUN_ID, {"job_id": "99999", "cluster": None}, late)
    assert after_submit.state == "completed"
    assert after_submit.receipt == original_receipt
    assert after_submit.observed_at == before.observed_at

    after_unknown = service.ledger.mark_unknown(RUN_ID, ErrorCode.COMPUTE_SSH_FAILED, late)
    assert after_unknown.state == "completed"
    assert after_unknown.receipt == original_receipt
    assert after_unknown.observed_at == before.observed_at

    after_running = service.ledger.update_status(RUN_ID, "running", "RUNNING", None, late)
    assert after_running.state == "completed"
    assert after_running.slurm_state == "COMPLETED"
    assert after_running.exit_code == "0:0"
    assert after_running.observed_at == before.observed_at

    stored = service.ledger.get_job(RUN_ID)
    assert stored is not None
    assert (stored.state, stored.slurm_state, stored.exit_code, stored.observed_at) == (
        after_running.state,
        after_running.slurm_state,
        after_running.exit_code,
        after_running.observed_at,
    )


def test_terminal_confirmation_wins_over_a_late_submit_result(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(
        recover_receipt={"job_id": "12345", "cluster": None},
        status_value={"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"},
    )
    fake.block_submit = True
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def do_submit() -> None:
        try:
            results.append(service.submit(RUN_ID))
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    thread = threading.Thread(target=do_submit)
    thread.start()
    try:
        assert fake.submit_started.wait(10)
        synced = service.sync(RUN_ID)
        assert synced["state"] == "completed"
    finally:
        fake.release_submit.set()
        thread.join(10)
    assert not thread.is_alive()
    assert errors == []
    assert results[0]["state"] == "completed"
    assert results[0]["job_id"] == "12345"
    stored = service.ledger.get_job(RUN_ID)
    assert stored is not None and stored.state == "completed"
    assert stored.receipt == {"job_id": "12345", "cluster": None}


def test_terminal_confirmation_wins_over_a_late_submit_failure(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(
        submit_error=RuntimeError("connection lost"),
        recover_receipt={"job_id": "12345", "cluster": None},
        status_value={"state": "failed", "slurm_state": "FAILED", "exit_code": "1:0"},
    )
    fake.block_submit = True
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    results: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def do_submit() -> None:
        try:
            results.append(service.submit(RUN_ID))
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    thread = threading.Thread(target=do_submit)
    thread.start()
    try:
        assert fake.submit_started.wait(10)
        synced = service.sync(RUN_ID)
        assert synced["state"] == "failed"
    finally:
        fake.release_submit.set()
        thread.join(10)
    assert not thread.is_alive()
    assert errors == []
    assert results[0]["state"] == "failed"
    stored = service.ledger.get_job(RUN_ID)
    assert stored is not None and stored.state == "failed"
    assert stored.exit_code == "1:0"


def test_sync_serves_a_confirmed_terminal_state_without_network(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    calls_before = len(fake.status_calls)
    result = service.sync(RUN_ID)
    assert result["state"] == "completed"
    assert result["exit_code"] == "0:0"
    assert len(fake.status_calls) == calls_before
    stored = service.ledger.get_job(RUN_ID)
    assert stored is not None
    assert (result["state"], result["slurm_state"], result["exit_code"], result["observed_at"]) == (
        stored.state,
        stored.slurm_state,
        stored.exit_code,
        stored.observed_at,
    )


# ---------------------------------------------------------------------------
# Result fetch and publication
# ---------------------------------------------------------------------------


def test_fetch_requires_a_confirmed_terminal_state(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.ARGUMENT_INVALID
    assert fake.fetch_calls == []

    service.sync(RUN_ID)  # running, still not terminal
    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.ARGUMENT_INVALID
    assert fake.fetch_calls == []
    assert not (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID).exists()


def test_fetch_publishes_a_verified_manifest_and_is_idempotent(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)

    summary = service.fetch(RUN_ID)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    assert summary["status"] == "complete"
    assert summary["result_path"] == f"{COMPUTE_DIR}/{RESULTS_DIR}/{RUN_ID}"
    assert summary["manifest_path"] == f"{COMPUTE_DIR}/{RESULTS_DIR}/{RUN_ID}/manifest.json"
    assert [item["name"] for item in summary["files"]] == list(RESULT_FILES)
    assert summary["missing_files"] == []
    assert summary["unfetched_files"] == []
    assert summary["total_bytes"] == sum(len(data) for data in _complete_files().values())
    assert result_dir.is_dir()
    assert [name for name, _limit in fake.fetch_calls] == list(RESULT_FILES)
    assert all(limit >= 1 for _name, limit in fake.fetch_calls)
    assert not (output_root / COMPUTE_DIR / STAGING_DIR / RUN_ID).exists()

    manifest = ResultManifest.model_validate_json((result_dir / "manifest.json").read_bytes())
    assert manifest.run_id == RUN_ID
    assert manifest.state == "completed"
    assert manifest.exit_code == "0:0"
    assert manifest.missing_files == []
    assert manifest.unfetched_files == []
    assert manifest.status == "complete"
    assert manifest.job_id == "12345"
    assert manifest.plan_sha256 == service.approval_preview(RUN_ID)["plan_sha256"]

    call_count = len(fake.fetch_calls)
    first_bytes = {name: (result_dir / name).read_bytes() for name in RESULT_FILES}
    repeated = service.fetch(RUN_ID)
    assert repeated == summary
    assert len(fake.fetch_calls) == call_count
    assert {name: (result_dir / name).read_bytes() for name in RESULT_FILES} == first_bytes
    assert service.ledger.get_job(RUN_ID).result is not None


def test_fetch_dos_publishes_v2_manifest_and_is_idempotent(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(DOS_RESULT_FILES))
    artifact, service = _terminal_run(config, fake, result_set="dos")

    preview = service.approval_preview(RUN_ID)
    assert preview["result_files"] == list(DOS_RESULT_FILES)
    summary = service.fetch(RUN_ID)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    manifest = ResultManifest.model_validate_json((result_dir / "manifest.json").read_bytes())

    assert manifest.schema_version == "2.0"
    assert manifest.plan_sha256 == artifact.plan_sha256
    assert [item.name for item in manifest.files] == list(DOS_RESULT_FILES)
    assert [name for name, _limit in fake.fetch_calls] == list(DOS_RESULT_FILES)
    assert [item["name"] for item in summary["files"]] == list(DOS_RESULT_FILES)
    assert summary["status"] == "complete"

    call_count = len(fake.fetch_calls)
    assert service.fetch(RUN_ID) == summary
    assert len(fake.fetch_calls) == call_count


def test_fetch_band_runs_full_v3_flow_and_reuses_published_result(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(BAND_RESULT_FILES))
    artifact, service = _terminal_run(config, fake, result_set="band")

    preview = service.approval_preview(RUN_ID)
    assert preview["schema_version"] == "3.0"
    assert preview["result_set"] == "band"
    assert preview["result_files"] == list(BAND_RESULT_FILES)
    summary = service.fetch(RUN_ID)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    manifest = ResultManifest.model_validate_json((result_dir / "manifest.json").read_bytes())

    assert artifact.plan.schema_version == "3.0"
    assert manifest.schema_version == "3.0"
    assert manifest.plan_sha256 == artifact.plan_sha256
    assert [item.name for item in manifest.files] == list(BAND_RESULT_FILES)
    assert [name for name, _limit in fake.fetch_calls] == list(BAND_RESULT_FILES)
    assert [item["name"] for item in summary["files"]] == list(BAND_RESULT_FILES)
    assert summary["status"] == "complete"

    call_count = len(fake.fetch_calls)
    assert service.fetch(RUN_ID) == summary
    assert len(fake.fetch_calls) == call_count


def test_fetch_rejects_reordered_v3_manifest_before_reuse(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(BAND_RESULT_FILES))
    _artifact, service = _terminal_run(config, fake, result_set="band")
    service.fetch(RUN_ID)
    manifest_path = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json"
    raw_manifest = json.loads(manifest_path.read_bytes())
    raw_manifest["files"][0], raw_manifest["files"][1] = (
        raw_manifest["files"][1],
        raw_manifest["files"][0],
    )
    manifest_path.write_text(json.dumps(raw_manifest), encoding="utf-8")
    fetch_calls = list(fake.fetch_calls)

    with pytest.raises(ValueError):
        ResultManifest.model_validate_json(manifest_path.read_bytes())

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert fake.fetch_calls == fetch_calls

    with pytest.raises(WorkbenchError) as exc:
        service.verify_published_result(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize(
    ("result_set", "result_files", "schema_version"),
    [
        ("basic", RESULT_FILES, "1.0"),
        ("dos", DOS_RESULT_FILES, "2.0"),
    ],
)
def test_unordered_v1_v2_manifests_are_accepted_for_reuse_and_verification(
    tmp_path: Path,
    result_set: str,
    result_files: tuple[str, ...],
    schema_version: str,
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(result_files))
    _artifact, service = _terminal_run(config, fake, result_set=result_set)
    service.fetch(RUN_ID)

    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    manifest_path = result_dir / "manifest.json"
    raw_manifest = json.loads(manifest_path.read_bytes())
    original_file_records = {item["name"]: item for item in raw_manifest["files"]}
    unordered_files = [result_files[2], result_files[0]]
    unordered_missing = [result_files[3], result_files[1]]
    unordered_unfetched = list(reversed(result_files[4:]))
    raw_manifest["files"] = [original_file_records[name] for name in unordered_files]
    raw_manifest["missing_files"] = unordered_missing
    raw_manifest["unfetched_files"] = unordered_unfetched
    raw_manifest["status"] = "partial"
    raw_manifest["total_bytes"] = sum(item["size_bytes"] for item in raw_manifest["files"])
    if schema_version == "1.0":
        raw_manifest.pop("schema_version")
    manifest_path.write_text(json.dumps(raw_manifest), encoding="utf-8")
    for name in set(result_files) - set(unordered_files):
        (result_dir / name).unlink()

    manifest = ResultManifest.model_validate_json(manifest_path.read_bytes())
    assert manifest.schema_version == schema_version
    assert [item.name for item in manifest.files] == unordered_files
    assert manifest.missing_files == unordered_missing
    assert manifest.unfetched_files == unordered_unfetched

    fetch_calls = list(fake.fetch_calls)
    reused = service.fetch(RUN_ID)
    assert [item["name"] for item in reused["files"]] == unordered_files
    assert reused["missing_files"] == unordered_missing
    assert reused["unfetched_files"] == unordered_unfetched
    assert reused["status"] == "partial"
    assert fake.fetch_calls == fetch_calls

    verified = service.verify_published_result(RUN_ID)
    assert [item["name"] for item in verified["files"]] == unordered_files
    assert verified["missing_files"] == unordered_missing
    assert verified["unfetched_files"] == unordered_unfetched
    assert verified["status"] == "partial"


def test_band_fetch_records_missing_procar_separately(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    files = _complete_files(BAND_RESULT_FILES)
    files.pop("PROCAR")
    fake = FakeAdapter(files=files)
    _artifact, service = _terminal_run(config, fake, result_set="band")

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert summary["missing_files"] == ["PROCAR"]
    assert summary["unfetched_files"] == []
    manifest = ResultManifest.model_validate_json(
        (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json").read_bytes()
    )
    assert manifest.missing_files == ["PROCAR"]
    assert [item.name for item in manifest.files] == list(BAND_RESULT_FILES[:-1])


def test_band_fetch_marks_eigenval_and_procar_unfetched_after_quota_exhaustion(
    tmp_path: Path,
) -> None:
    config, _home, _output_root = _make_environment(
        tmp_path, profile_overrides={"max_result_mib": 1}
    )
    fake = FakeAdapter(files={"INCAR": b"x" * (1024 * 1024), "EIGENVAL": b"e", "PROCAR": b"p"})
    _artifact, service = _terminal_run(config, fake, result_set="band")

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert summary["missing_files"] == []
    assert summary["unfetched_files"] == list(BAND_RESULT_FILES[1:])
    assert [name for name, _limit in fake.fetch_calls] == ["INCAR"]
    assert summary["unfetched_files"][-2:] == ["EIGENVAL", "PROCAR"]


def test_band_fetch_rejects_oversized_eigenval_without_publishing(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path, profile_overrides={"max_result_mib": 1})
    fake = FakeAdapter(files={"EIGENVAL": b"x" * (1024 * 1024 + 1)})
    _artifact, service = _terminal_run(config, fake, result_set="band")

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert not (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID).exists()


@pytest.mark.parametrize(
    ("result_set", "result_files", "schema_version"),
    [
        ("basic", RESULT_FILES, "1.0"),
        ("dos", DOS_RESULT_FILES, "2.0"),
    ],
)
def test_legacy_v1_v2_result_manifests_remain_verifiable_without_unfetched_files(
    tmp_path: Path,
    result_set: str,
    result_files: tuple[str, ...],
    schema_version: str,
) -> None:
    config, home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(result_files))
    artifact, service = _terminal_run(config, fake, result_set=result_set)
    service.fetch(RUN_ID)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    manifest_path = result_dir / "manifest.json"
    raw_manifest = json.loads(manifest_path.read_bytes())
    raw_manifest.pop("unfetched_files")
    if schema_version == "1.0":
        raw_manifest.pop("schema_version")
    manifest_path.write_text(json.dumps(raw_manifest), encoding="utf-8")

    def forbidden_adapter(_profile: Any) -> FakeAdapter:
        raise AssertionError("published-result verification must not construct an SSH adapter")

    ledger_path = home / LEDGER_FILENAME
    ledger_bytes = ledger_path.read_bytes()
    ledger_mtime = ledger_path.stat().st_mtime_ns
    verifier = ComputeService(config, adapter_factory=forbidden_adapter)
    result = verifier.verify_published_result(RUN_ID)

    assert result["run_id"] == RUN_ID
    assert result["profile_id"] == artifact.plan.profile_id
    assert result["input_set_id"] == artifact.plan.input_set_id
    assert result["job_id"] == "12345"
    assert result["cluster"] is None
    assert result["state"] == "completed"
    assert result["status"] == "complete"
    assert result["schema_version"] == schema_version
    assert result["result_set"] == result_set
    assert result["plan_sha256"] == artifact.plan_sha256
    assert result["config_digest"] == artifact.plan.config_digest
    assert result["total_bytes"] == sum(len(value) for value in _complete_files(result_files).values())
    assert result["files"] == [
        {"name": name, "sha256": sha256_bytes(_complete_files(result_files)[name]),
         "size_bytes": len(_complete_files(result_files)[name])}
        for name in result_files
    ]
    assert result["missing_files"] == []
    assert result["unfetched_files"] == []
    assert Path(result["plan_dir"]).is_absolute()
    assert Path(result["result_dir"]).is_absolute()
    assert Path(result["manifest_path"]).is_absolute()
    assert Path(result["manifest_path"]) == result_dir / "manifest.json"
    assert result["manifest_relative_path"] == f"{COMPUTE_DIR}/{RESULTS_DIR}/{RUN_ID}/manifest.json"
    assert ledger_path.read_bytes() == ledger_bytes
    assert ledger_path.stat().st_mtime_ns == ledger_mtime


def test_verify_published_result_missing_directory_is_read_only(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    _artifact, _service = _terminal_run(config, FakeAdapter(files=_complete_files()))

    def forbidden_adapter(_profile: Any) -> FakeAdapter:
        raise AssertionError("published-result verification must not construct an SSH adapter")

    verifier = ComputeService(config, adapter_factory=forbidden_adapter)
    with pytest.raises(WorkbenchError) as exc:
        verifier.verify_published_result(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert not (output_root / COMPUTE_DIR / RESULTS_DIR).exists()


def test_verify_published_result_rejects_tampered_file(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    _artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    service.fetch(RUN_ID)
    result_file = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "OUTCAR"
    result_file.write_bytes(b"tampered result\n")

    def forbidden_adapter(_profile: Any) -> FakeAdapter:
        raise AssertionError("published-result verification must not construct an SSH adapter")

    with pytest.raises(WorkbenchError) as exc:
        ComputeService(config, adapter_factory=forbidden_adapter).verify_published_result(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID


def test_verify_published_result_rejects_symlink_file(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    _artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    service.fetch(RUN_ID)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    result_file = result_dir / "OUTCAR"
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"external result\n")
    result_file.unlink()
    try:
        os.symlink(outside, result_file)
    except OSError:
        pytest.skip("This platform does not allow unprivileged symlink creation.")

    def forbidden_adapter(_profile: Any) -> FakeAdapter:
        raise AssertionError("published-result verification must not construct an SSH adapter")

    with pytest.raises(WorkbenchError) as exc:
        ComputeService(config, adapter_factory=forbidden_adapter).verify_published_result(RUN_ID)
    assert exc.value.code == ErrorCode.PATH_SYMLINK_DENIED


def test_verify_published_result_rejects_junction_like_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    _artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    service.fetch(RUN_ID)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    service_is_link_like = service_module.is_link_like

    def junction_like(path: Path) -> bool:
        return path == result_dir or service_is_link_like(path)

    monkeypatch.setattr(service_module, "is_link_like", junction_like)
    monkeypatch.setattr(paths_module, "is_link_like", junction_like)

    def forbidden_adapter(_profile: Any) -> FakeAdapter:
        raise AssertionError("published-result verification must not construct an SSH adapter")

    with pytest.raises(WorkbenchError) as exc:
        ComputeService(config, adapter_factory=forbidden_adapter).verify_published_result(RUN_ID)
    assert exc.value.code == ErrorCode.PATH_SYMLINK_DENIED


def test_verify_published_result_rejects_a_changed_approved_plan(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    artifact, service = _terminal_run(config, FakeAdapter(files=_complete_files()))
    service.fetch(RUN_ID)
    plan = json.loads(artifact.plan_path.read_bytes())
    plan["created_at"] = "2030-01-01T00:00:00+00:00"
    artifact.plan_path.write_text(json.dumps(plan), encoding="utf-8")

    def forbidden_adapter(_profile: Any) -> FakeAdapter:
        raise AssertionError("published-result verification must not construct an SSH adapter")

    with pytest.raises(WorkbenchError) as exc:
        ComputeService(config, adapter_factory=forbidden_adapter).verify_published_result(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json").is_file()


def test_fetch_rejects_dos_manifest_relabelled_as_legacy(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(DOS_RESULT_FILES))
    _artifact, service = _terminal_run(config, fake, result_set="dos")
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    service.fetch(RUN_ID)
    manifest_path = result_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["schema_version"] = "1.0"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    calls_before_reuse = list(fake.fetch_calls)

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert fake.fetch_calls == calls_before_reuse


@pytest.mark.parametrize("reuse_existing_result", [False, True])
def test_fetch_rejects_plan_changed_from_approved_basic_to_dos(
    tmp_path: Path, reuse_existing_result: bool
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(DOS_RESULT_FILES))
    artifact, service = _terminal_run(config, fake)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    if reuse_existing_result:
        service.fetch(RUN_ID)
        original_result = {path.name: path.read_bytes() for path in result_dir.iterdir()}
    else:
        original_result = None
    calls_before_tamper = list(fake.fetch_calls)

    plan = json.loads(artifact.plan_path.read_bytes())
    plan["schema_version"] = "2.0"
    plan["result_files"] = list(DOS_RESULT_FILES)
    artifact.plan_path.write_text(
        json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert fake.fetch_calls == calls_before_tamper
    if original_result is not None:
        assert {path.name: path.read_bytes() for path in result_dir.iterdir()} == original_result


def test_fetch_marks_missing_files_partial(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    files = _complete_files()
    files.pop("OUTCAR")
    fake = FakeAdapter(files=files)
    _artifact, service = _terminal_run(config, fake)

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert summary["missing_files"] == ["OUTCAR"]
    assert "OUTCAR" not in [item["name"] for item in summary["files"]]
    manifest = ResultManifest.model_validate_json(
        (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json").read_bytes()
    )
    assert manifest.status == "partial"
    assert manifest.missing_files == ["OUTCAR"]
    assert (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "OUTCAR").exists() is False


def test_fetch_rejects_an_oversized_payload_without_publishing(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path, profile_overrides={"max_result_mib": 1})
    fake = FakeAdapter(files={"INCAR": b"x" * (1024 * 1024 + 1)})
    _artifact, service = _terminal_run(config, fake)

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert not (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID).exists()
    assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())


def test_fetch_respects_the_aggregate_limit(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path, profile_overrides={"max_result_mib": 1})
    fake = FakeAdapter(files={"INCAR": b"x" * (1024 * 1024)})
    _artifact, service = _terminal_run(config, fake)

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert [name for name, _limit in fake.fetch_calls] == ["INCAR"]
    assert fake.fetch_calls[0][1] == 1024 * 1024
    assert summary["missing_files"] == []
    assert summary["unfetched_files"] == list(RESULT_FILES[1:])
    assert summary["total_bytes"] == 1024 * 1024
    assert (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "INCAR").stat().st_size == 1024 * 1024


def test_exactly_exhausted_quota_never_reports_unprobed_files_as_missing(
    tmp_path: Path,
) -> None:
    config, _home, output_root = _make_environment(tmp_path, profile_overrides={"max_result_mib": 1})
    files = {
        "INCAR": b"x" * (1024 * 1024),
        # A zero-byte remote file beyond the exhausted quota cannot be probed
        # with a positive transport limit, so it is unfetched, not missing.
        "POSCAR": b"",
    }
    fake = FakeAdapter(files=files)
    _artifact, service = _terminal_run(config, fake)

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert summary["missing_files"] == []
    assert summary["unfetched_files"] == list(RESULT_FILES[1:])
    assert [name for name, _limit in fake.fetch_calls] == ["INCAR"]
    manifest = ResultManifest.model_validate_json(
        (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json").read_bytes()
    )
    assert manifest.missing_files == []
    assert manifest.unfetched_files == list(RESULT_FILES[1:])
    assert manifest.status == "partial"

    call_count = len(fake.fetch_calls)
    repeated = service.fetch(RUN_ID)
    assert repeated == summary
    assert len(fake.fetch_calls) == call_count

    status = Runtime(config).call("compute_jobs.status", {"run_id": RUN_ID})
    assert status.status.value == "ok"
    assert status.data["result"]["missing_files"] == []
    assert status.data["result"]["unfetched_files"] == list(RESULT_FILES[1:])


def test_dos_fetch_keeps_doscar_unfetched_after_quota_exhaustion(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path, profile_overrides={"max_result_mib": 1})
    files = {"INCAR": b"x" * (1024 * 1024), "DOSCAR": b"dos data"}
    fake = FakeAdapter(files=files)
    _artifact, service = _terminal_run(config, fake, result_set="dos")

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert summary["unfetched_files"] == list(DOS_RESULT_FILES[1:])
    assert [name for name, _limit in fake.fetch_calls] == ["INCAR"]
    manifest = ResultManifest.model_validate_json(
        (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json").read_bytes()
    )
    assert manifest.schema_version == "2.0"
    assert manifest.unfetched_files[-1] == "DOSCAR"


def test_fetched_doscar_exports_and_validates_through_public_commands(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(
        tmp_path, enabled=("compute_jobs", "vasp", "electronic_structure", "data_export")
    )
    poscar = (
        b"GaAs\n1\n3 0 0\n0 3 0\n0 0 3\nGa As\n1 1\nDirect\n"
        b"0 0 0\n0.5 0.5 0.5\n"
    )
    outcar = (
        b" vasp.6.5.0 15Apr\nNIONS = 2\nISPIN = 1\nNELECT = 8\nENCUT = 520\n"
        b"GGA = PE\nICHARG = 2\nISMEAR = 0\nSIGMA = 0.05\nNSW = 0\nIBRION = -1\n"
        b"E-fermi : 0 XC(G=0):\nEDIFF is reached\nreached required accuracy\n"
        b"General timing and accounting informations for this job:\n"
    )
    doscar = (
        b"2 2 1\nGaAs\nheader\nheader\nheader\n2 -2 5 0\n"
        b"-2 1 1\n-1 2 3\n0 3 6\n1 4 10\n2 5 15\n"
    )
    incar = (
        b"ISPIN = 1\nLORBIT = 11\nENCUT = 520\nGGA = PE\nNELECT = 8\n"
        b"ICHARG = 2\nISMEAR = 0\nSIGMA = 0.05\nNSW = 0\nIBRION = -1\n"
    )
    fake = FakeAdapter(
        files={
            "INCAR": incar,
            "POSCAR": poscar,
            "KPOINTS": b"Gamma\n0\nGamma\n1 1 1\n0 0 0\n",
            "CONTCAR": poscar,
            "OUTCAR": outcar,
            "OSZICAR": b"DAV: 1 -10.0\n",
            "DOSCAR": doscar,
        }
    )
    _artifact, service = _terminal_run(config, fake, result_set="dos")
    fetched = service.fetch(RUN_ID)
    assert "DOSCAR" in [item["name"] for item in fetched["files"]]

    results_root = output_root / COMPUTE_DIR / RESULTS_DIR
    WorkspaceRegistry(config).add(
        name="slurm-results", path=str(results_root), workspace_id="slurm-results"
    )
    workbench = Workbench(config)
    exported = workbench.call(
        "data_export.export_electronic",
        workspace_id="slurm-results",
        calculation_path=RUN_ID,
        dataset="dos",
        format="csv",
        energy_reference="file",
        output_path="slurm-export/dos.csv",
    )
    assert exported.status.value == "ok", exported.to_jsonable()
    assert exported.data["row_count"] == 5
    assert (output_root / exported.data["output_path"]).is_file()

    validated = workbench.call("data_export.validate", manifest_path=exported.data["manifest_path"])
    assert validated.status.value == "ok", validated.to_jsonable()
    assert validated.data["verified"] is True


def test_missing_and_unfetched_files_are_distinct(tmp_path: Path) -> None:
    config, _home, _output_root = _make_environment(
        tmp_path, profile_overrides={"max_result_mib": 1}
    )
    # INCAR is confirmed absent, POSCAR consumes the exact remaining quota,
    # and the rest are never probed.
    fake = FakeAdapter(files={"POSCAR": b"y" * (1024 * 1024)})
    _artifact, service = _terminal_run(config, fake)

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "partial"
    assert summary["missing_files"] == ["INCAR"]
    assert summary["unfetched_files"] == list(RESULT_FILES[2:])
    assert [name for name, _limit in fake.fetch_calls] == ["INCAR", "POSCAR"]


def test_fetch_caps_each_transport_request(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path, profile_overrides={"max_result_mib": 1024})
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)

    service.fetch(RUN_ID)
    limits = [limit for _name, limit in fake.fetch_calls]
    assert len(limits) == len(RESULT_FILES)
    assert all(1 <= limit <= TRANSPORT_MAX_FILE_BYTES for limit in limits)
    assert limits[0] == TRANSPORT_MAX_FILE_BYTES


def test_repeated_fetch_never_overwrites_a_tampered_result(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    service.fetch(RUN_ID)
    result_file = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "OUTCAR"
    result_file.write_bytes(b"tampered locally\n")

    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert result_file.read_bytes() == b"tampered locally\n"


def test_fetch_preserves_a_preexisting_empty_result_directory(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    result_dir.mkdir(parents=True)
    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert fake.fetch_calls == []
    assert result_dir.is_dir()
    assert list(result_dir.iterdir()) == []


def test_publication_renames_verified_staging_in_one_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    staging_dir = output_root / COMPUTE_DIR / STAGING_DIR
    real_rename = os.rename
    calls: list[tuple[Path, Path]] = []

    def checked_rename(source: Any, target: Any) -> None:
        source_path, target_path = Path(source), Path(target)
        calls.append((source_path, target_path))
        # No final directory exists before the one-step rename, and the
        # directory being renamed already carries the complete result.
        assert not target_path.exists()
        manifest = ResultManifest.model_validate_json(
            (source_path / "manifest.json").read_bytes()
        )
        assert manifest.status == "complete"
        assert {item.name for item in manifest.files} == set(RESULT_FILES)
        real_rename(source_path, target_path)

    monkeypatch.setattr(service_module.os, "rename", checked_rename)
    summary = service.fetch(RUN_ID)
    assert summary["status"] == "complete"
    assert len(calls) == 1
    source, target = calls[0]
    assert source.parent == staging_dir
    assert target == result_dir
    assert result_dir.is_dir()
    assert not any(staging_dir.iterdir())


def test_interrupted_publication_leaves_no_partial_final_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    staging_dir = output_root / COMPUTE_DIR / STAGING_DIR
    real_rename = os.rename

    def interrupted_rename(source: Any, target: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(service_module.os, "rename", interrupted_rename)
    with pytest.raises(KeyboardInterrupt):
        service.fetch(RUN_ID)
    assert not result_dir.exists()
    assert not any(staging_dir.iterdir())

    # An ordinary retry after the interruption publishes the complete result.
    monkeypatch.setattr(service_module.os, "rename", real_rename)
    summary = service.fetch(RUN_ID)
    assert summary["status"] == "complete"
    assert (result_dir / "manifest.json").is_file()


def test_concurrent_fetches_publish_one_consistent_result(
    tmp_path: Path,
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    files_a = {name: f"set-a:{name}\n".encode() for name in RESULT_FILES}
    files_b = {name: f"set-b:{name}\n".encode() for name in RESULT_FILES}
    _artifact, _base_service = _terminal_run(config, FakeAdapter(files=files_a))
    barrier = threading.Barrier(2)
    fake_a = FakeAdapter(files=files_a)
    fake_a.fetch_barrier = barrier
    fake_b = FakeAdapter(files=files_b)
    fake_b.fetch_barrier = barrier
    service_a = _service(config, fake_a)
    service_b = _service(config, fake_b)
    outcomes: list[tuple[str, dict[str, Any] | None, BaseException | None]] = []

    def run(label: str, service: ComputeService) -> None:
        try:
            outcomes.append((label, service.fetch(RUN_ID), None))
        except BaseException as exc:  # pragma: no cover - surfaced through outcomes
            outcomes.append((label, None, exc))

    threads = [
        threading.Thread(target=run, args=("a", service_a)),
        threading.Thread(target=run, args=("b", service_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert all(not thread.is_alive() for thread in threads)
    assert len(outcomes) == 2
    summaries = [value for _label, value, error in outcomes if error is None]
    errors = [error for _label, _value, error in outcomes if error is not None]
    assert summaries
    for error in errors:
        assert isinstance(error, WorkbenchError)
        assert error.code == ErrorCode.COMPUTE_RESULT_INVALID
    if len(summaries) == 2:
        assert summaries[0] == summaries[1]

    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    published = {name: (result_dir / name).read_bytes() for name in RESULT_FILES}
    assert published in (files_a, files_b)
    manifest = ResultManifest.model_validate_json((result_dir / "manifest.json").read_bytes())
    assert manifest.status == "complete"
    assert {(item.name, item.sha256, item.size_bytes) for item in manifest.files} == {
        (name, sha256_bytes(published[name]), len(published[name])) for name in RESULT_FILES
    }
    repeated = service_a.fetch(RUN_ID)
    assert repeated["status"] == "complete"
    assert {name: (result_dir / name).read_bytes() for name in RESULT_FILES} == published
    assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())


def test_failed_publication_never_removes_foreign_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    real_rename = os.rename

    def contended_rename(source: Any, target: Any) -> None:
        # Another writer wins the destination before this process renames.
        target_path = Path(target)
        target_path.mkdir()
        (target_path / "foreign.txt").write_bytes(b"not ours\n")
        real_rename(source, target)

    monkeypatch.setattr(service_module.os, "rename", contended_rename)
    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert result_dir.is_dir()
    assert [path.name for path in result_dir.iterdir()] == ["foreign.txt"]
    assert (result_dir / "foreign.txt").read_bytes() == b"not ours\n"
    assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())


def test_existing_verified_result_backfills_a_missing_ledger_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files())
    _artifact, service = _terminal_run(config, fake)
    real_record = service.ledger.record_result
    failed = False

    def failing_record(*args: Any, **kwargs: Any):
        nonlocal failed
        if not failed:
            failed = True
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "simulated ledger failure")
        return real_record(*args, **kwargs)

    monkeypatch.setattr(service.ledger, "record_result", failing_record)
    with pytest.raises(WorkbenchError) as exc:
        service.fetch(RUN_ID)
    assert exc.value.code == ErrorCode.CONFIG_WRITE_FAILED
    result_dir = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    assert (result_dir / "manifest.json").is_file()
    stored = service.ledger.get_job(RUN_ID)
    assert stored is not None and stored.result is None

    summary = service.fetch(RUN_ID)
    assert summary["status"] == "complete"
    stored = service.ledger.get_job(RUN_ID)
    assert stored is not None and stored.result == summary
    runtime = Runtime(config)
    status = runtime.call("compute_jobs.status", {"run_id": RUN_ID})
    assert status.status.value == "ok"
    assert status.data["result"]["status"] == "complete"
    assert status.data["result"]["result_path"] == summary["result_path"]
    assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())


def test_results_can_be_registered_as_a_read_only_workspace(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path, enabled=("vasp", "compute_jobs"))
    runtime = Runtime(config)
    fake = FakeAdapter(files=_complete_files())
    artifact, service = _terminal_run(config, fake)
    service.fetch(artifact.run_id)

    results_root = output_root / COMPUTE_DIR / RESULTS_DIR
    runtime.workspaces.add(name="slurm-results", path=str(results_root), workspace_id="slurm-results")
    scanned = runtime.call(
        "vasp.scan_workspace",
        {"workspace_id": "slurm-results", "relative_path": artifact.run_id, "max_depth": 0},
    )
    assert scanned.status.value == "ok"
    records = scanned.data["calculations"]
    assert len(records) == 1
    assert set(records[0]["files_present"]) == set(RESULT_FILES)
    assert records[0]["p0_complete"] is True


# ---------------------------------------------------------------------------
# CLI parsing and trusted entry points
# ---------------------------------------------------------------------------


def test_cli_parses_every_compute_verb() -> None:
    parser = cli._build_parser()
    cases = {
        "init": cli._cmd_compute_init,
        "settings": cli._cmd_compute_settings,
        "approve": cli._cmd_compute_approve,
        "submit": cli._cmd_compute_submit,
        "sync": cli._cmd_compute_sync,
        "fetch": cli._cmd_compute_fetch,
    }
    for verb, handler in cases.items():
        argv = ["compute", verb] if verb in {"init", "settings"} else ["compute", verb, RUN_ID]
        args = parser.parse_args(argv)
        assert args.func is handler
        if verb not in {"init", "settings"}:
            assert args.run_id == RUN_ID


def test_cli_fetch_prints_missing_and_unfetched_separately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _config, home, _output_root = _make_environment(tmp_path)

    class StubComputeService:
        def __init__(self, _config: Config) -> None:
            pass

        def fetch(self, run_id: str) -> dict[str, Any]:
            assert run_id == RUN_ID
            return {
                "result_path": f"{COMPUTE_DIR}/{RESULTS_DIR}/{RUN_ID}",
                "status": "partial",
                "files": [{"name": "INCAR", "size_bytes": 4, "sha256": "a" * 64}],
                "missing_files": ["OUTCAR"],
                "unfetched_files": ["POSCAR", "KPOINTS"],
            }

    monkeypatch.setattr(service_module, "ComputeService", StubComputeService)

    code = cli.main(["--home", str(home), "compute", "fetch", RUN_ID])
    captured = capsys.readouterr()
    assert code == 0
    assert "INCAR" in captured.out
    assert "missing: OUTCAR" in captured.err
    assert "unfetched: POSCAR (not checked: result quota exhausted)" in captured.err
    assert "unfetched: KPOINTS (not checked: result quota exhausted)" in captured.err
    assert "missing: POSCAR" not in captured.err
    assert "missing: KPOINTS" not in captured.err
    assert "unfetched" not in captured.out

    code = cli.main(["--home", str(home), "--json", "compute", "fetch", RUN_ID])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["missing_files"] == ["OUTCAR"]
    assert payload["unfetched_files"] == ["POSCAR", "KPOINTS"]
    assert captured.err == ""


def test_cli_compute_init_creates_the_template(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    code = cli.main(["--home", str(home), "--json", "compute", "init"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert Path(payload["path"]) == home / "compute.toml"
    assert (home / "compute.toml").is_file()

    code = cli.main(["--home", str(home), "--json", "compute", "init"])
    assert code == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.OUTPUT_EXISTS


@pytest.mark.parametrize(
    ("as_json", "outcome", "expected_exit"), [(True, "ok", 0), (True, "failed", 1), (False, "failed", 1)]
)
def test_cli_compute_check_uses_registered_site_without_creating_a_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
    outcome: str,
    expected_exit: int,
) -> None:
    _config, home, output_root = _make_environment(tmp_path, enabled=())
    fake = FakeAdapter()
    fake.check_outcomes["accounting_query"] = outcome
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)
    argv = ["--home", str(home)]
    if as_json:
        argv.append("--json")

    assert cli.main([*argv, "compute", "check", "site", "static"]) == expected_exit

    captured = capsys.readouterr()
    assert captured.err == ""
    if as_json:
        assert json.loads(captured.out) == {
            "ok": expected_exit == 0, "profile_id": "site", "input_set_id": "static", "checks": fake.check_outcomes
        }
    else:
        assert captured.out.splitlines() == ["Slurm site site / static", "  accounting_query: failed"]
    assert fake.check_calls == [("/scratch/researcher/inputs/static", "/opt/vasp/6.5/bin/vasp_std", "compute")]
    assert not (home / LEDGER_FILENAME).exists()
    assert not (output_root / COMPUTE_DIR).exists()


def test_cli_compute_check_unknown_alias_and_ssh_error_are_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _config, home, _root = _make_environment(tmp_path)
    argv = ["--home", str(home), "--json", "compute", "check"]

    def unavailable(profile: Any) -> FakeAdapter:
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "private SSH error")

    monkeypatch.setattr(service_module, "default_adapter_factory", unavailable)
    assert cli.main([*argv, "site", "missing"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.ARGUMENT_INVALID

    assert cli.main([*argv, "site", "static"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error"] == {
        "code": ErrorCode.COMPUTE_SSH_FAILED,
        "message": "Could not check the configured Slurm site over SSH.",
    }
    assert captured.err == ""


def test_cli_approve_requires_the_typed_run_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID)
    monkeypatch.setattr(sys, "stdin", TtyStdin(f"{RUN_ID}\n"))
    code = cli.main(["--home", str(home), "--json", "compute", "approve", RUN_ID])
    captured = capsys.readouterr()
    assert code == 0
    assert RUN_ID in captured.err
    assert artifact.script_sha256 in captured.err
    assert "result_files: " + ", ".join(RESULT_FILES) in captured.err
    payload = json.loads(captured.out)
    assert payload["run_id"] == RUN_ID
    ledger = ComputeService(config).ledger
    assert ledger.get_approval(RUN_ID) is not None

    second = _prepare(config, run_id="b" * 32)
    monkeypatch.setattr(sys, "stdin", TtyStdin("wrong\n"))
    code = cli.main(["--home", str(home), "--json", "compute", "approve", second.run_id])
    captured = capsys.readouterr()
    assert code == 2
    assert json.loads(captured.out)["error"]["code"] == ErrorCode.ARGUMENT_INVALID
    assert ComputeService(config).ledger.get_approval(second.run_id) is None
    assert (output_root / COMPUTE_DIR / PLANS_DIR / second.run_id / "run.sh").is_file()
    assert home.is_dir()


def test_cli_approve_refuses_a_piped_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    _prepare(config, run_id=RUN_ID)
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{RUN_ID}\n"))
    code = cli.main(["--home", str(home), "--json", "compute", "approve", RUN_ID])
    captured = capsys.readouterr()
    assert code == 2
    assert json.loads(captured.out)["error"]["code"] == ErrorCode.ARGUMENT_INVALID
    assert ComputeService(config).ledger.get_approval(RUN_ID) is None
    assert "run.sh" not in captured.err


def test_cli_compute_errors_do_not_start_a_transport(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _write_workbench_config(home, tmp_path / "output", ("compute_jobs",))
    for verb in ("submit", "sync", "fetch"):
        code = cli.main(["--home", str(home), "--json", "compute", verb, RUN_ID])
        assert code == 2
        error = json.loads(capsys.readouterr().out)["error"]
        assert error["code"] == ErrorCode.COMPUTE_JOB_NOT_FOUND


def test_new_error_codes_have_the_expected_public_shape() -> None:
    for code in (
        ErrorCode.COMPUTE_JOB_NOT_FOUND,
        ErrorCode.COMPUTE_APPROVAL_REQUIRED,
        ErrorCode.COMPUTE_PLAN_CHANGED,
        ErrorCode.COMPUTE_SSH_FAILED,
        ErrorCode.COMPUTE_RESULT_INVALID,
    ):
        assert code.value.startswith("COMPUTE_")
    for code in (
        ErrorCode.COMPUTE_JOB_NOT_FOUND,
        ErrorCode.COMPUTE_APPROVAL_REQUIRED,
        ErrorCode.COMPUTE_PLAN_CHANGED,
    ):
        assert code in INVALID_ERROR_CODES
    for code in (ErrorCode.COMPUTE_SSH_FAILED, ErrorCode.COMPUTE_RESULT_INVALID):
        assert code not in INVALID_ERROR_CODES
