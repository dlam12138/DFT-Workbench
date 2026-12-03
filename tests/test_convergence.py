from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from dft_workbench import Workbench
from dft_workbench.core.models import ResultEnvelope, Status
from dft_workbench.plugins.convergence.plugin import analyze

ENERGY_QUANTITY = "free_energy_TOTEN_eV"
class StubContext:
    def __init__(self, envelope: ResultEnvelope) -> None:
        self.envelope = envelope
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, name: str, **params: Any) -> ResultEnvelope:
        self.calls.append((name, params))
        return self.envelope


def _fake_comparison(scan_type: str, axis_values: list[Any], energies_per_atom: list[float]) -> dict[str, Any]:
    purpose = {"encut": "encut_convergence", "kmesh": "kmesh_convergence", "lattice": "lattice_scan"}[scan_type]
    calculations: list[dict[str, Any]] = []
    scan_points: list[dict[str, Any]] = []
    for index, (axis, energy_per_atom) in enumerate(zip(axis_values, energies_per_atom, strict=True), start=1):
        relative = f"calc-{index}"
        incar_path = f"{relative}/INCAR"
        outcar_path = f"{relative}/OUTCAR"
        kpoints_path = f"{relative}/KPOINTS"
        calculation: dict[str, Any] = {
            "requested_index": index,
            "calculation_path": relative,
            "read_status": "read",
            "error_code": None,
            "atom_count": 2,
            "energies": {ENERGY_QUANTITY: energy_per_atom * 2},
            "energy_evidence": {
                ENERGY_QUANTITY: {
                    "value": energy_per_atom * 2,
                    "selected_source": "OUTCAR",
                    "role": "OUTCAR",
                    "source_file": outcar_path,
                    "sha256": f"{index:064x}",
                    "alignment": {"status": "single_source"},
                }
            },
            "convergence": {"electronic": "converged", "ionic": "not_applicable", "completed": "converged"},
            "version_evidence": {"status": "observed_supported", "reported_versions": ["6.5.0"]},
        }
        point: dict[str, Any] = {
            "requested_index": index,
            "calculation_path": relative,
            "energy_eV": energy_per_atom * 2,
            "energy_source": "OUTCAR",
        }
        if scan_type == "encut":
            calculation["parameter_evidence"] = {
                "ENCUT": {
                    "incar_request": {
                        "available": True,
                        "value": axis,
                        "role": "INCAR",
                        "source_file": incar_path,
                        "sha256": f"{index:064x}",
                    },
                    "xml_reported": {"available": False},
                    "comparison_value": {"available": True, "value": axis, "selected_source": "INCAR"},
                    "source_agreement": "single_source",
                }
            }
            point.update(
                encut_eV=axis,
                encut_available=True,
                encut_source="INCAR",
                encut_source_agreement="single_source",
                encut_source_conflict=False,
            )
        elif scan_type == "kmesh":
            point.update(
                kmesh=axis,
                kmesh_source="KPOINTS",
                axis_source={"role": "KPOINTS", "path": kpoints_path, "sha256": f"{index:064x}"},
            )
        else:
            length = axis ** (1 / 3)
            lattice = [[length, 0.0, 0.0], [0.0, length, 0.0], [0.0, 0.0, length]]
            calculation["structure_final"] = {"atom_count": 2, "source_file": "CONTCAR", "lattice": lattice}
            point.update(
                lattice_angstrom=lattice,
                axis_source={"role": "CONTCAR", "path": f"{relative}/CONTCAR", "sha256": f"{index:064x}"},
            )
        calculations.append(calculation)
        scan_points.append(point)
    count = len(axis_values)
    return {
        "purpose": purpose,
        "energy_quantity": ENERGY_QUANTITY,
        "comparability": "partially_comparable",
        "evidence_grade": "CONDITIONALLY_USABLE",
        "policy_version": "test-policy-1",
        "coverage": {
            "requested_count": count,
            "readable_count": count,
            "failed_count": 0,
            "all_inputs_read": True,
            "analysis_scope": "full_request",
        },
        "unknowns": [],
        "conflicts": [],
        "calculations": calculations,
        "scan_points": scan_points,
    }


def _run_stub(
    scan_type: str,
    axes: list[Any],
    energies: list[float],
    tolerance: float,
    *,
    data_changes: dict[str, Any] | None = None,
) -> tuple[ResultEnvelope, StubContext]:
    data = _fake_comparison(scan_type, axes, energies)
    if data_changes:
        data.update(data_changes)
    context = StubContext(ResultEnvelope(command="vasp.compare_calculations", status=Status.PARTIAL, data=data))
    params = {
        "workspace_id": "synthetic",
        "calculation_paths": [f"calc-{index}" for index in range(1, len(axes) + 1)],
        "scan_type": scan_type,
        "energy_tolerance_mev_per_atom": tolerance,
    }
    result = analyze(context, params)
    return result, context


