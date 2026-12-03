from __future__ import annotations

import hashlib
import itertools
import json
import math
from pathlib import Path
from typing import Any

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.plugins.vasp import services as vasp_services
from dft_workbench.plugins.vasp.comparison_policy import evaluate_comparison
from dft_workbench.plugins.vasp.parser.outcar import parse_outcar

PARAMETERS: dict[str, Any] = {
    "ENCUT": 400,
    "GGA": "PE",
    "METAGGA": "SCAN",
    "LHFCALC": False,
    "LDAU": False,
    "NELECT": 8.0,
    "ISPIN": 1,
    "LSORBIT": False,
    "LNONCOLLINEAR": False,
    "SAXIS": [0.0, 0.0, 1.0],
    "NUPDOWN": 0.0,
    "ISMEAR": 0,
    "SIGMA": 0.05,
    "ICHARG": 2,
    "NELM": 60,
    "EDIFF": 1e-6,
    "PREC": "Accurate",
    "LREAL": False,
    "ALGO": "Normal",
    "ADDGRID": True,
    "LASPH": True,
    "LMAXMIX": 4,
    "NSW": 0,
    "IBRION": -1,
    "ISIF": 2,
}
KPOINTS = {
    "style": "Gamma",
    "unshifted_gamma_verified": True,
    "num_kpts": 0,
    "kpts": [[2, 2, 2]],
    "kpts_shift": [0.0, 0.0, 0.0],
    "kpts_weights": None,
    "coord_type": None,
}
POTCAR_METADATA = {"status": "ok", "titel": ["PAW_PBE Si 05Jan2001"], "enmax": [245.345], "max_enmax": 245.345}


def record(index: int, *, version: str = "6.5.0", **changes: Any) -> dict[str, Any]:
    parameters = dict(PARAMETERS)
    parameters.update(changes.pop("parameters", {}))
    structure = {
        "formula": "Si2",
        "atom_count": 2,
        "species": ["Si", "Si"],
        "lattice": [[5.43, 0, 0], [0, 5.43, 0], [0, 0, 5.43]],
        "fractional_coordinates": [[0, 0, 0], [0.25, 0.25, 0.25]],
    }
    if "structure" in changes:
        structure.update(changes.pop("structure"))
    item = {
        "requested_index": index,
        "parameters": parameters,
        "version_evidence": {
            "status": "observed_supported",
            "reported_versions": [version],
            "observations": [
                {
                    "version": version,
                    "source_file": f"calc-{index}/OUTCAR",
                    "role": "OUTCAR",
                    "sha256": "6" * 64,
                }
            ],
        },
        "structure_final": structure,
        "kpoints": dict(KPOINTS),
        "potcar_metadata": dict(POTCAR_METADATA),
        "energies": {
            "free_energy_TOTEN_eV": -10.0 - index,
            "energy_without_entropy_eV": -10.0 - index,
            "energy_sigma_to_zero_eV": -10.0 - index,
        },
        "convergence": {"electronic": "converged", "ionic": "not_applicable", "completed": "converged"},
    }
    item.update(changes)
    return item


def policy(records: list[dict[str, Any]], purpose: str, **kwargs: Any) -> dict[str, Any]:
    return evaluate_comparison(
        records,
        purpose=purpose,
        energy_quantity=kwargs.pop("energy_quantity", "free_energy_TOTEN_eV"),
        scan_protocol=kwargs.pop("scan_protocol", "uniform_fixed_fractional"),
        **kwargs,
    )


def write_calc(
    root: Path,
    name: str,
    *,
    encut: int = 400,
    scale: float = 1.0,
    energy: float = -10.0,
    mesh: tuple[int, int, int] = (2, 2, 2),
    kpoint_style: str = "Gamma",
    kpoint_shift: str | None = "0 0 0",
) -> Path:
    calc = root / name
    calc.mkdir(parents=True)
    poscar = f"""Si
1.0
{5.43 * scale} 0 0
0 {5.43 * scale} 0
0 0 {5.43 * scale}
Si
2
Direct
0 0 0
0.25 0.25 0.25
"""
    incar = f"""ENCUT = {encut}
GGA = PE
METAGGA = SCAN
LHFCALC = .FALSE.
LDAU = .FALSE.
NELECT = 8
ISPIN = 1
LSORBIT = .FALSE.
LNONCOLLINEAR = .FALSE.
SAXIS = 0 0 1
NUPDOWN = 0
ISMEAR = 0
SIGMA = 0.05
ICHARG = 2
NELM = 60
EDIFF = 1e-6
PREC = Accurate
LREAL = .FALSE.
ALGO = Normal
ADDGRID = .TRUE.
LASPH = .TRUE.
LMAXMIX = 4
NSW = 0
IBRION = -1
ISIF = 2
"""
    outcar = f""" vasp.6.5.0
 NIONS = 2
 aborting loop because EDIFF is reached
 Elapsed time (sec): 1.0
 Iteration    1(   1)
 FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)
 free  energy   TOTEN  =      {energy:.8f} eV
 energy  without entropy=    {energy:.8f}  energy(sigma->0) =    {energy:.8f}
 General timing and accounting informations for this job:
"""
    (calc / "POSCAR").write_text(poscar, encoding="utf-8")
    (calc / "CONTCAR").write_text(poscar, encoding="utf-8")
    (calc / "INCAR").write_text(incar, encoding="utf-8")
    kpoints_text = f"Synthetic mesh\n0\n{kpoint_style}\n{mesh[0]} {mesh[1]} {mesh[2]}\n"
    if kpoint_shift is not None:
        kpoints_text += f"{kpoint_shift}\n"
    (calc / "KPOINTS").write_text(kpoints_text, encoding="utf-8")
    (calc / "OUTCAR").write_text(outcar, encoding="utf-8")
    (calc / "OSZICAR").write_text(f" 1 F= {energy:.8f} E0= {energy:.8f} d E = 0.0\n", encoding="utf-8")
    (calc / "POTCAR").write_text(
        "TITEL = PAW_PBE Si 05Jan2001\nENMAX = 245.345; ENMIN = 180.0\n",
        encoding="utf-8",
    )
    return calc


def write_commented_automatic_kpoints(
    calc: Path,
    *,
    style: str,
    mesh: tuple[int, int, int],
    shift: str,
) -> None:
    text = (
        "Original title ! kept verbatim\n"
        "0 ! number of points\n"
        f"{style} ! grid style\n"
        f"{mesh[0]} {mesh[1]} {mesh[2]} ! subdivisions\n"
        f"{shift} ! shift\n"
    )
    (calc / "KPOINTS").write_text(text, encoding="utf-8")


def workbench(config: Config, root: Path) -> Workbench:
    WorkspaceRegistry(config).add(name="synthetic-comparisons", path=root, workspace_id="project")
    return Workbench(config=config)


def test_internal_policy_allows_only_encut_variation_with_weak_potential_grade() -> None:
    result = policy(
        [record(1, parameters={"ENCUT": 400}), record(2, parameters={"ENCUT": 520})],
        "encut_convergence",
    )
    assert result["comparability"] == "partially_comparable"
    assert result["evidence_grade"] == "CONDITIONALLY_USABLE"
    assert "ENCUT" in result["allowed_variations"]
    assert not result["conflicts"]


def test_internal_policy_accepts_uniform_fixed_fractional_lattice_scan() -> None:
    second = record(
        2,
        structure={"lattice": [[5.70, 0, 0], [0, 5.70, 0], [0, 0, 5.70]]},
    )
    result = policy([record(1), second], "lattice_scan")
    assert result["comparability"] == "partially_comparable"
    assert result["evidence_grade"] == "CONDITIONALLY_USABLE"
    assert "lattice_uniform_scale" in result["allowed_variations"]


@pytest.mark.parametrize(
    ("replacement", "reason"),
    [
        ({"style": "Monkhorst"}, "unshifted_regular_gamma_mesh_required"),
        ({"kpts_shift": [0, 0.5, 0]}, "unshifted_regular_gamma_mesh_required"),
        ({"kpts": [[6, True, 6]]}, "unshifted_regular_gamma_mesh_required"),
        ({"kpts": [[6, 6, 0]]}, "unshifted_regular_gamma_mesh_required"),
        ({"kpts": [[6, 6, 6], [1, 1, 1]]}, "unshifted_regular_gamma_mesh_required"),
        ({}, "two_distinct_kmeshes_required"),
    ],
)
def test_kmesh_scan_unreviewed_or_indistinct_meshes_stay_unknown(
    replacement: dict[str, Any], reason: str,
) -> None:
    report = policy([record(1), record(2, kpoints=KPOINTS | replacement)], "kmesh_convergence")
    assert report["comparability"] == "unknown"
    assert reason in {item["reason"] for item in report["unknowns"]}


@pytest.mark.parametrize(
    ("changes", "blocker"),
    [
        ({"parameters": {"ENCUT": 520}}, "parameter.ENCUT"),
        ({"parameters": {"NSW": 30, "IBRION": 2}}, "ionic_protocol.not_static"),
        ({"parameters": {"ICHARG": 11}}, "scf_semantics.non_scf"),
        ({"structure": {"fractional_coordinates": [[0, 0, 0], [0.3, 0.3, 0.3]]}}, "geometry.fixed_for_kmesh"),
    ],
)
def test_kmesh_scan_preserves_other_comparison_blockers(changes: dict[str, Any], blocker: str) -> None:
    report = policy(
        [record(1), record(2, kpoints=KPOINTS | {"kpts": [[6, 6, 6]]}, **changes)],
        "kmesh_convergence",
    )
    assert report["comparability"] == "not_comparable"
    assert blocker in {item["code"] for item in report["conflicts"]}


def test_runtime_kmesh_scan_reads_declared_mesh_and_holds_other_settings(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "calcs"
    write_calc(root, "coarse", mesh=(2, 3, 4))
    write_calc(root, "fine", mesh=(4, 5, 6), energy=-10.01)
    api = workbench(config, root)
    report = api.call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["fine", "coarse"],
        purpose="kmesh_convergence",
    )
    assert report.status.value == "partial"
    assert report.data["comparability"] == "partially_comparable"
    assert report.data["evidence_grade"] == "CONDITIONALLY_USABLE"
    assert report.data["allowed_variations"] == ["kmesh_dimensions"]
    assert [
        {key: row[key] for key in ("requested_index", "kmesh", "kmesh_source", "energy_eV", "energy_source")}
        for row in report.data["scan_points"]
    ] == [
        {"requested_index": 1, "kmesh": [4, 5, 6], "kmesh_source": "KPOINTS", "energy_eV": -10.01, "energy_source": "OUTCAR"},
        {"requested_index": 2, "kmesh": [2, 3, 4], "kmesh_source": "KPOINTS", "energy_eV": -10.0, "energy_source": "OUTCAR"},
    ]
    for name, point in zip(("fine", "coarse"), report.data["scan_points"], strict=True):
        relative = f"{name}/KPOINTS"
        assert point["axis_source"] == {
            "role": "KPOINTS",
            "path": relative,
            "sha256": hashlib.sha256((root / relative).read_bytes()).hexdigest(),
        }
    legacy = api.call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["fine", "coarse"],
        purpose="encut_convergence",
    )
    assert legacy.data["comparability"] == "not_comparable"
    assert any(item["code"] == "kpoints.signature" for item in legacy.data["conflicts"])


