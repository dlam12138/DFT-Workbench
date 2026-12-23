from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.plugins.vasp.parser.electronic_common import iter_outcar_parameter_fields
from dft_workbench.plugins.vasp.stage_handoff import _parse_outcar_parameter_value

POSCAR = """Si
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

KPOINTS = """Automatic mesh
0
Gamma
4 4 4
0 0 0
"""

MODEL_SETTINGS = """ENCUT = 520
ISPIN = 1
LNONCOLLINEAR = .FALSE.
LSORBIT = .FALSE.
ICHARG = 2
GGA = PE
LDAU = .FALSE.
ISMEAR = 0
SIGMA = 0.05
IBRION = 2
ISIF = 3
"""


def _outcar(*, nsw: int = 60, ispin: int = 1, converged: bool = True, ionic: bool = True) -> str:
    electronic = " EDIFF is reached\n" if converged else " aborting loop because NELM was reached\n"
    reached_accuracy = " reached required accuracy - stopping structural energy minimisation\n" if ionic else ""
    return (
        " vasp.6.5.0 15Apr\n"
        f" NSW = {nsw}\n"
        " IBRION = 2\n"
        f" ISPIN = {ispin}\n"
        " LNONCOLLINEAR = .FALSE.\n"
        " LSORBIT = .FALSE.\n"
        " ICHARG = 2\n"
        " GGA = PE\n"
        " LDAU = .FALSE.\n"
        " ISMEAR = 0\n"
        + electronic
        + reached_accuracy
        + " General timing and accounting informations for this job:\n"
    )


def _make_calc(
    root: Path,
    name: str,
    *,
    static: bool,
    report: bool,
    source_nsw: int = 60,
    outcar_ispin: int = 1,
    electronic_converged: bool = True,
    ionic_converged: bool = True,
) -> Path:
    calculation = root / name
    calculation.mkdir(parents=True)
    (calculation / "POSCAR").write_text(POSCAR, encoding="utf-8")
    (calculation / "INCAR").write_text(
        MODEL_SETTINGS + f"NSW = {0 if static else source_nsw}\n", encoding="utf-8"
    )
    (calculation / "KPOINTS").write_text(KPOINTS, encoding="utf-8")
    if name == "relax":
        (calculation / "CONTCAR").write_text(POSCAR, encoding="utf-8")
    if report:
        nsw = 0 if static else source_nsw
        (calculation / "OUTCAR").write_text(
            _outcar(
                nsw=nsw,
                ispin=outcar_ispin,
                converged=electronic_converged,
                ionic=ionic_converged or static,
            ),
            encoding="utf-8",
        )
        if name == "relax":
            if source_nsw <= 2 and not ionic_converged:
                records = "".join(
                    f" {step} F= -10.0 E0= -10.0 d E =-0.1\n" for step in range(1, source_nsw + 1)
                )
                (calculation / "OSZICAR").write_text(records, encoding="utf-8")
            else:
                (calculation / "OSZICAR").write_text(" 1 F= -10.0 E0= -10.0 d E =-0.1\n", encoding="utf-8")
    return calculation


def _setup(
    config: Config,
    tmp_path: Path,
    *,
    target_report: bool = False,
    source_nsw: int = 60,
    electronic_converged: bool = True,
    ionic_converged: bool = True,
) -> tuple[Workbench, Path, Path]:
    source_root = tmp_path / "inbox"
    target_root = tmp_path / "slurm-results"
    source_root.mkdir()
    target_root.mkdir()
    _make_calc(
        source_root,
        "relax",
        static=False,
        report=True,
        source_nsw=source_nsw,
        electronic_converged=electronic_converged,
        ionic_converged=ionic_converged,
    )
    _make_calc(target_root, "static", static=True, report=target_report)
    registry = WorkspaceRegistry(config)
    registry.add(name="inbox", path=source_root, workspace_id="inbox")
    registry.add(name="Slurm results", path=target_root, workspace_id="slurm-results")
    return Workbench(config=config), source_root, target_root


def _params() -> dict[str, str]:
    return {
        "source_workspace_id": "inbox",
        "source_calculation_path": "relax",
        "target_workspace_id": "slurm-results",
        "target_calculation_path": "static",
    }


def _call(workbench: Workbench, **extra):
    return workbench.call("vasp.check_stage_handoff", **(_params() | extra))


def _mcp_payload(home: Path, arguments: dict) -> dict:
    env = os.environ.copy()
    env["DFTW_HOME"] = str(home)
    process = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1"},
            },
        }) + "\n")
        process.stdin.flush()
        process.stdout.readline()
        process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized","params":{}}\n')
        process.stdin.write(json.dumps({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "vasp_check_stage_handoff", "arguments": arguments},
        }) + "\n")
        process.stdin.flush()
        response = json.loads(process.stdout.readline())["result"]
        assert response["isError"] is False
        return json.loads(response["content"][0]["text"])
    finally:
        if process.stdin:
            process.stdin.close()
        process.wait(timeout=20)
        if process.stderr:
            process.stderr.close()


@pytest.mark.parametrize("target_report", [False, True], ids=["input-only-target", "executed-target"])
def test_stage_handoff_match_across_workspaces(config: Config, tmp_path: Path, target_report: bool) -> None:
    workbench, _, _ = _setup(config, tmp_path, target_report=target_report)

    result = _call(workbench)

    assert result.data["verdict"] == "match"
    assert result.data["structure_handoff"]["byte_equal"] is True
    assert result.data["source_convergence"]["electronic"]["status"] == "converged"
    assert result.data["source_convergence"]["ionic"]["status"] == "converged"
    assert result.data["source_convergence"]["job_completed"]["status"] == "converged"
    assert result.data["target_stage_role"] == "static"
    assert result.data["source_calculation"]["workspace_id"] != result.data["target_calculation"]["workspace_id"]
    assert result.data["parameter_checks"]["NSW"]["status"] == "expected_stage_change"
    assert result.data["parameter_checks"]["KPOINTS"]["target_evidence"] == "kpoints_file"
    if not target_report:
        assert "requested_parameter_evidence_only" in result.warnings


@pytest.mark.parametrize("difference", ["single_byte", "line_endings"])
def test_structure_handoff_requires_byte_identity(config: Config, tmp_path: Path, difference: str) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_poscar = target_root / "static" / "POSCAR"
    content = target_poscar.read_bytes()
    if difference == "single_byte":
        content = content.replace(b"5.43", b"5.44", 1)
    else:
        content = content.replace(b"\r\n", b"\n") if b"\r\n" in content else content.replace(b"\n", b"\r\n")
    target_poscar.write_bytes(content)

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert result.data["structure_handoff"]["byte_equal"] is False
    if difference == "line_endings":
        assert "line_ending_difference_detected" in result.warnings
        assert result.data["structure_handoff"]["geometric_equivalence"] == "unverified"


@pytest.mark.parametrize(
    ("electronic_converged", "ionic_converged", "axis"),
    [(False, True, "electronic"), (True, False, "ionic")],
)
def test_source_nonconvergence_blocks_match(
    config: Config,
    tmp_path: Path,
    electronic_converged: bool,
    ionic_converged: bool,
    axis: str,
) -> None:
    workbench, _, _ = _setup(
        config,
        tmp_path,
        source_nsw=2 if not ionic_converged else 60,
        electronic_converged=electronic_converged,
        ionic_converged=ionic_converged,
    )

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert result.data["source_convergence"][axis]["status"] == "not_converged"
    assert {"type": "source_not_converged", "axis": axis} in result.data["conflicts"]


def test_unknown_source_convergence_prevents_full_match(config: Config, tmp_path: Path) -> None:
    workbench, source_root, _ = _setup(config, tmp_path)
    (source_root / "relax" / "OUTCAR").unlink()
    (source_root / "relax" / "OSZICAR").unlink()

    result = _call(workbench)

    assert result.data["verdict"] == "unknown"
    assert result.status.value == "unknown"
    assert result.data["source_convergence"]["electronic"]["status"] == "unknown"
    assert "source_electronic_status_unknown" in result.warnings


def test_target_relaxation_settings_are_a_conflict(config: Config, tmp_path: Path) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_incar = target_root / "static" / "INCAR"
    target_incar.write_text(MODEL_SETTINGS + "NSW = 20\n", encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert result.data["target_stage_role"] == "non_static"
    assert {"type": "target_stage_not_static"} in result.data["conflicts"]


@pytest.mark.parametrize(
    ("parameter", "replacement", "expected_status"),
    [
        ("ENCUT", "ENCUT = 560", "difference"),
        ("ISMEAR", "ISMEAR = 1", "difference"),
        ("SIGMA", "SIGMA = 0.10", "difference"),
    ],
)
def test_common_stage_adjustments_are_reported(
    config: Config,
    tmp_path: Path,
    parameter: str,
    replacement: str,
    expected_status: str,
) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_incar = target_root / "static" / "INCAR"
    text = target_incar.read_text(encoding="utf-8")
    old_value = {"ENCUT": "ENCUT = 520", "ISMEAR": "ISMEAR = 0", "SIGMA": "SIGMA = 0.05"}[parameter]
    target_incar.write_text(text.replace(old_value, replacement), encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "match"
    assert result.data["parameter_checks"][parameter]["status"] == expected_status
    assert any(item["parameter"] == parameter for item in result.data["differences"])


def test_outcar_parameter_scan_stops_at_description_and_keeps_real_fields(
    config: Config, tmp_path: Path
) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path, target_report=True)
    for root, calculation in ((source_root, "relax"), (target_root, "static")):
        outcar = root / calculation / "OUTCAR"
        prose_assignment = " EFERMI_NEDOS = 21 - ISMEAR = -14 is an example\n" if calculation == "relax" else ""
        outcar.write_text(
            outcar.read_text(encoding="utf-8")
            + prose_assignment
            + " ISIF = 3    definition example: ISMEAR = -14 is not an execution setting\n"
            + " ISMEAR = 0; SIGMA = 0.05\n"
            + " ISIF = 3; ISMEAR = 0; SIGMA = 0.05\n"
            + " ISMEAR = 0\n",
            encoding="utf-8",
        )

    result = _call(workbench)

    assert result.data["verdict"] == "match"
    assert result.data["parameter_checks"]["ISIF"]["status"] == "match"
    assert result.data["parameter_checks"]["ISMEAR"]["status"] == "match"
    assert result.data["parameter_checks"]["SIGMA"]["status"] == "match"
    assert result.data["parameter_checks"]["SIGMA"]["source_evidence"] == "execution_reported"
    assert result.data["parameter_checks"]["SIGMA"]["target_evidence"] == "execution_reported"
    assert not any("ISMEAR" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    ("name", "token", "expected"),
    [
        ("LNONCOLLINEAR", "F", False),
        ("LSORBIT", "F", False),
        ("LDAU", "F", False),
        ("LNONCOLLINEAR", "T", True),
        ("LSORBIT", "T", True),
    ],
)
def test_xml_logical_parameters_match_outcar_and_incar(
    config: Config, tmp_path: Path, name: str, token: str, expected: bool
) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path, target_report=True)
    for root, calculation in ((source_root, "relax"), (target_root, "static")):
        directory = root / calculation
        incar = directory / "INCAR"
        outcar = directory / "OUTCAR"
        marker = ".FALSE." if expected is False else ".TRUE."
        incar.write_text(
            "\n".join(
                line.replace(".FALSE.", marker) if line.startswith(name) else line
                for line in incar.read_text(encoding="utf-8").splitlines()
            )
            + "\n",
            encoding="utf-8",
        )
        outcar.write_text(
            "\n".join(
                line.replace(".FALSE.", marker) if line.lstrip().startswith(name) else line
                for line in outcar.read_text(encoding="utf-8").splitlines()
            )
            + "\n",
            encoding="utf-8",
        )
        xml_flags = f'<i name="{name}" type="logical">{token}</i>'
        (directory / "vasprun.xml").write_text(
            f"<modeling><parameters><separator>{xml_flags}</separator></parameters></modeling>",
            encoding="utf-8",
        )

    result = _call(workbench)

    assert result.data["verdict"] == "match", result.to_jsonable()
    check = result.data["parameter_checks"][name]
    assert check["status"] == "match"
    assert check["source_value"] is expected
    assert check["target_value"] is expected


def test_xml_logical_disagreement_remains_a_conflict(config: Config, tmp_path: Path) -> None:
    workbench, source_root, _ = _setup(config, tmp_path)
    source_xml = source_root / "relax" / "vasprun.xml"
    source_xml.write_text(
        '<modeling><parameters><i name="LDAU" type="logical">T</i></parameters></modeling>',
        encoding="utf-8",
    )

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert result.data["parameter_checks"]["LDAU"]["status"] == "conflict"
    assert "execution_report_conflict:source:LDAU" in result.warnings


def test_repeated_conflicting_outcar_settings_remain_a_conflict(config: Config, tmp_path: Path) -> None:
    workbench, source_root, _ = _setup(config, tmp_path)
    source_outcar = source_root / "relax" / "OUTCAR"
    source_outcar.write_text(source_outcar.read_text(encoding="utf-8") + " ISMEAR = 1\n", encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert result.data["parameter_checks"]["ISMEAR"]["status"] == "conflict"
    assert "execution_report_conflict:source:ISMEAR" in result.warnings


def test_outcar_array_fields_are_bounded_and_keep_invalid_values() -> None:
    names = frozenset({"LDAUU", "LDAUL", "LSORBIT"})
    array_names = frozenset({"LDAUU", "LDAUL"})
    exactly_bounded = "LDAUU = " + " ".join(["4.0"] * 128) + ";LSORBIT = T"

    fields = list(iter_outcar_parameter_fields(exactly_bounded, names, array_names=array_names))

    assert fields[0] == ("LDAUU", ["4.0"] * 128)
    assert fields[1] == ("LSORBIT", "T")

    over_limit = "LDAUU = " + " ".join(["4.0"] * 129) + ";LSORBIT = T"
    fields = list(iter_outcar_parameter_fields(over_limit, names, array_names=array_names))
    assert isinstance(fields[0][1], str)
    assert _parse_outcar_parameter_value("LDAUU", fields[0][1]) == fields[0][1]
    assert fields[1] == ("LSORBIT", "T")

    invalid_array = list(iter_outcar_parameter_fields("LDAUU = 4.0 NaN;LDAUL = 3", names, array_names=array_names))
    assert invalid_array == [("LDAUU", "4.0 NaN"), ("LDAUL", ["3"])]
    assert _parse_outcar_parameter_value("LDAUU", invalid_array[0][1]) == "4.0 NaN"

    oversized_integer = "9" * 5000
    fields = list(iter_outcar_parameter_fields(f"LDAUL = {oversized_integer}", names, array_names=array_names))
    assert fields == [("LDAUL", oversized_integer)]
    assert _parse_outcar_parameter_value("LDAUL", fields[0][1]) == oversized_integer
    fields = list(iter_outcar_parameter_fields(f"NSW = {oversized_integer}", frozenset({"NSW"})))
    assert fields == [("NSW", oversized_integer)]
    assert _parse_outcar_parameter_value("NSW", fields[0][1]) == oversized_integer


@pytest.mark.parametrize("damaged_token", ["2*0.0", "1e+", "2*", "1e++2", "*****"])
def test_outcar_damaged_array_token_is_preserved_and_next_array_is_read(damaged_token: str) -> None:
    names = frozenset({"LDAUU", "LDAUL"})
    fields = list(
        iter_outcar_parameter_fields(
            f"LDAUU = 4.0 {damaged_token}; LDAUL = 2 -1 -1",
            names,
            array_names=names,
        )
    )

    assert fields == [("LDAUU", f"4.0 {damaged_token}"), ("LDAUL", ["2", "-1", "-1"])]
    assert _parse_outcar_parameter_value("LDAUU", fields[0][1]) == fields[0][1]


@pytest.mark.parametrize("damaged_token", ["2*0.0", "1e+", "2*", "1e++2", "*****"])
def test_invalid_outcar_ldau_array_cannot_match_valid_prefix(
    config: Config, tmp_path: Path, damaged_token: str
) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path, target_report=True)
    source_incar = source_root / "relax" / "INCAR"
    source_incar.write_text(
        source_incar.read_text(encoding="utf-8").replace("LDAU = .FALSE.", "LDAU = .TRUE."),
        encoding="utf-8",
    )
    source_outcar = source_root / "relax" / "OUTCAR"
    source_outcar.write_text(
        source_outcar.read_text(encoding="utf-8").replace("LDAU = .FALSE.", "LDAU = .TRUE.")
        + f" LDAUU = 4.0 {damaged_token}; LDAUL = 2 -1 -1\n",
        encoding="utf-8",
    )
    target_incar = target_root / "static" / "INCAR"
    target_incar.write_text(
        target_incar.read_text(encoding="utf-8").replace("LDAU = .FALSE.", "LDAU = .TRUE."),
        encoding="utf-8",
    )
    target_outcar = target_root / "static" / "OUTCAR"
    target_outcar.write_text(
        target_outcar.read_text(encoding="utf-8").replace("LDAU = .FALSE.", "LDAU = .TRUE.")
        + " LDAUU = 4.0; LDAUL = 2 -1 -1\n",
        encoding="utf-8",
    )

    result = _call(workbench)

    u_check = result.data["parameter_checks"]["LDAUU"]
    l_check = result.data["parameter_checks"]["LDAUL"]
    assert result.data["verdict"] == "mismatch"
    assert u_check["source_value"] == f"4.0 {damaged_token}"
    assert u_check["target_value"] == [4.0]
    assert u_check["source_evidence"] == "execution_reported"
    assert u_check["status"] == "conflict"
    assert l_check["source_value"] == [2, -1, -1]
    assert l_check["status"] == "match"


def test_invalid_icharg_is_a_physical_model_conflict(config: Config, tmp_path: Path) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_incar = target_root / "static" / "INCAR"
    target_incar.write_text(
        target_incar.read_text(encoding="utf-8").replace("ICHARG = 2", "ICHARG = 11"), encoding="utf-8"
    )

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert {"type": "invalid_physical_parameter", "side": "target", "parameter": "ICHARG"} in result.data[
        "conflicts"
    ]


def test_one_sided_xc_setting_keeps_verdict_unknown(config: Config, tmp_path: Path) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_incar = target_root / "static" / "INCAR"
    target_incar.write_text(target_incar.read_text(encoding="utf-8") + "METAGGA = SCAN\n", encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "unknown"
    assert "critical_parameter_unknown:METAGGA" in result.warnings


def test_ldau_array_difference_is_a_physical_model_conflict(config: Config, tmp_path: Path) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path)
    source_incar = source_root / "relax" / "INCAR"
    source_incar.write_text(
        source_incar.read_text(encoding="utf-8") + "LDAU = .TRUE.\nLDAUU = 4.0 0.0\nLDAUL = 2 -1\n",
        encoding="utf-8",
    )
    source_outcar = source_root / "relax" / "OUTCAR"
    source_outcar.write_text(
        _outcar() + " LDAU = .TRUE.; LDAUU = 4.0 0.0; LDAUL = 2 -1\n", encoding="utf-8"
    )
    target_incar = target_root / "static" / "INCAR"
    target_incar.write_text(
        target_incar.read_text(encoding="utf-8") + "LDAU = .TRUE.\nLDAUU = 5.0 0.0\nLDAUL = 2 -1\n",
        encoding="utf-8",
    )

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert result.data["parameter_checks"]["LDAUU"]["status"] == "conflict"
    assert {"type": "physical_model_conflict", "parameter": "LDAUU"} in result.data["conflicts"]


def test_kpoints_mesh_difference_is_reported(config: Config, tmp_path: Path) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    (target_root / "static" / "KPOINTS").write_text(KPOINTS.replace("4 4 4", "5 4 4"), encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "match"
    assert result.data["parameter_checks"]["KPOINTS"]["status"] == "difference"
    assert any(item["parameter"] == "KPOINTS" for item in result.data["differences"])


def test_ibrion_minus_one_confirms_static_target(config: Config, tmp_path: Path) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_incar = target_root / "static" / "INCAR"
    text = target_incar.read_text(encoding="utf-8").replace("IBRION = 2", "IBRION = -1").replace("NSW = 0", "NSW = 20")
    target_incar.write_text(text, encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "match"
    assert result.data["target_stage_role"] == "static"
    assert result.data["parameter_checks"]["IBRION"]["status"] == "expected_stage_change"


@pytest.mark.parametrize(
    ("name", "target_updates"),
    [
        ("ISPIN", "ISPIN = 2\n"),
        ("XC", "GGA = PS\n"),
        ("LDAU", "LDAU = .TRUE.\nLDAUU = 5.0\nLDAUL = 2\n"),
    ],
)
def test_physical_model_differences_are_conflicts(
    config: Config, tmp_path: Path, name: str, target_updates: str
) -> None:
    workbench, _, target_root = _setup(config, tmp_path)
    target_incar = target_root / "static" / "INCAR"
    text = target_incar.read_text(encoding="utf-8")
    if name == "ISPIN":
        text = text.replace("ISPIN = 1", target_updates.strip())
    elif name == "XC":
        text = text.replace("GGA = PE", target_updates.strip())
    else:
        text += target_updates
    target_incar.write_text(text, encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert any(
        item.get("parameter") in ({"ISPIN"} if name == "ISPIN" else {"GGA"} if name == "XC" else {"LDAU"})
        for item in result.data["conflicts"]
    )


def test_same_directory_incar_and_outcar_conflict_is_reported(config: Config, tmp_path: Path) -> None:
    workbench, source_root, _ = _setup(config, tmp_path)
    source_outcar = source_root / "relax" / "OUTCAR"
    source_outcar.write_text(_outcar(ispin=2) + " ENCUT = 400\n ISIF = 4\n SIGMA = 0.2\n", encoding="utf-8")

    result = _call(workbench)

    assert result.data["verdict"] == "mismatch"
    assert "source_parameter_request_report_conflict:source:ISPIN" in result.warnings
    assert "source_parameter_request_report_conflict:source:ENCUT" in result.warnings
    assert result.data["parameter_checks"]["ISPIN"]["status"] == "conflict"
    assert result.data["parameter_checks"]["ENCUT"]["status"] == "conflict"


@pytest.mark.parametrize("missing", ["source", "target"])
def test_missing_handoff_structure_returns_unknown(config: Config, tmp_path: Path, missing: str) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path)
    if missing == "source":
        (source_root / "relax" / "CONTCAR").unlink()
    else:
        (target_root / "static" / "POSCAR").unlink()

    result = _call(workbench)

    assert result.data["verdict"] == "unknown"
    assert result.data["structure_handoff"]["byte_equal"] is None
    assert result.status.value == "unknown"


def test_structure_permission_denial_is_file_unreadable(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbench, source_root, _ = _setup(config, tmp_path)
    protected = source_root / "relax" / "CONTCAR"
    original_open = Path.open

    def deny(path: Path, *args, **kwargs):
        if path == protected:
            raise PermissionError(5, "private ACL detail", str(path))
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny)
    result = _call(workbench)

    assert result.status.value == "invalid"
    assert result.errors[0].code == "FILE_UNREADABLE"
    assert str(protected) not in json.dumps(result.to_jsonable())


def test_oversized_handoff_structure_is_rejected(config: Config, dftw_home: Path, tmp_path: Path) -> None:
    dftw_home.mkdir(parents=True, exist_ok=True)
    (dftw_home / "config.toml").write_text("[security]\nmax_file_size_mb = 1\n", encoding="utf-8")
    limited_config = Config.load(home=dftw_home)
    workbench, source_root, _ = _setup(limited_config, tmp_path)
    (source_root / "relax" / "CONTCAR").write_bytes(b"x" * (1024 * 1024 + 1))

    result = _call(workbench)

    assert result.status.value == "invalid"
    assert result.errors[0].code == "FILE_TOO_LARGE"


def test_structure_replacement_while_hashing_fails_closed(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbench, source_root, _ = _setup(config, tmp_path)
    protected = source_root / "relax" / "CONTCAR"
    original_fstat = os.fstat
    expected = protected.stat()
    structure_fstat_calls = 0

    class ChangedStat:
        def __init__(self, info):
            self.info = info

        def __getattr__(self, name):
            if name == "st_size":
                return self.info.st_size + 1
            return getattr(self.info, name)

    # Simulate a replacement/in-place identity change between the pre-read and
    # post-read fstat calls while keeping this Windows test independent of the
    # host's sharing mode for replacing an open file.
    def changed_after_hash_read(fd):
        nonlocal structure_fstat_calls
        info = original_fstat(fd)
        if (info.st_dev, info.st_ino) == (expected.st_dev, expected.st_ino):
            structure_fstat_calls += 1
            if structure_fstat_calls == 2:
                return ChangedStat(info)
        return info

    monkeypatch.setattr("dft_workbench.plugins.vasp.stage_handoff.os.fstat", changed_after_hash_read)
    result = _call(workbench)

    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == "source_changed"


@pytest.mark.subprocess
def test_symlink_and_workspace_escape_are_rejected(config: Config, tmp_path: Path) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path)
    outside = tmp_path / "outside-poscar"
    outside.write_text(POSCAR, encoding="utf-8")
    link = source_root / "relax" / "CONTCAR"
    link.unlink()
    try:
        link.symlink_to(outside)
        linked = _call(workbench)
        assert linked.status.value == "invalid"
        assert linked.errors[0].code == "PATH_SYMLINK_DENIED"
    except OSError:
        junction = source_root / "outside-link"
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(target_root / "static")],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            pytest.skip("file symlink and directory junction creation are unavailable on this host")
        linked = _call(workbench, source_calculation_path="outside-link")
        assert linked.status.value == "invalid"
        assert linked.errors[0].code == "PATH_SYMLINK_DENIED"
    escaped = _call(workbench, source_calculation_path="../outside")

    assert escaped.status.value == "invalid"
    assert escaped.errors[0].code == "PATH_INVALID"


def test_forbidden_calculation_files_are_never_opened_or_reported(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workbench, source_root, target_root = _setup(config, tmp_path)
    forbidden = {"POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT"}
    calculations = {source_root / "relax", target_root / "static"}
    for directory in calculations:
        for name in forbidden:
            (directory / name).write_bytes(b"sentinel")

    opened: list[str] = []
    original_open = Path.open

    def guarded_open(path: Path, *args, **kwargs):
        if path.parent in calculations and path.name in forbidden:
            opened.append(path.name)
            raise AssertionError(f"forbidden file opened: {path.name}")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    result = _call(workbench)

    assert result.data["verdict"] == "match"
    assert opened == []
    assert not (forbidden & {item["role"] for item in result.data["source_files"]})


@pytest.mark.subprocess
def test_stage_handoff_is_identical_through_python_cli_and_mcp(
    config: Config, dftw_home: Path, tmp_path: Path
) -> None:
    workbench, _, _ = _setup(config, tmp_path)
    arguments = _params()
    tool = next(item for item in workbench.list_tools() if item["name"] == "vasp_check_stage_handoff")
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["inputSchema"]["required"] == [
        "source_workspace_id",
        "source_calculation_path",
        "target_workspace_id",
        "target_calculation_path",
    ]
    assert tool["inputSchema"]["properties"]["handoff_type"]["default"] == "relax_to_static"
    python_payload = workbench.call("vasp.check_stage_handoff", **arguments).to_jsonable()

    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "vasp.check_stage_handoff",
            "--params",
            json.dumps(arguments),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    cli_payload = json.loads(completed.stdout)
    mcp_payload = _mcp_payload(dftw_home, arguments)

    assert python_payload["data"] == cli_payload["data"] == mcp_payload["data"]
    assert python_payload["status"] == cli_payload["status"] == mcp_payload["status"]