def _write_calc(root: Path, name: str, *, encut: int, energy: float) -> Path:
    calculation = root / name
    calculation.mkdir()
    poscar = """Si
1.0
5.43 0 0
0 5.43 0
0 0 5.43
Si
2
Direct
0 0 0
0.25 0.25 0.25
"""
    (calculation / "POSCAR").write_text(poscar, encoding="utf-8")
    (calculation / "CONTCAR").write_text(poscar, encoding="utf-8")
    (calculation / "INCAR").write_text(
        f"ENCUT = {encut}\nGGA = PE\nMETAGGA = SCAN\nLHFCALC = .FALSE.\nLDAU = .FALSE.\n"
        "NELECT = 8\nISPIN = 1\nLSORBIT = .FALSE.\nLNONCOLLINEAR = .FALSE.\nSAXIS = 0 0 1\n"
        "NUPDOWN = 0\nISMEAR = 0\nSIGMA = 0.05\nICHARG = 2\nNELM = 60\nEDIFF = 1e-6\n"
        "PREC = Accurate\nLREAL = .FALSE.\nALGO = Normal\nADDGRID = .TRUE.\nLASPH = .TRUE.\nLMAXMIX = 4\n"
        "NSW = 0\nIBRION = -1\nISIF = 2\n",
        encoding="utf-8",
    )
    (calculation / "KPOINTS").write_text("Synthetic mesh\n0\nGamma\n2 2 2\n0 0 0\n", encoding="utf-8")
    (calculation / "OUTCAR").write_text(
        f" vasp.6.5.0\nNIONS = 2\nENCUT = {encut}\nISPIN = 1\nNSW = 0\nIBRION = -1\n"
        "aborting loop because EDIFF is reached\nreached required accuracy\n"
        "Iteration    1(   1)\nFREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        f"free  energy   TOTEN  = {energy:.8f} eV\n"
        f"energy  without entropy= {energy:.8f}  energy(sigma->0) = {energy:.8f}\n"
        "General timing and accounting informations for this job:\n",
        encoding="utf-8",
    )
    (calculation / "OSZICAR").write_text(f" 1 F= {energy:.8f} E0= {energy:.8f} d E = 0.0\n", encoding="utf-8")
    (calculation / "POTCAR").write_text(
        "TITEL = PAW_PBE Si 05Jan2001\nENMAX = 245.345; ENMIN = 180.0\n", encoding="utf-8"
    )
    return calculation


def _write_lattice_calc(root: Path, name: str, *, volume: float, energy_per_atom: float) -> Path:
    calculation = _write_calc(root, name, encut=400, energy=energy_per_atom * 2)
    length = volume ** (1 / 3)
    poscar = (
        "Si\n1.0\n"
        f"{length:.12f} 0 0\n0 {length:.12f} 0\n0 0 {length:.12f}\n"
        "Si\n2\nDirect\n0 0 0\n0.25 0.25 0.25\n"
    )
    for name in ("POSCAR", "CONTCAR"):
        (calculation / name).write_text(poscar, encoding="utf-8")
    return calculation


def _write_vasprun(calculation: Path, *, encut: int, energy: float) -> None:
    xml = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    for old_value in ("-10.1", "-10.0"):
        xml = xml.replace(old_value, f"{energy:.8f}")
    xml = xml.replace("<i name=\"ENCUT\" type=\"int\">400</i>", f"<i name=\"ENCUT\" type=\"int\">{encut}</i>")
    xml = xml.replace("<i name=\"IBRION\" type=\"int\">0</i>", "<i name=\"IBRION\" type=\"int\">-1</i>")
    xml = xml.replace("<i name=\"version\" type=\"string\">6.4.2</i>", "<i name=\"version\" type=\"string\">6.5.0</i>")
    (calculation / "vasprun.xml").write_text(xml, encoding="utf-8")


def _append_vasprun_step(calculation: Path, *, energy: float, final_free_energy: str | None) -> None:
    path = calculation / "vasprun.xml"
    xml = path.read_text(encoding="utf-8")
    marker = "<calculation>"
    start = xml.rfind(marker)
    end = xml.find("</calculation>", start) + len("</calculation>")
    step = xml[start:end]
    energy_record = f"<i name=\"e_fr_energy\">{energy:.8f}</i>"
    step = step.replace(energy_record, "" if final_free_energy is None else f"<i name=\"e_fr_energy\">{final_free_energy}</i>")
    path.write_text(xml.replace("</modeling>", f"{step}\n</modeling>"), encoding="utf-8")


def test_encut_sorts_axes_and_selects_earliest_qualifying_tail() -> None:
    result, context = _run_stub("encut", [520, 400, 450, 500, 600], [-10.01, -9.0, -9.5, -9.99, -10.0], 25)
    assert result.status == Status.PARTIAL
    assert len(context.calls) == 1
    assert context.calls[0][0] == "vasp.compare_calculations"
    assert context.calls[0][1]["purpose"] == "encut_convergence"
    assert [row["scan_value"] for row in result.data["scan_points"]] == [520, 400, 450, 500, 600]
    assert result.data["assessment"]["sorted_input_indices"] == [2, 3, 4, 1, 5]
    assert result.data["assessment"]["reference_input_index"] == 5
    assert result.data["assessment"]["candidate_input_index"] == 4
    assert result.data["assessment"]["outcome"] == "condition_met"
    assert result.data["assessment"]["energy_span_meV_per_atom"] == pytest.approx(20)
    assert result.data["scan_points"][0]["delta_meV_per_atom"] == pytest.approx(-10)
    assert result.data["scan_points"][0]["read_status"] == "read"
    assert result.data["scan_points"][0]["version_evidence"] == {
        "status": "observed_supported",
        "reported_versions": ["6.5.0"],
    }


def test_nonmonotonic_encut_tail_does_not_pass_on_reference_difference() -> None:
    result, _ = _run_stub("encut", [400, 500, 600, 700], [-10.0, -9.8, -10.01, -10.0], 20)
    assert result.data["assessment"]["outcome"] == "condition_not_met"
    assert result.data["assessment"]["candidate_input_index"] is None
    assert all(row["delta_meV_per_atom"] is not None for row in result.data["scan_points"])


