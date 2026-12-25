"""Offline unit, CLI, POSIX shell, and closed-loop tests for ADR 0033 reassignment."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import tomli_w
from compute_jobs_fixtures import (
    FakeAdapter,
    TtyStdin,
    _approve,
    _block_remote_network,
    _complete_files,
    _resources,
    _touch_identity,
    _write_workbench_config,
)
from test_derived_compute_batch import (
    _AS_POTCAR_FULL,
    _GA_POTCAR_FULL,
    WORKSPACE_ID,
    _fake_outcar_with_energy,
    _LocalSSH,
    _posix,
    _setup_local_site,
    _write_poscar,
)

from dft_workbench.compute_admin.config import (
    ComputeConfig,
    ComputeProfile,
    config_digest,
    derived_config_digest,
    load_compute_config,
    load_compute_config_snapshot,
    save_compute_config,
)
from dft_workbench.compute_admin.ledger import LEDGER_FILENAME, ComputeLedger, utc_now
from dft_workbench.compute_admin.paths import COMPUTE_DIR, PLANS_DIR
from dft_workbench.compute_admin.plans import (
    BAND_RESULT_FILES,
    DOS_RESULT_FILES,
    RESULT_FILES,
    load_plan,
    prepare_plan,
)
from dft_workbench.compute_admin.scan import analyze_scan
from dft_workbench.compute_admin.scan_report import verify_scan_report
from dft_workbench.compute_admin.service import ComputeService, ResultManifest
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.interfaces import cli
from dft_workbench.workflows import (
    DerivedInputsSpec,
    JudgmentGate,
    RelaxToStaticSpec,
    ReviewDecision,
    approve_workflow,
    link_compute_run,
    prepare_workflow,
    review_workflow,
    run_workflow,
    verify_workflow_task,
)
from dft_workbench.workspace_layout import init_user_workspace

__all__ = ["_block_remote_network"]

RUN_A = "a" * 32
RUN_B = "b" * 32
RUN_C = "c" * 32


class _SiteAdapter(FakeAdapter):
    """Fake adapter supporting check_potcar and submit_derived without network."""

    def __init__(
        self,
        *,
        potcar_check: dict[str, Any] | None = None,
        submit_derived_result: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.potcar_check = potcar_check
        self.submit_derived_result = submit_derived_result
        self.check_potcar_calls: list[tuple[str, list[str]]] = []
        self.submit_derived_calls: list[dict[str, Any]] = []

    def check_potcar(self, library_dir: str, aliases: Sequence[str]) -> dict[str, Any]:
        self.check_potcar_calls.append((library_dir, list(aliases)))
        if self.potcar_check is not None:
            return dict(self.potcar_check)
        return {
            "ok": True,
            "library_ok": True,
            "aliases": {
                alias: {
                    "status": "ok",
                    "sha256": hashlib.sha256(f"pot-{alias}".encode()).hexdigest(),
                    "enmax": 280.0,
                    "titel": f"PAW_PBE {alias} 01Jan2020",
                    "vrhfin": alias,
                }
                for alias in aliases
            },
        }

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
        self.submit_derived_calls.append(
            {
                "run_id": run_id,
                "library_dir": library_dir,
                "potcar_sequence": list(potcar_sequence),
                "incar": incar,
                "poscar": poscar,
                "kpoints": kpoints,
                "script": script,
            }
        )
        if self.submit_derived_result is not None:
            return dict(self.submit_derived_result)
        segments = [
            {
                "alias": alias,
                "sha256": hashlib.sha256(f"pot-{alias}".encode()).hexdigest(),
                "enmax": 280.0,
                "titel": f"PAW_PBE {alias} 01Jan2020",
                "vrhfin": alias,
            }
            for alias in potcar_sequence
        ]
        return {
            "job_id": "9001",
            "cluster": None,
            "potcar_metadata": {
                "potcar_sha256": hashlib.sha256(",".join(potcar_sequence).encode()).hexdigest(),
                "segments": segments,
            },
        }


def _two_site_env(
    tmp_path: Path,
    *,
    enabled: tuple[str, ...] = ("compute_jobs", "vasp"),
    site_b_overrides: dict[str, Any] | None = None,
) -> tuple[Config, Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    _touch_identity(home)
    output_root = tmp_path / "output"
    _write_workbench_config(home, output_root, enabled)

    site_a = {
        "host": "site-a.example.edu",
        "port": 22,
        "user": "alice",
        "known_hosts": str(home / "known_hosts"),
        "identity_file": str(home / "id_ed25519"),
        "remote_run_root": "/scratch/alice/dftw",
        "partition": "std",
        "account": "acct-a",
        "vasp_executable": "/opt/vasp/6.4.3/bin/vasp_std",
        "timeout_seconds": 30,
        "max_result_mib": 256,
        "max_nodes": 8,
        "max_mpi_ranks": 64,
        "max_threads_per_rank": 8,
        "max_memory_mib_per_node": 64_000,
        "max_walltime_min": 1440,
        "input_sets": {"static": "/scratch/alice/inputs/static"},
        "potcar_libraries": {"paw_pbe_a": "/opt/pot/a/PBE"},
    }
    site_b: dict[str, Any] = {
        "host": "site-b.example.edu",
        "port": 2222,
        "user": "bob",
        "known_hosts": str(home / "known_hosts"),
        "identity_file": str(home / "id_ed25519"),
        "remote_run_root": "/work/bob/dftw",
        "partition": "intel",
        "account": "acct-b",
        "vasp_executable": "/apps/vasp/6.4.3/bin/vasp_std",
        "timeout_seconds": 45,
        "max_result_mib": 256,
        "max_nodes": 4,
        "max_mpi_ranks": 32,
        "max_threads_per_rank": 4,
        "max_memory_mib_per_node": 32_000,
        "max_walltime_min": 2880,
        "mpi_launcher": "mpirun",
        "env_setup_script": "/opt/intel/oneapi/setvars.sh",
        "stack_limit": "unlimited",
        "accounting_mode": "scontrol_marker",
        "input_sets": {"static_b": "/work/bob/inputs/static"},
        "potcar_libraries": {"paw_pbe_b": "/apps/pot/b/PBE"},
    }
    if site_b_overrides:
        site_b.update(site_b_overrides)

    (home / "compute.toml").write_text(
        tomli_w.dumps({"schema_version": "1.0", "profiles": {"site_a": site_a, "site_b": site_b}}),
        encoding="utf-8",
    )
    return Config.load(home=home), home, output_root


def _prepare_site_a(config: Config, *, run_id: str = RUN_A, result_set: str = "basic"):
    profile = load_compute_config(config.home).profiles["site_a"]
    return prepare_plan(
        output_root=config.security.output_root,
        profile_id="site_a",
        profile=profile,
        input_set_id="static",
        input_set_path=profile.input_sets["static"],
        resources=_resources(nodes=1, mpi_ranks=4, threads_per_rank=1, memory_mib_per_node=4096, walltime_min=30),
        result_set=result_set,
        run_id=run_id,
    )


def _archive_derived_task(config: Config, tmp_path: Path, *, task_name: str = "gaas-encut") -> tuple[dict[str, Any], list[str]]:
    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="Reassign WS", inbox_root=tmp_path / "inboxes")
    _write_poscar(Path(paths["inbox_path"]), "gaas")
    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name=task_name,
        source_calculation_path="gaas",
        calculation_type="static",
        scan_mode="encut",
        encut_values_ev=[350.0, 450.0, 550.0],
        kmesh=[4, 4, 4],
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=task_name, expected_spec_sha256=prep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name=task_name)
    review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name=task_name,
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="ok for reassign test",
    )
    return paths, [spec.task_name]


# ---------------------------------------------------------------------------
# Standard schema 1.0–3.0 cross-site reassignment & lineage
# ---------------------------------------------------------------------------


def test_cross_site_reassign_failed_run_end_to_end_and_redaction(tmp_path: Path) -> None:
    config, home, output_root = _two_site_env(tmp_path)
    src = _prepare_site_a(config, run_id=RUN_A, result_set="basic")
    src_plan_before = src.plan_path.read_bytes()
    src_script_before = src.script_path.read_bytes()
    assert "reassigned_from" not in json.loads(src_plan_before)

    adapters = {
        "site-a.example.edu": _SiteAdapter(
            submit_receipt={"job_id": "101", "cluster": None},
            status_value={"state": "failed", "slurm_state": "TIMEOUT", "exit_code": "0:1"},
        ),
        "site-b.example.edu": _SiteAdapter(
            submit_receipt={"job_id": "202", "cluster": "b-clu"},
            status_value={"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"},
            files=_complete_files(DOS_RESULT_FILES),
        ),
    }
    service = ComputeService(config, adapter_factory=lambda p: adapters[p.host])
    _approve(service, RUN_A)
    service.submit(RUN_A)
    service.sync(RUN_A)

    reason = "site_a timed out; migrate to site_b SECRET_REASON_CANARY"
    res = service.reassign(
        RUN_A,
        target_profile_id="site_b",
        input_set_id="static_b",
        resources={"walltime_min": 120, "mpi_ranks": 8},
        result_set="dos",
        reason=reason,
        new_run_id=RUN_B,
    )
    assert res["ok"] is True
    assert res["source_run_id"] == RUN_A
    assert res["run_id"] == RUN_B
    assert res["profile_id"] == "site_b"
    assert res["input_set_id"] == "static_b"
    assert res["schema_version"] == "2.0"
    assert res["result_set"] == "dos"
    assert res["result_files"] == list(DOS_RESULT_FILES)
    assert res["approval_required"] is True
    assert res["reason"] == reason
    assert res["warnings"] == []
    # Default reassignment is 100% offline.
    assert adapters["site-b.example.edu"].check_calls == []
    assert adapters["site-b.example.edu"].submit_calls == []

    # Target plan binds site_b ADR 0031 runtime settings and does NOT leak reason.
    site_b_profile = load_compute_config(home).profiles["site_b"]
    new_artifact = load_plan(output_root, RUN_B)
    assert new_artifact.plan.config_digest == config_digest(site_b_profile, "static_b")
    assert new_artifact.plan.reassigned_from is not None
    assert new_artifact.plan.reassigned_from.source_run_id == RUN_A
    assert new_artifact.plan.reassigned_from.source_state == "failed"
    assert new_artifact.plan.reassigned_from.source_slurm_state == "TIMEOUT"
    assert new_artifact.plan.reassigned_from.source_exit_code == "0:1"
    assert new_artifact.plan.reassigned_from.allow_active_source is False
    assert new_artifact.plan.reassigned_from.site_checked is False
    assert new_artifact.plan.reassigned_from.potcar_checked is False
    assert "SECRET_REASON_CANARY" not in new_artifact.plan_bytes.decode("utf-8")

    new_script = new_artifact.script_bytes.decode("utf-8")
    assert 'source "/opt/intel/oneapi/setvars.sh"' in new_script
    assert "ulimit -S -s unlimited" in new_script
    assert 'mpirun -np 8 "/apps/vasp/6.4.3/bin/vasp_std"' in new_script
    assert "dftw.exit" in new_script
    assert "#SBATCH --time=120" in new_script

    # Source plan and script remain strictly immutable.
    assert src.plan_path.read_bytes() == src_plan_before
    assert src.script_path.read_bytes() == src_script_before

    # Model-visible compute_jobs.status exposes sanitized lineage with ZERO reason/host/path leakage.
    rt = Runtime(config)
    st_new = rt.call("compute_jobs.status", {"run_id": RUN_B}).data
    st_src = rt.call("compute_jobs.status", {"run_id": RUN_A}).data
    assert st_new["state"] == "planned"
    assert st_new["approval_state"] == "required"
    assert st_new["reassigned_from"]["source_run_id"] == RUN_A
    assert st_new["reassigned_to"] == []
    assert [item["run_id"] for item in st_src["reassigned_to"]] == [RUN_B]
    assert st_src["reassigned_to"][0]["profile_id"] == "site_b"
    assert st_src["reassigned_to"][0]["source_state"] == "failed"
    for payload in (st_new, st_src):
        dumped = json.dumps(payload)
        for secret in ("SECRET_REASON_CANARY", "site-a.example.edu", "site-b.example.edu", "/work/bob", "alice"):
            assert secret not in dumped

    # Approval preview surfaces reassignment metadata & private reason, then normal lifecycle succeeds.
    preview = service.approval_preview(RUN_B)
    assert preview["reassigned_from"]["source_run_id"] == RUN_A
    assert preview["reassignment_reason"] == reason
    _approve(service, RUN_B)
    submitted = service.submit(RUN_B)
    assert submitted["job_id"] == "202"
    assert service.sync(RUN_B)["state"] == "completed"
    fetched = service.fetch(RUN_B)
    assert fetched["schema_version"] == "2.0" and fetched["status"] == "complete"
    verified = service.verify_published_result(RUN_B)
    assert verified["profile_id"] == "site_b" and verified["result_set"] == "dos"


def test_reassign_from_planned_approved_deleted_source_and_chains(tmp_path: Path) -> None:
    config, home, _output = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A, result_set="band")
    fake_b = _SiteAdapter()
    service = ComputeService(config, adapter_factory=lambda _p: fake_b)

    # Approve source run without submitting -> warning on reassign.
    _approve(service, RUN_A)

    # Delete site_a from compute.toml; frozen source plan must still reassign cleanly!
    snap = load_compute_config_snapshot(home)
    only_b = ComputeConfig(profiles={"site_b": snap.config.profiles["site_b"]})
    save_compute_config(home, only_b, expected_revision=snap.revision)

    res_b = service.reassign(
        RUN_A,
        target_profile_id="site_b",
        input_set_id="static_b",
        new_run_id=RUN_B,
    )
    assert res_b["schema_version"] == "3.0"
    assert res_b["result_files"] == list(BAND_RESULT_FILES)
    assert any("unconsumed local approval" in w for w in res_b["warnings"])

    # Fan-out (A -> C) and verify order + chain B -> D.
    run_d = "d" * 32
    service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", new_run_id=RUN_C)
    service.reassign(
        RUN_B,
        target_profile_id="site_b",
        input_set_id="static_b",
        resources={"walltime_min": 60},
        new_run_id=run_d,
    )
    rt = Runtime(config)
    st_a = rt.call("compute_jobs.status", {"run_id": RUN_A}).data
    st_b = rt.call("compute_jobs.status", {"run_id": RUN_B}).data
    assert {item["run_id"] for item in st_a["reassigned_to"]} == {RUN_B, RUN_C}
    assert st_b["reassigned_from"]["source_run_id"] == RUN_A
    assert [item["run_id"] for item in st_b["reassigned_to"]] == [run_d]


def test_same_site_retry_allowed_when_failed_and_noop_blocked_when_unsubmitted(tmp_path: Path) -> None:
    config, _home, _output = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A)
    fake_a = _SiteAdapter(status_value={"state": "failed", "slurm_state": "NODE_FAIL", "exit_code": "1:0"})
    service = ComputeService(config, adapter_factory=lambda _p: fake_a)

    # Identical unsubmitted same-site reassignment is rejected as no-op.
    with pytest.raises(WorkbenchError) as exc_noop:
        service.reassign(RUN_A, target_profile_id="site_a")
    assert exc_noop.value.code == ErrorCode.ARGUMENT_INVALID

    # After failure, same-site retry with higher walltime succeeds.
    _approve(service, RUN_A)
    service.submit(RUN_A)
    service.sync(RUN_A)
    res = service.reassign(RUN_A, target_profile_id="site_a", resources={"walltime_min": 90}, new_run_id=RUN_B)
    assert res["profile_id"] == "site_a" and res["resources"]["walltime_min"] == 90


# ---------------------------------------------------------------------------
# Fail-closed guardrails & legacy SQLite read-only compatibility
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("active_state", ["submitting", "submitted", "queued", "running", "unknown"])
def test_active_source_states_require_explicit_flag_and_never_cancel(tmp_path: Path, active_state: str) -> None:
    config, _home, output_root = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A)
    fake = _SiteAdapter()
    service = ComputeService(config, adapter_factory=lambda _p: fake)
    _approve(service, RUN_A)
    service.ledger.claim_submission(RUN_A, service.ledger.get_approval(RUN_A)[0])
    if active_state != "submitting":
        service.ledger.update_status(RUN_A, active_state, None, None, utc_now())

    with pytest.raises(WorkbenchError) as exc_blocked:
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", new_run_id=RUN_B)
    assert exc_blocked.value.code == ErrorCode.ARGUMENT_INVALID
    assert exc_blocked.value.details["source_state"] == active_state
    assert exc_blocked.value.details["requires_flag"] == "--allow-active-source"
    assert not (output_root / COMPUTE_DIR / PLANS_DIR / RUN_B).exists()

    allowed = service.reassign(
        RUN_A,
        target_profile_id="site_b",
        input_set_id="static_b",
        allow_active_source=True,
        new_run_id=RUN_B,
    )
    assert allowed["reassigned_from"]["allow_active_source"] is True
    assert any("NOT automatically cancelled" in w for w in allowed["warnings"])
    assert fake.submit_calls == []


def test_completed_source_and_invalid_options_rejected(tmp_path: Path) -> None:
    config, _home, output_root = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A)
    fake = _SiteAdapter(status_value={"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"})
    service = ComputeService(config, adapter_factory=lambda _p: fake)

    # Non-derived plan rejects --potcar-library and --check-potcar.
    with pytest.raises(WorkbenchError) as exc_pot:
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", potcar_library_id="paw_pbe_b")
    assert exc_pot.value.code == ErrorCode.ARGUMENT_INVALID
    with pytest.raises(WorkbenchError) as exc_chk:
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", check_potcar=True)
    assert exc_chk.value.code == ErrorCode.ARGUMENT_INVALID

    # Resource overflow on site_b (max_nodes=4).
    with pytest.raises(WorkbenchError) as exc_res:
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", resources={"nodes": 5, "mpi_ranks": 5})
    assert exc_res.value.code == ErrorCode.ARGUMENT_INVALID

    # Control chars / oversized reason rejected.
    with pytest.raises(WorkbenchError):
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", reason="bad\nline")
    with pytest.raises(WorkbenchError):
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", reason="x" * 201)

    # Missing source run.
    with pytest.raises(WorkbenchError) as exc_missing:
        service.reassign("f" * 32, target_profile_id="site_b", input_set_id="static_b")
    assert exc_missing.value.code == ErrorCode.COMPUTE_JOB_NOT_FOUND

    # Completed run rejected even with allow_active_source=True.
    _approve(service, RUN_A)
    service.submit(RUN_A)
    service.sync(RUN_A)
    for flag in (False, True):
        with pytest.raises(WorkbenchError) as exc_done:
            service.reassign(
                RUN_A,
                target_profile_id="site_b",
                input_set_id="static_b",
                allow_active_source=flag,
            )
        assert exc_done.value.code == ErrorCode.ARGUMENT_INVALID
        assert exc_done.value.details["source_state"] == "completed"

    # Reassignment mismatch in ledger detected by compute_jobs.status.
    _prepare_site_a(config, run_id=RUN_B)
    res_c = service.reassign(RUN_B, target_profile_id="site_b", input_set_id="static_b", new_run_id=RUN_C)
    assert res_c["ok"] is True
    conn = sqlite3.connect(config.home / LEDGER_FILENAME)
    try:
        conn.execute("UPDATE reassignments SET source_run_id=? WHERE new_run_id=?", ("e" * 32, RUN_C))
        conn.commit()
    finally:
        conn.close()
    bad_status = Runtime(config).call("compute_jobs.status", {"run_id": RUN_C})
    assert bad_status.status.value != "ok"
    assert bad_status.errors[0].code == ErrorCode.COMPUTE_PLAN_CHANGED.value
    assert (output_root / COMPUTE_DIR / PLANS_DIR / RUN_C / "plan.json").is_file()


def test_legacy_read_only_ledger_without_reassignments_table(tmp_path: Path) -> None:
    config, home, _output = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A)
    ledger_path = home / LEDGER_FILENAME
    conn = sqlite3.connect(ledger_path)
    try:
        conn.executescript(
            """
            CREATE TABLE approvals (
                run_id TEXT PRIMARY KEY,
                record_json TEXT NOT NULL,
                consumed_at TEXT
            );
            CREATE TABLE jobs (
                run_id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                state TEXT NOT NULL,
                receipt_json TEXT,
                slurm_state TEXT,
                exit_code TEXT,
                observed_at TEXT,
                result_json TEXT,
                last_error_code TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    before = ledger_path.read_bytes()
    ro = ComputeLedger(home, read_only=True)
    assert ro.get_reassignment(RUN_A) is None
    assert ro.list_reassignments_from(RUN_A) == []
    st = Runtime(config).call("compute_jobs.status", {"run_id": RUN_A})
    assert st.status.value == "ok"
    assert st.data["reassigned_from"] is None and st.data["reassigned_to"] == []
    assert ledger_path.read_bytes() == before

    # Writable reassign upgrades legacy DB seamlessly.
    service = ComputeService(config, adapter_factory=lambda _p: _SiteAdapter())
    res = service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", new_run_id=RUN_B)
    assert res["ok"] is True
    assert ComputeLedger(home, read_only=True).get_reassignment(RUN_B) is not None


def test_ledger_failure_rolls_back_uncommitted_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config, _home, output_root = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A)
    service = ComputeService(config, adapter_factory=lambda _p: _SiteAdapter())

    def boom(_record: Any) -> None:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "simulated ledger write error")

    monkeypatch.setattr(service.ledger, "record_reassignment", boom)
    with pytest.raises(WorkbenchError) as exc:
        service.reassign(RUN_A, target_profile_id="site_b", input_set_id="static_b", new_run_id=RUN_B)
    assert exc.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert not (output_root / COMPUTE_DIR / PLANS_DIR / RUN_B).exists()


