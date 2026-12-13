from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import WorkbenchError
from dft_workbench.plugins.vasp import electronic
from dft_workbench.plugins.vasp.parser import electronic_common

ORBITALS = {
    10: ["s", "p", "d"],
    11: ["s", "py", "pz", "px", "dxy", "dyz", "dz2", "dxz", "x2-y2"],
}


def make_doscar(
    *,
    ispin: int = 1,
    lorbit: int = 11,
    nions: int = 2,
    nedos: int = 3,
    projected: bool = True,
    orbitals: list[str] | None = None,
    energies: list[float] | None = None,
) -> str:
    energies = energies if energies is not None else [-1.0, 0.0, 1.0][:nedos]
    rows = [f"{nions} {nions} 1", "system", "header", "header", "header", f"1 -1 {nedos} 0"]
    for index, energy in enumerate(energies):
        if ispin == 1:
            rows.append(f"{energy:g} {index + 1}.0 {index + 2}.0")
        else:
            rows.append(f"{energy:g} {index + 1}.0 {index + 2}.0 {index + 3}.0 {index + 4}.0")
    selected_orbitals = orbitals if orbitals is not None else ORBITALS[lorbit]
    if not projected:
        return "\n".join(rows) + "\n"
    for ion in range(1, nions + 1):
        rows.extend([f"1 -1 {nedos} 0"])
        for energy_index, energy in enumerate(energies):
            values = [float(ion * 10 + energy_index * 2 + orbital_index) / 10 for orbital_index in range(len(selected_orbitals))]
            if ispin == 1:
                channels = values
            else:
                channels = [item for value in values for item in (value, value + 0.01)]
            rows.append(" ".join([f"{energy:g}", *(f"{item:.6f}" for item in channels)]))
        if ion < nions:
            rows.append("")
    return "\n".join(rows) + "\n"


def make_eigenval(*, ispin: int = 1, nkpts: int = 2, nbands: int = 3) -> str:
    rows = [f"8 8 1 {ispin}", "1", "1", "1", "1", f"32 {nkpts} {nbands}"]
    for k_index in range(1, nkpts + 1):
        rows.extend(["", f"{(k_index - 1) / nkpts:.6f} 0 0 {1 / nkpts:.6f}"])
        for band in range(1, nbands + 1):
            if ispin == 1:
                rows.append(f"{band} {-2 + band + k_index / 10:.6f} {1 if band == 1 else 0:.6f}")
            else:
                rows.append(
                    f"{band} {-2 + band + k_index / 10:.6f} {-1 + band + k_index / 10:.6f} "
                    f"{1 if band == 1 else 0:.6f} {0.5 if band == 1 else 0:.6f}"
                )
    return "\n".join(rows) + "\n"


def make_procar(
    *, ispin: int = 1, lorbit: int = 11, nions: int = 2, nkpts: int = 2, nbands: int = 2, orbitals: list[str] | None = None
) -> str:
    orbitals = orbitals if orbitals is not None else ORBITALS[lorbit]
    labels = " ".join(orbitals)
    rows = ["PROCAR lm decomposed", f"# of k-points: {nkpts} # of bands: {nbands} # of ions: {nions}"]
    spins = range(1, ispin + 1)
    for spin in spins:
        if ispin == 2:
            rows.append(f"spin component {spin}")
        for k_index in range(1, nkpts + 1):
            rows.append(f"k-point {k_index} : {k_index / 10:.6f} 0 0 weight = {1 / nkpts:.6f}")
            for band in range(1, nbands + 1):
                rows.extend([f"band {band} # energy {-2 + band / 10:.8f} # occ. {1 if band == 1 else 0:.8f}", "", f"ion {labels} tot"])
                totals = [0.0] * len(orbitals)
                for ion in range(1, nions + 1):
                    weights = [spin * 0.01 + k_index * 0.001 + band * 0.0001 + ion * 0.00001 + idx * 0.000001 for idx in range(len(orbitals))]
                    totals = [left + right for left, right in zip(totals, weights, strict=True)]
                    rows.append(f"{ion} " + " ".join(f"{item:.6f}" for item in [*weights, sum(weights)]))
                rows.append("tot " + " ".join(f"{item:.6f}" for item in [*totals, sum(totals)]))
    return "\n".join(rows) + "\n"


def write_calculation(
    tmp_path: Path,
    *,
    ispin: int = 1,
    lorbit: int = 11,
    include_context: bool = True,
    nions: int = 2,
    nkpts: int = 2,
    nbands: int = 3,
) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace"
    calc = workspace / "calc"
    calc.mkdir(parents=True, exist_ok=True)
    (calc / "INCAR").write_text(f"ISPIN = {ispin}\nLORBIT = {lorbit}\n", encoding="utf-8")
    (calc / "DOSCAR").write_text(make_doscar(ispin=ispin, lorbit=lorbit, nions=nions), encoding="utf-8")
    (calc / "EIGENVAL").write_text(make_eigenval(ispin=ispin, nkpts=nkpts, nbands=nbands), encoding="utf-8")
    (calc / "PROCAR").write_text(make_procar(ispin=ispin, lorbit=lorbit, nions=nions, nkpts=nkpts, nbands=2), encoding="utf-8")
    if include_context:
        (calc / "POSCAR").write_text(
            "GaAs\n1\n3 0 0\n0 3 0\n0 0 3\nGa As\n1 1\nDirect\n0 0 0\n.5 .5 .5\n",
            encoding="utf-8",
        )
        (calc / "KPOINTS").write_text(
            "Band path\n20\nLine-mode\nReciprocal\n0 0 0 ! G\n.5 0 0 ! X\n\n.5 0 0 ! X\n.5 .5 0 ! M\n",
            encoding="utf-8",
        )
        (calc / "OUTCAR").write_text(
            f" vasp.6.5.0 15Apr\nNIONS = 2\nISPIN = {ispin}\nGGA = PE\nE-fermi : 0.123 XC(G=0):\n"
            "EDIFF is reached\nreached required accuracy\n"
            "General timing and accounting informations for this job:\n",
            encoding="utf-8",
        )
        (calc / "vasprun.xml").write_text(
            '<?xml version="1.0"?><modeling><generator><i name="version">6.5.0</i></generator>'
            f'<parameters><separator><i name="ISPIN">{ispin}</i><i name="ENCUT">520</i></separator></parameters>'
            '<dos><i name="efermi">0.12</i></dos><i name="converged_electronic">true</i></modeling>',
            encoding="utf-8",
        )
    return workspace, calc


def make_workbench(config: Config, workspace: Path) -> Workbench:
    workbench = Workbench(config=config)
    if any(item.workspace_id == "synthetic" for item in workbench.runtime.workspaces.list()):
        workbench.runtime.workspaces.remove("synthetic")
    workbench.runtime.workspaces.add(name="synthetic", workspace_id="synthetic", path=workspace / "calc")
    return workbench


def _mcp_read(proc: subprocess.Popen[str]) -> tuple[dict[str, Any], bytes]:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line, "MCP server closed before returning the expected frame."
    return json.loads(line), line.encode("utf-8")


@pytest.mark.parametrize("ispin", [1, 2])
@pytest.mark.parametrize("lorbit", [10, 11])
def test_native_reader_layouts_and_units(config: Config, tmp_path: Path, ispin: int, lorbit: int) -> None:
    workspace, _ = write_calculation(tmp_path, ispin=ispin, lorbit=lorbit)
    workbench = make_workbench(config, workspace)

    dos = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="total", limit=256)
    assert dos.status.value == "ok", dos.to_jsonable()
    assert dos.data["units"]["dos_states_per_eV"] == "states/eV"
    assert dos.data["total_rows"] == 3 * ispin
    assert [row["spin"] for row in dos.data["rows"][:ispin]] == (["sum"] if ispin == 1 else ["up", "down"])

    pdos = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=1, limit=256)
    assert pdos.status.value == "ok", pdos.to_jsonable()
    assert pdos.data["units"]["pdos_states_per_eV"] == "states/eV"
    assert pdos.data["total_rows"] == 3 * len(ORBITALS[lorbit]) * ispin
    assert pdos.data["rows"][0]["orbital"] == ORBITALS[lorbit][0]

    states = workbench.call("vasp.read_eigenval", workspace_id="synthetic", view="states", limit=256)
    assert states.status.value == "ok", states.to_jsonable()
    assert states.data["total_rows"] == 2 * 3 * ispin
    assert "occupation_raw" in states.data["rows"][0]

    weights = workbench.call("vasp.read_procar", workspace_id="synthetic", view="weights", limit=256)
    assert weights.status.value == "ok", weights.to_jsonable()
    assert weights.data["units"]["orbital_weights"] == "dimensionless"
    assert weights.data["total_rows"] == 2 * 2 * (2 + 1) * ispin
    assert {row["row_kind"] for row in weights.data["rows"]} == {"ion", "block_total"}
    if lorbit == 10:
        assert set(weights.data["rows"][0]["orbital_weights"]) == {"s", "p", "d"}
    else:
        assert "dx2-y2" in weights.data["rows"][0]["orbital_weights"]