def test_threshold_not_met_and_two_point_scan_only_reports_differences() -> None:
    full, _ = _run_stub("encut", [400, 500, 600], [-10.0, -9.5, -9.0], 1)
    assert full.data["assessment"]["outcome"] == "condition_not_met"
    assert full.data["assessment"]["candidate_input_index"] is None

    short, _ = _run_stub("encut", [400, 520], [-10.0, -10.002], 2)
    assert short.status == Status.PARTIAL
    assert short.data["assessment"]["outcome"] == "not_assessed"
    assert short.data["assessment"]["reason"] == "minimum_three_points_required"
    assert short.data["assessment"]["reference_input_index"] == 2
    assert [row["delta_meV_per_atom"] for row in short.data["scan_points"]] == pytest.approx([2, 0])


def test_missing_energy_source_identity_keeps_observations_but_blocks_deltas() -> None:
    data = _fake_comparison("encut", [400, 500, 600], [-10.0, -10.0, -10.0])
    data["calculations"][1]["energy_evidence"][ENERGY_QUANTITY]["sha256"] = None
    context = StubContext(ResultEnvelope(command="vasp.compare_calculations", status=Status.PARTIAL, data=data))
    result = analyze(
        context,
        {
            "workspace_id": "synthetic",
            "calculation_paths": ["calc-1", "calc-2", "calc-3"],
            "scan_type": "encut",
            "energy_tolerance_mev_per_atom": 0,
        },
    )
    assert result.data["scan_points"][1]["energy_eV"] == -20
    assert result.data["scan_points"][1]["energy_source"] is None
    assert result.data["scan_points"][1]["delta_meV_per_atom"] is None
    assert all(row["delta_meV_per_atom"] is None for row in result.data["scan_points"])
    assert result.data["assessment"]["candidate_input_index"] is None
    assert any(item["code"] == "selected_energy_evidence_missing" for item in result.data["unknowns"])


@pytest.mark.parametrize("mismatch", ["energy", "evidence", "source"])
def test_scan_point_energy_or_source_mismatch_blocks_decision(mismatch: str) -> None:
    data = _fake_comparison("encut", [400, 500, 600], [-10.0, -10.0, -10.0])
    if mismatch == "energy":
        data["scan_points"][1]["energy_eV"] += 0.01
        changes = {"scan_points": data["scan_points"]}
    elif mismatch == "evidence":
        data["calculations"][1]["energy_evidence"][ENERGY_QUANTITY]["value"] += 0.01
        changes = {"calculations": data["calculations"]}
    else:
        data["scan_points"][1]["energy_source"] = "OSZICAR"
        changes = {"scan_points": data["scan_points"]}
    result, _ = _run_stub(
        "encut",
        [400, 500, 600],
        [-10.0, -10.0, -10.0],
        0,
        data_changes=changes,
    )
    assert result.data["assessment"]["outcome"] == "not_comparable"
    assert result.data["assessment"]["candidate_input_index"] is None
    assert all(row["delta_meV_per_atom"] is None for row in result.data["scan_points"])
    expected_codes = {
        "energy": "energy_projection_mismatch",
        "evidence": "energy_evidence_value_mismatch",
        "source": "energy_source_projection_mismatch",
    }
    expected_code = expected_codes[mismatch]
    assert any(item["code"] == expected_code for item in result.data["conflicts"])


def test_missing_calculation_energy_is_not_filled_from_scan_point_projection() -> None:
    data = _fake_comparison("encut", [400, 500, 600], [-10.0, -10.0, -10.0])
    data["calculations"][1]["energies"].pop(ENERGY_QUANTITY)
    result, _ = _run_stub(
        "encut",
        [400, 500, 600],
        [-10.0, -10.0, -10.0],
        0,
        data_changes={"calculations": data["calculations"]},
    )
    assert result.data["scan_points"][1]["energy_eV"] is None
    assert result.data["assessment"]["candidate_input_index"] is None
    assert all(row["delta_meV_per_atom"] is None for row in result.data["scan_points"])
    assert any(item["code"] == "selected_energy_missing" for item in result.data["unknowns"])


def test_axis_source_without_identity_is_not_reconstructed_from_structure_basename() -> None:
    data = _fake_comparison("lattice", [100, 110, 120], [-10, -10, -10])
    data["scan_points"][1]["axis_source"] = {"role": "CONTCAR", "path": None, "sha256": None}
    result, _ = _run_stub(
        "lattice", [100, 110, 120], [-10, -10, -10], 0, data_changes={"scan_points": data["scan_points"]}
    )
    point = result.data["scan_points"][1]
    assert point["scan_value"] is not None
    assert point["scan_source"] == {"role": "CONTCAR", "path": None, "sha256": None}
    assert result.data["assessment"]["candidate_input_index"] is None


@pytest.mark.parametrize(
    ("energies", "tolerance", "expected"),
    [([-10.0, -10.001, -10.002], 2, "condition_met"), ([-10.0, -10.0, -10.0], 0, "condition_met")],
)
def test_decimal_threshold_inclusive_boundary_and_zero(
    energies: list[float], tolerance: float, expected: str
) -> None:
    result, _ = _run_stub("encut", [400, 500, 600], energies, tolerance)
    assert result.data["assessment"]["outcome"] == expected
    assert result.data["assessment"]["candidate_input_index"] == 1
    assert result.data["assessment"]["energy_span_meV_per_atom"] == pytest.approx(tolerance)


def test_duplicate_and_near_duplicate_encut_axes_do_not_produce_deltas() -> None:
    result, _ = _run_stub("encut", [400.0, 400.0 + 1e-10, 520.0], [-10.0, -10.0, -10.0], 1)
    assert result.data["assessment"]["reason"] == "duplicate_scan_axis"
    assert result.data["unknowns"][0]["code"] == "duplicate_scan_axis"
    assert all(row["delta_meV_per_atom"] is None for row in result.data["scan_points"])