# ---------------------------------------------------------------------------
# Schema 4.0 (derived_inputs) reassignment + preflights + POSIX shell
# ---------------------------------------------------------------------------


def test_schema4_reassign_checks_site_potcar_warns_on_diff_and_blocks_tamper(tmp_path: Path) -> None:
    config, home, _output = _two_site_env(tmp_path, enabled=("compute_jobs", "vasp", "convergence"))
    paths, _tasks = _archive_derived_task(config, tmp_path)

    src_adapter = _SiteAdapter(
        submit_derived_result={
            "job_id": "501",
            "cluster": None,
            "potcar_metadata": {
                "potcar_sha256": hashlib.sha256(b"src").hexdigest(),
                "segments": [
                    {
                        "alias": "Ga_d",
                        "sha256": hashlib.sha256(b"src-ga").hexdigest(),
                        "enmax": 282.697,
                        "titel": "PAW_PBE Ga_d 06Jul2010",
                        "vrhfin": "Ga",
                    },
                    {
                        "alias": "As",
                        "sha256": hashlib.sha256(b"src-as").hexdigest(),
                        "enmax": 208.702,
                        "titel": "PAW_PBE As 22Sep2009",
                        "vrhfin": "As",
                    },
                ],
            },
        },
        status_value={"state": "failed", "slurm_state": "FAILED", "exit_code": "1:0"},
    )
    tgt_adapter = _SiteAdapter(
        potcar_check={
            "ok": True,
            "library_ok": True,
            "aliases": {
                "Ga_d": {
                    "status": "ok",
                    "sha256": hashlib.sha256(b"tgt-ga-different").hexdigest(),
                    "enmax": 282.697,
                    "titel": "PAW_PBE Ga_d 06Jul2010",
                    "vrhfin": "Ga",
                },
                "As": {
                    "status": "ok",
                    "sha256": hashlib.sha256(b"src-as").hexdigest(),
                    "enmax": 208.702,
                    "titel": "PAW_PBE As 22Sep2009",
                    "vrhfin": "As",
                },
            },
        },
        status_value={"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"},
    )
    tgt_adapter.check_outcomes = {"run_root": "ok", "vasp_executable": "ok", "mpirun": "ok", "scontrol": "ok"}
    adapters = {"site-a.example.edu": src_adapter, "site-b.example.edu": tgt_adapter}
    service = ComputeService(config, adapter_factory=lambda p: adapters[p.host])

    batch = service.prepare_derived_plans(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-encut",
        profile_id="site_a",
        potcar_library_id="paw_pbe_a",
        resources={"nodes": 1, "mpi_ranks": 4, "threads_per_rank": 1, "memory_mib_per_node": 4096, "walltime_min": 30},
    )
    src_ids = batch["run_ids"]
    first_src = src_ids[0]
    assert "reassigned_from" not in json.loads(load_plan(config.security.output_root, first_src).plan_bytes)

    _approve(service, first_src)
    service.submit(first_src)
    service.sync(first_src)

    # Reject --input-set on schema 4.0 plan.
    with pytest.raises(WorkbenchError) as exc_inp:
        service.reassign(first_src, target_profile_id="site_b", input_set_id="static_b")
    assert exc_inp.value.code == ErrorCode.ARGUMENT_INVALID

    # Failed site check blocks plan creation.
    tgt_adapter.check_outcomes["run_root"] = "failed"
    with pytest.raises(WorkbenchError) as exc_site:
        service.reassign(first_src, target_profile_id="site_b", potcar_library_id="paw_pbe_b", check_site=True)
    assert exc_site.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert exc_site.value.details["failed_checks"] == ["run_root"]
    assert not (config.security.output_root / COMPUTE_DIR / PLANS_DIR / RUN_B).exists()
    tgt_adapter.check_outcomes["run_root"] = "ok"

    # Failed POTCAR check blocks plan creation.
    saved_potcar_check = tgt_adapter.potcar_check
    tgt_adapter.potcar_check = {
        "ok": False,
        "library_ok": True,
        "aliases": {"Ga_d": {"status": "failed", "reason": "alias_missing"}, "As": {"status": "ok"}},
    }
    with pytest.raises(WorkbenchError) as exc_pot:
        service.reassign(
            first_src,
            target_profile_id="site_b",
            potcar_library_id="paw_pbe_b",
            check_potcar=True,
            new_run_id=RUN_B,
        )
    assert exc_pot.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert exc_pot.value.details["failed_aliases"] == ["Ga_d"]
    assert not (config.security.output_root / COMPUTE_DIR / PLANS_DIR / RUN_B).exists()
    tgt_adapter.potcar_check = saved_potcar_check

    # Tampering derived INCAR blocks reassignment BEFORE any SSH preflight.
    first_plan = load_plan(config.security.output_root, first_src).plan
    assert first_plan.derived_input is not None
    case_dir = (
        Path(paths["runs_path"])
        / "gaas-encut"
        / Path(*first_plan.derived_input.input_manifest_relative_path.split("/"))
    ).parent
    incar_path = case_dir / "INCAR"
    saved_incar = incar_path.read_bytes()
    incar_path.write_bytes(saved_incar + b"# tamper\n")
    calls_before = len(tgt_adapter.check_potcar_calls)
    with pytest.raises(WorkbenchError) as exc_tamper:
        service.reassign(
            first_src,
            target_profile_id="site_b",
            potcar_library_id="paw_pbe_b",
            check_potcar=True,
            new_run_id=RUN_B,
        )
    assert exc_tamper.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert len(tgt_adapter.check_potcar_calls) == calls_before
    incar_path.write_bytes(saved_incar)

    # Local POTCAR file placed inside derived case dir also blocks reassignment.
    local_pot = case_dir / "POTCAR"
    local_pot.write_text("forbidden\n", encoding="utf-8")
    with pytest.raises(WorkbenchError) as exc_local_pot:
        service.reassign(first_src, target_profile_id="site_b", potcar_library_id="paw_pbe_b", new_run_id=RUN_B)
    assert exc_local_pot.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    local_pot.unlink()

    # Happy path: check_site + check_potcar pass and advisory warns about Ga_d sha256 diff.
    res = service.reassign(
        first_src,
        target_profile_id="site_b",
        potcar_library_id="paw_pbe_b",
        check_site=True,
        check_potcar=True,
        new_run_id=RUN_B,
    )
    assert res["schema_version"] == "4.0"
    assert res["derived_input"]["potcar_library_id"] == "paw_pbe_b"
    assert res["reassigned_from"]["site_checked"] is True
    assert res["reassigned_from"]["potcar_checked"] is True
    assert any("Ga_d" in w and "sha256" in w for w in res["warnings"])
    assert load_plan(config.security.output_root, RUN_B).plan.config_digest == derived_config_digest(
        load_compute_config(home).profiles["site_b"], "paw_pbe_b"
    )
    assert tgt_adapter.check_calls == [(None, "/apps/vasp/6.4.3/bin/vasp_std", "intel")] * 2
    assert tgt_adapter.check_potcar_calls[-1] == ("/apps/pot/b/PBE", ["Ga_d", "As"])