@pytest.mark.parametrize("repeated_nions", [2, 3])
def test_procar_repeated_dimensions_delimit_second_spin(
    config: Config, tmp_path: Path, repeated_nions: int,
) -> None:
    workspace, calc = write_calculation(tmp_path, ispin=2)
    procar = make_procar(ispin=2).replace("spin component 1\n", "").replace(
        "spin component 2", f"# of k-points:   2   # of bands:   2   # of ions:   {repeated_nions}"
    )
    (calc / "PROCAR").write_text(procar, encoding="utf-8")
    workbench = make_workbench(config, workspace)
    first = workbench.call("vasp.read_procar", workspace_id="synthetic", view="weights", limit=12)

    if repeated_nions != 2:
        assert first.errors[0].details["reason"] == "shape_mismatch"
        return
    assert first.status.value == "ok", first.to_jsonable()
    assert first.data["total_rows"] == 24
    assert {row["spin"] for row in first.data["rows"]} == {"up"}
    second = workbench.call(
        "vasp.read_procar", workspace_id="synthetic", view="weights",
        offset=first.data["next_offset"], expected_id=first.data["dataset_id"], limit=12,
    )
    assert second.status.value == "ok", second.to_jsonable()
    assert {row["spin"] for row in second.data["rows"]} == {"down"}
    assert second.data["rows"][0]["orbital_weights"]["s"] > first.data["rows"][0]["orbital_weights"]["s"]