def test_lattice_minimum_bracketed_unbracketed_and_not_unique() -> None:
    bracketed, _ = _run_stub("lattice", [130, 100, 115], [-9.95, -9.9, -10.0], 1)
    assert bracketed.data["assessment"]["outcome"] == "sampled_minimum_bracketed"
    assert bracketed.data["assessment"]["sorted_input_indices"] == [2, 3, 1]
    assert bracketed.data["assessment"]["candidate_input_index"] == 3

    unbracketed, _ = _run_stub("lattice", [100, 115, 130], [-10.0, -9.9, -9.95], 1)
    assert unbracketed.data["assessment"]["outcome"] == "sampled_minimum_unbracketed"

    tied, _ = _run_stub("lattice", [100, 115, 130], [-10.0, -9.999, -9.95], 1)
    assert tied.data["assessment"]["outcome"] == "sampled_minimum_not_unique"
    assert tied.data["assessment"]["candidate_input_index"] is None
    assert all(row["delta_meV_per_atom"] is not None for row in tied.data["scan_points"])


def test_kmesh_componentwise_chain_and_cross_refinement() -> None:
    valid, context = _run_stub("kmesh", [[4, 4, 4], [2, 2, 2], [4, 4, 2]], [-10.0, -9.98, -9.99], 20)
    assert context.calls[0][1]["purpose"] == "kmesh_convergence"
    assert valid.data["assessment"]["sorted_input_indices"] == [2, 3, 1]
    assert valid.data["assessment"]["candidate_input_index"] == 2
    assert valid.data["scan_points"][0]["scan_source"]["role"] == "KPOINTS"

    crossing, _ = _run_stub("kmesh", [[4, 2, 2], [2, 4, 2], [4, 4, 4]], [-10.0, -10.0, -10.0], 0)
    assert crossing.data["assessment"]["reason"] == "cross_refined_kmesh"
    assert all(row["delta_meV_per_atom"] is None for row in crossing.data["scan_points"])

    repeated, _ = _run_stub("kmesh", [[2, 2, 2], [2, 2, 2], [4, 4, 4]], [-10.0, -10.0, -10.0], 0)
    assert repeated.data["assessment"]["reason"] == "duplicate_kmesh"


@pytest.mark.parametrize("failure_kind", ["coverage", "conflict"])
def test_missing_input_or_comparison_conflict_blocks_all_cross_point_deltas(failure_kind: str) -> None:
    axes = [400, 500, 600]
    if failure_kind == "coverage":
        changes = {
            "coverage": {
                "requested_count": 3,
                "readable_count": 2,
                "failed_count": 1,
                "all_inputs_read": False,
                "analysis_scope": "readable_subset_only",
            },
            "unknowns": [{"code": "input_read_failure", "reason": "failed_inputs_cannot_license_the_requested_group", "input_indices": [3]}],
            "comparability": "unknown",
            "evidence_grade": "NOT_YET_TRUSTED",
        }
    else:
        changes = {
            "conflicts": [{"code": "parameter.ISPIN", "input_indices": [1, 2], "severity": "blocking"}],
            "comparability": "not_comparable",
            "evidence_grade": "INVALID_FOR_STATED_PURPOSE",
        }
    result, _ = _run_stub("encut", axes, [-10, -10, -10], 1, data_changes=changes)
    assert result.data["assessment"]["reference_input_index"] is None
    assert all(row["delta_meV_per_atom"] is None for row in result.data["scan_points"])
    assert bool(result.data["unknowns"]) is (failure_kind == "coverage")
    assert bool(result.data["conflicts"]) is (failure_kind == "conflict")


def test_failed_input_row_keeps_request_position_error_and_null_values() -> None:
    data = _fake_comparison("encut", [400, 500, 600], [-10, -10, -10])
    data["calculations"][2] = {
        "requested_index": 3,
        "calculation_path": "calc-3",
        "read_status": "failed",
        "error_code": "CALCULATION_INVALID",
        "atom_count": None,
        "energies": {ENERGY_QUANTITY: None},
        "energy_evidence": {},
        "version_evidence": {"status": "missing", "reported_versions": []},
        "convergence": None,
    }
    data["scan_points"][2] = {
        "requested_index": 3,
        "calculation_path": "calc-3",
        "encut_eV": None,
        "encut_available": False,
        "encut_source": None,
        "encut_source_agreement": "unavailable",
        "encut_source_conflict": False,
        "energy_eV": None,
        "energy_source": None,
    }
    data["coverage"] = {
        "requested_count": 3,
        "readable_count": 2,
        "failed_count": 1,
        "all_inputs_read": False,
        "analysis_scope": "readable_subset_only",
    }
    data["comparability"] = "unknown"
    data["evidence_grade"] = "NOT_YET_TRUSTED"
    data["unknowns"] = [{"code": "input_read_failure", "reason": "failed_inputs_cannot_license_the_requested_group", "input_indices": [3]}]
    result, _ = _run_stub(
        "encut", [400, 500, 600], [-10, -10, -10], 1, data_changes=data
    )
    failed = result.data["scan_points"][2]
    assert [row["requested_index"] for row in result.data["scan_points"]] == [1, 2, 3]
    assert failed["read_status"] == "failed"
    assert failed["error_code"] == "CALCULATION_INVALID"
    assert failed["version_evidence"] == {"status": "missing", "reported_versions": []}
    assert failed["scan_value"] is None
    assert failed["energy_eV"] is None
    assert failed["delta_meV_per_atom"] is None


