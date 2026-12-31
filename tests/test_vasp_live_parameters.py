from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.plugins.vasp import services as vasp_services


def write_calc(
    root: Path,
    name: str,
    *,
    version: str = "6.5.0",
    precision: str = "Accurate",
    encut: int = 400,
    ispin: int = 1,
    lhfcalc: bool = False,
    include_lhfcalc: bool = True,
    include_outcar_step_header: bool = False,
    extra_tags: tuple[str, ...] = (),
) -> Path:
    calc = root / name
    calc.mkdir(parents=True)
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
    lhfcalc_line = f"LHFCALC = {'.TRUE.' if lhfcalc else '.FALSE.'}\n" if include_lhfcalc else ""
    incar = f"""ENCUT = {encut}
GGA = PE
{lhfcalc_line}LDAU = .FALSE.
NELECT = 8
ISPIN = {ispin}
LSORBIT = .FALSE.
LNONCOLLINEAR = .FALSE.
SAXIS = 0 0 1
NUPDOWN = 0
ISMEAR = 0
SIGMA = 0.05
ICHARG = 2
NELM = 60
EDIFF = 1e-6
PREC = {precision}
LREAL = .FALSE.
ALGO = Normal
ADDGRID = .TRUE.
LASPH = .TRUE.
LMAXMIX = 4
NSW = 0
IBRION = -1
ISIF = 2
"""
    if extra_tags:
        incar += "\n".join(extra_tags) + "\n"
    if include_outcar_step_header:
        outcar = f""" vasp.{version}
 NIONS = 2
 Iteration 1(1)
 aborting loop because EDIFF is reached
 FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)
 free  energy   TOTEN  =      -10.00000000 eV
 energy  without entropy=    -10.00000000  energy(sigma->0) =    -10.00000000
 Elapsed time (sec): 1.0
 General timing and accounting informations for this job:
"""
    else:
        outcar = f""" vasp.{version}
 NIONS = 2
 aborting loop because EDIFF is reached
 Elapsed time (sec): 1.0
 General timing and accounting informations for this job:
 free  energy   TOTEN  =      -10.00000000 eV
 energy  without entropy=    -10.00000000  energy(sigma->0) =    -10.00000000
"""
    (calc / "POSCAR").write_text(poscar, encoding="utf-8")
    (calc / "CONTCAR").write_text(poscar, encoding="utf-8")
    (calc / "INCAR").write_text(incar, encoding="utf-8")
    (calc / "KPOINTS").write_text("Synthetic mesh\n0\nGamma\n2 2 2\n0 0 0\n", encoding="utf-8")
    (calc / "OUTCAR").write_text(outcar, encoding="utf-8")
    (calc / "OSZICAR").write_text(" 1 F= -10.00000000 E0= -10.00000000 d E = 0.0\n", encoding="utf-8")
    (calc / "POTCAR").write_text("TITEL = PAW_PBE Si 05Jan2001\nENMAX = 245.345\n", encoding="utf-8")
    (calc / "vasprun.xml").write_text("<modeling/>", encoding="utf-8")
    return calc


def compare(
    config: Config,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    xml_parameters: dict[str, dict[str, Any]],
    *,
    purpose: str = "settings_audit",
    xml_ionic_steps: list[dict[str, Any]] | None = None,
) -> Any:
    def parse_xml(path: Path) -> dict[str, Any]:
        return {
            "status": "ok",
            "parameters": xml_parameters.get(path.parent.name, {}),
            "ionic_steps": list(xml_ionic_steps or ()),
            "structures": [],
        }

    monkeypatch.setattr(vasp_services, "parse_vasprun", parse_xml)
    WorkspaceRegistry(config).add(name="synthetic", path=root, workspace_id="project")
    return Workbench(config=config).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-a", "calc-b"],
        purpose=purpose,
    )


def codes(items: list[dict[str, Any]]) -> set[str]:
    return {item["code"] for item in items}


def default_pbe_xc_xml() -> dict[str, Any]:
    return {
        "GGA": "Pe",
        "LHFCALC": False,
        "XC_C": 1,
        "ALDAX": 1.0,
        "ALDAC": 1.0,
        "AGGAX": 1.0,
        "AGGAC": 1.0,
        "AMGGAX": 1.0,
        "AMGGAC": 1.0,
    }