def test_context_normalizes_bare_outcar_and_xml_logical_parameters(
    config: Config, tmp_path: Path
) -> None:
    workspace, calc = write_calculation(tmp_path)
    incar = calc / "INCAR"
    incar.write_text(incar.read_text(encoding="utf-8") + "LDAU = .FALSE.\n", encoding="utf-8")
    outcar = calc / "OUTCAR"
    outcar.write_text(outcar.read_text(encoding="utf-8") + "LDAU = F\n", encoding="utf-8")
    vasprun = calc / "vasprun.xml"
    vasprun.write_text(
        vasprun.read_text(encoding="utf-8").replace(
            "</parameters>", '<i name="LDAU" type="logical">F</i></parameters>'
        ),
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")

    assert result.status.value == "ok", result.to_jsonable()
    assert result.data["parameters"]["reported"]["LDAU"] is False
    assert result.data["parameters"]["evidence"]["LDAU"]["source_agreement"] == "agree"
    assert "LDAU" not in result.data["execution_parameter_conflicts"]


@pytest.mark.parametrize(
    "setting",
    [
        "LDAUU = 4.0 0.0 LSORBIT = T",
        "MAGMOM = 2*1.0 4*0.0; LSORBIT = T",
        "MAGMOM = 2*1.0 4*; LSORBIT = T",
        "RWIGS = 2*1.0 4*0.0; LNONCOLLINEAR = T",
        "NSW = 0;LSORBIT = T",
    ],
)
def test_outcar_unsupported_mode_is_found_after_adjacent_settings(
    config: Config, tmp_path: Path, setting: str
) -> None:
    workspace, calc = write_calculation(tmp_path)
    outcar = calc / "OUTCAR"
    outcar.write_text(outcar.read_text(encoding="utf-8") + setting + "\n", encoding="utf-8")

    result = make_workbench(config, workspace).call(
        "vasp.read_eigenval", workspace_id="synthetic", view="states"
    )

    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == "unsupported_layout"


def test_outcar_reader_stops_before_mode_like_prose(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path)
    outcar = calc / "OUTCAR"
    outcar.write_text(
        outcar.read_text(encoding="utf-8")
        + "NSW = 0 definition example: LSORBIT = T\n",
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call(
        "vasp.read_eigenval", workspace_id="synthetic", view="states"
    )

    assert result.status.value == "ok", result.to_jsonable()


@pytest.mark.parametrize("flag", ["LSORBIT", "LNONCOLLINEAR", "LHFCALC"])
@pytest.mark.parametrize(
    "values",
    [
        ("",),
        ("   ",),
        ("", "F"),
        ("F", ""),
        ("   ", ".FALSE."),
        (".FALSE.", "   "),
    ],
)
def test_xml_empty_or_blank_mode_flags_reject_numeric_reader_in_any_order(
    config: Config, tmp_path: Path, flag: str, values: tuple[str, ...]
) -> None:
    workspace, calc = write_calculation(tmp_path, include_context=False)
    observations = "".join(f'<i name="{flag}" type="logical">{value}</i>' for value in values)
    (calc / "vasprun.xml").write_text(
        f'<modeling><parameters><i name="ISPIN">1</i>{observations}</parameters></modeling>',
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call(
        "vasp.read_eigenval", workspace_id="synthetic", view="states"
    )

    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(
    ("first", "second"),
    [("0", "F"), ("F", "0"), ("1", "T"), ("T", "1")],
)
def test_context_does_not_equate_xml_numeric_and_logical_observations(
    config: Config, tmp_path: Path, first: str, second: str
) -> None:
    workspace, calc = write_calculation(tmp_path)
    vasprun = calc / "vasprun.xml"
    vasprun.write_text(
        '<modeling><parameters><i name="ISPIN">1</i>'
        f'<i name="LDAU" type="logical">{first}</i>'
        f'<i name="LDAU" type="logical">{second}</i>'
        "</parameters></modeling>",
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")

    assert result.status.value == "ok", result.to_jsonable()
    assert "LDAU" in result.data["execution_parameter_conflicts"]


@pytest.mark.parametrize(("outcar_value", "xml_value"), [("0", "F"), ("1", "T")])
def test_context_marks_invalid_numeric_logical_source_agreement_unknown(
    config: Config, tmp_path: Path, outcar_value: str, xml_value: str
) -> None:
    workspace, calc = write_calculation(tmp_path)
    outcar = calc / "OUTCAR"
    outcar.write_text(outcar.read_text(encoding="utf-8") + f"LDAU = {outcar_value}\n", encoding="utf-8")
    vasprun = calc / "vasprun.xml"
    vasprun.write_text(
        vasprun.read_text(encoding="utf-8").replace(
            "</parameters>",
            f'<i name="LDAU" type="logical">{xml_value}</i></parameters>',
        ),
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")

    assert result.status.value == "ok", result.to_jsonable()
    assert result.data["parameters"]["evidence"]["LDAU"]["source_agreement"] == "unknown"


def test_context_preserves_conflicts_between_valid_logical_sources(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path)
    outcar = calc / "OUTCAR"
    outcar.write_text(outcar.read_text(encoding="utf-8") + "LDAU = F\n", encoding="utf-8")
    vasprun = calc / "vasprun.xml"
    vasprun.write_text(
        vasprun.read_text(encoding="utf-8").replace(
            "</parameters>", '<i name="LDAU" type="logical">T</i></parameters>'
        ),
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")

    assert result.status.value == "ok", result.to_jsonable()
    assert result.data["parameters"]["evidence"]["LDAU"]["source_agreement"] == "conflict"
    assert "LDAU" in result.data["execution_parameter_conflicts"]


@pytest.mark.parametrize("repeated", ["R2SCAN", "SCAN"])
def test_native_reader_ignores_xc_name_case_but_keeps_conflicts(
    config: Config, tmp_path: Path, repeated: str,
) -> None:
    workspace, calc = write_calculation(tmp_path, ispin=2)
    outcar = calc / "OUTCAR"
    outcar.write_text(
        outcar.read_text(encoding="utf-8").replace("6.5.0", "6.4.2")
        + f" METAGGA = R2scan\n METAGGA = {repeated}  LMAXTAU = 6\n",
        encoding="utf-8",
    )
    vasprun = calc / "vasprun.xml"
    vasprun.write_text(vasprun.read_text(encoding="utf-8").replace("6.5.0", "6.4.2"), encoding="utf-8")
    workbench = make_workbench(config, workspace)
    summary = workbench.call("vasp.read_electronic_context", workspace_id="synthetic").data
    dos = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=1)

    if repeated == "R2SCAN":
        assert "METAGGA" not in summary["execution_parameter_conflicts"]
        assert dos.status.value == "ok", dos.to_jsonable()
    else:
        assert "METAGGA" in summary["execution_parameter_conflicts"]
        assert dos.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(
    ("lines", "scalar", "vector"),
    [
        (" number of electron 32.0 magnetization 1.5\n number of electron 32.0 magnetization -0.187\n", -0.187, None),
        (" total magnetization = 0.0\n number of electron 32.0 magnetization 1.0\n", 0.0, None),
        (" number of electron 32.0 magnetization 1.0 -0.5 0.0\n", None, [1.0, -0.5, 0.0]),
        (
            " number of electron 32.0 magnetization 1.0 -0.5 0.0\n total magnetization = -1.0 0.5 2.0\n",
            None, [-1.0, 0.5, 2.0],
        ),
        (" number of electron 32.0 magnetization 1.0invalid\n", None, None),
        (" number of electron 32.0 magnetization \n", None, None),
        (" total magnetization = 1.0 -0.5 0.0\n total magnetization = 1.0 -0.5\n", None, None),
        (" total magnetization = 1.0 2.0 1e999\n", None, None),
        (" total magnetization = 1.0 2.0 3.0 4.0\n", None, None),
        (" LSORBIT = T spin-orbit coupling\n total magnetization = 1.0\n", None, None),
        (" total magnetization = 1.0 -0.5 0.0\n ------- Iteration 2(1) -------\n", None, None),
        (
            " number of electron 32.0 magnetization 1.0 -0.5 0.0\n"
            " ------- Iteration 2(1) -------\n number of electron 32.0 magnetization 2.0\n",
            None, None,
        ),
        (" total magnetization = 1.0 -0.5 0.0\n vasp.unrecognized\n", None, None),
        (" total magnetization = 1.0 -0.5 0.0\r vasp.6.5.0\r total magnetization = 0.125\r", 0.125, None),
    ],
)
def test_vasp_readers_agree_on_reported_cell_magnetization(
    config: Config, tmp_path: Path, lines: str, scalar: float | None, vector: list[float] | None,
) -> None:
    workspace, calc = write_calculation(tmp_path, ispin=2)
    outcar = calc / "OUTCAR"
    outcar.write_bytes(outcar.read_bytes() + lines.encode())
    with make_workbench(config, workspace) as workbench:
        context = workbench.call("vasp.read_electronic_context", workspace_id="synthetic")
        inspection = workbench.call("vasp.inspect_calculation", workspace_id="synthetic")
    basis = "vasp_spinor" if vector is not None else None

    assert context.status.value == "ok", context.to_jsonable()
    assert context.data["total_magnetization_muB_per_cell"] == scalar
    assert context.data["total_magnetization_vector_muB_per_cell"] == vector
    assert context.data["magnetization_vector_basis"] == basis
    assert inspection.status.value in {"ok", "partial"}, inspection.to_jsonable()
    moment = inspection.data["magnetization"] or {}
    assert moment.get("total_magnetization_muB") == scalar
    assert moment.get("total_magnetization_vector_muB") == vector
    assert moment.get("magnetization_vector_basis") == basis


@pytest.mark.parametrize(
    ("command", "file_name", "content", "params", "reason"),
    [
        ("vasp.read_doscar", "DOSCAR", make_doscar().replace("1.0 2.0", "NaN 2.0", 1), {"view": "total"}, "non_finite"),
        ("vasp.read_doscar", "DOSCAR", make_doscar().replace("1 -1 3 0", "1 -1 99 0", 1), {"view": "total"}, "shape_mismatch"),
        ("vasp.read_eigenval", "EIGENVAL", make_eigenval().replace("1 -0.900000", "2 -0.900000", 1), {"view": "states"}, "shape_mismatch"),
        ("vasp.read_eigenval", "EIGENVAL", make_eigenval().replace("-0.900000", "inf", 1), {"view": "states"}, "non_finite"),
        ("vasp.read_procar", "PROCAR", make_procar().replace("tot ", "bad ", 1), {"view": "weights"}, "shape_mismatch"),
        ("vasp.read_procar", "PROCAR", make_procar().replace("x2-y2", "f1", 1), {"view": "weights"}, "unsupported_layout"),
        ("vasp.read_procar", "PROCAR", make_procar().replace("PROCAR lm decomposed", "PROCAR phase decomposed"), {"view": "weights"}, "unsupported_layout"),
    ],
)
def test_native_readers_reject_bad_or_unsupported_records(
    config: Config,
    tmp_path: Path,
    command: str,
    file_name: str,
    content: str,
    params: dict[str, Any],
    reason: str,
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / file_name).write_text(content, encoding="utf-8")
    workbench = make_workbench(config, workspace)
    result = workbench.call(command, workspace_id="synthetic", **params)
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details.get("reason") == reason


@pytest.mark.parametrize(
    ("lorbit", "orbitals"),
    [(10, ["s"]), (10, ["s", "p"]), (11, ["s"]), (11, ["s", "py", "pz", "px"])],
)
def test_doscar_and_procar_supported_s_and_sp_subsets(
    config: Config, tmp_path: Path, lorbit: int, orbitals: list[str]
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "INCAR").write_text(f"ISPIN = 1\nLORBIT = {lorbit}\n", encoding="utf-8")
    (calc / "DOSCAR").write_text(make_doscar(lorbit=lorbit, orbitals=orbitals), encoding="utf-8")
    (calc / "PROCAR").write_text(make_procar(lorbit=lorbit, orbitals=orbitals), encoding="utf-8")
    workbench = make_workbench(config, workspace)
    dos = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=1, limit=256)
    procar = workbench.call("vasp.read_procar", workspace_id="synthetic", view="weights", limit=256)
    assert dos.status.value == "ok", [(error.code, error.details) for error in dos.errors]
    assert procar.status.value == "ok", procar.to_jsonable()
    assert {row["orbital"] for row in dos.data["rows"]} == set(orbitals)
    assert procar.data["rows"][0]["orbital_weights"].keys() == set(orbitals)


def test_doscar_total_only_and_printed_precision(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path)
    only_total = make_doscar(projected=False).replace("1 -1 3 0", "1 -1 3 0.0000", 1)
    (calc / "DOSCAR").write_text(only_total, encoding="utf-8")
    workbench = make_workbench(config, workspace)
    summary = workbench.call("vasp.read_doscar", workspace_id="synthetic")
    total = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="total", limit=64)
    assert summary.status.value == "ok"
    assert summary.data["projection_available"] is False
    assert summary.data["fermi_resolution_eV"] == pytest.approx(1e-4)
    assert total.status.value == "ok"
    site = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=1)
    assert site.errors[0].details["reason"] == "unsupported_layout"

    rounded = make_doscar(energies=[-1.004, 0.0, 1.004]).replace("1 -1 3 0", "1.00 -1.00 3 0.000")
    (calc / "DOSCAR").write_text(rounded, encoding="utf-8")
    accepted = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="total", limit=64)
    assert accepted.status.value == "ok", accepted.to_jsonable()


def test_doscar_accepts_the_standard_fifth_header_scale_and_rejects_other_values(
    config: Config, tmp_path: Path
) -> None:
    workspace, calc = write_calculation(tmp_path)
    standard = make_doscar().replace("1 -1 3 0", "1 -1 3 0 1.00000000")
    (calc / "DOSCAR").write_text(standard, encoding="utf-8")
    workbench = make_workbench(config, workspace)
    summary = workbench.call("vasp.read_doscar", workspace_id="synthetic")
    site = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=1, limit=256)
    assert summary.status.value == "ok", summary.to_jsonable()
    assert site.status.value == "ok", site.to_jsonable()

    unsupported = standard.replace("0 1.00000000", "0 2.00000000", 1)
    (calc / "DOSCAR").write_text(unsupported, encoding="utf-8")
    rejected = workbench.call("vasp.read_doscar", workspace_id="synthetic")
    assert rejected.status.value == "invalid"
    assert rejected.errors[0].details["reason"] == "shape_mismatch"