@pytest.mark.subprocess
def test_schema4_reassign_local_posix_shell_closed_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_local_site(tmp_path, monkeypatch)
    config, home, _output = _two_site_env(tmp_path, enabled=("compute_jobs", "vasp", "convergence"))
    snap = load_compute_config_snapshot(home)
    site_a_profile = snap.config.profiles["site_a"]
    site_b_profile = ComputeProfile(
        host="local-b.example.test",
        port=2222,
        user="researcher",
        known_hosts=env["profile"].known_hosts,
        remote_run_root=_posix(env["runs_dir"]),
        partition="compute",
        vasp_executable="/opt/vasp/6.5.0/bin/vasp_std",
        potcar_libraries={"paw_pbe_b": _posix(env["lib_dir"])},
    )
    save_compute_config(
        home,
        ComputeConfig(profiles={"site_a": site_a_profile, "site_b": site_b_profile}),
        expected_revision=snap.revision,
    )
    _archive_derived_task(config, tmp_path, task_name="gaas-posix")

    service = ComputeService(config, adapter_factory=lambda p: _LocalSSH(p))
    batch = service.prepare_derived_plans(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-posix",
        profile_id="site_a",
        potcar_library_id="paw_pbe_a",
        resources={"nodes": 1, "mpi_ranks": 4, "threads_per_rank": 1, "memory_mib_per_node": 4096, "walltime_min": 30},
    )
    src_ids = batch["run_ids"]
    reassigned_ids: list[str] = []
    for src_rid in src_ids:
        res = service.reassign(
            src_rid,
            target_profile_id="site_b",
            potcar_library_id="paw_pbe_b",
            check_potcar=True,
        )
        assert "SUPER_SECRET_POTCAR_BODY" not in json.dumps(res)
        assert res["potcar_check"]["aliases"]["Ga_d"]["sha256"] == hashlib.sha256(_GA_POTCAR_FULL).hexdigest()
        assert res["potcar_check"]["aliases"]["As"]["sha256"] == hashlib.sha256(_AS_POTCAR_FULL).hexdigest()
        reassigned_ids.append(res["run_id"])

    # Submit, mark completed, fetch, scan-report, verify --verify-inputs, and link-run on all reassigned runs.
    for rid, encut, energy in zip(reassigned_ids, (350.0, 450.0, 550.0), (-10.0, -10.001, -10.0012), strict=True):
        _approve(service, rid)
        submitted = service.submit(rid)
        assert submitted["state"] == "submitted"
        service.ledger.update_status(rid, "completed", "COMPLETED", "0:0", utc_now())
        files = _complete_files(RESULT_FILES)
        files["OUTCAR"] = _fake_outcar_with_energy(encut, energy)
        fetch_root = env["runs_dir"] / rid
        for name, data in files.items():
            if name in {"INCAR", "POSCAR", "KPOINTS"}:
                continue
            (fetch_root / name).write_bytes(data)
        fetched = service.fetch(rid)
        assert fetched["schema_version"] == "4.0" and fetched["status"] == "complete"
        manifest = ResultManifest.model_validate_json(
            (config.security.output_root / fetched["manifest_path"]).read_bytes()
        )
        assert manifest.potcar_metadata is not None

    analysis = analyze_scan(
        config,
        reassigned_ids,
        {"scan_type": "encut", "energy_tolerance_mev_per_atom": 1.0, "energy_quantity": "energy_sigma_to_zero_eV"},
        report_name="reassigned-encut",
    )
    assert analysis.status.value in {"ok", "partial", "unknown"}
    assert verify_scan_report(config, "reassigned-encut", verify_inputs=True)["input_archives"] == "verified"

    downstream = RelaxToStaticSpec(workspace_id=WORKSPACE_ID, task_name="downstream-reassigned", relax_path="gaas", static_path="gaas2")
    prepare_workflow(config, spec=downstream)
    for rid in reassigned_ids:
        linked = link_compute_run(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="downstream-reassigned",
            run_id=rid,
            compute_service=service,
        )
    assert len(linked["linked_compute_runs"]) == 3
    assert verify_workflow_task(config, WORKSPACE_ID, "downstream-reassigned")["verified"] is True