def test_runtime_validates_arguments_and_loads_optional_plugin(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    workbench = Workbench(config)
    tools = {item["name"] for item in workbench.runtime.list_tools()}
    assert "convergence_analyze" in tools
    declaration = next(item for item in workbench.runtime.list_tools() if item["name"] == "convergence_analyze")
    assert declaration["inputSchema"]["required"] == [
        "workspace_id",
        "calculation_paths",
        "scan_type",
        "energy_tolerance_mev_per_atom",
    ]
    assert declaration["inputSchema"]["properties"]["fit_lattice"]["type"] == "boolean"
    assert declaration["inputSchema"]["properties"]["fit_lattice"]["default"] is False
    base = {
        "workspace_id": "synthetic",
        "calculation_paths": ["a", "b"],
        "scan_type": "encut",
        "energy_tolerance_mev_per_atom": 1.0,
    }
    for change in (
        {"energy_tolerance_mev_per_atom": math.inf},
        {"energy_tolerance_mev_per_atom": -1},
        {"energy_tolerance_mev_per_atom": 1_000_001},
        {"scan_type": "unsupported"},
        {"calculation_paths": ["a"]},
        {"fit_lattice": "true"},
    ):
        result = workbench.call("convergence.analyze", **(base | change))
        assert result.status == Status.INVALID
    invalid_fit = workbench.call("convergence.analyze", **(base | {"fit_lattice": True}))
    assert invalid_fit.status == Status.INVALID
    assert invalid_fit.errors[0].code == "ARGUMENT_INVALID"


def test_public_runtime_uses_one_vasp_compare_for_real_scan_files(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    _write_calc(root, "low", encut=400, energy=-20.0)
    _write_calc(root, "mid", encut=500, energy=-20.002)
    _write_calc(root, "high", encut=600, energy=-20.004)
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_tolerance_mev_per_atom=2,
    )
    assert result.status == Status.PARTIAL, (
        f"status={result.status}; unknowns={result.data.get('unknowns')}; "
        f"conflicts={result.data.get('conflicts')}; coverage={result.data.get('coverage')}; "
        f"assessment={result.data.get('assessment')}"
    )
    assert result.data["comparability"] == "partially_comparable"
    assert result.data["evidence_grade"] == "CONDITIONALLY_USABLE"
    assert result.data["assessment"]["outcome"] == "condition_met"
    assert result.data["assessment"]["energy_span_meV_per_atom"] == pytest.approx(2)
    assert [point["scan_value"] for point in result.data["scan_points"]] == [400, 500, 600]
    assert all(point["energy_source"]["path"] and point["energy_source"]["sha256"] for point in result.data["scan_points"])
    assert "lattice_fit" not in result.data


@pytest.mark.parametrize("perturb_endpoint", [False, True])
def test_public_runtime_lattice_fit_is_local_and_checks_residual(
    config, tmp_path: Path, perturb_endpoint: bool
) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    volumes = [104.0, 96.0, 100.0, 98.0, 102.0]
    for index, volume in enumerate(volumes):
        energy = -10.0 + 0.002 * (volume - 100.6) ** 2
        if perturb_endpoint and volume == 96.0:
            energy += 0.001
        _write_lattice_calc(root, f"cell-{index}", volume=volume, energy_per_atom=energy)

    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")
    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=[f"cell-{index}" for index in range(len(volumes))],
        scan_type="lattice",
        energy_tolerance_mev_per_atom=0.01,
        fit_lattice=True,
    )
    assert result.status == Status.PARTIAL, (
        f"status={result.status}; unknowns={result.data.get('unknowns')}; "
        f"conflicts={result.data.get('conflicts')}; assessment={result.data.get('assessment')}"
    )
    assert result.data["assessment"]["outcome"] == "sampled_minimum_bracketed"
    fit = result.data["lattice_fit"]
    assert fit["sample_input_indices"] == [2, 4, 3, 5, 1]
    assert fit["sampled_minimum_input_index"] == 3
    assert fit["residual_tolerance_mev_per_atom"] == 0.01
    if perturb_endpoint:
        assert fit["status"] == "not_assessed"
        assert fit["reason"] == "fit_residual_exceeds_tolerance"
        assert fit["fit_volume_A3_per_cell"] is None
    else:
        assert fit["status"] == "accepted"
        assert fit["fit_volume_A3_per_cell"] == pytest.approx(100.6, abs=1e-5)
        assert fit["max_abs_residual_mev_per_atom"] <= 0.01
        assert fit["relative_linear_scale_to_sampled_minimum"] == pytest.approx((100.6 / 100.0) ** (1 / 3))


@pytest.mark.parametrize(
    ("energies", "tolerance", "status", "residual"),
    [
        ([-100 + (volume - 216) ** 2 / 1024 for volume in (64, 125, 216, 343, 512)], 0, "accepted", 0),
        ([2.3104e44, 8.281e43, 0.001, 1.6129e44, 8.7616e44], 0.563, "not_assessed", 0.567229885),
    ],
)
def test_lattice_fit_compares_residual_before_rounding(energies, tolerance, status, residual) -> None:
    data = _fake_comparison("lattice", [64, 125, 216, 343, 512], energies)
    for length, point in enumerate(data["scan_points"], start=4):
        point["lattice_angstrom"] = [[length, 0, 0], [0, length, 0], [0, 0, length]]
    context = StubContext(ResultEnvelope(command="vasp.compare_calculations", status=Status.PARTIAL, data=data))
    result = analyze(
        context,
        {
            "workspace_id": "synthetic",
            "calculation_paths": [f"calc-{index}" for index in range(1, 6)],
            "scan_type": "lattice",
            "energy_tolerance_mev_per_atom": tolerance,
            "fit_lattice": True,
        },
    )
    fit = result.data["lattice_fit"]
    assert fit["status"] == status
    assert fit["max_abs_residual_mev_per_atom"] == pytest.approx(residual, abs=1e-9)
    if status == "accepted":
        assert fit["max_abs_residual_mev_per_atom"] == 0
        assert fit["fit_volume_A3_per_cell"] == 216
    else:
        assert fit["reason"] == "fit_residual_exceeds_tolerance"