def test_readers_reject_long_lines_truncation_and_nonfinite_values(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "DOSCAR").write_text(make_doscar().replace("-1 1.0", "-1 " + "1" * 17000, 1), encoding="utf-8")
    result = make_workbench(config, workspace).call("vasp.read_doscar", workspace_id="synthetic", view="total")
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "record_limit"

    workspace, calc = write_calculation(tmp_path / "truncated")
    (calc / "EIGENVAL").write_text("\n".join(make_eigenval().splitlines()[:-1]) + "\n", encoding="utf-8")
    result = make_workbench(config, workspace).call("vasp.read_eigenval", workspace_id="synthetic", view="states")
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "shape_mismatch"


@pytest.mark.parametrize(
    ("command", "file_name", "header", "params"),
    [
        ("vasp.read_doscar", "DOSCAR", "2 2 1\nsystem\nheader\nheader\nheader\n1 -1 200001 0\n", {"view": "total"}),
        ("vasp.read_eigenval", "EIGENVAL", "8 8 1 1\n1\n1\n1\n1\n32 50001 1\n", {"view": "states"}),
        ("vasp.read_procar", "PROCAR", "PROCAR lm decomposed\n# of k-points: 50001 # of bands: 1 # of ions: 1\n", {"view": "weights"}),
    ],
)
def test_reader_dimension_limits_precede_record_allocation(
    config: Config, tmp_path: Path, command: str, file_name: str, header: str, params: dict[str, Any]
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / file_name).write_text(header, encoding="utf-8")
    result = make_workbench(config, workspace).call(command, workspace_id="synthetic", **params)
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "record_limit"


@pytest.mark.parametrize("file_name,command,view", [
    ("DOSCAR", "vasp.read_doscar", "total"),
    ("EIGENVAL", "vasp.read_eigenval", "states"),
    ("PROCAR", "vasp.read_procar", "weights"),
])
def test_electronic_readers_reject_soc_execution_flags(
    config: Config, tmp_path: Path, file_name: str, command: str, view: str
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "INCAR").write_text("ISPIN = 1\nLORBIT = 11\nLSORBIT = .TRUE.\n", encoding="utf-8")
    result = make_workbench(config, workspace).call(command, workspace_id="synthetic", view=view)
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


def test_unlabelled_poscar_retains_geometry_without_assigning_elements(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path, include_context=False)
    (calc / "POSCAR").write_text(
        "GaAs\n1\n3 0 0\n0 3 0\n0 0 3\n1 1\nDirect\n0 0 0\n.5 .5 .5\n", encoding="utf-8"
    )
    workbench = make_workbench(config, workspace)
    summary = workbench.call("vasp.read_electronic_context", workspace_id="synthetic")
    assert summary.status.value == "partial" and not summary.errors
    assert summary.data["formula"] is None and summary.data["nions"] == 2
    assert summary.data["lattice"] == [[3, 0, 0], [0, 3, 0], [0, 0, 3]]
    assert any("POSCAR" in warning and "element labels" in warning for warning in summary.warnings)
    sites = workbench.call("vasp.read_electronic_context", workspace_id="synthetic", view="sites")
    assert sites.status.value == "invalid" and sites.data is None
    assert sites.errors[0].code == "CALCULATION_INVALID"
    assert sites.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(
    "positions",
    [
        "H He\n1 1\nDirect\n0 0 0\n.5 .5 .5\n",
        "1 1\nDirect\n0 0 0 H\n.5 .5 .5 He\n",
    ],
    ids=["element-line", "coordinate-labels"],
)
def test_explicit_elements_equal_to_placeholder_names_are_valid(
    config: Config, tmp_path: Path, positions: str
) -> None:
    workspace, calc = write_calculation(tmp_path, include_context=False)
    (calc / "POSCAR").write_text("test\n1\n3 0 0\n0 3 0\n0 0 3\n" + positions, encoding="utf-8")
    workbench = make_workbench(config, workspace)
    sites = workbench.call("vasp.read_electronic_context", workspace_id="synthetic", view="sites")
    assert sites.status.value == "ok"
    assert [row["element"] for row in sites.data["rows"]] == ["H", "He"]


def test_context_views_report_evidence_and_never_open_forbidden_files(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "KPOINTS").write_text(
        "Band path\n20 ! points per segment\nline mode\nfractional\n"
        "0 0 0 G\n.5 0 0 ! X\n\n.5 0 0 X\n.5 .5 0 # M\n",
        encoding="utf-8",
    )
    for name in ("POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT"):
        (calc / name).write_text("DO_NOT_OPEN_" + name, encoding="utf-8")
    workbench = make_workbench(config, workspace)
    original_open = Path.open
    opened: list[str] = []

    def guarded_open(path: Path, *args: Any, **kwargs: Any):
        opened.append(path.name.upper())
        assert path.name.upper() not in {"POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT"}
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    summary = workbench.call("vasp.read_electronic_context", workspace_id="synthetic")
    assert summary.status.value == "ok", summary.to_jsonable()
    assert summary.data["version_evidence"]["reported_versions"] == ["6.5.0"]
    assert [item["source"] for item in summary.data["electronic_fermi_observations"]] == ["OUTCAR", "vasprun.xml"]
    assert [item["resolution_eV"] for item in summary.data["electronic_fermi_observations"]] == [0.001, 0.01]
    assert summary.data["parameters"]["reported"]["GGA"] == "PE"
    assert summary.data["parameters"]["evidence"]["GGA"]["source_agreement"] == "single_source"
    assert summary.data["convergence"] == {
        "electronic": "converged",
        "ionic": "converged",
        "completed": "converged",
        "evidence_conflicts": [],
    }
    assert all(name not in opened for name in ("POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT"))

    first = workbench.call("vasp.read_electronic_context", workspace_id="synthetic", view="sites", limit=1)
    second = workbench.call(
        "vasp.read_electronic_context", workspace_id="synthetic", view="sites", offset=1,
        expected_id=first.data["dataset_id"], limit=1,
    )
    assert [*first.data["rows"], *second.data["rows"]] == [
        {"site_index": 1, "element": "Ga", "fractional_coordinates": [0.0, 0.0, 0.0]},
        {"site_index": 2, "element": "As", "fractional_coordinates": [0.5, 0.5, 0.5]},
    ]
    kpath = workbench.call("vasp.read_electronic_context", workspace_id="synthetic", view="kpath", limit=8)
    assert kpath.data["points_per_segment"] == 20
    assert kpath.data["coordinate_system"] == "Reciprocal"
    assert [row["start"]["label"] for row in kpath.data["rows"]] == ["G", "X"]
    assert [row["end"]["label"] for row in kpath.data["rows"]] == ["X", "M"]