def test_runtime_prec_xml_abbreviation_is_an_exact_alias(config: Config, tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    result = compare(config, root, monkeypatch, {"calc-a": {"PREC": "Accura"}, "calc-b": {"PREC": "Accura"}})

    assert "source_disagreement.PREC" not in codes(result.data["conflicts"])
    assert "parameter.PREC" not in codes(result.data["conflicts"])
    evidence = result.data["calculations"][0]["parameter_evidence"]["PREC"]
    assert evidence["incar_request"]["value"] == "Accurate"
    assert evidence["xml_reported"]["value"] == "Accura"
    assert evidence["source_agreement"] == "agree"


def test_runtime_prec_alias_does_not_merge_distinct_precision_levels(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a", precision="Accurate")
    write_calc(root, "calc-b", precision="Normal")
    result = compare(config, root, monkeypatch, {"calc-a": {"PREC": "Accura"}, "calc-b": {"PREC": "Normal"}})

    assert "source_disagreement.PREC" not in codes(result.data["conflicts"])
    assert any(item["code"] == "parameter.PREC" and item["input_indices"] == [1, 2] for item in result.data["conflicts"])


def test_runtime_reports_version_bound_inactive_defaults_and_metagga_branch(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    extra = ("IVDW = 0", "EFIELD = 0.0", "I_CONSTRAINED_M = 0")
    write_calc(root, "calc-a", extra_tags=extra)
    write_calc(root, "calc-b", extra_tags=extra)
    xml = {
        name: {
            "GGA": "Pe",
            "IVDW": 0.0,
            "LUSE_VDW": False,
            "EFIELD": 0.0,
            "LDIPOL": False,
            "IDIPOL": 0,
            "MAGMOM": [1.0, 1.0],
            "ISPIN": 1,
            "LSORBIT": False,
            "LNONCOLLINEAR": False,
        }
        for name in ("calc-a", "calc-b")
    }

    result = compare(config, root, monkeypatch, xml)
    checks = {(item["code"], item["status"]) for item in result.data["checks"]}

    for key in ("METAGGA", "IVDW", "LUSE_VDW", "EFIELD", "LDIPOL", "IDIPOL", "I_CONSTRAINED_M", "MAGMOM"):
        assert (f"applicability.{key}", "not_applicable") in checks
        assert f"unsupported_parameter.{key}" not in codes(result.data["unknowns"])
    magmom = result.data["calculations"][0]["parameter_evidence"]["MAGMOM"]
    assert magmom["incar_request"]["present"] is False
    assert magmom["incar_request"]["read_status"] == "parsed"


def test_runtime_keeps_active_parameters_and_source_conflicts_visible(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    active = (
        "METAGGA = SCAN",
        "IVDW = 12",
        "EFIELD = 0.2",
        "LDIPOL = .TRUE.",
        "IDIPOL = 3",
        "I_CONSTRAINED_M = 1",
    )
    write_calc(root, "calc-a", extra_tags=active)
    write_calc(root, "calc-b", extra_tags=active)
    xml = {
        name: {
            "LUSE_VDW": True,
            "LDIPOL": True,
            "IDIPOL": 3,
            "MAGMOM": [2.0, 2.0],
            "ISPIN": 1,
            "LSORBIT": False,
            "LNONCOLLINEAR": False,
        }
        for name in ("calc-a", "calc-b")
    }

    result = compare(config, root, monkeypatch, xml)

    for key in ("IVDW", "LUSE_VDW", "EFIELD", "LDIPOL", "IDIPOL", "I_CONSTRAINED_M", "MAGMOM"):
        assert f"unsupported_parameter.{key}" in codes(result.data["unknowns"])
    assert any(item["code"] == "parameter.METAGGA" and item["status"] == "consistent" for item in result.data["checks"])
    assert not any(
        item["code"] == "applicability.METAGGA" and item["status"] == "not_applicable"
        for item in result.data["checks"]
    )


def test_runtime_keeps_true_source_disagreement_for_inactive_candidate_fields(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a", extra_tags=("EFIELD = 0.0",))
    write_calc(root, "calc-b", extra_tags=("EFIELD = 0.0",))
    xml = {name: {"EFIELD": 0.2} for name in ("calc-a", "calc-b")}

    result = compare(config, root, monkeypatch, xml)

    assert "source_disagreement.EFIELD" in codes(result.data["conflicts"])
    assert "unsupported_parameter.EFIELD" in codes(result.data["unknowns"])


def test_runtime_does_not_suppress_default_magmoms_when_spin_is_active(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a", ispin=2)
    write_calc(root, "calc-b", ispin=2)
    xml = {
        name: {"ISPIN": 2, "LSORBIT": False, "LNONCOLLINEAR": False, "MAGMOM": [1.0, 1.0]}
        for name in ("calc-a", "calc-b")
    }

    result = compare(config, root, monkeypatch, xml)

    assert "unsupported_parameter.MAGMOM" in codes(result.data["unknowns"])
    assert not any(
        item["code"] == "applicability.MAGMOM" and item["status"] == "not_applicable"
        for item in result.data["checks"]
    )


def test_runtime_does_not_infer_inactive_defaults_for_unknown_vasp_version(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    extra = ("IVDW = 0", "EFIELD = 0.0", "I_CONSTRAINED_M = 0")
    write_calc(root, "calc-a", version="6.4.99", extra_tags=extra)
    write_calc(root, "calc-b", version="6.4.99", extra_tags=extra)
    xml = {
        name: {"GGA": "Pe", "LUSE_VDW": False, "LDIPOL": False, "IDIPOL": 0}
        for name in ("calc-a", "calc-b")
    }

    result = compare(config, root, monkeypatch, xml)

    assert any(item["code"] == "version.branch" and item["reason"] == "version_unsupported" for item in result.data["unknowns"])
    assert "unsupported_parameter.IVDW" in codes(result.data["unknowns"])
    assert "applicability.METAGGA" in codes(result.data["unknowns"])
    assert not any(item["code"] == "applicability.IVDW" and item["status"] == "not_applicable" for item in result.data["checks"])


def test_runtime_requires_a_hashed_parsed_incar_to_prove_metagga_absence(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    first = write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    (first / "INCAR").unlink()
    xml = {name: {"GGA": "Pe"} for name in ("calc-a", "calc-b")}

    result = compare(config, root, monkeypatch, xml)

    assert "applicability.METAGGA" in codes(result.data["unknowns"])
    assert not any(
        item["code"] == "applicability.METAGGA"
        and item["status"] == "not_applicable"
        and item["input_indices"] == [1]
        for item in result.data["checks"]
    )
    source = result.data["calculations"][0]["parameter_evidence"]["METAGGA"]["incar_request"]
    assert source["read_status"] == "missing"
    assert source["sha256"] is None


def test_runtime_custom_xc_blocks_metagga_not_applicable_inference(config: Config, tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a", extra_tags=("XC = PE",))
    write_calc(root, "calc-b", extra_tags=("XC = PE",))
    xml = {name: {"GGA": "Pe"} for name in ("calc-a", "calc-b")}

    result = compare(config, root, monkeypatch, xml)

    assert "applicability.METAGGA" in codes(result.data["unknowns"])
    assert "unsupported_parameter.XC" in codes(result.data["unknowns"])
    assert not any(
        item["code"] == "applicability.METAGGA"
        and item["status"] == "not_applicable"
        and item["input_indices"] == [1]
        for item in result.data["checks"]
    )


def test_runtime_accepts_only_complete_default_scalar_pbe_xc_coefficients(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a")
    write_calc(root, "calc-b")
    xml = {name: default_pbe_xc_xml() for name in ("calc-a", "calc-b")}

    result = compare(config, root, monkeypatch, xml)

    checks = {(item["code"], item["status"]) for item in result.data["checks"]}
    assert ("applicability.METAGGA", "not_applicable") in checks
    assert ("applicability.XC_C", "not_applicable") in checks
    assert "applicability.METAGGA" not in codes(result.data["unknowns"])
    assert "unsupported_parameter.XC_C" not in codes(result.data["unknowns"])


@pytest.mark.parametrize(
    ("requested", "reported", "expected_unknown", "expected_conflict"),
    [(None, 1.0, False, False), (0.55, None, True, False), (None, 0.55, True, False), (0.55, 1.0, True, True)],
)
def test_runtime_checks_xc_scaling_without_xc_c(
    config: Config, tmp_path: Path, monkeypatch, requested, reported, expected_unknown, expected_conflict,
) -> None:
    root = tmp_path / "calculations"
    extra_tags = (f"ALDAC = {requested}",) if requested is not None else ()
    write_calc(root, "calc-a", extra_tags=extra_tags)
    write_calc(root, "calc-b")
    xml = {name: {"GGA": "Pe", "LHFCALC": False} for name in ("calc-a", "calc-b")}
    if reported is not None:
        xml["calc-a"]["ALDAC"] = reported

    result = compare(config, root, monkeypatch, xml)

    unknowns = codes(result.data["unknowns"])
    conflicts = codes(result.data["conflicts"])
    assert ("unsupported_parameter.ALDAC" in unknowns) is expected_unknown
    assert ("applicability.METAGGA" in unknowns) is expected_unknown
    assert ("source_disagreement.ALDAC" in conflicts) is expected_conflict


@pytest.mark.parametrize(
    "case",
    [
        "nonunit",
        "nonunit_scale",
        "array",
        "boolean",
        "explicit_request",
        "explicit_xc_request",
        "hybrid",
        "custom_xc",
        "missing_scale",
        "unknown_version",
        "pre_xc_version",
    ],
)
def test_runtime_keeps_xc_c_unknown_outside_default_pbe_projection(
    config: Config,
    tmp_path: Path,
    monkeypatch,
    case: str,
) -> None:
    root = tmp_path / "calculations"
    extra_tags = ("XC_C = 1",) if case == "explicit_request" else ()
    if case == "explicit_xc_request":
        extra_tags = ("XC = PE",)
    lhfcalc = case == "hybrid"
    version = {"unknown_version": "6.4.99", "pre_xc_version": "6.4.2"}.get(case, "6.5.0")
    write_calc(root, "calc-a", version=version, extra_tags=extra_tags, lhfcalc=lhfcalc)
    write_calc(root, "calc-b", version=version, extra_tags=extra_tags, lhfcalc=lhfcalc)
    xml = {name: default_pbe_xc_xml() for name in ("calc-a", "calc-b")}
    if case == "nonunit":
        xml["calc-a"]["XC_C"] = 0.75
        xml["calc-b"]["XC_C"] = 0.75
    elif case == "nonunit_scale":
        xml["calc-a"]["AGGAX"] = 0.85
        xml["calc-b"]["AGGAX"] = 0.85
    elif case == "array":
        xml["calc-a"]["XC_C"] = [1.0]
        xml["calc-b"]["XC_C"] = [1.0]
    elif case == "boolean":
        xml["calc-a"]["XC_C"] = True
        xml["calc-b"]["XC_C"] = True
    elif case == "hybrid":
        xml["calc-a"]["LHFCALC"] = True
        xml["calc-b"]["LHFCALC"] = True
    elif case == "custom_xc":
        xml["calc-a"]["XC"] = "PE"
        xml["calc-b"]["XC"] = "PE"
    elif case == "missing_scale":
        del xml["calc-a"]["AMGGAC"]
        del xml["calc-b"]["AMGGAC"]

    result = compare(config, root, monkeypatch, xml)

    assert "unsupported_parameter.XC_C" in codes(result.data["unknowns"])
    assert "applicability.METAGGA" in codes(result.data["unknowns"])


def test_runtime_preserves_explicit_xc_c_source_conflict(
    config: Config, tmp_path: Path, monkeypatch,
) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a", extra_tags=("XC_C = 0.5",))
    write_calc(root, "calc-b", extra_tags=("XC_C = 0.5",))
    xml = {name: default_pbe_xc_xml() for name in ("calc-a", "calc-b")}

    result = compare(config, root, monkeypatch, xml)

    assert "source_disagreement.XC_C" in codes(result.data["conflicts"])
    assert "unsupported_parameter.XC_C" in codes(result.data["unknowns"])
    assert "applicability.METAGGA" in codes(result.data["unknowns"])


@pytest.mark.parametrize("version", ["6.4.3", "6.5.0"])
def test_runtime_accepts_default_pbe_xc_projection_when_lhfcalc_omitted_in_incar(
    config: Config, tmp_path: Path, monkeypatch, version: str,
) -> None:
    root = tmp_path / "calculations"
    write_calc(root, "calc-a", version=version, encut=300, include_lhfcalc=False, include_outcar_step_header=True)
    write_calc(root, "calc-b", version=version, encut=400, include_lhfcalc=False, include_outcar_step_header=True)
    xml = {name: default_pbe_xc_xml() for name in ("calc-a", "calc-b")}

    result = compare(
        config,
        root,
        monkeypatch,
        xml,
        purpose="encut_convergence",
        xml_ionic_steps=[
            {
                "ionic_step": 1,
                "free_energy_TOTEN_eV": -10.0,
                "energy_without_entropy_eV": -10.0,
                "energy_sigma_to_zero_eV": -10.0,
            }
        ],
    )

    assert result.data["policy_version"] == "vasp-comparison-r1.10"
    assert result.data["conflicts"] == []
    checks = {(item["code"], item["status"]) for item in result.data["checks"]}
    unknowns = codes(result.data["unknowns"])
    for key in ("METAGGA", "XC_C", "ALDAX", "ALDAC", "AGGAX", "AGGAC", "AMGGAX", "AMGGAC"):
        assert (f"applicability.{key}", "not_applicable") in checks
        assert f"unsupported_parameter.{key}" not in unknowns
    assert "applicability.METAGGA" not in unknowns
    assert result.data["comparability"] == "partially_comparable"
    assert result.data["evidence_grade"] == "CONDITIONALLY_USABLE"


@pytest.mark.parametrize(
    "case",
    [
        "xml_missing_lhfcalc",
        "xml_hybrid_true",
        "missing_incar",
        "incar_hybrid_conflict",
        "incar_invalid_lhfcalc",
        "pre_xc_version",
    ],
)
def test_runtime_rejects_omitted_lhfcalc_xc_projection_without_bound_evidence(
    config: Config, tmp_path: Path, monkeypatch, case: str,
) -> None:
    root = tmp_path / "calculations"
    version = "6.4.2" if case == "pre_xc_version" else "6.4.3"
    include_lhfcalc = case == "incar_hybrid_conflict"
    lhfcalc = case == "incar_hybrid_conflict"
    extra_tags = ("LHFCALC = garbage",) if case == "incar_invalid_lhfcalc" else ()
    first = write_calc(
        root,
        "calc-a",
        version=version,
        include_lhfcalc=include_lhfcalc,
        lhfcalc=lhfcalc,
        extra_tags=extra_tags,
    )
    write_calc(
        root,
        "calc-b",
        version=version,
        include_lhfcalc=include_lhfcalc,
        lhfcalc=lhfcalc,
        extra_tags=extra_tags,
    )
    if case == "missing_incar":
        (first / "INCAR").unlink()
    xml = {name: default_pbe_xc_xml() for name in ("calc-a", "calc-b")}
    if case == "xml_missing_lhfcalc":
        del xml["calc-a"]["LHFCALC"]
        del xml["calc-b"]["LHFCALC"]
    elif case == "xml_hybrid_true":
        xml["calc-a"]["LHFCALC"] = True
        xml["calc-b"]["LHFCALC"] = True

    result = compare(config, root, monkeypatch, xml)

    unknowns = codes(result.data["unknowns"])
    assert "applicability.METAGGA" in unknowns
    assert "unsupported_parameter.XC_C" in unknowns
    if case in {"incar_hybrid_conflict", "incar_invalid_lhfcalc"}:
        assert "source_disagreement.LHFCALC" in codes(result.data["conflicts"])


@pytest.mark.parametrize(
    ("lreal_a", "lreal_b"),
    [
        ("Auto", "Auto"),
        ("Auto", "A"),
        ("auto", "AUTO"),
        ("On", "On"),
        ("On", "O"),
    ],
)
def test_runtime_lreal_auto_on_xml_true_projection_preserves_incar_mode(
    config: Config, tmp_path: Path, monkeypatch, lreal_a: str, lreal_b: str,
) -> None:
    root = tmp_path / "calculations"
    for name, value in (("calc-a", lreal_a), ("calc-b", lreal_b)):
        calc = write_calc(root, name)
        incar_text = (calc / "INCAR").read_text(encoding="utf-8").replace("LREAL = .FALSE.", f"LREAL = {value}")
        (calc / "INCAR").write_text(incar_text, encoding="utf-8")

    result = compare(config, root, monkeypatch, {"calc-a": {"LREAL": True}, "calc-b": {"LREAL": True}})

    assert "source_disagreement.LREAL" not in codes(result.data["conflicts"])
    assert "parameter.LREAL" not in codes(result.data["conflicts"])
    ev_a = result.data["calculations"][0]["parameter_evidence"]["LREAL"]
    assert ev_a["source_agreement"] == "agree"
    assert ev_a["xml_reported"]["value"] is True
    assert ev_a["comparison_value"]["selected_source"] == "INCAR"


@pytest.mark.parametrize(
    ("lreal_a", "xml_a", "lreal_b", "xml_b", "expected_conflict"),
    [
        ("Auto", False, "Auto", False, "source_disagreement.LREAL"),
        (".FALSE.", True, ".FALSE.", True, "source_disagreement.LREAL"),
        ("Bogus", True, "Bogus", True, "source_disagreement.LREAL"),
        ("Auto", True, "On", True, "parameter.LREAL"),
        ("Auto", True, ".TRUE.", True, "parameter.LREAL"),
        ("Auto", True, None, True, "parameter.LREAL"),
    ],
)
def test_runtime_lreal_projection_fails_closed_on_conflicts_and_mode_mismatches(
    config: Config,
    tmp_path: Path,
    monkeypatch,
    lreal_a: str,
    xml_a: bool,
    lreal_b: str | None,
    xml_b: bool,
    expected_conflict: str,
) -> None:
    root = tmp_path / "calculations"
    for name, value in (("calc-a", lreal_a), ("calc-b", lreal_b)):
        calc = write_calc(root, name)
        lines = [line for line in (calc / "INCAR").read_text(encoding="utf-8").splitlines() if not line.startswith("LREAL")]
        if value is not None:
            lines.append(f"LREAL = {value}")
        (calc / "INCAR").write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = compare(config, root, monkeypatch, {"calc-a": {"LREAL": xml_a}, "calc-b": {"LREAL": xml_b}})

    assert expected_conflict in codes(result.data["conflicts"])
    if expected_conflict == "parameter.LREAL":
        assert "source_disagreement.LREAL" not in codes(result.data["conflicts"])


@pytest.mark.parametrize(
    ("oszicar_e0", "xml_e0", "expected_status", "expected_oszi_tol", "expected_res"),
    [
        ("-.11992068E+04", -1199.20682649, "aligned_agree", 5.001e-5, 1e-4),
        ("-.11992069E+04", -1199.20682649, "contradictory", 5.001e-5, 1e-4),
        ("-1.2E+03", -1199.20682649, "contradictory", 1e-5, None),
        ("-1.199207E+03", -1199.20682649, "contradictory", 1e-5, None),
        ("-.11992068E+04", -1199.20680649, "contradictory", 5.001e-5, 1e-4),
    ],
)
def test_oszicar_e168_printed_resolution_keeps_outcar_xml_strict(
    config: Config,
    tmp_path: Path,
    monkeypatch,
    oszicar_e0: str,
    xml_e0: float,
    expected_status: str,
    expected_oszi_tol: float,
    expected_res: float | None,
) -> None:
    root = tmp_path / "calculations"
    outcar_e = -1199.20682649
    for name in ("calc-a", "calc-b"):
        calc = write_calc(root, name, include_outcar_step_header=True)
        outcar_text = (calc / "OUTCAR").read_text(encoding="utf-8").replace("-10.00000000", f"{outcar_e:.8f}")
        (calc / "OUTCAR").write_text(outcar_text, encoding="utf-8")
        (calc / "OSZICAR").write_text(
            f" 1 F= -.11992068E+04 E0= {oszicar_e0} d E =-.304326E-01\n",
            encoding="utf-8",
        )

    result = compare(
        config,
        root,
        monkeypatch,
        {"calc-a": {}, "calc-b": {}},
        xml_ionic_steps=[
            {
                "ionic_step": 1,
                "free_energy_TOTEN_eV": outcar_e,
                "energy_without_entropy_eV": outcar_e,
                "energy_sigma_to_zero_eV": xml_e0,
            }
        ],
    )

    evidence = result.data["calculations"][0]["energy_evidence"]["energy_sigma_to_zero_eV"]
    alignment = evidence["alignment"]
    assert alignment["tolerance_eV"] == pytest.approx(1e-5)
    assert alignment["status"] == expected_status

    oszi_obs = [obs for obs in evidence["observations"] if obs["role"] == "OSZICAR"][0]
    if expected_res is None:
        assert "printed_resolution_eV" not in oszi_obs
    else:
        assert oszi_obs["printed_resolution_eV"] == pytest.approx(expected_res)

    by_pair = {(row["left_source"], row["right_source"]): row for row in alignment["comparisons"]}
    outcar_xml = by_pair[("OUTCAR", "vasprun.xml")]
    assert outcar_xml["effective_tolerance_eV"] == pytest.approx(1e-5)
    if xml_e0 != outcar_e:
        assert outcar_xml["relation"] == "contradictory"
    else:
        assert outcar_xml["relation"] == "aligned_agree"
    assert by_pair[("OUTCAR", "OSZICAR")]["effective_tolerance_eV"] == pytest.approx(expected_oszi_tol)
    assert by_pair[("OSZICAR", "vasprun.xml")]["effective_tolerance_eV"] == pytest.approx(expected_oszi_tol)
