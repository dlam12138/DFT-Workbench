"""Tests for ADR 0035: derived_inputs v1.1 (freq, catalysis tags, source_run_id chaining)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from pymatgen.io.vasp.inputs import Incar
from test_compute_jobs import _complete_files, _make_environment
from test_derived_compute_batch import _LocalSSH, _setup_local_site

from dft_workbench.compute_admin.config import (
    ComputeConfig,
    ComputeProfile,
    load_compute_config_snapshot,
    save_compute_config,
)
from dft_workbench.compute_admin.ledger import utc_now
from dft_workbench.compute_admin.plans import load_plan
from dft_workbench.compute_admin.service import ComputeService
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.workflows import (
    DerivedInputsSpec,
    JudgmentGate,
    ReviewDecision,
    WorkflowState,
    approve_workflow,
    prepare_workflow,
    review_workflow,
    run_workflow,
    verify_workflow_task,
)
from dft_workbench.workflows.board import MANIFEST_RELATIVE, canonical_json_bytes, sha256_bytes
from dft_workbench.workflows.derived_inputs import (
    _parse_incar_bytes,
    _parse_poscar_bytes,
    _verify_case_semantics,
)
from dft_workbench.workspace_layout import init_user_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ID = "catws"


def _write_slab_poscar(
    root: Path,
    rel_dir: str,
    *,
    selective: bool = True,
    movable: list[tuple[bool, bool, bool]] | None = None,
    species: tuple[str, ...] = ("Fe", "O"),
    counts: tuple[int, ...] = (2, 2),
) -> Path:
    d = root / rel_dir
    d.mkdir(parents=True, exist_ok=True)
    total = sum(counts)
    lines = [
        "synthetic catalytic slab",
        "1.0",
        "  6.0000000000  0.0000000000  0.0000000000",
        "  0.0000000000  6.0000000000  0.0000000000",
        "  0.0000000000  0.0000000000  18.0000000000",
        "  " + "  ".join(species),
        "  " + "  ".join(str(c) for c in counts),
    ]
    if selective:
        lines.append("Selective dynamics")
    lines.append("Direct")
    for idx in range(total):
        fx = 0.1 * (idx % 5)
        fy = 0.2 * ((idx // 2) % 4)
        fz = 0.1 + 0.08 * idx
        row = f"  {fx:.10f}  {fy:.10f}  {fz:.10f}"
        if selective:
            flags = movable[idx] if movable is not None else (idx >= total // 2, idx >= total // 2, idx >= total // 2)
            row += "  " + " ".join("T" if f else "F" for f in flags)
        lines.append(row)
    p = d / "POSCAR"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _fake_relax_outcar(*, electronic_ok: bool = True, ionic_ok: bool = True, nions: int = 4) -> bytes:
    lines = [
        " vasp.6.4.3 19Mar24 complex",
        "   ENCUT  =  450.0 eV",
        f"   NIONS =      {nions}",
        "   NSW    =    100",
        "   IBRION =      2",
        "   EDIFF  = 0.1E-06",
        "--------------------------------------- Iteration      1(   1)  ---------------------------------------",
    ]
    if electronic_ok:
        lines.append("  aborting loop because EDIFF is reached")
    else:
        lines.append("  electronic convergence has NOT been achieved")
    lines.extend([
        "  FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)",
        "  ---------------------------------------------------",
        "  free  energy   TOTEN  =     -24.12345678 eV",
        "",
        "  energy  without entropy=    -24.12345678  energy(sigma->0) =    -24.12345678",
    ])
    if ionic_ok:
        lines.append(" reached required accuracy - stopping structural energy minimisation")
    lines.extend([
        " General timing and accounting informations for this job:",
        " Elapsed time (sec):        2.345",
    ])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _rehash_bundle(task_dir: Path, case_id: str, new_incar: bytes) -> None:
    case_dir = task_dir / "recipe" / "derived_inputs" / case_id
    (case_dir / "INCAR").write_bytes(new_incar)
    im_path = case_dir / "input_manifest.json"
    im = json.loads(im_path.read_text(encoding="utf-8"))
    for entry in im["files"]:
        if entry["name"] == "INCAR":
            entry["size_bytes"] = len(new_incar)
            entry["sha256"] = sha256_bytes(new_incar)
    im_bytes = canonical_json_bytes(im)
    im_path.write_bytes(im_bytes)
    im_sha = sha256_bytes(im_bytes)

    bundle_path = task_dir / "recipe" / "derived_inputs" / "bundle_manifest.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    for c in bundle["cases"]:
        if c["case_id"] == case_id:
            c["manifest_sha256"] = im_sha
            c["manifest_size_bytes"] = len(im_bytes)
    bundle_bytes = canonical_json_bytes(bundle)
    bundle_path.write_bytes(bundle_bytes)
    bundle_sha = sha256_bytes(bundle_bytes)

    manifest_path = task_dir / Path(*MANIFEST_RELATIVE.split("/"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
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

    state_path = task_dir / "workflow_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["manifest_sha256"] = manifest_sha
    state["derived_bundle_manifest"]["sha256"] = bundle_sha
    state["derived_bundle_manifest"]["size_bytes"] = len(bundle_bytes)
    events_path = task_dir / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    prev_hash = None
    for idx, ev in enumerate(events, start=1):
        ev["seq"] = idx
        ev["prev_event_sha256"] = prev_hash
        if ev.get("event_type") in {"workflow_paused_for_review", "gate_reviewed"}:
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


def test_freq_recipe_positive_advisories_and_fail_closed(config: Config, tmp_path: Path) -> None:
    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="Catalysis", inbox_root=tmp_path / "inboxes")
    inbox = Path(paths["inbox_path"])
    _write_slab_poscar(inbox, "slab")
    _write_slab_poscar(inbox, "frozen", movable=[(False, False, False)] * 4)
    _write_slab_poscar(inbox, "big_unfrozen", selective=False, species=("Fe", "O"), counts=(8, 6))

    # Positive freq run with zero spurious advisories
    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slab-freq-ok",
        source_calculation_path="slab",
        calculation_type="freq",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        encut_ev=450.0,
        kmesh=[3, 3, 1],
        ediff=1e-7,
        lreal="False",
    )
    assert spec.recipe_version == "1.1"
    prep = prepare_workflow(config, spec=spec)
    assert prep["recipe_version"] == "1.1"
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name, expected_spec_sha256=prep["spec_sha256"])
    ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name)
    assert ran["ok"] is True
    assert ran["pending_gates"] == [JudgmentGate.input_review.value]

    case_dir = Path(paths["runs_path"]) / spec.task_name / "recipe/derived_inputs/case_01_single"
    incar_text = (case_dir / "INCAR").read_text(encoding="utf-8")
    parsed = dict(Incar.from_str(incar_text))
    assert parsed["IBRION"] == 5
    assert parsed["NSW"] == 1
    assert parsed["NFREE"] == 2
    assert parsed["POTIM"] == pytest.approx(0.015)
    assert parsed["ISYM"] == 0
    assert parsed["EDIFF"] == pytest.approx(1e-7)
    assert parsed["LREAL"] is False

    verified = verify_workflow_task(config, WORKSPACE_ID, spec.task_name)
    assert verified["verified"] is True
    assert verified["derived_cases_verified"] == 1
    archived = review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name=spec.task_name,
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="Verified freq settings",
    )
    assert archived["state"] == WorkflowState.archived.value

    # Advisories: loose EDIFF, LREAL=Auto, and >12 unfrozen atoms
    adv_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slab-freq-adv",
        source_calculation_path="big_unfrozen",
        calculation_type="freq",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        encut_ev=450.0,
        kmesh=[1, 1, 1],
        ediff=1e-6,
        lreal="Auto",
        nfree=4,
        potim=0.02,
    )
    prep_adv = prepare_workflow(config, spec=adv_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=adv_spec.task_name, expected_spec_sha256=prep_adv["spec_sha256"])
    ran_adv = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=adv_spec.task_name)
    assert ran_adv["pending_gates"] == [JudgmentGate.input_review.value, JudgmentGate.diagnosis.value]
    adv_manifest = json.loads(
        (Path(paths["runs_path"]) / adv_spec.task_name / "recipe/derived_inputs/case_01_single/input_manifest.json").read_text(encoding="utf-8")
    )
    adv_text = "\n".join(adv_manifest["advisories"])
    assert "freq_loose_ediff_advisory" in adv_text
    assert "freq_lreal_auto_advisory" in adv_text
    assert "freq_unfrozen_slab_advisory" in adv_text

    # All-frozen Selective dynamics slab fails closed without writing derived_inputs
    frz_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slab-freq-frozen",
        source_calculation_path="frozen",
        calculation_type="freq",
        potcar_aliases={"Fe": "Fe", "O": "O"},
    )
    prep_frz = prepare_workflow(config, spec=frz_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=frz_spec.task_name, expected_spec_sha256=prep_frz["spec_sha256"])
    ran_frz = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=frz_spec.task_name)
    assert ran_frz["ok"] is False
    assert ran_frz["state"] == WorkflowState.failed.value
    assert not (Path(paths["runs_path"]) / frz_spec.task_name / "recipe/derived_inputs").exists()


def test_catalysis_v2_tags_validation_rle_and_tamper_detection(config: Config, tmp_path: Path) -> None:
    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="Catalysis", inbox_root=tmp_path / "inboxes")
    inbox = Path(paths["inbox_path"])
    _write_slab_poscar(inbox, "slab")

    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slab-cat-v2",
        source_calculation_path="slab",
        calculation_type="static",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        encut_ev=500.0,
        kmesh=[3, 3, 1],
        ispin=2,
        nupdown=2.0,
        magmom=[2.0, 2.0, 0.0, 0.0],
        ivdw=10,
        ldipol=True,
        idipol=3,
        dipol=[0.5, 0.5, 0.5],
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name, expected_spec_sha256=prep["spec_sha256"])
    ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name)
    assert ran["ok"] is True
    assert ran["pending_gates"] == [JudgmentGate.input_review.value]

    task_dir = Path(paths["runs_path"]) / spec.task_name
    case_dir = task_dir / "recipe/derived_inputs/case_01_single"
    incar_bytes = (case_dir / "INCAR").read_bytes()
    parsed_raw = _parse_incar_bytes(incar_bytes)
    assert parsed_raw["MAGMOM"] == "2*2.0 2*0.0"
    assert parsed_raw["NUPDOWN"] == "2"
    assert parsed_raw["IVDW"] == "10"
    assert parsed_raw["LDIPOL"] == ".TRUE."
    assert parsed_raw["IDIPOL"] == "3"
    assert parsed_raw["DIPOL"] == "0.5 0.5 0.5"

    pmg_incar = dict(Incar.from_str(incar_bytes.decode("utf-8")))
    assert pmg_incar["MAGMOM"] == [2.0, 2.0, 0.0, 0.0]
    assert pmg_incar["NUPDOWN"] == pytest.approx(2.0)
    assert pmg_incar["IVDW"] == 10
    assert pmg_incar["LDIPOL"] is True
    assert pmg_incar["IDIPOL"] == 3
    assert pmg_incar["DIPOL"] == [0.5, 0.5, 0.5]

    manifest = json.loads((case_dir / "input_manifest.json").read_text(encoding="utf-8"))
    assert not any("spin_polarized_no_magmom_advisory" in a for a in manifest["advisories"])
    assert verify_workflow_task(config, WORKSPACE_ID, spec.task_name)["verified"] is True

    # Tampering MAGMOM in INCAR fails verification even after re-hashing the whole bundle.
    _rehash_bundle(task_dir, "case_01_single", incar_bytes.replace(b"2*2.0 2*0.0", b"3*2.0 0.0"))
    with pytest.raises(WorkbenchError) as exc_tamper:
        verify_workflow_task(config, WORKSPACE_ID, spec.task_name)
    assert exc_tamper.value.code == ErrorCode.WORKFLOW_VERIFICATION_FAILED

    # Isolated dipole axis with non-Gamma mesh emits advisory.
    iso_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="iso-dipol-adv",
        source_calculation_path="slab",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        kmesh=[2, 2, 1],
        ldipol=True,
        idipol=4,
    )
    p_iso = prepare_workflow(config, spec=iso_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=iso_spec.task_name, expected_spec_sha256=p_iso["spec_sha256"])
    r_iso = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=iso_spec.task_name)
    assert JudgmentGate.diagnosis.value in r_iso["pending_gates"]
    iso_im = json.loads(
        (Path(paths["runs_path"]) / iso_spec.task_name / "recipe/derived_inputs/case_01_single/input_manifest.json").read_text(encoding="utf-8")
    )
    assert any("dipole_isolated_non_gamma_advisory" in a for a in iso_im["advisories"])

    # MAGMOM length mismatch vs structure atom_count fails closed without writing derived_inputs.
    bad_len = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="slab-magmom-mismatch",
        source_calculation_path="slab",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        ispin=2,
        magmom=[2.0, 2.0],
    )
    p_bad = prepare_workflow(config, spec=bad_len)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=bad_len.task_name, expected_spec_sha256=p_bad["spec_sha256"])
    r_bad = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=bad_len.task_name)
    assert r_bad["ok"] is False
    assert not (Path(paths["runs_path"]) / bad_len.task_name / "recipe/derived_inputs").exists()


@pytest.mark.parametrize(
    "overrides",
    [
        {"calculation_type": "freq", "scan_mode": "encut", "encut_values_ev": [400.0, 500.0]},
        {"calculation_type": "freq", "isif": 2},
        {"calculation_type": "freq", "ediffg": -0.02},
        {"calculation_type": "freq", "ibrion": 2},
        {"calculation_type": "freq", "nsw": 10},
        {"calculation_type": "static", "nfree": 2},
        {"calculation_type": "static", "potim": 0.015},
        {"calculation_type": "relax", "ibrion": 5},
        {"ldipol": True},
        {"idipol": 3},
        {"dipol": [0.5, 0.5, 0.5]},
        {"ldipol": False, "idipol": 3},
        {"ldipol": True, "idipol": 3, "dipol": [1.2, 0.5, 0.5]},
        {"ispin": 1, "magmom": [2.0, 0.0]},
        {"ispin": 1, "nupdown": 2.0},
        {"ispin": 2, "nupdown": 1.5},
        {"source_run_id": "a" * 32, "source_workspace_id": WORKSPACE_ID},
        {"source_run_id": "a" * 32, "source_calculation_path": "slab"},
        {"require_source_converged": False},
        {"recipe_version": "1.0", "calculation_type": "freq"},
        {"recipe_version": "1.0", "ivdw": 10},
        {"recipe_version": "1.0", "ldipol": True, "idipol": 3},
        {"recipe_version": "1.0", "ispin": 2, "magmom": [1.0, 1.0]},
        {"recipe_version": "1.0", "source_run_id": "a" * 32},
    ],
)
def test_derived_inputs_v11_cross_field_rejections(overrides: dict[str, Any]) -> None:
    base: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "task_name": "invalid-spec",
        "potcar_aliases": {"Fe": "Fe", "O": "O"},
    }
    base.update(overrides)
    with pytest.raises(ValidationError):
        DerivedInputsSpec(**base)


def test_legacy_v10_spec_still_validates_and_runs(config: Config, tmp_path: Path) -> None:
    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="Catalysis", inbox_root=tmp_path / "inboxes")
    _write_slab_poscar(Path(paths["inbox_path"]), "slab")
    spec = DerivedInputsSpec(
        recipe_version="1.0",
        workspace_id=WORKSPACE_ID,
        task_name="legacy-v10-static",
        source_calculation_path="slab",
        calculation_type="static",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        encut_ev=450.0,
        kmesh=[2, 2, 1],
    )
    prep = prepare_workflow(config, spec=spec)
    assert prep["recipe_version"] == "1.0"
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name, expected_spec_sha256=prep["spec_sha256"])
    ran = run_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name)
    assert ran["ok"] is True
    assert ran["recipe_version"] == "1.0"
    assert verify_workflow_task(config, WORKSPACE_ID, spec.task_name)["verified"] is True


def _run_stage1_relax(
    config: Config,
    env: dict[str, Any],
    paths: dict[str, str],
    service: ComputeService,
    *,
    task_name: str,
    electronic_ok: bool = True,
    ionic_ok: bool = True,
) -> str:
    inbox = Path(paths["inbox_path"])
    _write_slab_poscar(inbox, f"src_{task_name}")
    relax_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name=task_name,
        source_calculation_path=f"src_{task_name}",
        calculation_type="relax",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        encut_ev=450.0,
        kmesh=[3, 3, 1],
    )
    prep = prepare_workflow(config, spec=relax_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=task_name, expected_spec_sha256=prep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name=task_name)
    review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name=task_name,
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="Stage 1 relax inputs approved",
    )
    res_spec = {"nodes": 1, "mpi_ranks": 4, "threads_per_rank": 1, "memory_mib_per_node": 4096, "walltime_min": 30}
    batch = service.prepare_derived_plans(
        workspace_id=WORKSPACE_ID,
        task_name=task_name,
        profile_id="cluster",
        potcar_library_id="paw_pbe",
        resources=res_spec,
        result_set="basic",
    )
    rid = batch["run_ids"][0]
    preview = service.approval_preview(rid)
    service.approve(rid, expected_plan_sha256=preview["plan_sha256"], expected_script_sha256=preview["script_sha256"])
    service.submit(rid)
    service.ledger.update_status(rid, "completed", "COMPLETED", "0:0", utc_now())
    plan = load_plan(config.security.output_root, rid).plan
    files = _complete_files(plan.result_files)
    # Write a slightly relaxed CONTCAR distinct from POSCAR.
    relaxed_poscar = (inbox / f"src_{task_name}" / "POSCAR").read_text(encoding="utf-8").replace("0.3400000000", "0.3550000000")
    files["CONTCAR"] = relaxed_poscar.encode("utf-8")
    files["OUTCAR"] = _fake_relax_outcar(electronic_ok=electronic_ok, ionic_ok=ionic_ok, nions=4)
    fetch_root = env["runs_dir"] / rid
    for name, data in files.items():
        if name in {"INCAR", "POSCAR", "KPOINTS"}:
            continue
        (fetch_root / name).write_bytes(data)
    service.fetch(rid)
    return rid


@pytest.mark.subprocess
def test_multistage_chaining_from_fetched_relax_run_to_freq_and_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _setup_local_site(tmp_path, monkeypatch)
    # Add Fe and O POTCAR fixtures into the local site library.
    (env["lib_dir"] / "Fe").mkdir()
    (env["lib_dir"] / "Fe" / "POTCAR").write_bytes(
        b"   TITEL  = PAW_PBE Fe 06Sep2000\n"
        b"   VRHFIN =Fe: d7 s1\n"
        b"   ENMAX  =  267.882; ENMIN =  200.912 eV\n"
        b"   SECRET_FE_POTCAR_LINE\n"
    )
    (env["lib_dir"] / "O").mkdir()
    (env["lib_dir"] / "O" / "POTCAR").write_bytes(
        b"   TITEL  = PAW_PBE O 08Apr2002\n"
        b"   VRHFIN =O: s2p4\n"
        b"   ENMAX  =  400.000; ENMIN =  300.000 eV\n"
        b"   SECRET_O_POTCAR_LINE\n"
    )
    profile: ComputeProfile = env["profile"]
    config, _home, _output = _make_environment(tmp_path)
    config.set_enabled_plugins(["vasp", "convergence", "compute_jobs", "workflow_board"])
    save_compute_config(
        config.home,
        ComputeConfig(profiles={"cluster": profile}),
        expected_revision=load_compute_config_snapshot(config.home).revision,
    )
    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="Chained", inbox_root=tmp_path / "inboxes")
    service = ComputeService(config, adapter_factory=lambda p: _LocalSSH(p))

    relax_rid = _run_stage1_relax(config, env, paths, service, task_name="stage1-relax")
    inbox_before = sorted(p.relative_to(Path(paths["inbox_path"])).as_posix() for p in Path(paths["inbox_path"]).rglob("*"))

    # Stage 2: derive freq + catalysis v2 tags directly from relax_rid's CONTCAR (zero copy into inbox).
    freq_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="stage2-freq",
        source_run_id=relax_rid,
        source_structure="CONTCAR",
        calculation_type="freq",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        encut_ev=450.0,
        kmesh=[3, 3, 1],
        ediff=1e-7,
        ispin=2,
        magmom=[2.5, 2.5, 0.0, 0.0],
        ivdw=12,
        ldipol=True,
        idipol=3,
    )
    prep2 = prepare_workflow(config, spec=freq_spec)
    assert prep2["recipe_version"] == "1.1"
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-freq", expected_spec_sha256=prep2["spec_sha256"])
    ran2 = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-freq")
    assert ran2["ok"] is True
    assert ran2["pending_gates"] == [JudgmentGate.input_review.value]

    inbox_after = sorted(p.relative_to(Path(paths["inbox_path"])).as_posix() for p in Path(paths["inbox_path"]).rglob("*"))
    assert inbox_after == inbox_before

    case_dir = Path(paths["runs_path"]) / "stage2-freq" / "recipe/derived_inputs/case_01_single"
    poscar = _parse_poscar_bytes((case_dir / "POSCAR").read_bytes())
    assert poscar["selective_dynamics"] is True
    assert poscar["fractional"][3][2] == pytest.approx(0.355)

    im = json.loads((case_dir / "input_manifest.json").read_text(encoding="utf-8"))
    bundle = json.loads((case_dir.parent / "bundle_manifest.json").read_text(encoding="utf-8"))
    for block in (im["source_compute_run"], bundle["source_compute_run"]):
        assert block["run_id"] == relax_rid
        assert block["converged"] is True
        raw_block = json.dumps(block)
        for secret in ("login.example.test", "researcher", "SECRET_FE_POTCAR_LINE", str(tmp_path)):
            assert secret not in raw_block

    assert verify_workflow_task(config, WORKSPACE_ID, "stage2-freq")["verified"] is True

    # workflow_board projects recipe_version="1.1".
    board_status = Runtime(config).call(
        "workflow_board.status", {"workspace_id": WORKSPACE_ID, "task_name": "stage2-freq"}
    ).to_jsonable()
    assert board_status["status"] == "ok"
    assert board_status["data"]["recipe_version"] == "1.1"

    # Approve input_review and prepare Stage 2 schema-4.0 Slurm plan!
    review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="stage2-freq",
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="Stage 2 freq approved",
    )
    res_spec = {"nodes": 1, "mpi_ranks": 4, "threads_per_rank": 1, "memory_mib_per_node": 4096, "walltime_min": 60}
    stage2_batch = service.prepare_derived_plans(
        workspace_id=WORKSPACE_ID,
        task_name="stage2-freq",
        profile_id="cluster",
        potcar_library_id="paw_pbe",
        resources=res_spec,
        result_set="basic",
    )
    assert len(stage2_batch["run_ids"]) == 1
    assert stage2_batch["plans"][0]["schema_version"] == "4.0"

    # Unconverged upstream run blocks chaining when require_source_converged=True.
    bad_relax_rid = _run_stage1_relax(config, env, paths, service, task_name="stage1-unconv", ionic_ok=False)
    blocked_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="stage2-blocked",
        source_run_id=bad_relax_rid,
        source_structure="CONTCAR",
        calculation_type="freq",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        ediff=1e-7,
    )
    pb = prepare_workflow(config, spec=blocked_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-blocked", expected_spec_sha256=pb["spec_sha256"])
    rb = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-blocked")
    assert rb["ok"] is False
    assert rb["state"] == WorkflowState.failed.value
    assert not (Path(paths["runs_path"]) / "stage2-blocked" / "recipe/derived_inputs").exists()

    # Explicit opt-out emits upstream_run_not_converged_advisory and pauses on diagnosis.
    override_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="stage2-override",
        source_run_id=bad_relax_rid,
        source_structure="CONTCAR",
        calculation_type="freq",
        potcar_aliases={"Fe": "Fe", "O": "O"},
        ediff=1e-7,
        require_source_converged=False,
    )
    po = prepare_workflow(config, spec=override_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-override", expected_spec_sha256=po["spec_sha256"])
    ro = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-override")
    assert ro["ok"] is True
    assert ro["pending_gates"] == [JudgmentGate.input_review.value, JudgmentGate.diagnosis.value]
    override_im = json.loads(
        (Path(paths["runs_path"]) / "stage2-override" / "recipe/derived_inputs/case_01_single/input_manifest.json").read_text(encoding="utf-8")
    )
    assert any("upstream_run_not_converged_advisory" in a for a in override_im["advisories"])

    # Tampered upstream CONTCAR fails closed even after prepare.
    tamper_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="stage2-tampered",
        source_run_id=relax_rid,
        source_structure="CONTCAR",
        calculation_type="static",
        potcar_aliases={"Fe": "Fe", "O": "O"},
    )
    pt = prepare_workflow(config, spec=tamper_spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-tampered", expected_spec_sha256=pt["spec_sha256"])
    contcar_path = config.security.output_root / "compute_jobs" / "results" / relax_rid / "CONTCAR"
    saved_contcar = contcar_path.read_bytes()
    contcar_path.write_bytes(saved_contcar + b"# tampered\n")
    rt_bad = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="stage2-tampered")
    assert rt_bad["ok"] is False
    assert rt_bad["state"] == WorkflowState.failed.value
    contcar_path.write_bytes(saved_contcar)

    # Reject forbidden field inside source_compute_run metadata.
    bad_meta = dict(im)
    bad_meta["source_compute_run"] = {**im["source_compute_run"], "host": "leak.example.test"}
    raw_files = {name: (case_dir / name).read_bytes() for name in ("POSCAR", "INCAR", "KPOINTS")}
    with pytest.raises(ValueError, match="Forbidden field host"):
        _verify_case_semantics(bad_meta, raw_files)


@pytest.mark.subprocess
def test_derived_inputs_v11_cli_end_to_end_subprocess(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_local_site(tmp_path, monkeypatch)
    (env["lib_dir"] / "Fe").mkdir()
    (env["lib_dir"] / "Fe" / "POTCAR").write_bytes(
        b"   TITEL  = PAW_PBE Fe 06Sep2000\n   VRHFIN =Fe: d7 s1\n   ENMAX  =  267.882; ENMIN =  200.912 eV\n"
    )
    (env["lib_dir"] / "O").mkdir()
    (env["lib_dir"] / "O" / "POTCAR").write_bytes(
        b"   TITEL  = PAW_PBE O 08Apr2002\n   VRHFIN =O: s2p4\n   ENMAX  =  400.000; ENMIN =  300.000 eV\n"
    )
    profile: ComputeProfile = env["profile"]
    config, home, _output = _make_environment(tmp_path)
    config.set_enabled_plugins(["vasp", "convergence", "compute_jobs"])
    save_compute_config(
        config.home,
        ComputeConfig(profiles={"cluster": profile}),
        expected_revision=load_compute_config_snapshot(config.home).revision,
    )
    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="CLI v11", inbox_root=tmp_path / "inboxes")
    service = ComputeService(config, adapter_factory=lambda p: _LocalSSH(p))
    relax_rid = _run_stage1_relax(config, env, paths, service, task_name="cli-stage1-relax")

    def run_cli(*args: str) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, "-m", "dft_workbench", "--home", str(home), "--config", str(home / "config.toml"), "--json", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, f"CLI failed: {args}\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
        return json.loads(proc.stdout)

    prep = run_cli(
        "workflow", "prepare", WORKSPACE_ID,
        "--task", "cli-stage2-freq",
        "--recipe", "derived_inputs",
        "--source-run-id", relax_rid,
        "--calc-type", "freq",
        "--potcar-alias", "Fe=Fe",
        "--potcar-alias", "O=O",
        "--encut", "450",
        "--kmesh", "3x3x1",
        "--ediff", "1e-7",
        "--ivdw", "10",
        "--ispin", "2",
        "--magmom", "2*2.0,2*0.0",
        "--nupdown", "2",
        "--ldipol",
        "--idipol", "3",
        "--dipol", "0.5,0.5,0.5",
    )
    assert prep["recipe_version"] == "1.1"
    run_cli(
        "workflow", "approve", WORKSPACE_ID,
        "--task", "cli-stage2-freq",
        "--spec-sha256", prep["spec_sha256"],
    )
    ran = run_cli("workflow", "run", WORKSPACE_ID, "--task", "cli-stage2-freq")
    assert ran["ok"] is True
    assert ran["pending_gates"] == ["input_review"]
    verified = run_cli("workflow", "verify", WORKSPACE_ID, "--task", "cli-stage2-freq")
    assert verified["verified"] is True
    rev = run_cli(
        "workflow", "review", WORKSPACE_ID,
        "--task", "cli-stage2-freq",
        "--gate", "input_review",
        "--decision", "approved",
        "--note", "CLI v1.1 verified",
    )
    assert rev["state"] == "archived"

    im = json.loads(
        (Path(paths["runs_path"]) / "cli-stage2-freq/recipe/derived_inputs/case_01_single/input_manifest.json").read_text(encoding="utf-8")
    )
    assert im["source_structure"]["role"] == "CONTCAR"
    assert im["source_compute_run"]["run_id"] == relax_rid