@pytest.mark.parametrize("purpose", ["encut_convergence", "lattice_scan"])
@pytest.mark.parametrize("style", ["Gamma", "Monkhorst-Pack"])
def test_runtime_comparison_detects_annotated_nonzero_automatic_shift(
    config: Config, tmp_path: Path, purpose: str, style: str,
) -> None:
    root = tmp_path / "calcs"
    if purpose == "encut_convergence":
        write_calc(root, "base", encut=400, kpoint_style=style, kpoint_shift="0 0 0")
        write_calc(root, "changed", encut=520, kpoint_style=style, kpoint_shift="0.5 0 0 ! shift")
    else:
        write_calc(root, "base", scale=1.0, kpoint_style=style, kpoint_shift="0 0 0")
        write_calc(root, "changed", scale=1.05, kpoint_style=style, kpoint_shift="0.5 0 0 ! shift")

    report = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["base", "changed"],
        purpose=purpose,
    )

    assert report.data["comparability"] == "not_comparable"
    assert any(item["code"] == "kpoints.signature" for item in report.data["conflicts"])


@pytest.mark.parametrize("purpose", ["encut_convergence", "lattice_scan"])
@pytest.mark.parametrize("style", ["Gamma", "Monkhorst-Pack"])
def test_runtime_comparison_allows_same_verified_nonzero_automatic_shift(
    config: Config, tmp_path: Path, purpose: str, style: str,
) -> None:
    root = tmp_path / "calcs"
    if purpose == "encut_convergence":
        write_calc(root, "base", encut=400, kpoint_style=style, kpoint_shift="0.5 0 0 ! shift")
        write_calc(root, "changed", encut=520, kpoint_style=style, kpoint_shift="0.5 0 0 ! shift")
    else:
        write_calc(root, "base", scale=1.0, kpoint_style=style, kpoint_shift="0.5 0 0 ! shift")
        write_calc(root, "changed", scale=1.05, kpoint_style=style, kpoint_shift="0.5 0 0 ! shift")

    report = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["base", "changed"],
        purpose=purpose,
    )

    assert report.data["comparability"] == "partially_comparable"
    assert not any(item["code"] == "kpoints.signature" for item in report.data["conflicts"])


@pytest.mark.parametrize("shift", ["-0 0 -0", None])
def test_runtime_kmesh_accepts_verified_zero_gamma_shift_forms(
    config: Config, tmp_path: Path, shift: str | None,
) -> None:
    root = tmp_path / "calcs"
    write_calc(root, "coarse", mesh=(2, 2, 2), kpoint_shift=shift)
    write_calc(root, "fine", mesh=(4, 4, 4), kpoint_shift=shift)

    report = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["coarse", "fine"],
        purpose="kmesh_convergence",
    )

    assert report.data["comparability"] == "partially_comparable"
    assert report.data["scan_points"][0]["kmesh"] == [2, 2, 2]
    assert report.data["scan_points"][1]["kmesh"] == [4, 4, 4]


def test_runtime_kmesh_accepts_commented_g_shorthand_and_hashes_original_kpoints(
    config: Config, tmp_path: Path,
) -> None:
    root = tmp_path / "calcs"
    coarse = write_calc(root, "coarse", mesh=(2, 2, 2))
    fine = write_calc(root, "fine", mesh=(4, 4, 4))
    write_commented_automatic_kpoints(coarse, style="g", mesh=(2, 2, 2), shift="-0 0 -0")
    write_commented_automatic_kpoints(fine, style="G", mesh=(4, 4, 4), shift="0 0 0")

    report = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["coarse", "fine"],
        purpose="kmesh_convergence",
    )

    assert report.data["comparability"] == "partially_comparable"
    assert [point["kmesh"] for point in report.data["scan_points"]] == [[2, 2, 2], [4, 4, 4]]
    for name, point in zip(("coarse", "fine"), report.data["scan_points"], strict=True):
        raw = (root / name / "KPOINTS").read_bytes()
        assert point["axis_source"]["sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("style", ["g", "M"])
@pytest.mark.parametrize(
    ("base_shift", "changed_shift", "expected"),
    [
        ("0 0 0", "0.5 0 0", "not_comparable"),
        ("0.5 0 0", "0.5 0 0", "partially_comparable"),
    ],
)
def test_runtime_comparison_handles_commented_g_m_shorthand_offsets(
    config: Config,
    tmp_path: Path,
    style: str,
    base_shift: str,
    changed_shift: str,
    expected: str,
) -> None:
    root = tmp_path / "calcs"
    base = write_calc(root, "base", encut=400)
    changed = write_calc(root, "changed", encut=520)
    write_commented_automatic_kpoints(base, style=style, mesh=(2, 2, 2), shift=base_shift)
    write_commented_automatic_kpoints(changed, style=style, mesh=(2, 2, 2), shift=changed_shift)

    report = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["base", "changed"],
        purpose="encut_convergence",
    )

    assert report.data["comparability"] == expected
    assert any(item["code"] == "kpoints.signature" for item in report.data["conflicts"]) is (expected == "not_comparable")


@pytest.mark.parametrize(
    "count,shift",
    [
        ("1", "0 0 0"),
        ("0", "0.5 0 0 ! shift"),
        ("0", "bad shift"),
        ("0", "1e-999 0 0"),
        ("0", "NaN 0 0"),
        ("0", "Infinity 0 0"),
    ],
)
def test_runtime_kmesh_scan_rejects_ambiguous_gamma_input(
    config: Config, tmp_path: Path, count: str, shift: str,
) -> None:
    root = tmp_path / "calcs"
    write_calc(root, "coarse")
    fine = write_calc(root, "fine", mesh=(4, 4, 4))
    (fine / "KPOINTS").write_text(f"Mesh\n{count}\nGamma\n4 4 4\n{shift}\n", encoding="utf-8")
    report = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["coarse", "fine"],
        purpose="kmesh_convergence",
    )
    assert report.data["comparability"] == "unknown"
    assert report.data["scan_points"][1]["kmesh"] is None
    assert any(item["code"] == "kpoints.regular_gamma_mesh" for item in report.data["unknowns"])


def test_internal_strong_policy_evidence_allows_different_ranking_geometry_only() -> None:
    second = record(
        2,
        structure={"fractional_coordinates": [[0.1, 0, 0], [0.25, 0.25, 0.25]]},
    )
    result = policy(
        [record(1), second],
        "energy_ranking",
        execution_bound_potential_identities=["synthetic-execution-1", "synthetic-execution-1"],
    )
    assert result["comparability"] == "comparable"
    assert result["evidence_grade"] == "TRUSTED_FOR_STATED_PURPOSE"
    assert "candidate_geometry" in result["allowed_variations"]


def test_public_ranking_remains_unknown_without_execution_bound_potential_identity() -> None:
    result = policy([record(1), record(2)], "energy_ranking")
    assert result["comparability"] == "unknown"
    assert result["evidence_grade"] == "NOT_YET_TRUSTED"
    assert any(item["code"] == "potential.execution_identity" for item in result["unknowns"])


@pytest.mark.parametrize("values", list(itertools.permutations([None, "PE", "PS"])))
def test_first_unknown_never_hides_later_known_conflict(values: tuple[str | None, ...]) -> None:
    items = [record(index + 1, parameters={"GGA": value}) for index, value in enumerate(values)]
    result = policy(items, "settings_audit")
    assert result["comparability"] == "not_comparable"
    assert any(item["code"] == "parameter.GGA" for item in result["conflicts"])


def test_tolerance_chain_checks_every_known_pair() -> None:
    items = [
        record(1, parameters={"NELECT": 8.0}),
        record(2, parameters={"NELECT": 8.000000006}),
        record(3, parameters={"NELECT": 8.000000012}),
    ]
    result = policy(items, "settings_audit")
    assert any(item["code"] == "parameter.NELECT" and item["input_indices"] == [1, 3] for item in result["conflicts"])


def test_known_conflict_outranks_unknown_and_source_disagreement_is_retained() -> None:
    items = [
        record(1, parameters={"GGA": "PE", "NELECT": None}),
        record(2, parameters={"GGA": "PS", "NELECT": 8.0}),
    ]
    items[0]["parameter_evidence"] = {"GGA": {"source_agreement": "conflict"}}
    result = policy(items, "settings_audit")
    assert result["comparability"] == "not_comparable"
    assert any(item["code"] == "parameter.GGA" for item in result["conflicts"])
    assert any(item["code"] == "source_disagreement.GGA" for item in result["conflicts"])


@pytest.mark.parametrize(
    ("left_changes", "right_changes", "expected_code"),
    [
        pytest.param({"parameters": {"GGA": "PE"}}, {"parameters": {"GGA": "PS"}}, "parameter.GGA", id="gga"),
        pytest.param({"parameters": {"LHFCALC": False}}, {"parameters": {"LHFCALC": True}}, "parameter.LHFCALC", id="hybrid-switch"),
        pytest.param(
            {"parameters": {"LHFCALC": True, "AEXX": 0.25, "HFSCREEN": 0.2}},
            {"parameters": {"LHFCALC": True, "AEXX": 0.30, "HFSCREEN": 0.2}},
            "parameter.AEXX",
            id="hybrid-fraction",
        ),
        pytest.param(
            {"parameters": {"LDAU": True, "LDAUTYPE": 2, "LDAUL": [-1, 2], "LDAUU": [0.0, 4.0], "LDAUJ": [0.0, 0.0]}},
            {"parameters": {"LDAU": True, "LDAUTYPE": 2, "LDAUL": [-1, 2], "LDAUU": [0.0, 5.0], "LDAUJ": [0.0, 0.0]}},
            "parameter.LDAUU",
            id="u-value",
        ),
        pytest.param({"parameters": {"NELECT": 8.0}}, {"parameters": {"NELECT": 9.0}}, "parameter.NELECT", id="charge"),
        pytest.param({"parameters": {"ISPIN": 1}}, {"parameters": {"ISPIN": 2}}, "parameter.ISPIN", id="spin-treatment"),
        pytest.param({"parameters": {"ICHARG": 1}}, {"parameters": {"ICHARG": 2}}, "parameter.ICHARG", id="scf-mode"),
        pytest.param({"parameters": {"LSORBIT": False}}, {"parameters": {"LSORBIT": True}}, "parameter.LSORBIT", id="soc-switch"),
        pytest.param(
            {"parameters": {"LSORBIT": True, "LNONCOLLINEAR": True, "SAXIS": [0.0, 0.0, 1.0]}},
            {"parameters": {"LSORBIT": True, "LNONCOLLINEAR": True, "SAXIS": [1.0, 0.0, 0.0]}},
            "parameter.SAXIS",
            id="soc-axis",
        ),
        pytest.param(
            {"potcar_metadata": {"status": "ok", "titel": ["PAW_PBE Si 05Jan2001"], "enmax": [245.345]}},
            {"potcar_metadata": {"status": "ok", "titel": ["PAW_PBE Si 06Jan2001"], "enmax": [245.345]}},
            "potential.titel",
            id="potential-label",
        ),
        pytest.param(
            {"potcar_metadata": {"status": "ok", "titel": ["PAW_PBE Si 05Jan2001"], "enmax": [245.345]}},
            {"potcar_metadata": {"status": "ok", "titel": ["PAW_PBE Si 05Jan2001"], "enmax": [246.0]}},
            "potential.enmax",
            id="potential-enmax",
        ),
    ],
)
def test_model_charge_spin_soc_and_potential_conflicts_are_blockers(
    left_changes: dict[str, Any], right_changes: dict[str, Any], expected_code: str
) -> None:
    left = record(1, **left_changes)
    right = record(2, **right_changes)
    if expected_code == "parameter.LDAUU":
        for item in (left, right):
            item["structure_final"]["species"] = ["Si", "O"]
            item["potcar_metadata"] = {
                "status": "ok",
                "titel": ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"],
                "enmax": [245.0, 400.0],
            }
    result = policy([left, right], "settings_audit")
    assert result["comparability"] == "not_comparable"
    assert result["evidence_grade"] == "INVALID_FOR_STATED_PURPOSE"
    assert any(item["code"] == expected_code for item in result["conflicts"])