@pytest.mark.parametrize(
    ("energy_quantity", "damaged_record"),
    [
        ("free_energy_TOTEN_eV", "free energy TOTEN = ******** eV"),
        ("free_energy_TOTEN_eV", "free energy TOTEN = NaN eV"),
        ("energy_without_entropy_eV", "energy without entropy = NaN"),
        ("energy_sigma_to_zero_eV", "energy(sigma->0) = ********"),
    ],
)
def test_public_runtime_rejects_damaged_final_energy_record(
    config, tmp_path: Path, energy_quantity: str, damaged_record: str
) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        _write_vasprun(calculation, encut=encut, energy=energy)
        with (calculation / "OUTCAR").open("a", encoding="utf-8") as stream:
            stream.write(f"{damaged_record}\n")
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity=energy_quantity,
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation",
        workspace_id="synthetic",
        calculation_path="low",
    )
    evidence = inspection.data["energy_evidence"][energy_quantity]

    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["delta_meV_per_atom"] is None for point in result.data["scan_points"])
    assert any(item["code"] == "energy_alignment_unresolved" for item in result.data["unknowns"])
    assert inspection.data["energies"][energy_quantity] == pytest.approx(-20)
    assert evidence["alignment"]["status"] == "unresolved"
    assert evidence["alignment"]["reason"] == "source_final_record_invalid"
    assert next(item for item in evidence["source_availability"] if item["role"] == "OUTCAR")["status"] == (
        "invalid_final_record"
    )
    old_outcar_observation = next(item for item in evidence["observations"] if item["role"] == "OUTCAR")
    assert old_outcar_observation["value_eV"] == pytest.approx(-20)
    assert old_outcar_observation["is_final_record"] is False
    oszicar_status = next(item for item in evidence["source_availability"] if item["role"] == "OSZICAR")["status"]
    assert oszicar_status == ("parsed_no_value" if energy_quantity == "energy_without_entropy_eV" else "available")
    assert next(item for item in evidence["source_availability"] if item["role"] == "vasprun.xml")["status"] == (
        "available"
    )
    assert {item["role"] for item in evidence["observations"] if item["is_final_record"] is True} == {
        "OSZICAR",
        "vasprun.xml",
    } - ({"OSZICAR"} if energy_quantity == "energy_without_entropy_eV" else set())


@pytest.mark.parametrize(
    "energy_quantity",
    ["free_energy_TOTEN_eV", "energy_without_entropy_eV", "energy_sigma_to_zero_eV"],
)
def test_public_runtime_allows_valid_single_source_energy(config, tmp_path: Path, energy_quantity: str) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        (calculation / "OUTCAR").write_text(
            f" vasp.6.5.0\nNIONS = 2\nENCUT = {encut}\nISPIN = 1\nNSW = 0\nIBRION = -1\n"
            "aborting loop because EDIFF is reached\nreached required accuracy\n"
            "Iteration    1(   1)\nFREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
            f"free  energy   TOTEN  = {energy:.8f} eV\n"
            f"energy  without entropy= {energy:.8f} eV\nenergy(sigma->0) = {energy:.8f} eV\n"
            "General timing and accounting informations for this job.\n",
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text("", encoding="utf-8")
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity=energy_quantity,
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call("vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low")

    assert result.data["assessment"]["outcome"] == "condition_met"
    assert all(point["energy_source"]["role"] == "OUTCAR" for point in result.data["scan_points"])
    assert all(point["energy_alignment"] == "single_source" for point in result.data["scan_points"])
    assert inspection.data["energy_evidence"][energy_quantity]["alignment"][
        "selected_record_matches_final"
    ] is True


@pytest.mark.parametrize(
    ("energy_quantity", "expected_source", "remove_marker"),
    [
        ("free_energy_TOTEN_eV", "OSZICAR", "free  energy   TOTEN"),
        ("energy_sigma_to_zero_eV", "OSZICAR", "energy  without entropy"),
    ],
)
def test_public_runtime_allows_same_definition_oszicar_fallback(
    config, tmp_path: Path, energy_quantity: str, expected_source: str, remove_marker: str
) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(line for line in outcar.read_text(encoding="utf-8").splitlines() if remove_marker not in line)
            + "\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity=energy_quantity,
        energy_tolerance_mev_per_atom=2,
    )

    assert result.data["assessment"]["outcome"] == "condition_met"
    assert all(point["energy_source"]["role"] == expected_source for point in result.data["scan_points"])
    assert all(point["energy_alignment"] == "single_source" for point in result.data["scan_points"])


def test_public_runtime_allows_xml_energy_fallback_when_other_records_are_absent(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(
                line for line in outcar.read_text(encoding="utf-8").splitlines()
                if "free  energy   TOTEN" not in line and "energy  without entropy" not in line
            )
            + "\n",
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text("", encoding="utf-8")
        _write_vasprun(calculation, encut=encut, energy=energy)
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call("vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low")

    assert result.data["assessment"]["outcome"] == "condition_met", (
        f"status={result.status}; unknowns={result.data['unknowns']}; "
        f"conflicts={result.data['conflicts']}; assessment={result.data['assessment']}"
    )
    assert all(point["energy_source"]["role"] == "vasprun.xml" for point in result.data["scan_points"])
    assert all(point["energy_alignment"] == "single_source" for point in result.data["scan_points"])
    assert inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]["alignment"][
        "selected_record_matches_final"
    ] is True


