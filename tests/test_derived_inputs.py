"""Unit, contract, tamper, and CLI tests for ADR 0029 controlled derived input generation."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from dft_workbench.compute_admin.config import (
    ComputeConfig,
    ComputeProfile,
    save_compute_config,
)
from dft_workbench.compute_admin.plans import PlanResources, render_script
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.core.security import sha256_file
from dft_workbench.workflows import (
    RECIPE_DERIVED_INPUTS,
    DerivedComputeResources,
    DerivedInputsSpec,
    JudgmentGate,
    ReviewDecision,
    WorkflowState,
    approve_workflow,
    prepare_workflow,
    read_workflow_events,
    read_workflow_state,
    review_workflow,
    run_workflow,
    verify_workflow_task,
)
from dft_workbench.workflows.board import (
    MANIFEST_RELATIVE,
    SPEC_RELATIVE,
    SUMMARY_RELATIVE,
    canonical_json_bytes,
    sha256_bytes,
)
from dft_workbench.workflows.derived_inputs import (
    DERIVED_BUNDLE_MANIFEST_RELATIVE,
    _parse_incar_bytes,
    _parse_kpoints_bytes,
    _parse_poscar_bytes,
)
from dft_workbench.workspace_layout import init_user_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ID = "research"


def _hash_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _write_poscar(
    root: Path,
    rel_dir: str,
    *,
    species: tuple[str, ...] = ("Ga", "As"),
    counts: tuple[int, ...] = (1, 1),
    lattice: tuple[tuple[float, float, float], ...] = (
        (0.0, 2.825, 2.825),
        (2.825, 0.0, 2.825),
        (2.825, 2.825, 0.0),
    ),
    coords: list[tuple[float, float, float]] | None = None,
    selective: list[tuple[str, str, str]] | None = None,
    filename: str = "POSCAR",
) -> Path:
    target_dir = root / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    if coords is None:
        coords = [(0.0, 0.0, 0.0), (0.25, 0.25, 0.25)]
    lines = [
        "synthetic test structure",
        "1.0",
        *(f"  {r[0]:.10f}  {r[1]:.10f}  {r[2]:.10f}" for r in lattice),
        "  " + "  ".join(species),
        "  " + "  ".join(str(c) for c in counts),
    ]
    if selective is not None:
        lines.append("Selective dynamics")
    lines.append("Direct")
    for idx, (x, y, z) in enumerate(coords):
        row = f"  {x:.10f}  {y:.10f}  {z:.10f}"
        if selective is not None:
            row += "  " + " ".join(selective[idx])
        lines.append(row)
    path = target_dir / filename
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _init_layout(config: Config, tmp_path: Path) -> tuple[dict[str, Any], Path]:
    paths = init_user_workspace(
        config,
        workspace_id=WORKSPACE_ID,
        name="Derived inputs test workspace",
        inbox_root=tmp_path / "inboxes",
    )
    return paths, Path(paths["inbox_path"])


def _write_compute_profile(config: Config, tmp_path: Path, profile_id: str = "cluster1") -> ComputeProfile:
    known_hosts = tmp_path / "known_hosts"
    identity_file = tmp_path / "id_ed25519"
    known_hosts.write_text("cluster.secret.example ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITEST\n", encoding="utf-8")
    identity_file.write_text("DUMMY_KEY_DO_NOT_LEAK\n", encoding="utf-8")
    profile = ComputeProfile(
        host="cluster.secret.example",
        port=2222,
        user="secretuser",
        known_hosts=known_hosts,
        identity_file=identity_file,
        remote_run_root="/scratch/secretuser/runs",
        partition="compute",
        account="proj-secret",
        vasp_executable="/opt/vasp/6.5.0/bin/vasp_std",
        max_nodes=4,
        max_mpi_ranks=64,
        max_threads_per_rank=8,
        max_memory_mib_per_node=65536,
        max_walltime_min=1440,
    )
    save_compute_config(
        config.home,
        ComputeConfig(profiles={profile_id: profile}),
        expected_revision=None,
    )
    return profile


def _rehash_case_and_manifests(task_dir: Path, case_id: str) -> None:
    """Recompute all manifest hashes in lockstep so only semantic checks can catch tampering."""
    case_dir = task_dir / "recipe" / "derived_inputs" / case_id
    input_manifest_path = case_dir / "input_manifest.json"
    input_manifest = json.loads(input_manifest_path.read_text(encoding="utf-8"))
    for entry in input_manifest["files"]:
        f_bytes = (case_dir / entry["name"]).read_bytes()
        entry["size_bytes"] = len(f_bytes)
        entry["sha256"] = sha256_bytes(f_bytes)
    input_manifest_bytes = canonical_json_bytes(input_manifest)
    input_manifest_path.write_bytes(input_manifest_bytes)
    im_sha = sha256_bytes(input_manifest_bytes)

    bundle_path = task_dir / Path(*DERIVED_BUNDLE_MANIFEST_RELATIVE.split("/"))
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    for c_entry in bundle["cases"]:
        if c_entry["case_id"] == case_id:
            c_entry["manifest_size_bytes"] = len(input_manifest_bytes)
            c_entry["manifest_sha256"] = im_sha
    bundle_bytes = canonical_json_bytes(bundle)
    bundle_path.write_bytes(bundle_bytes)
    bundle_sha = sha256_bytes(bundle_bytes)

    state_path = task_dir / "workflow_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["derived_bundle_manifest"]["sha256"] = bundle_sha
    state["derived_bundle_manifest"]["size_bytes"] = len(bundle_bytes)

    summary_path = task_dir / Path(*SUMMARY_RELATIVE.split("/"))
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["derived_bundle_manifest"]["sha256"] = bundle_sha
    summary["derived_bundle_manifest"]["size_bytes"] = len(bundle_bytes)
    summary_bytes = canonical_json_bytes(summary)
    summary_path.write_bytes(summary_bytes)

    manifest_path = task_dir / Path(*MANIFEST_RELATIVE.split("/"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["summary_sha256"] = sha256_bytes(summary_bytes)
    manifest["derived_bundle_manifest"]["sha256"] = bundle_sha
    manifest["derived_bundle_manifest"]["size_bytes"] = len(bundle_bytes)
    for f_entry in manifest["files"]:
        full = task_dir / Path(*f_entry["relative_path"].split("/"))
        data = full.read_bytes()
        f_entry["size_bytes"] = len(data)
        f_entry["sha256"] = sha256_bytes(data)
    manifest_bytes = canonical_json_bytes(manifest)
    manifest_path.write_bytes(manifest_bytes)
    manifest_sha = sha256_bytes(manifest_bytes)

    state["manifest_sha256"] = manifest_sha
    events_path = task_dir / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    prev_hash = None
    for idx, ev in enumerate(events, start=1):
        ev["seq"] = idx
        ev["prev_event_sha256"] = prev_hash
        if ev.get("event_type") == "workflow_paused_for_review":
            ev["artifact_sha256"] = manifest_sha
        elif ev.get("event_type") == "gate_reviewed":
            ev["artifact_sha256"] = manifest_sha
        body = {k: v for k, v in ev.items() if k != "event_sha256"}
        ev_hash = hashlib.sha256(
            json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        ev["event_sha256"] = ev_hash
        prev_hash = ev_hash
    events_path.write_text(
        "\n".join(json.dumps(ev, ensure_ascii=True, sort_keys=True, separators=(",", ":")) for ev in events) + "\n",
        encoding="utf-8",
    )
    state["last_event_sha256"] = prev_hash
    state_path.write_bytes(canonical_json_bytes(state))


def test_single_static_and_dos_end_to_end_with_dual_gates(config: Config, tmp_path: Path) -> None:
    paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(inbox, "gaas")
    inbox_before = _hash_tree(inbox)

    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-static-inputs",
        source_calculation_path="gaas",
        calculation_type="static",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
        encut_ev=450.0,
        kmesh=[6, 6, 6],
        rationale_note="Baseline GaAs static run",
    )
    # Direct run without prepare/approve fails closed and writes nothing under derived_inputs.
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gaas-static-inputs", spec=spec)
    assert caught.value.code == ErrorCode.WORKFLOW_APPROVAL_REQUIRED
    task_dir = Path(paths["runs_path"]) / "gaas-static-inputs"
    assert not task_dir.exists()

    prepared = prepare_workflow(config, spec=spec)
    assert prepared["state"] == WorkflowState.pending_approval.value
    assert prepared["recipe_name"] == RECIPE_DERIVED_INPUTS

    approved = approve_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="gaas-static-inputs",
        expected_spec_sha256=prepared["spec_sha256"],
        reason="Reviewed static settings",
    )
    assert approved["state"] == WorkflowState.approved.value

    ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gaas-static-inputs")
    assert ran["ok"] is True
    assert ran["state"] == WorkflowState.pending_review.value
    assert ran["pending_gates"] == [JudgmentGate.input_review.value]
    assert ran["visual_reviewed"] is False
    assert _hash_tree(inbox) == inbox_before

    case_dir = task_dir / "recipe" / "derived_inputs" / "case_01_single"
    assert sorted(p.name for p in case_dir.iterdir()) == ["INCAR", "KPOINTS", "POSCAR", "input_manifest.json"]
    assert not (case_dir / "POTCAR").exists()
    manifest = json.loads((case_dir / "input_manifest.json").read_text(encoding="utf-8"))
    assert manifest["potcar_binding"]["potcar_file_present"] is False
    assert manifest["potcar_binding"]["ordered_potcar_sequence"] == ["Ga_d", "As"]
    assert any(p["key"] == "ENCUT" and p["source"] == "user_override" and p["rationale"] for p in manifest["parameters"])
    assert b"\r" not in (case_dir / "POSCAR").read_bytes()
    assert b"\r" not in (case_dir / "INCAR").read_bytes()
    assert b"\r" not in (case_dir / "KPOINTS").read_bytes()

    verified = verify_workflow_task(config, WORKSPACE_ID, "gaas-static-inputs")
    assert verified["verified"] is True
    assert verified["derived_cases_verified"] == 1

    # Approve input_review gate -> archived, visual_reviewed remains False.
    reviewed = review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="gaas-static-inputs",
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="Confirmed POSCAR/INCAR/KPOINTS and aliases.",
    )
    assert reviewed["state"] == WorkflowState.archived.value
    assert reviewed["visual_reviewed"] is False
    assert verify_workflow_task(config, WORKSPACE_ID, "gaas-static-inputs")["derived_cases_verified"] == 1

    # DOS template defaults LORBIT=11 and NEDOS=2001.
    dos_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-dos-inputs",
        source_calculation_path="gaas",
        calculation_type="dos",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
        ismear=-5,
        kmesh=[8, 8, 8],
    )
    dos_prep = prepare_workflow(config, spec=dos_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="gaas-dos-inputs", expected_spec_sha256=dos_prep["spec_sha256"])
    dos_ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gaas-dos-inputs")
    assert dos_ran["pending_gates"] == [JudgmentGate.input_review.value]
    dos_incar = _parse_incar_bytes((Path(paths["runs_path"]) / "gaas-dos-inputs/recipe/derived_inputs/case_01_single/INCAR").read_bytes())
    assert dos_incar["LORBIT"] == "11"
    assert dos_incar["NEDOS"] == "2001"
    assert dos_incar["ISMEAR"] == "-5"
    assert "SIGMA" not in dos_incar


def test_scans_selective_dynamics_roundtrip_and_advisories(config: Config, tmp_path: Path) -> None:
    paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(
        inbox,
        "slab",
        species=("Cu", "O"),
        counts=(1, 1),
        lattice=((4.0, 0.0, 0.0), (0.0, 4.0, 0.0), (0.0, 0.0, 12.0)),
        coords=[(0.0, 0.0, 0.25), (0.5, 0.5, 0.45)],
        selective=[("F", "F", "F"), ("T", "T", "T")],
    )

    # Lattice scan + cell_relax + selective dynamics + low ENCUT + ISPIN=2 + coarse ISMEAR=-5 triggers diagnosis gate.
    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slab-lattice-scan",
        source_calculation_path="slab",
        calculation_type="cell_relax",
        scan_mode="lattice",
        lattice_scales=[0.95, 1.0, 1.05],
        encut_ev=250.0,
        kmesh=[2, 2, 1],
        ismear=-5,
        ispin=2,
        potcar_aliases={"Cu": "Cu_pv", "O": "O"},
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="slab-lattice-scan", expected_spec_sha256=prep["spec_sha256"])
    ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="slab-lattice-scan")
    assert ran["execution_status"] == "partial"
    assert set(ran["pending_gates"]) == {JudgmentGate.input_review.value, JudgmentGate.diagnosis.value}

    task_dir = Path(paths["runs_path"]) / "slab-lattice-scan"
    assert verify_workflow_task(config, WORKSPACE_ID, "slab-lattice-scan")["derived_cases_verified"] == 3

    case1_dir = task_dir / "recipe/derived_inputs/case_01_scale_0p9500"
    m1 = json.loads((case1_dir / "input_manifest.json").read_text(encoding="utf-8"))
    advisories_text = "\n".join(m1["advisories"])
    for key in (
        "low_encut_advisory",
        "spin_polarized_no_magmom_advisory",
        "selective_dynamics_with_cell_relax_advisory",
        "tetrahedron_coarse_kmesh_advisory",
    ):
        assert key in advisories_text

    parsed = _parse_poscar_bytes((case1_dir / "POSCAR").read_bytes())
    assert math.isclose(parsed["lattice_A"][0][0], 3.8, rel_tol=1e-12, abs_tol=1e-12)
    assert math.isclose(parsed["lattice_A"][2][2], 11.4, rel_tol=1e-12, abs_tol=1e-12)
    assert parsed["selective_dynamics"] is True
    assert parsed["movable"] == [[False, False, False], [True, True, True]]
    assert math.isclose(parsed["fractional"][1][2], 0.45, rel_tol=1e-12, abs_tol=1e-12)

    # Confirm generated POSCAR parses cleanly via real vasp.read_structure in an isolated read-only copy.
    ro_copy = tmp_path / "derived_ro_copy"
    ro_copy.mkdir()
    (ro_copy / "POSCAR").write_bytes((case1_dir / "POSCAR").read_bytes())
    rt = Runtime(config)
    rt.workspaces.add(name="Derived check", path=ro_copy, workspace_id="derived-ro")
    res = rt.call("vasp.read_structure", {"workspace_id": "derived-ro", "calculation_path": "."}).to_jsonable()
    assert res["status"] == "ok"
    assert res["data"]["selective_dynamics"] is True
    assert res["data"]["atom_count"] == 2
    assert math.isclose(res["data"]["lattice_A"][0][0], 3.8, rel_tol=1e-12, abs_tol=1e-12)

    # ENCUT & kmesh scans.
    encut_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="encut-scan",
        source_calculation_path="slab",
        scan_mode="encut",
        encut_values_ev=[350.0, 450.0, 550.0],
        kmesh=[4, 4, 1],
        potcar_aliases={"Cu": "Cu", "O": "O"},
    )
    ep = prepare_workflow(config, spec=encut_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="encut-scan", expected_spec_sha256=ep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name="encut-scan")
    assert verify_workflow_task(config, WORKSPACE_ID, "encut-scan")["derived_cases_verified"] == 3

    kmesh_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="kmesh-scan",
        source_calculation_path="slab",
        scan_mode="kmesh",
        kmesh_values=[[2, 2, 1], [4, 4, 1]],
        kmesh_scheme="Monkhorst-Pack",
        kmesh_shift=[0.5, 0.0, 0.0],
        potcar_aliases={"Cu": "Cu", "O": "O"},
    )
    kp = prepare_workflow(config, spec=kmesh_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="kmesh-scan", expected_spec_sha256=kp["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name="kmesh-scan")
    assert verify_workflow_task(config, WORKSPACE_ID, "kmesh-scan")["derived_cases_verified"] == 2
    kp_parsed = _parse_kpoints_bytes(
        (Path(paths["runs_path"]) / "kmesh-scan/recipe/derived_inputs/case_02_k_4x4x1/KPOINTS").read_bytes()
    )
    assert kp_parsed == {"scheme": "Monkhorst-Pack", "grid": [4, 4, 1], "shift": [0.5, 0.0, 0.0]}


def test_slurm_preview_redacts_secrets_and_enforces_limits(config: Config, tmp_path: Path) -> None:
    paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(inbox, "gaas")
    profile = _write_compute_profile(config, tmp_path)

    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slurm-preview-ok",
        source_calculation_path="gaas",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
        compute_profile_id="cluster1",
        compute_resources=DerivedComputeResources(
            nodes=1,
            mpi_ranks=8,
            threads_per_rank=2,
            memory_mib_per_node=16384,
            walltime_min=60,
        ),
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="slurm-preview-ok", expected_spec_sha256=prep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name="slurm-preview-ok")
    assert verify_workflow_task(config, WORKSPACE_ID, "slurm-preview-ok")["derived_cases_verified"] == 1

    case_dir = Path(paths["runs_path"]) / "slurm-preview-ok/recipe/derived_inputs/case_01_single"
    manifest_text = (case_dir / "input_manifest.json").read_text(encoding="utf-8")
    bundle_text = (Path(paths["runs_path"]) / "slurm-preview-ok" / DERIVED_BUNDLE_MANIFEST_RELATIVE).read_text(encoding="utf-8")
    for secret in ("cluster.secret.example", "secretuser", "known_hosts", "id_ed25519", "DUMMY_KEY_DO_NOT_LEAK", "/opt/vasp/6.5.0"):
        assert secret not in manifest_text
        assert secret not in bundle_text

    manifest = json.loads(manifest_text)
    preview = manifest["slurm_preview"]
    expected_script = render_script(
        profile,
        PlanResources(**preview["resources"]),
        preview["preview_run_id"],
    )
    assert (case_dir / "run.sh").read_bytes() == expected_script

    # Over-limit resources fail cleanly in step 2 with zero derived files written.
    over_spec = spec.model_copy(
        update={
            "task_name": "slurm-preview-over",
            "compute_resources": DerivedComputeResources(
                nodes=8,
                mpi_ranks=16,
                threads_per_rank=1,
                memory_mib_per_node=1024,
                walltime_min=30,
            ),
        }
    )
    op = prepare_workflow(config, spec=over_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="slurm-preview-over", expected_spec_sha256=op["spec_sha256"])
    over_res = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="slurm-preview-over")
    assert over_res["ok"] is False
    assert over_res["state"] == WorkflowState.failed.value
    assert not (Path(paths["runs_path"]) / "slurm-preview-over/recipe/derived_inputs").exists()


def test_slurm_preview_with_runtime_adaptation_redacts_env_script(config: Config, tmp_path: Path) -> None:
    from dft_workbench.compute_admin.config import ComputeConfig, ComputeProfile, save_compute_config
    from dft_workbench.workflows.derived_inputs import _verify_case_semantics

    paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(inbox, "gaas")
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("cluster.secret.example ssh-ed25519 AAAATEST\n", encoding="utf-8")
    env_script = "/opt/intel/secret_oneapi/setvars.sh"
    adapted = ComputeProfile.model_validate(
        {
            "host": "cluster.secret.example",
            "user": "secretuser",
            "known_hosts": str(known_hosts),
            "remote_run_root": "/scratch/secret/runs",
            "partition": "debug",
            "vasp_executable": "/opt/vasp/6.5.0/bin/vasp_std",
            "mpi_launcher": "mpirun",
            "env_setup_script": env_script,
            "stack_limit": 102400,
            "accounting_mode": "scontrol_marker",
        }
    )
    save_compute_config(config.home, ComputeConfig(profiles={"cluster1": adapted}), expected_revision=None)

    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slurm-preview-adapted",
        source_calculation_path="gaas",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
        compute_profile_id="cluster1",
        compute_resources=DerivedComputeResources(
            nodes=1,
            mpi_ranks=8,
            threads_per_rank=1,
            memory_mib_per_node=16384,
            walltime_min=60,
        ),
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(
        config, workspace_id=WORKSPACE_ID, task_name="slurm-preview-adapted", expected_spec_sha256=prep["spec_sha256"]
    )
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name="slurm-preview-adapted")
    assert verify_workflow_task(config, WORKSPACE_ID, "slurm-preview-adapted")["derived_cases_verified"] == 1

    case_dir = Path(paths["runs_path"]) / "slurm-preview-adapted/recipe/derived_inputs/case_01_single"
    manifest_text = (case_dir / "input_manifest.json").read_text(encoding="utf-8")
    assert env_script not in manifest_text
    manifest = json.loads(manifest_text)
    preview = manifest["slurm_preview"]
    expected_script = render_script(adapted, PlanResources(**preview["resources"]), preview["preview_run_id"])
    assert (case_dir / "run.sh").read_bytes() == expected_script

    tampered = json.loads(manifest_text)
    tampered["slurm_preview"]["env_setup_script"] = env_script
    file_bytes = {
        name: (case_dir / name).read_bytes() for name in ("POSCAR", "INCAR", "KPOINTS", "run.sh")
    }
    with pytest.raises(ValueError, match="env_setup_script"):
        _verify_case_semantics(tampered, file_bytes)


def test_input_guards_and_resume_after_step2_failure(config: Config, tmp_path: Path) -> None:
    paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(inbox, "gaas")

    base = {
        "workspace_id": WORKSPACE_ID,
        "task_name": "guard",
        "source_calculation_path": "gaas",
        "potcar_aliases": {"Ga": "Ga_d", "As": "As"},
    }
    bad_variants: list[dict[str, Any]] = [
        {"require_approval": False},
        {"potcar_aliases": {"Ga": "../escape"}},
        {"potcar_aliases": {"Xx": "Xx_pv"}},
        {"scan_mode": "encut", "encut_values_ev": [500.0, 400.0]},
        {"scan_mode": "encut", "encut_values_ev": [float(100 + i * 20) for i in range(21)]},
        {"ismear": -5, "sigma": 0.05},
        {"calculation_type": "static", "nsw": 10},
        {"calculation_type": "static", "isif": 2},
        {"compute_profile_id": "cluster1"},
    ]
    for override in bad_variants:
        with pytest.raises(ValidationError):
            DerivedInputsSpec(**{**base, **override})

    # Missing/extra element in potcar_aliases fails in step 2; verify --resume reuses step 1 when restored.
    mismatch_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="alias-mismatch",
        source_calculation_path="gaas",
        potcar_aliases={"Ga": "Ga_d"},
    )
    mp = prepare_workflow(config, spec=mismatch_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="alias-mismatch", expected_spec_sha256=mp["spec_sha256"])
    failed = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="alias-mismatch")
    assert failed["ok"] is False
    assert failed["state"] == WorkflowState.failed.value
    assert failed["steps"][0]["status"] == "ok"
    assert failed["steps"][1]["status"] == "invalid"
    assert not (Path(paths["runs_path"]) / "alias-mismatch/recipe/derived_inputs").exists()

    # Step 2 transient failure (compute profile missing) followed by adding profile and --resume reuses step 1.
    resume_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="resume-derived",
        source_calculation_path="gaas",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
        compute_profile_id="cluster1",
        compute_resources=DerivedComputeResources(
            nodes=1, mpi_ranks=4, threads_per_rank=1, memory_mib_per_node=4096, walltime_min=30
        ),
    )
    rp = prepare_workflow(config, spec=resume_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="resume-derived", expected_spec_sha256=rp["spec_sha256"])
    r1 = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="resume-derived")
    assert r1["ok"] is False and r1["state"] == WorkflowState.failed.value

    _write_compute_profile(config, tmp_path)
    r2 = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="resume-derived", resume=True)
    assert r2["ok"] is True
    assert r2["state"] == WorkflowState.pending_review.value
    assert r2["steps"][0]["reused"] is True
    assert verify_workflow_task(config, WORKSPACE_ID, "resume-derived")["derived_cases_verified"] == 1


@pytest.mark.parametrize(
    "tamper",
    ["plant_potcar", "incar", "kpoints", "poscar", "run_sh", "forge_archived"],
)
def test_verify_catches_semantic_tampering_even_after_rehash(config: Config, tmp_path: Path, tamper: str) -> None:
    paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(inbox, "gaas")
    _write_compute_profile(config, tmp_path)

    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name=f"tamper-{tamper}",
        source_calculation_path="gaas",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
        compute_profile_id="cluster1",
        compute_resources=DerivedComputeResources(
            nodes=1, mpi_ranks=4, threads_per_rank=1, memory_mib_per_node=4096, walltime_min=30
        ),
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name, expected_spec_sha256=prep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name)
    task_dir = Path(paths["runs_path"]) / spec.task_name
    case_dir = task_dir / "recipe/derived_inputs/case_01_single"

    if tamper == "plant_potcar":
        (case_dir / "POTCAR").write_text("FORBIDDEN\n", encoding="utf-8")
    elif tamper == "incar":
        p = case_dir / "INCAR"
        p.write_text(p.read_text(encoding="utf-8").replace("ENCUT = 520.0", "ENCUT = 900.0"), encoding="utf-8")
        _rehash_case_and_manifests(task_dir, "case_01_single")
    elif tamper == "kpoints":
        p = case_dir / "KPOINTS"
        p.write_text(p.read_text(encoding="utf-8").replace("4 4 4", "8 8 8"), encoding="utf-8")
        _rehash_case_and_manifests(task_dir, "case_01_single")
    elif tamper == "poscar":
        p = case_dir / "POSCAR"
        p.write_text(p.read_text(encoding="utf-8").replace("0.2500000000000000", "0.3000000000000000", 1), encoding="utf-8")
        _rehash_case_and_manifests(task_dir, "case_01_single")
    elif tamper == "run_sh":
        p = case_dir / "run.sh"
        p.write_text(p.read_text(encoding="utf-8").replace("--ntasks=4", "--ntasks=16"), encoding="utf-8")
        _rehash_case_and_manifests(task_dir, "case_01_single")
    else:  # forge_archived without bound input_review record
        state_path = task_dir / "workflow_state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["state"] = "archived"
        state["pending_gates"] = []
        events_path = task_dir / "events.jsonl"
        events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        events[-1]["to_state"] = "archived"
        body = {k: v for k, v in events[-1].items() if k != "event_sha256"}
        ev_hash = hashlib.sha256(
            json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        events[-1]["event_sha256"] = ev_hash
        events_path.write_text(
            "\n".join(json.dumps(ev, ensure_ascii=True, sort_keys=True, separators=(",", ":")) for ev in events) + "\n",
            encoding="utf-8",
        )
        state["last_event_sha256"] = ev_hash
        state_path.write_bytes(canonical_json_bytes(state))

    with pytest.raises(WorkbenchError) as caught:
        verify_workflow_task(config, WORKSPACE_ID, spec.task_name)
    assert caught.value.code == ErrorCode.WORKFLOW_VERIFICATION_FAILED


def test_multipage_source_structure_pagination(config: Config, tmp_path: Path) -> None:
    paths, inbox = _init_layout(config, tmp_path)
    n_atoms = 300
    coords = [((i % 10) / 10.0, ((i // 10) % 10) / 10.0, (i // 100) / 3.0) for i in range(n_atoms)]
    _write_poscar(
        inbox,
        "supercell",
        species=("Cu", "O"),
        counts=(200, 100),
        lattice=((15.0, 0.0, 0.0), (0.0, 15.0, 0.0), (0.0, 0.0, 15.0)),
        coords=coords,
    )
    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="supercell-static",
        source_calculation_path="supercell",
        potcar_aliases={"Cu": "Cu_pv", "O": "O"},
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="supercell-static", expected_spec_sha256=prep["spec_sha256"])
    ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="supercell-static")
    assert ran["ok"] is True
    assert ran["state"] == WorkflowState.pending_review.value
    task_dir = Path(paths["runs_path"]) / "supercell-static"
    parsed = _parse_poscar_bytes((task_dir / "recipe/derived_inputs/case_01_single/POSCAR").read_bytes())
    assert parsed["atom_count"] == n_atoms
    assert parsed["species_counts"] == [200, 100]
    assert verify_workflow_task(config, WORKSPACE_ID, "supercell-static")["derived_cases_verified"] == 1
    assert read_workflow_events(config, WORKSPACE_ID, "supercell-static")[-1].to_state == WorkflowState.pending_review
    assert read_workflow_state(config, WORKSPACE_ID, "supercell-static").spec_sha256 == prep["spec_sha256"]
    assert (task_dir / Path(*SPEC_RELATIVE.split("/"))).is_file()


@pytest.mark.subprocess
def test_derived_inputs_cli_end_to_end_subprocess(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cfg_path = home / "config.toml"
    home.mkdir()
    config = Config.load(home=home, config_path=cfg_path)
    config.ensure_home()
    _paths, inbox = _init_layout(config, tmp_path)
    _write_poscar(inbox, "gaas")

    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(home)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "dft_workbench", "--home", str(home), "--config", str(cfg_path), "--json", *args],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    prep = _run_cli(
        "workflow",
        "prepare",
        WORKSPACE_ID,
        "--task",
        "cli-derived",
        "--recipe",
        "derived_inputs",
        "--source-path",
        "gaas",
        "--calc-type",
        "static",
        "--scan-mode",
        "encut",
        "--encut-values",
        "400,500",
        "--kmesh",
        "4x4x4",
        "--potcar-alias",
        "Ga=Ga_d",
        "--potcar-alias",
        "As=As",
    )
    assert prep.returncode == 0, prep.stderr
    prep_json = json.loads(prep.stdout)
    assert prep_json["state"] == "pending_approval"

    # Non-interactive approve without --spec-sha256 must fail with exit code 2.
    bad_approve = _run_cli("workflow", "approve", WORKSPACE_ID, "--task", "cli-derived")
    assert bad_approve.returncode == 2

    approved = _run_cli(
        "workflow",
        "approve",
        WORKSPACE_ID,
        "--task",
        "cli-derived",
        "--spec-sha256",
        prep_json["spec_sha256"],
        "--reason",
        "CLI derived test approval",
    )
    assert approved.returncode == 0, approved.stderr

    ran = _run_cli("workflow", "run", WORKSPACE_ID, "--task", "cli-derived")
    assert ran.returncode == 0, ran.stderr
    assert json.loads(ran.stdout)["state"] == "pending_review"
    assert json.loads(ran.stdout)["pending_gates"] == ["input_review"]

    verified_pre = _run_cli("workflow", "verify", WORKSPACE_ID, "--task", "cli-derived")
    assert verified_pre.returncode == 0, verified_pre.stderr
    assert json.loads(verified_pre.stdout)["derived_cases_verified"] == 2

    reviewed = _run_cli(
        "workflow",
        "review",
        WORKSPACE_ID,
        "--task",
        "cli-derived",
        "--gate",
        "input_review",
        "--decision",
        "approved",
        "--note",
        "CLI reviewed derived inputs",
    )
    assert reviewed.returncode == 0, reviewed.stderr
    assert json.loads(reviewed.stdout)["state"] == "archived"

    verified_post = _run_cli("workflow", "verify", WORKSPACE_ID, "--task", "cli-derived")
    assert verified_post.returncode == 0, verified_post.stderr
    post_json = json.loads(verified_post.stdout)
    assert post_json["verified"] is True
    assert post_json["derived_cases_verified"] == 2