@pytest.mark.parametrize(
    "values",
    [
        pytest.param((None, None), id="both-sources-unknown"),
        pytest.param((None, "PE"), id="one-side-unknown"),
    ],
)
def test_parameter_unknowns_never_become_agreement(values: tuple[str | None, str | None]) -> None:
    items = [record(index + 1, parameters={"GGA": value}) for index, value in enumerate(values)]
    result = policy(items, "settings_audit")
    assert result["comparability"] == "unknown"
    assert any(item["code"] == "parameter.GGA" for item in result["unknowns"])
    assert not any(item["code"] == "parameter.GGA" for item in result["conflicts"])


def test_any_electronic_not_converged_blocks_every_scientific_purpose() -> None:
    items = [record(1), record(2)]
    items[0]["convergence"]["electronic"] = "not_converged"
    for purpose in ("encut_convergence", "lattice_scan", "energy_ranking"):
        result = policy(items, purpose)
        assert result["comparability"] == "not_comparable"
        assert result["evidence_grade"] == "INVALID_FOR_STATED_PURPOSE"


def test_missing_selected_energy_does_not_fall_back_to_another_definition() -> None:
    items = [record(1), record(2)]
    for item in items:
        item["energies"]["energy_without_entropy_eV"] = None
    result = policy(items, "settings_audit", energy_quantity="energy_without_entropy_eV")
    assert result["comparability"] == "unknown"
    assert any(item["code"] == "energy.energy_without_entropy_eV" for item in result["unknowns"])


def test_equal_volume_shear_and_fractional_coordinate_change_are_not_lattice_scans() -> None:
    sheared = record(2, structure={"lattice": [[5.43, 0, 0], [1.0, 5.43, 0], [0, 0, 5.43]]})
    result = policy([record(1), sheared], "lattice_scan")
    assert result["comparability"] == "not_comparable"
    assert any(item["code"] == "geometry.uniform_fixed_fractional" for item in result["conflicts"])

    moved = record(2, structure={"fractional_coordinates": [[0.02, 0, 0], [0.25, 0.25, 0.25]]})
    moved_result = policy([record(1), moved], "lattice_scan")
    assert moved_result["comparability"] == "not_comparable"

    nonuniform = record(2, structure={"lattice": [[5.70, 0, 0], [0, 5.43, 0], [0, 0, 5.43]]})
    nonuniform_result = policy([record(1), nonuniform], "lattice_scan")
    assert nonuniform_result["comparability"] == "not_comparable"


def test_fixed_charge_and_unreviewed_active_settings_are_not_certified() -> None:
    fixed_charge = policy([record(1), record(2, parameters={"ICHARG": 11})], "energy_ranking")
    assert fixed_charge["comparability"] == "not_comparable"
    unsupported = policy([record(1, parameters={"IVDW": 12}), record(2, parameters={"IVDW": 12})], "encut_convergence")
    assert unsupported["comparability"] == "unknown"
    assert any(item["code"] == "unsupported_parameter.IVDW" for item in unsupported["unknowns"])