def test_public_runtime_does_not_promote_prior_oszicar_step_after_damaged_final(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(line for line in outcar.read_text(encoding="utf-8").splitlines() if "free  energy   TOTEN" not in line)
            + "\n",
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text(
            f" 1 F= {energy:.8f} E0= {energy:.8f} d E = 0.0\n"
            " 2 F= ******** E0= ******** d E = 0.0\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low"
    )
    evidence = inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]

    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])
    assert evidence["selected_source"] == "OSZICAR"
    assert evidence["alignment"]["status"] == "unresolved"
    assert evidence["alignment"]["reason"] == "source_final_record_invalid"
    assert next(item for item in evidence["source_availability"] if item["role"] == "OSZICAR")["status"] == (
        "invalid_final_record"
    )


@pytest.mark.parametrize(
    ("energy_quantity", "missing_key"),
    [
        ("free_energy_TOTEN_eV", "toten"),
        ("energy_without_entropy_eV", "without_entropy"),
        ("energy_sigma_to_zero_eV", "sigma_to_zero"),
    ],
)
@pytest.mark.parametrize(
    ("first_marked", "final_marker"),
    [
        (True, "Iteration    2(   1)"),
        (True, "---------------- Iteration    2(   1)  ----------------"),
        (True, "FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)"),
        (False, ""),
        (True, ""),
    ],
    ids=["iteration", "dashed_iteration", "free_energy_block", "unmarked_energy_group", "marked_then_unmarked"],
)
def test_public_runtime_does_not_reuse_prior_outcar_energy_when_final_section_omits_definition(
    config, tmp_path: Path, energy_quantity: str, missing_key: str, first_marked: bool, final_marker: str
) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    labels = {
        "toten": lambda energy: f"free  energy   TOTEN  = {energy:.8f} eV",
        "without_entropy": lambda energy: f"energy  without entropy= {energy:.8f} eV",
        "sigma_to_zero": lambda energy: f"energy(sigma->0) = {energy:.8f} eV",
    }
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        (calculation / "INCAR").write_text(
            (calculation / "INCAR").read_text(encoding="utf-8").replace("NSW = 0", "NSW = 2"),
            encoding="utf-8",
        )
        (calculation / "OSZICAR").unlink()
        first_section = "\n".join(label(energy) for label in labels.values())
        final_section = "\n".join(
            labels[key](energy + 0.5) for key in labels if key != missing_key
        )
        first_marker = "Iteration    1(   1)\n" if first_marked else ""
        (calculation / "OUTCAR").write_text(
            f" vasp.6.5.0\nNIONS = 2\nENCUT = {encut}\nISPIN = 1\nNSW = 2\nIBRION = -1\n"
            "aborting loop because EDIFF is reached\nreached required accuracy\n"
            f"{first_marker}{first_section}\n{final_marker}\n{final_section}\n"
            "General timing and accounting informations for this job.\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity=energy_quantity,
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call("vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low")
    evidence = inspection.data["energy_evidence"][energy_quantity]

    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])
    assert inspection.data["energies"][energy_quantity] == pytest.approx(-20)
    assert evidence["alignment"]["selected_record_matches_final"] is False
    assert evidence["alignment"]["status"] == "unresolved"
    assert evidence["alignment"]["reason"] == "selected_source_final_record_mismatch"


def test_public_runtime_does_not_align_prior_outcar_energy_against_other_source_final_record(
    config, tmp_path: Path
) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        (calculation / "INCAR").write_text(
            (calculation / "INCAR").read_text(encoding="utf-8").replace("NSW = 0", "NSW = 2"),
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text(
            f" 1 F= {energy + 0.1:.8f} E0= {energy + 0.1:.8f} d E = 0.0\n",
            encoding="utf-8",
        )
        (calculation / "OUTCAR").write_text(
            f" vasp.6.5.0\nNIONS = 2\nENCUT = {encut}\nISPIN = 1\nNSW = 2\nIBRION = -1\n"
            "aborting loop because EDIFF is reached\nreached required accuracy\n"
            "Iteration    1(   1)\nFREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
            f"free  energy   TOTEN  = {energy:.8f} eV\n"
            f"energy  without entropy= {energy:.8f} eV\nenergy(sigma->0) = {energy:.8f} eV\n"
            "---------------- Iteration    2(   1)  ----------------\n"
            f"energy  without entropy= {energy + 0.5:.8f} eV\n"
            f"energy(sigma->0) = {energy + 0.5:.8f} eV\n"
            "reached required accuracy\nGeneral timing and accounting informations for this job.\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call("vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low")
    evidence = inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]
    outcar_observation = next(item for item in evidence["observations"] if item["role"] == "OUTCAR")

    assert evidence["value"] == pytest.approx(-20)
    assert outcar_observation["is_final_record"] is False
    assert evidence["alignment"]["selected_record_matches_final"] is False
    assert evidence["alignment"]["status"] != "contradictory"
    assert not any(item["relation"] == "contradictory" for item in evidence["alignment"]["comparisons"])
    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])


def test_public_runtime_binds_oszicar_selection_to_final_record_ordinal(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(line for line in outcar.read_text(encoding="utf-8").splitlines() if "free  energy   TOTEN" not in line)
            + "\n",
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text(
            f" 1 F= {energy:.8f} E0= {energy:.8f} d E = 0.0\n"
            f" 2 F= {energy + 0.5:.8f} E0= {energy + 0.5:.8f}\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low"
    )
    evidence = inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]

    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])
    assert evidence["value"] == pytest.approx(-20)
    assert evidence["alignment"]["status"] == "unresolved"
    assert evidence["alignment"]["reason"] == "selected_source_final_record_mismatch"
    final_observation = next(item for item in evidence["observations"] if item["is_final_record"] is True)
    assert final_observation["role"] == "OSZICAR"
    assert final_observation["record_ordinal"] == 2
    assert final_observation["value_eV"] == pytest.approx(-19.5)