@pytest.mark.parametrize(
    ("outcar", "xml_version", "expected_status", "expected_versions", "markers", "unrecognized"),
    [
        pytest.param(
            b" vasp.6.5.0 15Apr\n vasp.\n", "6.5.0", "unresolved", ["6.5.0"], 2, 1,
            id="valid-and-empty-marker-is-unresolved",
        ),
        pytest.param(
            b" vasp.6.5.0 15Apr\r vasp.6.4.3 14Apr\r", "6.5.0", "conflicting",
            ["6.4.3", "6.5.0"], 2, 0, id="cr-only-run-headers-conflict",
        ),
        pytest.param(
            b" vasp.6.4.3(build)\n", "6.4.3", "observed_supported", ["6.4.3"], 1, 0,
            id="parenthesized-build-suffix-keeps-version",
        ),
        pytest.param(
            b" vasp.6.4.2 20Jul23\n", "6.4.2", "observed_supported", ["6.4.2"], 1, 0,
            id="supported-6-4-2",
        ),
        pytest.param(
            b" vasp.6.4.99 24Sep2024\n", "6.4.99", "unsupported", ["6.4.99"], 1, 0,
            id="unreviewed-6-4-patch",
        ),
        pytest.param(
            b" vasp.6.3.8 24Sep2024\n", "6.3.8", "unsupported", ["6.3.8"], 1, 0,
            id="unsupported-6-3-x",
        ),
        pytest.param(
            b" vasp.5.4.4 24Sep2024\n", "5.4.4", "unsupported", ["5.4.4"], 1, 0,
            id="unsupported-5-4-4",
        ),
        pytest.param(
            b" vasp.6.5.0 15Apr\n"
            b"| documentation vasp.4.4\nCOPYR = software VASP.\n"
            b"GGA_COMPAT = T compatible to vasp.4.4-vasp.4.6\n",
            "6.5.0", "observed_supported", ["6.5.0"], 1, 0,
            id="supported-header-ignores-body-references",
        ),
        pytest.param(
            b"\xef\xbb\xbf vasp.6.5.0 15Apr\n", "6.5.0", "observed_supported",
            ["6.5.0"], 1, 0, id="utf8-bom-keeps-electronic-compatibility",
        ),
    ],
)
def test_context_version_evidence_uses_shared_outcar_run_header_parser(
    config: Config,
    tmp_path: Path,
    outcar: bytes,
    xml_version: str,
    expected_status: str,
    expected_versions: list[str],
    markers: int,
    unrecognized: int,
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "OUTCAR").write_bytes(outcar)
    xml_path = calc / "vasprun.xml"
    xml_text = xml_path.read_text(encoding="utf-8")
    xml_path.write_text(
        xml_text.replace('name="version">6.5.0', f'name="version">{xml_version}'),
        encoding="utf-8",
    )

    result = make_workbench(config, workspace).call(
        "vasp.read_electronic_context", workspace_id="synthetic"
    )

    evidence = result.data["version_evidence"]
    assert evidence["status"] == expected_status
    assert evidence["reported_versions"] == expected_versions
    assert evidence["outcar_marker_count"] == markers
    assert evidence["outcar_unrecognized_count"] == unrecognized
    source = next(item for item in result.data["source_files"] if item["role"] == "OUTCAR")
    assert source["size_bytes"] == len(outcar)
    assert source["sha256"] == hashlib.sha256(outcar).hexdigest()


@pytest.mark.parametrize("value", ["", "6.4.2-private-canary", "<ignored/>6.4.2"])
def test_context_does_not_echo_or_trust_malformed_xml_version(config: Config, tmp_path: Path, value: str) -> None:
    workspace, calc = write_calculation(tmp_path)
    xml_path = calc / "vasprun.xml"
    xml = xml_path.read_text(encoding="utf-8")
    xml_path.write_text(xml.replace('name="version">6.5.0', f'name="version">{value}'), encoding="utf-8")

    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")

    evidence = result.data["version_evidence"]
    assert evidence["status"] == "unresolved"
    assert evidence["reported_versions"] == ["6.5.0"]
    assert evidence["xml_unrecognized_count"] == 1
    assert "private-canary" not in str(result.to_jsonable())


@pytest.mark.parametrize("newline", [b"\r\n", b"\r"], ids=["crlf", "cr-only"])
def test_context_outcar_line_limit_accepts_exact_cr_boundary_and_preserves_source(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newline: bytes
) -> None:
    workspace, calc = write_calculation(tmp_path)
    records = (calc / "OUTCAR").read_bytes().splitlines()
    records[0] = b"\xef\xbb\xbf" + records[0]
    records.extend([b""] * (12 - len(records)))
    outcar = newline.join(records) + newline
    assert len(outcar.splitlines()) == 12
    monkeypatch.setattr(electronic_common, "MAX_LINES", 12)
    (calc / "OUTCAR").write_bytes(outcar)

    result = make_workbench(config, workspace).call(
        "vasp.read_electronic_context", workspace_id="synthetic"
    )

    assert result.status.value == "ok", result.to_jsonable()
    assert result.data["version_evidence"]["reported_versions"] == ["6.5.0"]
    source = next(item for item in result.data["source_files"] if item["role"] == "OUTCAR")
    assert source["size_bytes"] == len(outcar)
    assert source["sha256"] == hashlib.sha256(outcar).hexdigest()


def test_context_outcar_line_limit_rejects_excess_mixed_cr_records(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, calc = write_calculation(tmp_path)
    records = (calc / "OUTCAR").read_bytes().splitlines()
    records[0] = b"\xef\xbb\xbf" + records[0]
    records.extend([b"padding"] * 5)
    separators = (b"\r", b"\r\n", b"\n")
    outcar = b"".join(
        record + separators[index % len(separators)] for index, record in enumerate(records)
    )
    assert len(outcar.splitlines()) == 13
    assert outcar.count(b"\n") < 12
    monkeypatch.setattr(electronic_common, "MAX_LINES", 12)
    (calc / "OUTCAR").write_bytes(outcar)

    result = make_workbench(config, workspace).call(
        "vasp.read_electronic_context", workspace_id="synthetic"
    )

    assert result.status.value == "invalid", result.to_jsonable()
    assert result.errors[0].details["reason"] == "record_limit"


@pytest.mark.parametrize(
    ("markers", "xml_state", "expected", "conflicts"),
    [
        (
            "aborting loop because EDIFF is reached\naborting loop because NELM was reached\n",
            None,
            "not_converged",
            [],
        ),
        (
            "aborting loop because NELM was reached\naborting loop because EDIFF is reached\n",
            None,
            "converged",
            [],
        ),
        ("", None, "unknown", []),
        ("aborting loop because NELM was reached\n", True, "unknown", ["electronic"]),
        ("aborting loop because EDIFF is reached\n", False, "unknown", ["electronic"]),
    ],
)
def test_context_uses_last_electronic_marker_and_exposes_xml_conflicts(
    config: Config,
    tmp_path: Path,
    markers: str,
    xml_state: bool | None,
    expected: str,
    conflicts: list[str],
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "OUTCAR").write_text(f" vasp.6.5.0 15Apr\nISPIN = 1\n{markers}", encoding="utf-8")
    if xml_state is None:
        (calc / "vasprun.xml").unlink()
    else:
        xml_flag = "true" if xml_state else "false"
        (calc / "vasprun.xml").write_text(
            '<modeling><parameters><i name="ISPIN">1</i></parameters>'
            f'<i name="converged_electronic">{xml_flag}</i></modeling>',
            encoding="utf-8",
        )
    workbench = make_workbench(config, workspace)
    result = workbench.call("vasp.read_electronic_context", workspace_id="synthetic")
    assert result.status.value == "ok", result.to_jsonable()
    assert result.data["convergence"]["electronic"] == expected
    assert result.data["convergence"]["evidence_conflicts"] == conflicts


_NUMERIC_READER_CASES = [
    ("vasp.read_doscar", {"view": "total"}),
    ("vasp.read_doscar", {"view": "site", "site_index": 1}),
    ("vasp.read_eigenval", {"view": "states"}),
    ("vasp.read_procar", {"view": "weights"}),
]


@pytest.mark.parametrize(("command", "view"), _NUMERIC_READER_CASES)
@pytest.mark.parametrize(
    ("flag", "value"),
    [("LSORBIT", "T"), ("LNONCOLLINEAR", ".TRUE."), ("LHFCALC", "T")],
)
def test_outcar_unsupported_mode_rejects_even_without_current_incar(
    config: Config, tmp_path: Path, command: str, view: dict[str, Any], flag: str, value: str
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "INCAR").unlink()
    (calc / "vasprun.xml").unlink()
    (calc / "OUTCAR").write_text(f"ISPIN = 1\n{flag} = {value}\n", encoding="utf-8")
    result = make_workbench(config, workspace).call(command, workspace_id="synthetic", **view)
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(("command", "view"), _NUMERIC_READER_CASES)
@pytest.mark.parametrize("flag", ["LSORBIT", "LNONCOLLINEAR", "LHFCALC"])
def test_xml_unsupported_mode_rejects_for_each_numeric_reader(
    config: Config, tmp_path: Path, command: str, view: dict[str, Any], flag: str
) -> None:
    workspace, calc = write_calculation(tmp_path, include_context=False)
    (calc / "vasprun.xml").write_text(
        f'<modeling><parameters><i name="ISPIN">1</i><i name="{flag}">true</i>'
        "</parameters></modeling>",
        encoding="utf-8",
    )
    result = make_workbench(config, workspace).call(command, workspace_id="synthetic", **view)
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(("command", "view"), _NUMERIC_READER_CASES)
def test_incar_outcar_ispin_conflict_rejects_for_each_numeric_reader(
    config: Config, tmp_path: Path, command: str, view: dict[str, Any]
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "vasprun.xml").unlink()
    (calc / "OUTCAR").write_text("ISPIN = 2\n", encoding="utf-8")
    result = make_workbench(config, workspace).call(command, workspace_id="synthetic", **view)
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(("command", "view"), _NUMERIC_READER_CASES)
def test_incar_only_ispin_is_not_execution_evidence_and_summaries_remain_available(
    config: Config, tmp_path: Path, command: str, view: dict[str, Any]
) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "OUTCAR").unlink()
    (calc / "vasprun.xml").unlink()
    workbench = make_workbench(config, workspace)

    result = workbench.call(command, workspace_id="synthetic", **view)
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"

    summary = workbench.call(command, workspace_id="synthetic", view="summary")
    assert summary.status.value == "ok", summary.to_jsonable()
    assert summary.data["spin_evidence"] == {
        "incar_requested_ispin": 1,
        "execution_ispin": None,
        "execution_ispin_sources": [],
        "file_ispin_observed": 1,
        "file_evidence": {
            "vasp.read_doscar": "DOSCAR channel layout",
            "vasp.read_eigenval": "EIGENVAL first-line field 4",
            "vasp.read_procar": "PROCAR spin-block layout",
        }[command],
    }