# ---------------------------------------------------------------------------
# CLI & approval preview UX
# ---------------------------------------------------------------------------


def test_cli_reassign_json_text_and_approve_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, home, _output = _two_site_env(tmp_path)
    _prepare_site_a(config, run_id=RUN_A)
    fake = _SiteAdapter()
    service = ComputeService(config, adapter_factory=lambda _p: fake)
    _approve(service, RUN_A)
    service.ledger.claim_submission(RUN_A, service.ledger.get_approval(RUN_A)[0])
    service.ledger.update_status(RUN_A, "queued", "PENDING", None, utc_now())

    # JSON CLI output
    rc = cli.main(
        [
            "--home", str(home), "--config", str(home / "config.toml"), "--json",
            "compute", "reassign", RUN_A,
            "--to-profile", "site_b", "--input-set", "static_b",
            "--walltime-min", "180", "--reason", "queue stuck", "--allow-active-source",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    new_id = payload["run_id"]
    assert payload["source_run_id"] == RUN_A
    assert payload["reassigned_from"]["allow_active_source"] is True
    assert payload["resources"]["walltime_min"] == 180
    assert any("NOT automatically cancelled" in w for w in payload["warnings"])

    # Approve preview prints lineage, private reason, and active-source warning to stderr.
    monkeypatch.setattr(sys, "stdin", TtyStdin(f"{new_id}\n"))
    rc_approve = cli.main(
        ["--home", str(home), "--config", str(home / "config.toml"), "compute", "approve", new_id]
    )
    assert rc_approve == 0
    captured = capsys.readouterr()
    assert f"reassigned_from: {RUN_A}" in captured.err
    assert "reassignment_reason: queue stuck" in captured.err
    assert "NOT auto-cancelled" in captured.err
    assert f"Approved {new_id}" in captured.out

    # Text CLI output
    rc_text = cli.main(
        [
            "--home", str(home), "--config", str(home / "config.toml"),
            "compute", "reassign", RUN_A,
            "--to-profile", "site_b", "--input-set", "static_b",
            "--allow-active-source",
        ]
    )
    assert rc_text == 0
    cap_text = capsys.readouterr()
    assert f"Reassigned {RUN_A} -> " in cap_text.out
    assert "next_step: dftw compute approve " in cap_text.out
    assert "Warning:" in cap_text.err


@pytest.mark.subprocess
def test_cli_reassign_help_subprocess() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "dft_workbench", "compute", "reassign", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0
    assert "--to-profile" in proc.stdout
    assert "--check-potcar" in proc.stdout
    assert "--allow-active-source" in proc.stdout