@pytest.mark.filterwarnings("ignore:Calculation does not have a total energy.*:UserWarning")
def test_public_runtime_does_not_promote_prior_xml_step_after_missing_final(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(
                line for line in outcar.read_text(encoding="utf-8").splitlines()
                if "free  energy   TOTEN" not in line
            )
            + "\n",
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text("", encoding="utf-8")
        _write_vasprun(calculation, encut=encut, energy=energy)
        _append_vasprun_step(calculation, energy=energy, final_free_energy=None)
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low"
    )
    evidence = inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]

    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["delta_meV_per_atom"] is None for point in result.data["scan_points"])
    assert inspection.data["energies"]["free_energy_TOTEN_eV"] is None
    assert evidence["alignment"]["status"] == "unresolved"
    assert evidence["alignment"]["reason"] == "source_final_record_invalid"
    assert evidence["alignment"]["selected_record_matches_final"] is None
    assert next(item for item in evidence["source_availability"] if item["role"] == "vasprun.xml")["status"] == (
        "invalid_final_record"
    )
    earlier_xml_observation = next(item for item in evidence["observations"] if item["role"] == "vasprun.xml")
    assert earlier_xml_observation["value_eV"] == pytest.approx(-20)
    assert earlier_xml_observation["is_final_record"] is False


def test_oszicar_without_entropy_absence_is_not_a_damaged_record(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        (calculation / "OSZICAR").write_text(
            f" 1 F= {energy:.8f} E0= {energy:.8f} d E = 0.0\n"
            " 2 F= ******** E0= ******** d E = 0.0\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="energy_without_entropy_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low"
    )
    evidence = inspection.data["energy_evidence"]["energy_without_entropy_eV"]

    assert result.data["assessment"]["outcome"] == "condition_met"
    assert evidence["alignment"]["status"] == "single_source"
    assert next(item for item in evidence["source_availability"] if item["role"] == "OSZICAR")["status"] == (
        "parsed_no_value"
    )


def test_public_runtime_preserves_source_conflict_over_damaged_final_record(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        _write_vasprun(calculation, encut=encut, energy=energy + 0.1)
        with (calculation / "OUTCAR").open("a", encoding="utf-8") as stream:
            stream.write("free energy TOTEN = ******** eV\n")
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low"
    )
    evidence = inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]

    assert evidence["alignment"]["status"] == "contradictory"
    assert evidence["alignment"]["reason"] == "aligned_sources_disagree"
    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])


def test_public_runtime_withholds_selected_value_when_conflicting_final_sources_disagree_with_it(
    config, tmp_path: Path
) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(line for line in outcar.read_text(encoding="utf-8").splitlines() if "free  energy   TOTEN" not in line)
            + "\n",
            encoding="utf-8",
        )
        (calculation / "OSZICAR").write_text(
            f" 1 F= {energy:.8f} E0= {energy:.8f} d E = 0.0\n"
            f" 2 F= {energy + 0.5:.8f} E0= {energy + 0.5:.8f}\n",
            encoding="utf-8",
        )
        _write_vasprun(calculation, encut=encut, energy=energy)
        _append_vasprun_step(calculation, energy=energy, final_free_energy=f"{energy + 0.85:.8f}")
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="free_energy_TOTEN_eV",
        energy_tolerance_mev_per_atom=2,
    )
    inspection = workbench.call(
        "vasp.inspect_calculation", workspace_id="synthetic", calculation_path="low"
    )
    evidence = inspection.data["energy_evidence"]["free_energy_TOTEN_eV"]
    final_values = {
        item["role"]: item["value_eV"]
        for item in evidence["observations"]
        if item["is_final_record"] is True
    }

    assert evidence["selected_source"] == "OSZICAR"
    assert evidence["value"] == pytest.approx(-20)
    assert evidence["alignment"]["status"] == "contradictory"
    assert evidence["alignment"]["reason"] == "aligned_sources_disagree"
    assert evidence["alignment"]["selected_record_matches_final"] is False
    assert final_values == {"OSZICAR": pytest.approx(-19.5), "vasprun.xml": pytest.approx(-19.15)}
    assert result.data["assessment"]["outcome"] != "condition_met"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])


def test_public_runtime_does_not_fallback_between_energy_definitions(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        outcar = calculation / "OUTCAR"
        outcar.write_text(
            "\n".join(
                line for line in outcar.read_text(encoding="utf-8").splitlines()
                if "energy  without entropy" not in line
            )
            + "\n",
            encoding="utf-8",
        )
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_quantity="energy_without_entropy_eV",
        energy_tolerance_mev_per_atom=2,
    )

    assert result.data["assessment"]["outcome"] == "not_assessed"
    assert all(point["energy_eV"] is None and point["delta_meV_per_atom"] is None for point in result.data["scan_points"])


def test_public_runtime_omits_raw_outcar_warning_text(config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "convergence"])
    root = tmp_path / "workspace"
    root.mkdir()
    for name, encut, energy in (("low", 400, -20.0), ("mid", 500, -20.002), ("high", 600, -20.004)):
        calculation = _write_calc(root, name, encut=encut, energy=energy)
        with (calculation / "OUTCAR").open("a", encoding="utf-8") as stream:
            stream.write("WARNING SYNTHETIC_RAW_WARNING_CANARY /private/source/details\n")
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", path=root, workspace_id="synthetic")

    result = workbench.call(
        "convergence.analyze",
        workspace_id="synthetic",
        calculation_paths=["low", "mid", "high"],
        scan_type="encut",
        energy_tolerance_mev_per_atom=2,
    )

    serialized = str(result.model_dump(mode="json"))
    assert "SYNTHETIC_RAW_WARNING_CANARY" not in serialized
    assert "/private/source/details" not in serialized
    assert any("upstream comparison warnings" in warning.lower() and "omitted" in warning.lower() for warning in result.warnings)