@pytest.mark.parametrize(("command", "view"), _NUMERIC_READER_CASES)
@pytest.mark.parametrize(
    "execution_files",
    [("OUTCAR",), ("vasprun.xml",), ("OUTCAR", "vasprun.xml")],
)
def test_execution_files_without_ispin_do_not_authorize_numeric_views(
    config: Config,
    tmp_path: Path,
    command: str,
    view: dict[str, Any],
    execution_files: tuple[str, ...],
) -> None:
    workspace, calc = write_calculation(tmp_path)
    if "OUTCAR" in execution_files:
        (calc / "OUTCAR").write_text(" vasp.6.5.0 15Apr\nNIONS = 2\n", encoding="utf-8")
    else:
        (calc / "OUTCAR").unlink()
    if "vasprun.xml" in execution_files:
        (calc / "vasprun.xml").write_text(
            '<modeling><parameters><i name="ENCUT">520</i></parameters></modeling>',
            encoding="utf-8",
        )
    else:
        (calc / "vasprun.xml").unlink()

    result = make_workbench(config, workspace).call(
        command, workspace_id="synthetic", **view
    )
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


def test_eigenval_header_only_rejects_states_but_reports_summary(
    config: Config, tmp_path: Path
) -> None:
    workspace, calc = write_calculation(tmp_path, include_context=False)
    (calc / "INCAR").unlink()
    workbench = make_workbench(config, workspace)

    states = workbench.call("vasp.read_eigenval", workspace_id="synthetic", view="states")
    assert states.status.value == "invalid"
    assert states.errors[0].details["reason"] == "unsupported_layout"

    summary = workbench.call("vasp.read_eigenval", workspace_id="synthetic", view="summary")
    assert summary.status.value == "ok", summary.to_jsonable()
    assert summary.data["header_ispin"] == 1
    assert summary.data["spin_evidence"] == {
        "incar_requested_ispin": None,
        "execution_ispin": None,
        "execution_ispin_sources": [],
        "file_ispin_observed": 1,
        "file_evidence": "EIGENVAL first-line field 4",
    }


@pytest.mark.parametrize(("command", "view"), _NUMERIC_READER_CASES)
@pytest.mark.parametrize("ispin", [1, 2])
def test_outcar_execution_ispin_allows_numeric_pages_without_xml(
    config: Config, tmp_path: Path, command: str, view: dict[str, Any], ispin: int
) -> None:
    workspace, calc = write_calculation(tmp_path, ispin=ispin)
    (calc / "vasprun.xml").unlink()

    result = make_workbench(config, workspace).call(
        command, workspace_id="synthetic", **view
    )
    assert result.status.value == "ok", result.to_jsonable()
    assert {row["spin"] for row in result.data["rows"]} == (
        {"sum"} if ispin == 1 else {"up", "down"}
    )


@pytest.mark.parametrize(
    ("command", "view", "filename", "content"),
    [
        ("vasp.read_doscar", {"view": "total"}, "DOSCAR", make_doscar(ispin=2)),
        ("vasp.read_eigenval", {"view": "states"}, "EIGENVAL", make_eigenval(ispin=2)),
        ("vasp.read_procar", {"view": "weights"}, "PROCAR", make_procar(ispin=2)),
    ],
)
def test_numeric_file_spin_layout_must_match_execution_ispin(
    config: Config,
    tmp_path: Path,
    command: str,
    view: dict[str, Any],
    filename: str,
    content: str,
) -> None:
    workspace, calc = write_calculation(tmp_path, ispin=1)
    (calc / filename).write_text(content, encoding="utf-8")
    result = make_workbench(config, workspace).call(command, workspace_id="synthetic", **view)
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


def test_eigenval_header_ispin_must_match_band_column_layout(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path, ispin=1)
    (calc / "INCAR").write_text("ISPIN = 2\nLORBIT = 11\n", encoding="utf-8")
    (calc / "OUTCAR").write_text("ISPIN = 2\n", encoding="utf-8")
    (calc / "vasprun.xml").unlink()
    eigenval = make_eigenval(ispin=1).replace("8 8 1 1", "8 8 1 2", 1)
    (calc / "EIGENVAL").write_text(eigenval, encoding="utf-8")

    result = make_workbench(config, workspace).call(
        "vasp.read_eigenval", workspace_id="synthetic", view="states"
    )
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(
    ("command", "view"),
    [
        ("vasp.read_doscar", "total"),
        ("vasp.read_procar", "weights"),
    ],
)
def test_single_channel_doscar_and_procar_require_execution_ispin(
    config: Config, tmp_path: Path, command: str, view: str
) -> None:
    workspace, calc = write_calculation(tmp_path)
    for name in ("INCAR", "OUTCAR", "vasprun.xml"):
        (calc / name).unlink()
    if command == "vasp.read_procar":
        procar_path = calc / "PROCAR"
        procar = procar_path.read_text(encoding="utf-8")
        title, header, rest = procar.split("\n", 2)
        procar_path.write_text(
            f"{title}\n{header}\nspin component 1\n{rest}", encoding="utf-8"
        )

    result = make_workbench(config, workspace).call(
        command, workspace_id="synthetic", view=view
    )
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"