def test_runtime_scan_records_sources_and_finite_points(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a", encut=400, energy=-10.0)
    write_calc(root, "calc-b", encut=520, energy=-10.1)
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    assert result.status.value == "partial"
    assert result.data["comparability"] == "partially_comparable"
    assert result.data["evidence_grade"] == "CONDITIONALLY_USABLE"
    assert result.data["allowed_variations"] == ["ENCUT"]
    assert [point["encut_eV"] for point in result.data["scan_points"]] == [400.0, 520.0]
    evidence = result.data["calculations"][0]["parameter_evidence"]["ENCUT"]
    assert evidence["incar_request"]["evidence_kind"] == "input_request"
    assert evidence["incar_request"]["role"] == "INCAR"
    assert evidence["incar_request"]["sha256"]
    energy = result.data["calculations"][0]["energy_evidence"]["free_energy_TOTEN_eV"]
    assert energy["selected_source"] == "OUTCAR"
    assert energy["unit"] == "eV"


def test_nonempty_incar_does_not_hide_xml_fields_and_source_conflict(config: Config, tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a")
    incar_path = root / "calc-a" / "INCAR"
    incar_lines = incar_path.read_text(encoding="utf-8").splitlines()
    incar_path.write_text(
        "\n".join(line for line in incar_lines if not line.strip().startswith("NELECT")) + "\n",
        encoding="utf-8",
    )
    xml = root / "calc-a" / "vasprun.xml"
    xml.write_text("<modeling/>", encoding="utf-8")

    monkeypatch.setattr(
        vasp_services,
        "parse_vasprun",
        lambda _path: {"status": "ok", "parameters": {"GGA": "PS", "NELECT": 9.0}, "ionic_steps": [], "structures": []},
    )
    inspected = workbench(config, root).call(
        "vasp.inspect_calculation",
        workspace_id="project",
        calculation_path="calc-a",
    ).data
    assert inspected["parameters_source"] == "INCAR"
    assert "NELECT" not in inspected["parameters"]
    assert inspected["parameter_evidence"]["NELECT"]["xml_reported"]["value"] == 9.0
    assert inspected["parameter_evidence"]["GGA"]["source_agreement"] == "conflict"
    assert inspected["parameter_evidence"]["GGA"]["comparison_value"]["selected_source"] == "vasprun.xml"
    assert inspected["parameter_evidence"]["GGA"]["xml_reported"]["sha256"]


def test_failed_third_input_is_retained_and_cannot_license_group(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b", "missing"],
        purpose="encut_convergence",
    )
    assert result.status.value == "partial"
    assert result.data["coverage"] == {
        "requested_count": 3,
        "readable_count": 2,
        "failed_count": 1,
        "all_inputs_read": False,
        "analysis_scope": "readable_subset_only",
    }
    assert [item["requested_index"] for item in result.data["calculations"]] == [1, 2, 3]
    assert result.data["calculations"][2]["read_status"] == "failed"
    assert result.data["failed_inputs"][0]["requested_index"] == 3
    assert result.data["comparability"] == "unknown"
    assert result.data["scan_points"][2]["encut_eV"] is None
    assert result.data["scan_points"][2]["encut_available"] is False
    assert result.data["scan_points"][2]["encut_source"] is None


def test_duplicate_canonical_directories_are_invalid(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "CALC-A"],
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "ARGUMENT_INVALID"


def test_explicit_energy_quantity_missing_stays_unknown(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    for name in ("calc-a", "calc-b"):
        path = root / name / "OUTCAR"
        path.write_text(
            path.read_text(encoding="utf-8").split(" energy  without entropy=")[0],
            encoding="utf-8",
        )
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        energy_quantity="energy_without_entropy_eV",
    )
    assert result.data["comparability"] == "unknown"
    assert all(item["energies"]["energy_without_entropy_eV"] is None for item in result.data["calculations"])
    assert any(item["code"] == "energy.energy_without_entropy_eV" for item in result.data["unknowns"])


@pytest.mark.parametrize(
    ("parent", "child_key", "child_values"),
    [
        ("LHFCALC", "AEXX", (0.20, 0.25)),
        ("LDAU", "LDAUU", ([3.0], [4.0])),
    ],
)
def test_unknown_conditional_parent_preserves_later_active_child_conflict(
    parent: str, child_key: str, child_values: tuple[Any, Any]
) -> None:
    active_changes = [
        {"parameters": {parent: True, child_key: child_values[0]}},
        {"parameters": {parent: True, child_key: child_values[1]}},
    ]
    if parent == "LDAU":
        active_changes = [
            {"parameters": {parent: True, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": child_values[0], "LDAUJ": [0.0]}},
            {"parameters": {parent: True, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": child_values[1], "LDAUJ": [0.0]}},
        ]
    items = [
        record(1, parameters={parent: None}),
        record(2, **active_changes[0]),
        record(3, **active_changes[1]),
    ]
    for permutation in itertools.permutations(items):
        result = policy(list(permutation), "settings_audit")
        assert any(item["code"] == f"parameter.{child_key}" and set(item["input_indices"]) == {2, 3} for item in result["conflicts"])
        assert any(item["code"] == f"applicability.{child_key}" and item["input_indices"] == [1] for item in result["unknowns"])


def test_two_unknown_conditional_parents_do_not_establish_child_conflict() -> None:
    result = policy(
        [
            record(1, parameters={"LDAU": None, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": [3.0], "LDAUJ": [0.0]}),
            record(2, parameters={"LDAU": None, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": [7.0], "LDAUJ": [0.0]}),
        ],
        "settings_audit",
    )
    assert not any(item["code"] in {"parameter.LDAUU", "parameter.LDAUTYPE"} for item in result["conflicts"])
    assert any(item["code"] == "applicability.LDAUU" for item in result["unknowns"])


@pytest.mark.parametrize(
    "version_evidence",
    [
        {"status": "missing", "reported_versions": [], "observations": []},
        {
            "status": "unsupported",
            "reported_versions": ["6.4.99"],
            "observations": [
                {"version": "6.4.99", "source_file": "calc/OUTCAR", "role": "OUTCAR", "sha256": "6" * 64}
            ],
        },
        {
            "status": "conflicting",
            "reported_versions": ["6.4.2", "6.5.0"],
            "observations": [
                {"version": value, "source_file": "calc/OUTCAR", "role": "OUTCAR", "sha256": "6" * 64}
                for value in ("6.4.2", "6.5.0")
            ],
        },
    ],
)
def test_conditional_not_applicable_requires_bound_supported_outcar_version(
    version_evidence: dict[str, Any],
) -> None:
    items = [record(1), record(2)]
    for item in items:
        item["version_evidence"] = version_evidence
    result = policy(items, "settings_audit")
    assert not any(
        check["code"] in {"applicability.AEXX", "applicability.LDAUU"}
        and check["status"] == "not_applicable"
        for check in result["checks"]
    )
    assert any(item["code"] == "version.branch" for item in result["unknowns"])
    assert any(item["code"] == "applicability.AEXX" for item in result["unknowns"])


@pytest.mark.parametrize("version", ["6.4.0", "6.4.1", "6.4.2", "6.4.3"])
def test_vasp_64_does_not_apply_650_noncollinear_abort_rule(version: str) -> None:
    result = policy(
        [
            record(index, version=version, parameters={"ISPIN": 2, "LNONCOLLINEAR": True, "MAGMOM": [0, 0, 1]})
            for index in (1, 2)
        ],
        "settings_audit",
    )
    assert not any(item["code"] == "spin.ISPIN_MAGMOM_noncollinear" for item in result["conflicts"])
    assert sum(
        item["code"] == "spin.ISPIN_MAGMOM_noncollinear" and item["status"] == "not_applicable"
        for item in result["checks"]
    ) == 2


def test_energy_ranking_blocks_known_version_mismatch_among_unknown_inputs() -> None:
    missing = record(2)
    missing["version_evidence"]["status"] = "identity_unavailable"
    result = policy(
        [record(1, version="6.4.2"), missing, record(3, version="6.4.3")],
        "energy_ranking",
    )
    assert result["comparability"] == "not_comparable"
    assert [(item["code"], item["input_indices"]) for item in result["conflicts"]] == [("version.mismatch", [1, 3])]
    assert {"code": "version.branch", "input_indices": [2], "reason": "version_identity_unavailable"} in result["unknowns"]


@pytest.mark.parametrize("method", [3, 99, -1])
def test_unreviewed_ldautype_remains_unknown_with_ordered_arrays(method: int) -> None:
    items = [
        record(1, parameters={"LDAU": True, "LDAUTYPE": method, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
        record(2, parameters={"LDAU": True, "LDAUTYPE": method, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
    ]
    result = policy(items, "settings_audit")
    assert result["comparability"] == "unknown"
    assert any(item["code"] == "unsupported_parameter.LDAUTYPE" for item in result["unknowns"])
    assert items[0]["parameters"]["LDAUU"] == [4.0]
    assert not any("U-J" in item.get("reason", "") for item in result["unknowns"])


def test_reviewed_ldautypes_keep_method_and_ordered_array_conflicts() -> None:
    supported = [
        record(1, parameters={"LDAU": True, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
        record(2, parameters={"LDAU": True, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
    ]
    assert not any(item["code"] == "unsupported_parameter.LDAUTYPE" for item in policy(supported, "settings_audit")["unknowns"])
    conflict = policy(
        [
            record(1, parameters={"LDAU": True, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
            record(2, parameters={"LDAU": True, "LDAUTYPE": 2, "LDAUL": [2], "LDAUU": [5.0], "LDAUJ": [0.5]}),
        ],
        "settings_audit",
    )
    assert any(item["code"] == "parameter.LDAUU" for item in conflict["conflicts"])
    method_conflict = policy(
        [
            record(1, parameters={"LDAU": True, "LDAUTYPE": 1, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
            record(2, parameters={"LDAU": True, "LDAUTYPE": 4, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.5]}),
        ],
        "settings_audit",
    )
    assert any(item["code"] == "parameter.LDAUTYPE" for item in method_conflict["conflicts"])


def test_spin_applicability_keeps_collinear_and_noncollinear_branches_distinct() -> None:
    collinear = policy(
        [record(1), record(2, parameters={"ISPIN": 2})],
        "settings_audit",
    )
    assert any(item["code"] == "parameter.ISPIN" for item in collinear["conflicts"])

    noncollinear = policy(
        [
            record(1, parameters={"LNONCOLLINEAR": True, "ISPIN": 1}),
            record(2, parameters={"LNONCOLLINEAR": True, "ISPIN": 2}),
        ],
        "settings_audit",
    )
    assert not any(item["code"] == "parameter.ISPIN" for item in noncollinear["conflicts"])
    assert any(item["code"] == "parameter.ISPIN" and item["status"] == "not_relevant_noncollinear" for item in noncollinear["checks"])

    illegal = policy(
        [
            record(1, parameters={"LNONCOLLINEAR": True, "ISPIN": 2, "MAGMOM": [0.0, 0.0, 1.0]}),
            record(2, parameters={"LNONCOLLINEAR": True, "ISPIN": 2, "MAGMOM": [0.0, 0.0, 1.0]}),
        ],
        "settings_audit",
    )
    assert any(item["code"] == "spin.ISPIN_MAGMOM_noncollinear" for item in illegal["conflicts"])


@pytest.mark.parametrize("ismear", [-2, -3, -14, -15, 99])
def test_unreviewed_ismear_modes_stay_policy_not_evaluated(ismear: int) -> None:
    result = policy(
        [
            record(1, parameters={"ISMEAR": ismear}),
            record(2, parameters={"ISMEAR": ismear}),
        ],
        "encut_convergence",
    )
    assert any(item["code"] == "unsupported_parameter.ISMEAR" for item in result["unknowns"])


@pytest.mark.parametrize("ismear", [-4, -5])
def test_tetrahedron_without_smearing_marks_sigma_not_applicable_only_with_version(ismear: int) -> None:
    result = policy(
        [
            record(1, parameters={"ISMEAR": ismear, "SIGMA": None}),
            record(2, parameters={"ISMEAR": ismear, "SIGMA": None}),
        ],
        "settings_audit",
    )
    assert any(item["code"] == "applicability.SIGMA" and item["status"] == "not_applicable" for item in result["checks"])
    assert not any(item["code"] == "parameter.SIGMA" for item in result["unknowns"])


@pytest.mark.parametrize("purpose", ["settings_audit", "encut_convergence", "lattice_scan", "energy_ranking"])
@pytest.mark.parametrize("mode", [3, 7, 13, -1])
def test_unreviewed_icharg_modes_are_unknown_for_every_purpose(purpose: str, mode: int) -> None:
    result = policy(
        [record(1, parameters={"ICHARG": mode}), record(2, parameters={"ICHARG": mode})],
        purpose,
    )
    assert any(item["code"] == "scf_semantics" for item in result["unknowns"])


def test_fixed_charge_is_a_blocker_for_scientific_energy_purposes_only() -> None:
    descriptive = policy(
        [record(1, parameters={"ICHARG": 11}), record(2, parameters={"ICHARG": 11})],
        "settings_audit",
    )
    assert not any(item["code"] == "scf_semantics.non_scf" for item in descriptive["conflicts"])
    assert any(item["code"] == "scf_semantics" and item["status"] == "fixed_charge_non_scf_descriptive" for item in descriptive["checks"])
    energy = policy(
        [record(1, parameters={"ICHARG": 11}), record(2, parameters={"ICHARG": 11})],
        "energy_ranking",
    )
    assert any(item["code"] == "scf_semantics.non_scf" for item in energy["conflicts"])


@pytest.mark.parametrize("purpose", ["settings_audit", "encut_convergence", "lattice_scan", "energy_ranking"])
@pytest.mark.parametrize("records", [[], [record(1)]])
def test_zero_and_one_policy_records_return_unknown_without_exception(
    purpose: str, records: list[dict[str, Any]]
) -> None:
    result = policy(records, purpose)
    assert result["comparability"] == "unknown"
    assert result["evidence_grade"] == "NOT_YET_TRUSTED"
    assert any(item["code"] == "readable_input_count" for item in result["unknowns"])


def test_public_ranking_preserves_missing_identity_with_known_blocker() -> None:
    result = policy(
        [record(1, parameters={"ENCUT": 400}), record(2, parameters={"ENCUT": 520})],
        "energy_ranking",
    )
    assert result["comparability"] == "not_comparable"
    assert any(item["code"] == "parameter.ENCUT" for item in result["conflicts"])
    assert any(item["code"] == "potential.execution_identity" for item in result["unknowns"])


def test_runtime_ranking_blocker_and_missing_identity_produce_partial_envelope(
    config: Config, tmp_path: Path
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a", encut=400)
    write_calc(root, "calc-b", encut=520)
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="energy_ranking",
    )
    assert result.status.value == "partial"
    assert result.data["comparability"] == "not_comparable"
    assert any(item["code"] == "parameter.ENCUT" for item in result.data["conflicts"])
    assert any(item["code"] == "potential.execution_identity" for item in result.data["unknowns"])


def test_runtime_missing_outcar_version_prevents_conditional_not_applicable(
    config: Config, tmp_path: Path
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    first = write_calc(root, "calc-a")
    second = write_calc(root, "calc-b")
    for calc in (first, second):
        outcar = calc / "OUTCAR"
        outcar.write_text(
            "\n".join(line for line in outcar.read_text(encoding="utf-8").splitlines() if "vasp.6.5.0" not in line)
            + "\n",
            encoding="utf-8",
        )
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    assert result.status.value == "unknown"
    assert all(item["version_evidence"]["status"] == "missing" for item in result.data["calculations"])
    assert any(item["code"] == "version.branch" for item in result.data["unknowns"])
    assert not any(
        item["code"] == "applicability.LDAUTYPE" and item["status"] == "not_applicable"
        for item in result.data["checks"]
    )


@pytest.mark.parametrize("purpose", ["settings_audit", "encut_convergence", "lattice_scan", "energy_ranking"])
@pytest.mark.parametrize(
    ("case", "paths", "expected_readable", "expected_failed"),
    [
        ("two-missing", ["missing-a", "missing-b"], 0, 2),
        ("two-empty", ["empty-a", "empty-b"], 0, 2),
        ("mixed", ["missing-a", "empty-a"], 0, 2),
        ("one-readable", ["calc-a", "missing-a"], 1, 1),
    ],
)
def test_runtime_compare_zero_or_one_readable_inputs_keep_requested_coverage(
    config: Config,
    tmp_path: Path,
    purpose: str,
    case: str,
    paths: list[str],
    expected_readable: int,
    expected_failed: int,
) -> None:
    root = tmp_path / case
    root.mkdir()
    for name in ("empty-a", "empty-b"):
        (root / name).mkdir()
    if expected_readable:
        write_calc(root, "calc-a")
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=paths,
        purpose=purpose,
    )
    assert result.status.value == "partial"
    assert result.data["comparability"] == "unknown"
    assert result.data["coverage"] == {
        "requested_count": 2,
        "readable_count": expected_readable,
        "failed_count": expected_failed,
        "all_inputs_read": False,
        "analysis_scope": "readable_subset_only",
    }
    assert [item["requested_index"] for item in result.data["calculations"]] == [1, 2]
    assert len(result.data["failed_inputs"]) == expected_failed
    assert all(item["error_code"] for item in result.data["failed_inputs"])


def test_runtime_version_is_bound_to_outcar_and_energy_observations_keep_sources(
    config: Config, tmp_path: Path
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calc = write_calc(root, "calc-a", energy=-10.1)
    (calc / "vasprun.xml").write_text(
        Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    wb = workbench(config, root)
    inspected = wb.call("vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a").data
    version = inspected["version_evidence"]
    assert version["status"] == "observed_supported"
    assert version["reported_versions"] == ["6.5.0"]
    assert version["observations"][0]["role"] == "OUTCAR"
    assert version["observations"][0]["source_file"] == "calc-a/OUTCAR"
    assert version["observations"][0]["sha256"]

    free = inspected["energy_evidence"]["free_energy_TOTEN_eV"]
    assert free["selected_source"] == "OUTCAR"
    assert {item["role"] for item in free["observations"]} == {"OUTCAR", "OSZICAR", "vasprun.xml"}
    assert all(item["sha256"] and item["source_file"] for item in free["observations"])
    assert free["alignment"]["status"] == "aligned_agree"
    sigma = inspected["energy_evidence"]["energy_sigma_to_zero_eV"]
    assert sigma["alignment"]["status"] == "aligned_agree"
    assert {item["role"] for item in sigma["observations"]} == {"OUTCAR", "OSZICAR", "vasprun.xml"}
    without = inspected["energy_evidence"]["energy_without_entropy_eV"]
    assert without["alignment"]["status"] == "contradictory"
    assert all(item["quantity"] == "energy_without_entropy_eV" for item in without["observations"])
    assert inspected["energies"]["vasprun_final_energy_eV"] == -10.1
    assert inspected["energy_evidence"]["vasprun_final_energy_eV"]["alignment"]["status"] == "separate_definition_not_compared"


def test_outcar_scf_energy_records_align_by_complete_ionic_summary_steps(
    config: Config, tmp_path: Path
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calculation = write_calc(root, "calc-a", energy=-10.1)
    energy_lines = (
        "free energy TOTEN = -10.10000000 eV\n"
        "energy without entropy = -10.10000000 eV\n"
        "energy(sigma->0) = -10.10000000 eV\n"
    )
    outcar = (
        " vasp.6.5.0\nNIONS = 2\n"
        + "".join(
            f"---------------- Iteration    1( {iteration:3d})  ----------------\n{energy_lines}"
            for iteration in range(1, 14)
        )
        + "FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        + energy_lines
        + "General timing and accounting informations for this job:\n"
    )
    (calculation / "OUTCAR").write_text(outcar, encoding="utf-8")
    (calculation / "vasprun.xml").write_text(
        Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8"), encoding="utf-8"
    )

    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data
    evidence = inspected["energy_evidence"]["free_energy_TOTEN_eV"]
    outcar_observation = next(
        item for item in evidence["observations"] if item["role"] == "OUTCAR" and item["is_final_record"] is True
    )

    assert evidence["alignment"]["status"] == "aligned_agree"
    assert outcar_observation["record_ordinal"] == 14
    assert outcar_observation["record_count"] == 14
    assert outcar_observation["ionic_step_index"] == 1
    assert outcar_observation["is_final_record"] is True


def _outcar_potential_headers(*, repeated: bool = True) -> str:
    blocks = (
        "POTCAR: PAW_PBE Si 05Jan2001\n"
        " VRHFIN =Si: s2p2\n"
        " TITEL = PAW_PBE Si 05Jan2001\n"
        " ENMAX = 245.345; ENMIN = 180.0\n"
        "POTCAR: PAW_PBE O 08Apr2002\n"
        " VRHFIN =O: s2p4\n"
        " TITEL = PAW_PBE O 08Apr2002\n"
        " ENMAX = 400.0; ENMIN = 300.0\n"
    )
    return blocks * (2 if repeated else 1)


def _outcar_potential_metadata_blocks() -> str:
    return (
        " VRHFIN =Si: s2p2\n"
        " TITEL = PAW_PBE Si 05Jan2001\n"
        " ENMAX = 245.345; ENMIN = 180.0\n"
        " VRHFIN =O: s2p4\n"
        " TITEL = PAW_PBE O 08Apr2002\n"
        " ENMAX = 400.0; ENMIN = 300.0\n"
    )


def _write_two_species_poscar(path: Path) -> None:
    poscar = """Si O
1.0
5.43 0 0
0 5.43 0
0 0 5.43
Si O
1 1
Direct
0 0 0
0.25 0.25 0.25
"""
    path.write_text(poscar, encoding="utf-8")


@pytest.mark.parametrize("repeated", [False, True], ids=["single-sequence", "exact-two-sequence-repeat"])
def test_inspect_uses_complete_ordered_outcar_potential_headers_only_when_potcar_is_missing(
    config: Config, tmp_path: Path, repeated: bool
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calculation = write_calc(root, "calc-a")
    _write_two_species_poscar(calculation / "POSCAR")
    _write_two_species_poscar(calculation / "CONTCAR")
    outcar_path = calculation / "OUTCAR"
    outcar_text = outcar_path.read_text(encoding="utf-8").replace(
        " vasp.6.5.0\n", " vasp.6.5.0\n" + _outcar_potential_headers(repeated=repeated), 1
    )
    outcar_path.write_text(outcar_text, encoding="utf-8")
    (calculation / "POTCAR").unlink()

    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data

    metadata = inspected["potcar_metadata"]
    assert metadata["status"] == "ok"
    assert metadata["titel"] == ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"]
    assert metadata["enmax"] == [245.345, 400.0]
    assert metadata["max_enmax"] == 400.0
    assert metadata["evidence_kind"] == "outcar_potcar_headers_weak"
    assert metadata["source_role"] == "OUTCAR"
    assert metadata["source_file"] == "calc-a/OUTCAR"
    assert metadata["sha256"] == hashlib.sha256(outcar_path.read_bytes()).hexdigest()


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        pytest.param(
            "POTCAR: PAW_PBE Si 05Jan2001\nPOTCAR: PAW_PBE O 08Apr2002\n" + _outcar_potential_metadata_blocks(),
            True,
            id="ordered-prefixes-before-complete-blocks",
        ),
        pytest.param(
            "POTCAR: PAW_PBE O 08Apr2002\nPOTCAR: PAW_PBE Si 05Jan2001\n"
            + _outcar_potential_metadata_blocks(),
            False,
            id="prefix-order-mismatch",
        ),
        pytest.param(
            "POTCAR: PAW_PBE Si 05Jan2001\nPOTCAR: PAW_PBE O 08Apr2002\n",
            False,
            id="prefixes-without-metadata-blocks",
        ),
    ],
)
def test_inspect_requires_complete_blocks_and_matching_ordered_potcar_prefixes(
    config: Config, tmp_path: Path, headers: str, expected: bool
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calculation = write_calc(root, "calc-a")
    _write_two_species_poscar(calculation / "POSCAR")
    _write_two_species_poscar(calculation / "CONTCAR")
    outcar_path = calculation / "OUTCAR"
    outcar_path.write_text(
        outcar_path.read_text(encoding="utf-8").replace(" vasp.6.5.0\n", " vasp.6.5.0\n" + headers, 1),
        encoding="utf-8",
    )
    (calculation / "POTCAR").unlink()

    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data

    if expected:
        assert inspected["potcar_metadata"]["titel"] == ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"]
        assert inspected["potcar_metadata"]["evidence_kind"] == "outcar_potcar_headers_weak"
    else:
        assert inspected["potcar_metadata"] is None


@pytest.mark.parametrize(
    "header_change",
    [
        pytest.param(lambda text: text.replace("VRHFIN =O:", "VRHFIN =Si:", 1), id="element-order-mismatch"),
        pytest.param(
            lambda text: text.replace(" VRHFIN =O: s2p4\n", " VRHFIN =broken\n VRHFIN =O: s2p4\n", 1),
            id="malformed-vrhfin-prefix",
        ),
        pytest.param(
            lambda text: text.replace("TITEL = PAW_PBE O 08Apr2002", "TITEL = PAW_PBE Si 08Apr2002"),
            id="title-mismatch",
        ),
        pytest.param(
            lambda text: text.replace(
                " TITEL = PAW_PBE O 08Apr2002\n", " TITEL =\n TITEL = PAW_PBE O 08Apr2002\n", 1
            ),
            id="malformed-title-prefix",
        ),
        pytest.param(lambda text: text.replace(" ENMAX = 400.0; ENMIN = 300.0\n", "", 1), id="missing-enmax"),
        pytest.param(
            lambda text: text.replace(
                " ENMAX = 400.0; ENMIN = 300.0\n",
                " ENMAX = NaN; ENMIN = 300.0\n ENMAX = 400.0; ENMIN = 300.0\n",
                1,
            ),
            id="malformed-enmax-prefix",
        ),
        pytest.param(
            lambda text: text.replace("TITEL = PAW_PBE O 08Apr2002", "TITEL = PAW_PBE O 09Apr2002", 1),
            id="nonidentical-repeated-sequence",
        ),
    ],
)
def test_inspect_withholds_outcar_potential_fallback_for_incomplete_or_mismatched_headers(
    config: Config, tmp_path: Path, header_change
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calculation = write_calc(root, "calc-a")
    _write_two_species_poscar(calculation / "POSCAR")
    _write_two_species_poscar(calculation / "CONTCAR")
    outcar_path = calculation / "OUTCAR"
    outcar_text = outcar_path.read_text(encoding="utf-8").replace(
        " vasp.6.5.0\n", " vasp.6.5.0\n" + header_change(_outcar_potential_headers()), 1
    )
    outcar_path.write_text(outcar_text, encoding="utf-8")
    (calculation / "POTCAR").unlink()

    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data

    assert inspected["potcar_metadata"] is None


def test_inspect_does_not_treat_nonfile_potcar_path_as_missing_for_outcar_fallback(
    config: Config, tmp_path: Path
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calculation = write_calc(root, "calc-a")
    _write_two_species_poscar(calculation / "POSCAR")
    _write_two_species_poscar(calculation / "CONTCAR")
    outcar_path = calculation / "OUTCAR"
    outcar_path.write_text(
        outcar_path.read_text(encoding="utf-8").replace(
            " vasp.6.5.0\n", " vasp.6.5.0\n" + _outcar_potential_headers(), 1
        ),
        encoding="utf-8",
    )
    (calculation / "POTCAR").unlink()
    (calculation / "POTCAR").mkdir()

    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data

    assert inspected["potcar_metadata"] is None


def test_inspect_does_not_use_outcar_fallback_when_potcar_resolution_is_blocked(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calculation = write_calc(root, "calc-a")
    _write_two_species_poscar(calculation / "POSCAR")
    _write_two_species_poscar(calculation / "CONTCAR")
    outcar_path = calculation / "OUTCAR"
    outcar_path.write_text(
        outcar_path.read_text(encoding="utf-8").replace(
            " vasp.6.5.0\n", " vasp.6.5.0\n" + _outcar_potential_headers(), 1
        ),
        encoding="utf-8",
    )
    original = vasp_services.VaspService._calculation_file

    def block_potcar(self, workspace_id, root_path, base, name, *, report_metadata_errors=False):
        if name == "POTCAR":
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "POTCAR access is blocked.")
        return original(
            self,
            workspace_id,
            root_path,
            base,
            name,
            report_metadata_errors=report_metadata_errors,
        )

    monkeypatch.setattr(vasp_services.VaspService, "_calculation_file", block_potcar)

    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data

    assert inspected["potcar_metadata"] is None


@pytest.mark.parametrize(
    ("oszicar_steps", "expected_alignment"),
    [
        (
            " 1 F= -10.00000000 E0= -10.00000000 d E = 0.0\n"
            " 2 F= -10.00000000 E0= -10.00000000 d E = 0.0\n",
            "different_final_step",
        ),
        (" 0 F= -10.00000000 E0= -10.00000000 d E = 0.0\n", "unresolved"),
    ],
)
def test_energy_source_step_mismatch_is_unknown_not_a_physical_conflict(
    config: Config, tmp_path: Path, oszicar_steps: str, expected_alignment: str
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    first = write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    (first / "OSZICAR").write_text(oszicar_steps, encoding="utf-8")
    wb = workbench(config, root)
    evidence = wb.call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data["energy_evidence"]["free_energy_TOTEN_eV"]
    assert evidence["alignment"]["status"] == expected_alignment
    assert all(item["relation"] != "contradictory" for item in evidence["alignment"]["comparisons"])
    result = wb.call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    assert result.data["comparability"] == "unknown"
    assert any(item["code"] == "energy.source_alignment.free_energy_TOTEN_eV" for item in result.data["unknowns"])
    assert not any(item["code"].startswith("energy.source_conflict") for item in result.data["conflicts"])


def test_runtime_encut_scan_points_follow_xml_comparison_value(config: Config, tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    first = write_calc(root, "calc-a", encut=400)
    second = write_calc(root, "calc-b", encut=520)
    first_incar = first / "INCAR"
    first_incar.write_text(
        "\n".join(line for line in first_incar.read_text(encoding="utf-8").splitlines() if not line.startswith("ENCUT"))
        + "\n",
        encoding="utf-8",
    )
    for calc in (first, second):
        (calc / "vasprun.xml").write_text("<modeling/>", encoding="utf-8")
    monkeypatch.setattr(
        vasp_services,
        "parse_vasprun",
        lambda path: {
            "status": "ok",
            "parameters": {"ENCUT": 450 if path.parent.name == "calc-a" else 520},
            "ionic_steps": [],
            "structures": [],
        },
    )
    payload = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    ).to_jsonable()
    points = payload["data"]["scan_points"]
    assert [item["encut_eV"] for item in points] == [450.0, 520.0]
    assert [item["encut_source"] for item in points] == ["vasprun.xml", "vasprun.xml"]
    assert points[0]["encut_available"] is True
    assert points[0]["encut_source_agreement"] == "single_source"
    assert points[0]["encut_source_conflict"] is False


def test_xml_encut_source_disagreement_is_carried_by_scan_point(config: Config, tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    write_calc(root, "calc-a", encut=400)
    write_calc(root, "calc-b", encut=520)
    for name in ("calc-a", "calc-b"):
        (root / name / "vasprun.xml").write_text("<modeling/>", encoding="utf-8")
    monkeypatch.setattr(
        vasp_services,
        "parse_vasprun",
        lambda path: {
            "status": "ok",
            "parameters": {"ENCUT": 450 if path.parent.name == "calc-a" else 520},
            "ionic_steps": [],
            "structures": [],
        },
    )
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    first = result.data["scan_points"][0]
    assert first["encut_eV"] == 450.0
    assert first["encut_source"] == "vasprun.xml"
    assert first["encut_source_agreement"] == "conflict"
    assert first["encut_source_conflict"] is True
    assert any(item["code"] == "source_disagreement.ENCUT" for item in result.data["conflicts"])


def test_nonfinite_energy_source_is_not_returned_and_no_other_definition_is_substituted(
    config: Config, tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "synthetic"
    root.mkdir()
    calc = write_calc(root, "calc-a")
    outcar = calc / "OUTCAR"
    outcar.write_text(
        outcar.read_text(encoding="utf-8").replace("-10.00000000 eV", "1e999 eV", 1),
        encoding="utf-8",
    )
    (calc / "OSZICAR").unlink()
    (calc / "vasprun.xml").write_text("<modeling/>", encoding="utf-8")
    monkeypatch.setattr(
        vasp_services,
        "parse_vasprun",
        lambda _path: {
            "status": "ok",
            "parameters": {},
            "ionic_steps": [],
            "structures": [],
            "final_energy_eV": -8.0,
        },
    )
    inspected = workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-a"
    ).data
    assert inspected["energies"]["free_energy_TOTEN_eV"] is None
    assert inspected["energies"]["vasprun_final_energy_eV"] == -8.0
    assert inspected["energy_evidence"]["free_energy_TOTEN_eV"]["selected_source"] is None
    assert inspected["energy_evidence"]["free_energy_TOTEN_eV"]["source_availability"][0]["status"] == "nonfinite_only"

# F01 v3 targeted regression cases: ordered U mapping, independent child arrays,
# and complete OUTCAR version tokens. All records/files here are synthetic.
def _active_u_record(
    index: int,
    *,
    species: list[str] | None = None,
    titles: list[str] | None = None,
    arrays: dict[str, Any] | None = None,
    parameter_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ordered_species = species or ["Si", "Si"]
    ordered_titles = titles or ["PAW_PBE Si 05Jan2001"]
    array_count = len(ordered_titles)
    parameters = {
        "LDAU": True,
        "LDAUTYPE": 2,
        "LDAUL": [2] * array_count,
        "LDAUU": [4.0] * array_count,
        "LDAUJ": [0.0] * array_count,
    }
    parameters.update(arrays or {})
    metadata = {
        "status": "ok",
        "titel": ordered_titles,
        "enmax": [245.345] * len(ordered_titles),
        "max_enmax": 245.345,
    }
    item = record(
        index,
        parameters=parameters,
        structure={"species": ordered_species},
        potcar_metadata=metadata,
    )
    if parameter_evidence is not None:
        item["parameter_evidence"] = parameter_evidence
    return item


def _write_two_species_u_calc(
    root: Path, name: str, *, encut: int, title_order: tuple[str, str]
) -> Path:
    calc = write_calc(root, name, encut=encut)
    poscar = """Synthetic SiO
1.0
5.43 0 0
0 5.43 0
0 0 5.43
Si O
1 1
Direct
0 0 0
0.5 0.5 0.5
"""
    (calc / "POSCAR").write_text(poscar, encoding="utf-8")
    (calc / "CONTCAR").write_text(poscar, encoding="utf-8")
    incar_path = calc / "INCAR"
    incar = incar_path.read_text(encoding="utf-8")
    incar = incar.replace(
        "LDAU = .FALSE.",
        "\n".join(
            (
                "LDAU = .TRUE.",
                "LDAUTYPE = 2",
                "LDAUL = 2 -1",
                "LDAUU = 4.0 0.0",
                "LDAUJ = 0.0 0.0",
            )
        ),
    )
    incar_path.write_text(incar, encoding="utf-8")
    title_by_element = {
        "Si": "PAW_PBE Si_pv 06Sep2000",
        "O": "PAW_PBE O 08Apr2002",
    }
    enmax_by_element = {"Si": 245.345, "O": 400.0}
    potcar = "".join(
        f"TITEL = {title_by_element[element]}\nENMAX = {enmax_by_element[element]}; ENMIN = 180.0\n"
        for element in title_order
    )
    (calc / "POTCAR").write_text(potcar, encoding="utf-8")
    return calc


@pytest.mark.parametrize(
    ("species", "titles", "mapping_is_known"),
    [
        (["Si", "Si", "O"], ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"], True),
        (["Si", "O"], ["PAW_PBE Si_pv 06Sep2000", "PAW_PBE_54 O 08Apr2002"], True),
        (["Si", "O"], ["PAW_PBE O 08Apr2002", "PAW_PBE Si 05Jan2001"], False),
        (["Si", "O"], ["PAW_PBE Si 05Jan2001"], False),
        (["Si", "O"], ["custom Si synthetic", "PAW_PBE O 08Apr2002"], False),
        (["Si", "O"], ["PAW_PBE Si 05Jan2001", "PAW_PBE Si_pv 06Sep2000"], False),
        (["Si", "O", "Si"], ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002", "PAW_PBE Si_pv 06Sep2000"], False),
        (["Si", "O"], ["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"], True),
    ],
)
def test_active_u_mapping_requires_full_ordered_titel_element_evidence(
    species: list[str], titles: list[str], mapping_is_known: bool
) -> None:
    first = _active_u_record(1, species=species, titles=titles)
    second = _active_u_record(2, species=species, titles=titles, arrays={"LDAUU": [5.0] * len(titles)})
    result = policy([first, second], "settings_audit")
    mapping_unknown = [item for item in result["unknowns"] if item["code"] == "u_array_species_mapping"]
    u_conflicts = [item for item in result["conflicts"] if item["code"] == "parameter.LDAUU"]
    if mapping_is_known:
        assert not mapping_unknown
        assert u_conflicts and set(u_conflicts[0]["input_indices"]) == {1, 2}
    else:
        assert mapping_unknown
        assert not u_conflicts


def test_unproved_u_mapping_does_not_hide_conflicts_between_later_valid_records() -> None:
    rows = [
        _active_u_record(1, species=["Si", "O"], titles=["PAW_PBE O 08Apr2002", "PAW_PBE Si 05Jan2001"]),
        _active_u_record(2, species=["Si", "O"], titles=["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"]),
        _active_u_record(
            3,
            species=["Si", "O"],
            titles=["PAW_PBE Si 05Jan2001", "PAW_PBE O 08Apr2002"],
            arrays={"LDAUU": [5.0, 0.0]},
        ),
    ]
    for permutation in itertools.permutations(rows):
        result = policy(list(permutation), "settings_audit")
        assert any(
            item["code"] == "u_array_species_mapping" and item["input_indices"] == [1]
            for item in result["unknowns"]
        )
        assert any(
            item["code"] == "parameter.LDAUU" and set(item["input_indices"]) == {2, 3}
            for item in result["conflicts"]
        )


@pytest.mark.parametrize(
    ("bad_child", "bad_value", "known_child", "second_value", "third_value"),
    [
        ("LDAUJ", None, "LDAUU", [4.0], [5.0]),
        ("LDAUU", None, "LDAUJ", [0.0], [0.5]),
        ("LDAUL", [2.0], "LDAUU", [4.0], [5.0]),
        ("LDAUU", [True], "LDAUJ", [0.0], [0.5]),
        ("LDAUJ", [math.inf], "LDAUU", [4.0], [5.0]),
        ("LDAUJ", [0.0, 0.0], "LDAUU", [4.0], [5.0]),
    ],
)
def test_each_u_array_unknown_keeps_other_child_known_pair_conflict(
    bad_child: str, bad_value: Any, known_child: str, second_value: list[Any], third_value: list[Any]
) -> None:
    first = _active_u_record(1, arrays={bad_child: bad_value})
    second = _active_u_record(2, arrays={known_child: second_value})
    third = _active_u_record(3, arrays={known_child: third_value})
    for permutation in itertools.permutations([first, second, third]):
        result = policy(list(permutation), "settings_audit")
        assert any(
            item["code"] == f"parameter.{bad_child}" and item["input_indices"] == [1]
            for item in result["unknowns"]
        )
        assert any(
            item["code"] == f"parameter.{known_child}" and set(item["input_indices"]) == {2, 3}
            for item in result["conflicts"]
        )


def test_u_child_source_disagreement_survives_another_child_unknown() -> None:
    first = _active_u_record(
        1,
        arrays={"LDAUJ": None},
        parameter_evidence={"LDAUJ": {"source_agreement": "conflict"}},
    )
    second = _active_u_record(2, arrays={"LDAUU": [4.0]})
    third = _active_u_record(3, arrays={"LDAUU": [5.0]})
    result = policy([first, second, third], "settings_audit")
    assert any(
        item["code"] == "source_disagreement.LDAUJ" and item["input_indices"] == [1]
        for item in result["conflicts"]
    )
    assert any(item["code"] == "parameter.LDAUJ" for item in result["unknowns"])
    assert any(
        item["code"] == "parameter.LDAUU" and set(item["input_indices"]) == {2, 3}
        for item in result["conflicts"]
    )


def test_u_array_tolerance_is_pairwise_and_nontransitive_under_permutations() -> None:
    values = (4.0, 4.0 + 0.75e-8, 4.0 + 1.5e-8)
    rows = [_active_u_record(index, arrays={"LDAUU": [value]}) for index, value in enumerate(values, 1)]
    for permutation in itertools.permutations(rows):
        result = policy(list(permutation), "settings_audit")
        assert any(
            item["code"] == "parameter.LDAUU" and set(item["input_indices"]) == {1, 3}
            for item in result["conflicts"]
        )


@pytest.mark.parametrize("method", [1, 2, 4])
def test_equal_arrays_remain_known_for_each_reviewed_u_method(method: int) -> None:
    rows = [
        _active_u_record(index, arrays={"LDAUTYPE": method, "LDAUL": [2], "LDAUU": [4.0], "LDAUJ": [0.0]})
        for index in (1, 2)
    ]
    result = policy(rows, "settings_audit")
    assert not any(item["code"] == "u_array_species_mapping" for item in result["unknowns"])
    assert not any(item["code"].startswith("unsupported_parameter.LDAUTYPE") for item in result["unknowns"])
    assert all(
        any(item["code"] == f"parameter.{child}" and item["status"] == "consistent" for item in result["checks"])
        for child in ("LDAUL", "LDAUU", "LDAUJ")
    )


@pytest.mark.parametrize(
    ("text", "versions", "marker_count", "unrecognized_count", "legacy_version"),
    [
        ("vasp.6.5.0\n", ["6.5.0"], 1, 0, "6.5.0"),
        (" VASP.6.5.0 24Sep2024\n", ["6.5.0"], 1, 0, "6.5.0"),
        ("vasp.6.5.0.1 synthetic\n", ["6.5.0.1"], 1, 0, "6.5.0.1"),
        ("vasp.6.5.0+build7\n", [], 1, 1, None),
        ("vasp.6.5.0rc1\n", [], 1, 1, None),
        ("prefix_vasp.6.5.0\n", [], 0, 0, None),
        ("\n no version marker\n", [], 0, 0, None),
        ("vasp.6.5.0\nvasp.6.4.2\n", ["6.4.2", "6.5.0"], 2, 0, None),
        (
            "vasp.6.5.0\nvasp.6.5.0_ERROR_F01_VERSION_CANARY /synthetic/private/path\n",
            ["6.5.0"], 2, 1, None,
        ),
        ("vasp.\n", [], 1, 1, None),
    ],
)
def test_outcar_requires_complete_bounded_version_marker(
    tmp_path: Path,
    text: str,
    versions: list[str],
    marker_count: int,
    unrecognized_count: int,
    legacy_version: str | None,
) -> None:
    path = tmp_path / "OUTCAR"
    path.write_text(text, encoding="utf-8")
    parsed = parse_outcar(path)
    serialized = json.dumps(parsed, ensure_ascii=False)
    assert parsed["vasp_versions"] == versions
    assert parsed["vasp_version_marker_count"] == marker_count
    assert parsed["vasp_version_unrecognized_count"] == unrecognized_count
    assert parsed["vasp_version"] == legacy_version
    if unrecognized_count:
        assert "F01_VERSION_CANARY" not in serialized
        assert "/synthetic/private/path" not in serialized


@pytest.mark.parametrize(
    ("delimiter", "trailing"),
    [
        pytest.param("\t", "24Sep2024", id="ascii-tab"),
        pytest.param("\n", "24Sep2024", id="ascii-line-feed"),
        pytest.param("\v", "24Sep2024", id="ascii-vertical-tab"),
        pytest.param("\f", "24Sep2024", id="ascii-form-feed"),
        pytest.param("\r", "24Sep2024", id="ascii-carriage-return"),
        pytest.param(" ", "24Sep2024", id="ascii-space"),
        pytest.param(",", "24Sep2024", id="comma"),
        pytest.param(";", "24Sep2024", id="semicolon"),
        pytest.param("(", "24Sep2024", id="open-parenthesis"),
        pytest.param(")", "24Sep2024", id="close-parenthesis"),
        pytest.param("[", "24Sep2024", id="open-square-bracket"),
        pytest.param("]", "24Sep2024", id="close-square-bracket"),
        pytest.param("{", "24Sep2024", id="open-curly-bracket"),
        pytest.param("}", "24Sep2024", id="close-curly-bracket"),
        pytest.param("<", "24Sep2024", id="open-angle-bracket"),
        pytest.param(">", "24Sep2024", id="close-angle-bracket"),
        pytest.param("", "", id="end-of-input"),
    ],
)
def test_outcar_version_token_accepts_only_literal_reviewed_delimiters(
    tmp_path: Path, delimiter: str, trailing: str
) -> None:
    path = tmp_path / "OUTCAR"
    path.write_text(f"vasp.6.5.0{delimiter}{trailing}", encoding="utf-8")

    parsed = parse_outcar(path)

    assert parsed["vasp_versions"] == ["6.5.0"]
    assert parsed["vasp_version"] == "6.5.0"
    assert parsed["vasp_version_marker_count"] == 1
    assert parsed["vasp_version_unrecognized_count"] == 0


@pytest.mark.parametrize(
    "suffix",
    [
        pytest.param(":unreviewed-build", id="colon"),
        pytest.param("::unreviewed-build", id="repeated-colon"),
        pytest.param("+build7", id="plus-build"),
        pytest.param("-build7", id="hyphen-build"),
        pytest.param("!suffix", id="exclamation"),
        pytest.param("/suffix", id="slash"),
        pytest.param("_suffix", id="underscore"),
        pytest.param("=suffix", id="equals"),
        pytest.param("\u00a0suffix", id="non-ascii-space"),
    ],
)
def test_outcar_rejects_unlisted_attached_version_suffixes_without_echo(
    tmp_path: Path, suffix: str
) -> None:
    canary = "F01_V4_SUFFIX_CANARY"
    private_path = "/synthetic/private/path"
    path = tmp_path / "OUTCAR"
    path.write_text(f"vasp.6.5.0{suffix}{canary} {private_path}\n", encoding="utf-8")

    parsed = parse_outcar(path)
    serialized = json.dumps(parsed, ensure_ascii=False)

    assert parsed["vasp_versions"] == []
    assert parsed["vasp_version"] is None
    assert parsed["vasp_version_marker_count"] == 1
    assert parsed["vasp_version_unrecognized_count"] == 1
    assert canary not in serialized
    assert private_path not in serialized
    assert not parsed["warnings"]


def test_outcar_overlong_version_token_is_counted_without_echo(tmp_path: Path) -> None:
    canary = "F01_SYNTHETIC_PRIVATE_CANARY"
    path = tmp_path / "OUTCAR"
    path.write_text("vasp.6.5.0ERROR_" + canary * 8 + " /synthetic/private/path\n", encoding="utf-8")
    parsed = parse_outcar(path)
    serialized = json.dumps(parsed, ensure_ascii=False)
    assert parsed["vasp_versions"] == []
    assert parsed["vasp_version"] is None
    assert parsed["vasp_version_marker_count"] == 1
    assert parsed["vasp_version_unrecognized_count"] == 1
    assert canary not in serialized
    assert "/synthetic/private/path" not in serialized
    assert not parsed["warnings"]


def test_outcar_cr_only_run_headers_still_conflict(tmp_path: Path) -> None:
    path = tmp_path / "OUTCAR"
    path.write_bytes(b" vasp.6.5.0 24Sep2024\r vasp.6.4.2 24Sep2024\r")
    parsed = parse_outcar(path)
    assert parsed["vasp_versions"] == ["6.4.2", "6.5.0"]
    assert parsed["vasp_version"] is None
    assert parsed["vasp_version_marker_count"] == 2
    assert parsed["vasp_version_unrecognized_count"] == 0


def test_outcar_uses_run_header_not_body_version_references(tmp_path: Path) -> None:
    path = tmp_path / "OUTCAR"
    path.write_text(
        " vasp.6.5.0 16Dec24 (build Aug 10 2025 11:11:13) complex\n"
        "| own testing! More info at https://www.vasp.at/wiki/index.php/NCORE |\n"
        "   COPYR  = This file is part of the software VASP. Any use is reserved.\n"
        "   COPYR  = This file is part of the software VASP. Any use is reserved.\n"
        "   LCOMPAT=      F    compatible to vasp.4.4\n"
        "   GGA_COMPAT  = T    GGA compatible to vasp.4.4-vasp.4.6\n",
        encoding="utf-8",
    )
    parsed = parse_outcar(path)
    assert parsed["vasp_versions"] == ["6.5.0"]
    assert parsed["vasp_version"] == "6.5.0"
    assert parsed["vasp_version_marker_count"] == 1
    assert parsed["vasp_version_unrecognized_count"] == 0

    body_only = tmp_path / "OUTCAR-body-only"
    body_only.write_text(
        "https://www.vasp.at/wiki/index.php/NCORE\n"
        "COPYR = This file is part of the software VASP. Any use is reserved.\n"
        "LCOMPAT = F compatible to vasp.4.4\n"
        "GGA_COMPAT = T GGA compatible to vasp.4.4-vasp.4.6\n",
        encoding="utf-8",
    )
    parsed_body = parse_outcar(body_only)
    assert parsed_body["vasp_versions"] == []
    assert parsed_body["vasp_version"] is None
    assert parsed_body["vasp_version_marker_count"] == 0
    assert parsed_body["vasp_version_unrecognized_count"] == 0


@pytest.mark.parametrize(
    ("case_name", "raw", "expected"),
    [
        pytest.param(
            "clean",
            b" vasp.6.5.0 24Sep2024\n",
            {"version": "6.5.0", "versions": ["6.5.0"], "markers": 1, "unrecognized": 0},
            id="valid-ascii-header",
        ),
        pytest.param(
            "clean-crlf-header-and-energy",
            b" VASP.6.5.0 24Sep2024\r\n free energy TOTEN = -10.25 eV\r\n",
            {"version": "6.5.0", "versions": ["6.5.0"], "markers": 1, "unrecognized": 0, "energy": -10.25},
            id="legacy-crlf-text-compatibility",
        ),
        pytest.param(
            "invalid-standalone-suffix",
            b" vasp.6.5.0\xffF01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="invalid-standalone-byte-suffix",
        ),
        pytest.param(
            "invalid-continuation-suffix",
            b" vasp.6.5.0\xc2A F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="invalid-continuation-byte-suffix",
        ),
        pytest.param(
            "overlong-suffix",
            b" vasp.6.5.0\xc0\xaf F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="overlong-utf8-suffix",
        ),
        pytest.param(
            "truncated-suffix",
            b" vasp.6.5.0\xe2\x82",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="truncated-utf8-suffix",
        ),
        pytest.param(
            "invalid-internal-token",
            b" vasp.6.\xff5.0 F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="invalid-byte-in-numeric-token",
        ),
        pytest.param(
            "invalid-marker-interior",
            b" va\xffsp.6.5.0:F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="marker-assembled-only-after-ignore-decode",
        ),
        pytest.param(
            "invalid-byte-before-marker",
            b"\xffvasp.6.5.0 24Sep2024\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="undecodable-byte-adjacent-to-marker",
        ),
        pytest.param(
            "mixed-valid-invalid-suffix",
            b" vasp.6.5.0 24Sep2024\n vasp.6.5.0\xffF01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": ["6.5.0"], "markers": 2, "unrecognized": 1},
            id="valid-plus-invalid-suffix-marker",
        ),
        pytest.param(
            "mixed-valid-invalid-marker",
            b" vasp.6.5.0 24Sep2024\n va\xffsp.6.5.0:F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": ["6.5.0"], "markers": 2, "unrecognized": 1},
            id="valid-plus-byte-damaged-marker",
        ),
        pytest.param(
            "unicode-nbsp-suffix",
            b" vasp.6.5.0\xc2\xa0F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": None, "versions": [], "markers": 1, "unrecognized": 1},
            id="valid-utf8-nonascii-suffix",
        ),
        pytest.param(
            "unrelated-invalid-body",
            b" vasp.6.5.0 24Sep2024\n free energy TOTEN = -10.25 eV\n\xff F01_V5_RAW_CANARY /synthetic/private/v5\n",
            {"version": "6.5.0", "versions": ["6.5.0"], "markers": 1, "unrecognized": 0, "energy": -10.25},
            id="unrelated-invalid-body-compatibility",
        ),
    ],
)
def test_outcar_version_byte_view_preserves_undecodable_octets(
    tmp_path: Path, case_name: str, raw: bytes, expected: dict[str, Any]
) -> None:
    case_dir = tmp_path / "F01-v5-byte-parser-evidence" / case_name
    case_dir.mkdir(parents=True)
    input_path = case_dir / "OUTCAR"
    input_path.write_bytes(raw)
    parsed = parse_outcar(input_path)
    serialized = json.dumps(parsed, ensure_ascii=False)

    assert parsed["vasp_version"] == expected["version"]
    assert parsed["vasp_versions"] == expected["versions"]
    assert parsed["vasp_version_marker_count"] == expected["markers"]
    assert parsed["vasp_version_unrecognized_count"] == expected["unrecognized"]
    assert "F01_V5_RAW_CANARY" not in serialized
    assert "/synthetic/private/v5" not in serialized
    if "energy" in expected:
        assert parsed["free_energy_TOTEN_eV"] == expected["energy"]

    raw_hash = hashlib.sha256(raw).hexdigest()
    record = {
        "case": case_name,
        "input": {"path": str(input_path), "bytes": len(raw), "sha256": raw_hash, "hex": raw.hex()},
        "expected": expected,
        "observed": {
            "version": parsed["vasp_version"],
            "versions": parsed["vasp_versions"],
            "markers": parsed["vasp_version_marker_count"],
            "unrecognized": parsed["vasp_version_unrecognized_count"],
            "free_energy_TOTEN_eV": parsed["free_energy_TOTEN_eV"],
            "serialized_sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
        },
        "raw_canary_absent_from_serialized": "F01_V5_RAW_CANARY" not in serialized,
        "synthetic_fixture_only": True,
    }
    (case_dir / "case-result.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("marker_text", "expected_status", "expected_versions", "expected_unrecognized"),
    [
        ("vasp.6.5.0.1", "unsupported", ["6.5.0.1"], 0),
        ("vasp.6.5.0:unreviewed-build", "unrecognized", [], 1),
        ("vasp.6.5.0::unreviewed-build", "unrecognized", [], 1),
        (
            "vasp.6.5.0 24Sep2024\nvasp.6.5.0:unreviewed-build F01_RUNTIME_COLON_CANARY /synthetic/private/path",
            "unrecognized", ["6.5.0"], 1,
        ),
        ("vasp.6.4.2\nvasp.6.5.0", "conflicting", ["6.4.2", "6.5.0"], 0),
        (
            "vasp.6.5.0\nvasp.6.5.0_ERROR_F01_RUNTIME_CANARY /synthetic/private/path",
            "unrecognized", ["6.5.0"], 1,
        ),
        (
            "vasp.6.5.0ERROR_F01_RUNTIME_CANARY_" + "x" * 80,
            "unrecognized", [], 1,
        ),
    ],
)
def test_runtime_version_uncertainty_never_activates_conditional_rules(
    config: Config,
    tmp_path: Path,
    marker_text: str,
    expected_status: str,
    expected_versions: list[str],
    expected_unrecognized: int,
) -> None:
    root = tmp_path / "synthetic-version"
    root.mkdir()
    for name, encut in (("calc-a", 400), ("calc-b", 520)):
        calc = write_calc(root, name, encut=encut)
        outcar = calc / "OUTCAR"
        lines = [line for line in outcar.read_text(encoding="utf-8").splitlines() if "vasp." not in line.lower()]
        outcar.write_text(marker_text + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    assert result.status.value == "unknown"
    assert result.data["comparability"] == "unknown"
    for item in result.data["calculations"]:
        evidence = item["version_evidence"]
        assert evidence["status"] == expected_status
        assert evidence["reported_versions"] == expected_versions
        assert evidence["unrecognized_marker_count"] == expected_unrecognized
    assert not any(
        check["status"] == "not_applicable" and check["code"].startswith("applicability.")
        for check in result.data["checks"]
    )
    assert [point["encut_eV"] for point in result.data["scan_points"]] == [400.0, 520.0]
    serialized = json.dumps(result.to_jsonable(), ensure_ascii=False)
    assert "F01_RUNTIME_CANARY" not in serialized
    assert "/synthetic/private/path" not in serialized


def test_runtime_version_evidence_ignores_outcar_body_references(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "synthetic-header-only"
    root.mkdir()
    header = " vasp.6.5.0 16Dec24 (build Aug 10 2025 11:11:13) complex\n"
    body = (
        "| own testing! More info at https://www.vasp.at/wiki/index.php/NCORE |\n"
        "   COPYR  = This file is part of the software VASP. Any use is reserved.\n"
        "   COPYR  = This file is part of the software VASP. Any use is reserved.\n"
        "   LCOMPAT=      F    compatible to vasp.4.4\n"
        "   GGA_COMPAT  = T    GGA compatible to vasp.4.4-vasp.4.6\n"
    )
    for name, encut in (("calc-a", 400), ("calc-b", 520)):
        calc = write_calc(root, name, encut=encut)
        outcar = calc / "OUTCAR"
        lines = [line for line in outcar.read_text(encoding="utf-8").splitlines() if "vasp." not in line.lower()]
        outcar.write_text(header + body + "\n".join(lines) + "\n", encoding="utf-8")
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    for item in result.data["calculations"]:
        evidence = item["version_evidence"]
        assert evidence["status"] == "observed_supported"
        assert evidence["reported_versions"] == ["6.5.0"]
        assert evidence["marker_count"] == 1
        assert evidence["unrecognized_marker_count"] == 0
    assert [point["encut_eV"] for point in result.data["scan_points"]] == [400.0, 520.0]


@pytest.mark.parametrize(
    ("title_order", "mapping_is_known"),
    [(("Si", "O"), True), (("O", "Si"), False)],
)
def test_runtime_active_u_scan_uses_serialized_ordered_titel_mapping(
    config: Config, tmp_path: Path, title_order: tuple[str, str], mapping_is_known: bool
) -> None:
    root = tmp_path / "synthetic-active-u"
    root.mkdir()
    _write_two_species_u_calc(root, "calc-a", encut=400, title_order=title_order)
    _write_two_species_u_calc(root, "calc-b", encut=520, title_order=title_order)
    result = workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose="encut_convergence",
    )
    assert [point["encut_eV"] for point in result.data["scan_points"]] == [400.0, 520.0]
    mapping_unknowns = [item for item in result.data["unknowns"] if item["code"] == "u_array_species_mapping"]
    if mapping_is_known:
        assert result.data["comparability"] == "partially_comparable"
        assert result.data["evidence_grade"] == "CONDITIONALLY_USABLE"
        assert not mapping_unknowns
    else:
        assert result.data["comparability"] == "unknown"
        assert result.data["evidence_grade"] != "CONDITIONALLY_USABLE"
        assert len(mapping_unknowns) == 2
        assert not any(item["code"] == "parameter.LDAUU" for item in result.data["conflicts"])