def test_pagination_identity_response_budget_and_private_call_cache(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, calc = write_calculation(tmp_path)
    workbench = make_workbench(config, workspace)
    first = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="total", limit=1)
    assert first.data["next_offset"] == 1
    page = workbench.call(
        "vasp.read_doscar", workspace_id="synthetic", view="total", offset=1, limit=1,
        expected_id=first.data["dataset_id"],
    )
    assert page.data["rows"][0]["energy_index"] == 2
    assert len(json.dumps(page.to_jsonable(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 192 * 1024
    missing_id = workbench.call("vasp.read_doscar", workspace_id="synthetic", view="total", offset=1)
    assert missing_id.errors[0].code == "ARGUMENT_INVALID"
    wrong_id = workbench.call(
        "vasp.read_doscar", workspace_id="synthetic", view="total", offset=1, expected_id="0" * 64, limit=1
    )
    assert wrong_id.errors[0].details["reason"] == "source_changed"

    import dft_workbench.plugins.vasp.electronic as electronic

    monkeypatch.setattr(electronic, "PAGE_BYTES", 1800)
    shortened = workbench.call("vasp.read_procar", workspace_id="synthetic", view="weights", limit=256)
    assert shortened.status.value == "ok"
    assert 0 < shortened.data["returned_rows"] < shortened.data["total_rows"]
    assert shortened.data["next_offset"] == shortened.data["returned_rows"]
    monkeypatch.setattr(electronic, "PAGE_BYTES", 192 * 1024)

    before = (calc / "DOSCAR").stat()
    original = (calc / "DOSCAR").read_text(encoding="utf-8")
    changed = original.replace("1.0 2.0", "9.0 2.0", 1)
    assert len(changed) == len(original)
    (calc / "DOSCAR").write_text(changed, encoding="utf-8")
    os.utime(calc / "DOSCAR", ns=(before.st_atime_ns, before.st_mtime_ns))
    changed_page = workbench.call(
        "vasp.read_doscar", workspace_id="synthetic", view="total", offset=2,
        expected_id=first.data["dataset_id"], limit=1,
    )
    assert changed_page.status.value == "invalid"
    assert changed_page.errors[0].details["reason"] == "source_changed"

    calls = 0
    procar_calls = 0
    scan = electronic.scan_doscar
    procar_scan = electronic.scan_procar

    def counted_scan(*args: Any, **kwargs: Any):
        nonlocal calls
        calls += 1
        return scan(*args, **kwargs)

    def counted_procar_scan(*args: Any, **kwargs: Any):
        nonlocal procar_calls
        procar_calls += 1
        return procar_scan(*args, **kwargs)

    monkeypatch.setattr(electronic, "scan_doscar", counted_scan)
    monkeypatch.setattr(electronic, "scan_procar", counted_procar_scan)
    core_stores: list[dict[str, Any]] = []
    vasp_stores: list[dict[str, Any]] = []
    nested_trace: list[tuple[str, str]] = []

    def vasp_scope(context, _params):
        vasp_stores.append(context.temporary_storage)
        context.temporary_storage["scope_probe"] = True
        return {"owner": "vasp"}

    def nested(context, _params):
        core_stores.append(context.temporary_storage)
        context.temporary_storage["outer_probe"] = True
        context.call("vasp.scope_probe")
        sites = context.call("vasp.read_electronic_context", workspace_id="synthetic", view="sites", limit=1)
        nested_trace.append(("sites", sites.status.value))
        with pytest.raises(WorkbenchError) as bad_context_page:
            context.call(
                "vasp.read_electronic_context", workspace_id="synthetic", view="sites", limit=1,
                offset=1, expected_id="0" * 64,
            )
        nested_trace.append(("bad_context_page", str(bad_context_page.value.details["reason"])))
        assert bad_context_page.value.details["reason"] == "source_changed"
        dos_summary = context.call("vasp.read_doscar", workspace_id="synthetic")
        assert dos_summary.status.value == "ok"
        nested_trace.append(("dos_summary", dos_summary.status.value))
        site_one = context.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=1, limit=2)
        site_two = context.call("vasp.read_doscar", workspace_id="synthetic", view="site", site_index=2, limit=2)
        assert site_one.status.value == site_two.status.value == "ok"
        nested_trace.append(("dos_sites", f"{site_one.status.value}/{site_two.status.value}"))
        first_page = context.call("vasp.read_doscar", workspace_id="synthetic", view="total", limit=1)
        nested_trace.append(("dos_first", first_page.status.value))
        context.call(
            "vasp.read_doscar", workspace_id="synthetic", view="total", offset=1,
            expected_id=first_page.data["dataset_id"], limit=1,
        )
        nested_trace.append(("dos_next", "called"))
        procar_summary = context.call("vasp.read_procar", workspace_id="synthetic")
        procar_all = context.call("vasp.read_procar", workspace_id="synthetic", view="weights", limit=2)
        procar_site_one = context.call(
            "vasp.read_procar", workspace_id="synthetic", view="weights", site_index=1, limit=2
        )
        procar_site_two = context.call(
            "vasp.read_procar", workspace_id="synthetic", view="weights", site_index=2, limit=2
        )
        assert all(
            item.status.value == "ok"
            for item in (procar_summary, procar_all, procar_site_one, procar_site_two)
        )
        nested_trace.append(("procar_views", "/".join(
            item.status.value for item in (procar_summary, procar_all, procar_site_one, procar_site_two)
        )))
        return {"core_id": id(context.temporary_storage), "sites_id": sites.data["dataset_id"]}

    workbench.runtime.registry.command("vasp.scope_probe", vasp_scope, owner="vasp")
    workbench.runtime.registry.command("core.nested_electronic_probe", nested, owner="core")
    result = workbench.call("core.nested_electronic_probe")
    assert result.status.value == "ok", (result.to_jsonable(), nested_trace)
    assert workbench.runtime._call_storage.get() is None
    assert calls == 1
    assert procar_calls == 1
    assert core_stores[0] is not vasp_stores[0]
    assert "scope_probe" not in core_stores[0]
    assert "_electronic_reader_indexes" in vasp_stores[0]
    workbench.call("core.nested_electronic_probe")
    assert calls == 2
    assert procar_calls == 2
    assert core_stores[0] is not core_stores[1]
    assert vasp_stores[0] is not vasp_stores[1]


def test_larger_dos_pages_keep_identity_budget_and_tail_validation(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dft_workbench.plugins.vasp import electronic

    ions, nedos = 32, 1001
    workspace, calc = write_calculation(tmp_path, ispin=2, nions=ions)
    doscar = calc / "DOSCAR"
    original = make_doscar(ispin=2, nions=ions, nedos=nedos, energies=[-1 + n / 500 for n in range(nedos)])
    doscar.write_text(original, encoding="utf-8")
    config.set_enabled_plugins(["vasp", "electronic_structure"])
    workbench = make_workbench(config, workspace)
    real_scan = electronic.scan_doscar
    scans = 0

    def count_scan(*args, **kwargs):
        nonlocal scans
        scans += 1
        return real_scan(*args, **kwargs)

    monkeypatch.setattr(electronic, "scan_doscar", count_scan)
    for command, selector in (
        ("vasp.read_doscar", {"view": "total"}),
        ("electronic_structure.dos", {"energy_reference": "file"}),
    ):
        args = {"workspace_id": "synthetic", **selector}
        before = scans
        large = workbench.call(command, limit=1024, **args)
        assert large.status.value == "ok", large.to_jsonable()
        assert scans == before + 1
        assert large.data["returned_rows"] == large.data["next_offset"] == 1024
        assert large.data["total_rows"] == nedos * 2
        assert len(json.dumps(large.to_jsonable(), ensure_ascii=False, separators=(",", ":")).encode()) <= 192 * 1024
        narrow = workbench.call(command, limit=256, **args)
        assert narrow.data["rows"] == large.data["rows"][:256]
        assert narrow.data["dataset_id"] == large.data["dataset_id"]
        assert workbench.call(command, limit=1025, **args).errors[0].code == "ARGUMENT_INVALID"
        doscar.write_text(original + "unexpected tail\n", encoding="utf-8")
        invalid = workbench.call(command, limit=1024, offset=1024, expected_id=large.data["dataset_id"], **args)
        assert invalid.errors[0].details["reason"] == "shape_mismatch"
        doscar.write_text(original, encoding="utf-8")
    assert workbench.runtime._call_storage.get() is None


def test_kpath_nested_pages_keep_metadata_and_count_it_toward_budget(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, _ = write_calculation(tmp_path)
    workbench = make_workbench(config, workspace)

    def nested_kpath(context, _params):
        first = context.call(
            "vasp.read_electronic_context", workspace_id="synthetic", view="kpath", limit=1
        )
        second = context.call(
            "vasp.read_electronic_context",
            workspace_id="synthetic",
            view="kpath",
            offset=first.data["next_offset"],
            expected_id=first.data["dataset_id"],
            limit=1,
        )
        assert first.status.value == second.status.value == "ok"
        return {"pages": [first.data, second.data]}

    workbench.runtime.registry.command("core.nested_kpath_probe", nested_kpath, owner="core")
    outer = workbench.call("core.nested_kpath_probe")
    assert outer.status.value == "ok", outer.to_jsonable()
    first, last = outer.data["pages"]
    assert first["next_offset"] == 1
    assert last["offset"] == 1 and last["next_offset"] is None
    for page in (first, last):
        assert page["coordinate_system"] == first["coordinate_system"]
        assert page["points_per_segment"] == 20

    initial = workbench.call("vasp.read_electronic_context", workspace_id="synthetic", view="kpath", limit=1)
    assert initial.status.value == "ok"
    payload_without_page_metadata = initial.to_jsonable()
    payload_without_page_metadata["data"].pop("coordinate_system")
    payload_without_page_metadata["data"].pop("points_per_segment")
    metadata_omitted_bytes = len(
        json.dumps(payload_without_page_metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )

    import dft_workbench.plugins.vasp.electronic as electronic

    monkeypatch.setattr(electronic, "PAGE_BYTES", metadata_omitted_bytes)
    bounded = workbench.call("vasp.read_electronic_context", workspace_id="synthetic", view="kpath", limit=1)
    assert bounded.status.value == "invalid"
    assert bounded.errors[0].details["reason"] == "record_limit"


@pytest.mark.subprocess
def test_tool_declarations_and_three_entrypoint_parity(config: Config, tmp_path: Path) -> None:
    workspace, _ = write_calculation(tmp_path)
    workbench = make_workbench(config, workspace)
    params = {"workspace_id": "synthetic", "view": "states", "limit": 2}
    python_result = workbench.call("vasp.read_eigenval", **params)
    tool_names = {item["name"] for item in workbench.list_tools()}
    assert {"vasp_read_doscar", "vasp_read_eigenval", "vasp_read_procar", "vasp_read_electronic_context"} <= tool_names

    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    cli = subprocess.run(
        [sys.executable, "-m", "dft_workbench", "--home", str(config.home), "--json", "call", "vasp.read_eigenval", "--params", json.dumps(params)],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=30, check=False,
    )
    assert cli.returncode == 0, cli.stderr
    cli_payload = json.loads(cli.stdout)
    assert cli_payload["data"]["rows"] == python_result.data["rows"]
    assert cli_payload["data"]["dataset_id"] == python_result.data["dataset_id"]


@pytest.mark.subprocess
def test_mcp_stdio_lists_and_calls_native_readers_within_frame_limit(config: Config, tmp_path: Path) -> None:
    workspace, _ = write_calculation(tmp_path)
    make_workbench(config, workspace)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env.pop("DFTW_PRIVATE_GAAS_ROOT", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(config.home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        bufsize=1,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}},
        }) + "\n")
        proc.stdin.flush()
        _mcp_read(proc)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
        proc.stdin.flush()
        listed, list_frame = _mcp_read(proc)
        assert len(list_frame) < 2_097_152
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert {"vasp_read_doscar", "vasp_read_eigenval", "vasp_read_procar", "vasp_read_electronic_context"} <= names

        proc.stdin.write(json.dumps({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "vasp_read_eigenval", "arguments": {"workspace_id": "synthetic", "view": "states", "limit": 2}},
        }) + "\n")
        proc.stdin.flush()
        called, call_frame = _mcp_read(proc)
        assert len(call_frame) < 2_097_152
        assert called["result"]["isError"] is False
        payload = json.loads(called["result"]["content"][0]["text"])
        assert len(payload["data"]["rows"]) == 2
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        proc.wait(timeout=30)
        if proc.stderr is not None:
            proc.stderr.close()


def test_xml_array_rows_preserve_late_execution_evidence(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(electronic, "_XML_ELEMENT_LIMIT", 14)
    monkeypatch.setattr(electronic, "_XML_ARRAY_ROW_LIMIT", 16)
    workspace, calc = write_calculation(tmp_path)
    xml = (
        b"<modeling><calculation><projected><array><set><set><set><set>"
        + b"<r>0.1 0.2</r>" * 16
        + b"</set></set></set></set></array></projected></calculation>"
        b'<generator><i name="version">6.4.0</i></generator>'
        b'<parameters><i name="ISPIN">2</i></parameters>'
        b'<i name="converged_electronic">false</i><i name="efermi">0.123</i></modeling>'
    )
    (calc / "vasprun.xml").write_bytes(xml)

    with make_workbench(config, workspace) as bench:
        summary = bench.call("vasp.read_electronic_context", workspace_id="synthetic")
        dos = bench.call("vasp.read_doscar", workspace_id="synthetic", view="total")

    assert summary.status.value == "ok"
    assert summary.data["version_evidence"]["status"] == "conflicting"
    assert summary.data["version_evidence"]["reported_versions"] == ["6.4.0", "6.5.0"]
    assert summary.data["execution_parameter_conflicts"] == ["ISPIN"]
    assert summary.data["convergence"]["electronic"] == "unknown"
    assert summary.data["convergence"]["evidence_conflicts"] == ["electronic"]
    assert summary.data["electronic_fermi_observations"][-1] == {
        "source": "vasprun.xml", "energy_eV": 0.123, "resolution_eV": 0.001, "observation_count": 1,
    }
    source = next(item for item in summary.data["source_files"] if item["role"] == "vasprun.xml")
    assert source["size_bytes"] == len(xml)
    assert source["sha256"] == hashlib.sha256(xml).hexdigest()
    assert dos.status.value == "invalid"
    assert dos.errors[0].details["reason"] == "unsupported_layout"


@pytest.mark.parametrize(
    ("block", "rows", "tail", "reason"),
    [
        pytest.param("projected", "<r>0</r>" * 9, "</modeling>", "record_limit", id="array-row-limit"),
        pytest.param("other", "<r>0</r>", "</modeling>", "record_limit", id="unexpected-array-path"),
        pytest.param("projected", '<r name="other">0</r>', "</modeling>", "record_limit", id="row-with-attribute"),
        pytest.param("projected", "<r><other/></r>", "</modeling>", "record_limit", id="non-array-child"),
        pytest.param("projected", "<r>0</r>" * 8, "</broken>", "shape_mismatch", id="malformed-tail"),
    ],
)
def test_xml_array_rows_remain_bounded_and_validate_the_tail(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    block: str, rows: str, tail: str, reason: str,
) -> None:
    monkeypatch.setattr(electronic, "_XML_ELEMENT_LIMIT", 8)
    monkeypatch.setattr(electronic, "_XML_ARRAY_ROW_LIMIT", 8)
    workspace, calc = write_calculation(tmp_path)
    (calc / "vasprun.xml").write_text(
        f"<modeling><calculation><{block}><array><set><set><set><set>"
        f"{rows}</set></set></set></set></array></{block}></calculation>{tail}",
        encoding="utf-8",
    )

    with make_workbench(config, workspace) as bench:
        result = bench.call("vasp.read_electronic_context", workspace_id="synthetic")

    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == reason


def test_xml_rejects_dtd_and_depth_overflow(config: Config, tmp_path: Path) -> None:
    workspace, calc = write_calculation(tmp_path)
    (calc / "vasprun.xml").write_text('<!DOCTYPE modeling [<!ENTITY x "unsafe">]><modeling/>', encoding="utf-8")
    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "unsupported_layout"

    workspace, calc = write_calculation(tmp_path / "deep")
    depth = 70
    (calc / "vasprun.xml").write_text("<a>" * depth + "</a>" * depth, encoding="utf-8")
    result = make_workbench(config, workspace).call("vasp.read_electronic_context", workspace_id="synthetic")
    assert result.status.value == "invalid"
    assert result.errors[0].details["reason"] == "record_limit"
