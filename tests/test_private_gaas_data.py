"""Opt-in regression tests against the user's local GaAs VASP 6.5.0 dataset.

These tests never ship or copy raw VASP output. Set
``DFTW_PRIVATE_GAAS_ROOT`` to the private calculation tree to enable them; the
module skips otherwise. The source tree is treated as read-only.

Recorded expectations come from the raw OUTCAR/OSZICAR/vasprun.xml/POSCAR/
CONTCAR files in that tree and were independently cross-checked with pymatgen
and line-oriented regex extraction during the 2026-11-09 validation run.
The 2026-12-12 replay checked OUTCAR diagnostics and the two version sources.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry

pytestmark = pytest.mark.external_backend

_PRIVATE_ROOT = os.environ.get("DFTW_PRIVATE_GAAS_ROOT")
if not _PRIVATE_ROOT:
    pytest.skip("DFTW_PRIVATE_GAAS_ROOT is not configured", allow_module_level=True)

ROOT = Path(_PRIVATE_ROOT)
if not ROOT.is_dir():
    pytest.skip(f"DFTW_PRIVATE_GAAS_ROOT is not a directory: {ROOT}", allow_module_level=True)

CASES: dict[str, dict] = {
    "1-opt": {
        "outcar_status": "ok",
        "encut": 400.0,
        "e_toten": -33.14075489,
        "e_without_entropy": -33.14068626,
        "e_sigma0": -33.14072058,
        "ionic": "converged",
        "ionic_steps": 3,
        "scf_records": 22,
        "force_blocks": 3,
        "force_valid": True,
        "final_a": 5.761404863092523,
    },
    "5-scf": {
        "outcar_status": "ok",
        "encut": 270.0,
        "e_toten": -33.14441742,
        "e_without_entropy": -33.14441742,
        "e_sigma0": -33.14441742,
        "ionic": "not_applicable",
        "ionic_steps": 1,
        "scf_records": 13,
        "force_blocks": 1,
        "force_valid": True,
        "final_a": 5.761404863092523,
    },
    "6-dos": {
        "outcar_status": "partial",
        "encut": 270.0,
        "e_toten": -33.14882051,
        "e_without_entropy": -33.14882051,
        "e_sigma0": -33.14882051,
        "ionic": "not_applicable",
        "ionic_steps": 1,
        "scf_records": 2,
        "force_blocks": 0,
        "force_valid": False,
        "final_a": 5.761404863092523,
    },
    "7-band": {
        "outcar_status": "partial",
        "encut": 270.0,
        "e_toten": -31.43642602,
        "e_without_entropy": -31.43596559,
        "e_sigma0": -31.4361958,
        "ionic": "not_applicable",
        "ionic_steps": 1,
        "scf_records": 6,
        "force_blocks": 0,
        "force_valid": False,
        "final_a": 5.761404863092523,
    },
    "2-Ktest/k-points3": {
        "outcar_status": "partial",
        "encut": 400.0,
        "e_toten": -33.02410978,
        "e_without_entropy": -33.02374167,
        "e_sigma0": -33.02392573,
        "ionic": "not_applicable",
        "ionic_steps": 100,
        "scf_records": 210,
        "force_blocks": 100,
        "force_valid": True,
        "final_a": 5.761404863092523,
    },
    "3-ENCUT/encut270": {
        "outcar_status": "partial",
        "encut": 270.0,
        "e_toten": -33.14442268,
        "e_without_entropy": -33.14438299,
        "e_sigma0": -33.14440283,
        "ionic": "not_applicable",
        "ionic_steps": 100,
        "scf_records": 210,
        "force_blocks": 100,
        "force_valid": True,
        "final_a": 5.761404863092523,
    },
    "4-lattice/scale-0.94": {
        "outcar_status": "ok",
        "encut": 270.0,
        "e_toten": -31.61730283,
        "e_without_entropy": -31.61730283,
        "e_sigma0": -31.61730283,
        "ionic": "converged",
        "ionic_steps": 1,
        "scf_records": 12,
        "force_blocks": 1,
        "force_valid": True,
        "final_a": 5.415720571306972,
    },
}

P0_FILES = ("OUTCAR", "OSZICAR", "vasprun.xml", "INCAR", "KPOINTS", "POSCAR", "CONTCAR")


@pytest.fixture(scope="module")
def private_workbench(tmp_path_factory: pytest.TempPathFactory) -> tuple[Workbench, Path]:
    home = tmp_path_factory.mktemp("private-gaas-home")
    config = Config.load(home=home)
    WorkspaceRegistry(config).add(name="private-gaas", path=ROOT, workspace_id="private-gaas")
    return Workbench(config=config), home


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


FLOAT = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[Ee][-+]?\d+)?"


def _raw_oszicar(path: Path) -> dict:
    ionic: list[tuple[int, float, float]] = []
    scf: list[float] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        scf_match = re.match(r"^\s*(?:DAV|RMM|DIA|CG|DMP|EDD|SDA|BSE|CGA|LDIAG):\s*(\d+)\s+(" + FLOAT + ")", line)
        if scf_match:
            scf.append(float(scf_match.group(2)))
            continue
        ionic_match = re.match(r"^\s*(\d+)\s+F=\s*(" + FLOAT + r")\s+E0=\s*(" + FLOAT + ")", line)
        if ionic_match:
            ionic.append((int(ionic_match.group(1)), float(ionic_match.group(2)), float(ionic_match.group(3))))
    return {"ionic": ionic, "scf": scf}


def _raw_force_blocks(path: Path) -> list[dict]:
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    blocks: list[dict] = []
    index = 0
    while index < len(lines):
        if "POSITION" in lines[index] and "TOTAL-FORCE" in lines[index]:
            index += 1
            while index < len(lines) and not lines[index].lstrip().startswith("---"):
                index += 1
            forces: list[list[float]] = []
            positions: list[list[float]] = []
            while index < len(lines):
                current = lines[index].strip()
                if current.startswith("---"):
                    if forces:
                        break
                    index += 1
                    continue
                numbers = re.findall(FLOAT, current)
                if len(numbers) >= 6:
                    try:
                        positions.append([float(value) for value in numbers[0:3]])
                        forces.append([float(value) for value in numbers[3:6]])
                    except ValueError:
                        pass
                index += 1
            if forces:
                norms = [math.sqrt(sum(component * component for component in force)) for force in forces]
                blocks.append(
                    {
                        "atom_count": len(forces),
                        "max_force": max(norms),
                        "rms_force": math.sqrt(sum(value * value for value in norms) / len(norms)),
                        "positions": positions,
                    }
                )
        index += 1
    return blocks


def _export_rows(path: Path, fmt: str) -> list[dict]:
    if fmt == "csv":
        with path.open("r", encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload["rows"]


def _assert_export_contract(
    workbench: Workbench,
    home: Path,
    result,
    *,
    expected_rows: int,
    expected_dataset: str,
    expected_columns: dict[str, str],
    expected_status: str,
) -> list[dict]:
    assert result.status.value == expected_status, result.warnings
    assert result.data["row_count"] == expected_rows
    assert result.data["verification"]["values_match"] is True
    data_file = home / "output" / result.data["output_path"]
    manifest_file = home / "output" / result.data["manifest_path"]
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest["status"] == expected_status
    assert manifest["dataset_kind"] == expected_dataset
    assert {column["name"]: column["unit"] for column in manifest["columns"]} == expected_columns
    assert manifest["output_files"][0]["sha256"] == _sha256(data_file)
    assert manifest["output_files"][0]["size_bytes"] == data_file.stat().st_size
    assert result.data["output_sha256"] == _sha256(data_file)
    assert result.data["manifest_sha256"] == _sha256(manifest_file)
    for source in manifest["source_files"]:
        assert source["sha256"] == _sha256(ROOT / source["relative_path"])

    validation = workbench.call("data_export.validate", manifest_path=result.data["manifest_path"])
    assert validation.status.value == "ok"
    assert validation.data["verified"] is True
    assert validation.data["status"] == expected_status
    return _export_rows(data_file, result.data["format"])


SCF_COLUMNS = {"ionic_step": "1", "scf_step": "1", "energy_eV": "eV"}
FORCE_COLUMNS = {
    "block": "1",
    "max_force_eV_per_A": "eV/A",
    "rms_force_eV_per_A": "eV/A",
    "atom_count": "1",
}
SCF_EXPORT_CASES = (
    ("1-opt", "csv"),
    ("1-opt", "json"),
    ("5-scf", "csv"),
    ("5-scf", "json"),
    ("2-Ktest/k-points3", "csv"),
    ("3-ENCUT/encut270", "json"),
    ("4-lattice/scale-0.94", "csv"),
)
FORCE_EXPORT_CASES = (
    ("1-opt", "csv"),
    ("1-opt", "json"),
    ("5-scf", "csv"),
    ("5-scf", "json"),
    ("2-Ktest/k-points3", "csv"),
    ("3-ENCUT/encut270", "json"),
    ("4-lattice/scale-0.94", "csv"),
)


def _cli_payload(home: Path, command: str, params: dict, expected_returncode: int = 0) -> dict:
    env = os.environ.copy()
    env["DFTW_HOME"] = str(home)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(home),
            "--json",
            "call",
            command,
            "--params",
            json.dumps(params),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=120,
        check=False,
    )
    assert completed.returncode == expected_returncode, (completed.returncode, completed.stderr)
    return json.loads(completed.stdout)


def _read_message(proc: subprocess.Popen[str]) -> dict:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout"
    return json.loads(line)


def _mcp_payload(home: Path, name: str, arguments: dict, expect_error: bool = False) -> dict:
    env = os.environ.copy()
    env["DFTW_HOME"] = str(home)
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest-private", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        _read_message(proc)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        called = _read_message(proc)
        assert called["result"]["isError"] is expect_error
        return json.loads(called["result"]["content"][0]["text"])
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=30)
        if proc.stderr:
            proc.stderr.close()


@pytest.mark.parametrize("relative,expected", list(CASES.items()), ids=list(CASES))
def test_private_inspect_matches_recorded_values(
    private_workbench: tuple[Workbench, Path], relative: str, expected: dict
) -> None:
    workbench, _home = private_workbench
    result = workbench.call(
        "vasp.inspect_calculation", workspace_id="private-gaas", calculation_path=relative
    )

    # The routine kinetic energy correction to EATOM is present in every run.
    assert result.status.value == expected["outcar_status"], result.warnings
    if expected["outcar_status"] == "ok":
        assert not result.warnings
    else:
        assert "OUTCAR reports a warning." in result.warnings
        assert "OUTCAR reports an error." not in result.warnings
    data = result.data
    assert data["structure_initial"]["formula"] == "Ga4As4"
    assert data["structure_initial"]["atom_count"] == 8
    assert data["parameters"]["ENCUT"] == expected["encut"]
    assert data["energies"]["free_energy_TOTEN_eV"] == pytest.approx(expected["e_toten"], abs=1e-8)
    assert data["energies"]["energy_without_entropy_eV"] == pytest.approx(
        expected["e_without_entropy"], abs=1e-8
    )
    assert data["energies"]["energy_sigma_to_zero_eV"] == pytest.approx(expected["e_sigma0"], abs=1e-8)
    assert data["structure_final"]["lattice"][0][0] == pytest.approx(expected["final_a"], abs=1e-9)
    assert data["convergence"]["electronic"] == "converged"
    assert data["convergence"]["ionic"] == expected["ionic"]
    assert data["convergence"]["completed"] == "converged"
    assert data["potcar_metadata"]["titel"] == ["PAW_PBE Ga 08Apr2002", "PAW_PBE As 22Sep2009"]
    assert data["potcar_metadata"]["enmax"] == [134.678, 208.702]
    assert data["potcar_metadata"]["max_enmax"] == 208.702
    encoded = json.dumps(result.to_jsonable(), ensure_ascii=False)
    assert "parameters from file" not in encoded
    assert "RCORE" not in encoded

    if expected["force_valid"]:
        assert data["force_summary"] is not None
        assert data["stress"]["kbar"] is not None
    else:
        assert data["force_summary"] is None
        assert data["stress"]["kbar"] is None
        assert data["stress"]["GPa"] is None
        assert any("stress and forces are not correct" in warning for warning in result.warnings)


@pytest.mark.parametrize("relative,expected", list(CASES.items()), ids=list(CASES))
def test_private_convergence_and_series_match_recorded_values(
    private_workbench: tuple[Workbench, Path], relative: str, expected: dict
) -> None:
    workbench, _home = private_workbench
    convergence = workbench.call(
        "vasp.check_convergence", workspace_id="private-gaas", calculation_path=relative
    )
    assert convergence.data["convergence"]["electronic"] == "converged"
    assert convergence.data["convergence"]["ionic"] == expected["ionic"]
    assert convergence.data["convergence"]["completed"] == "converged"

    ionic = workbench.call(
        "vasp.extract_series",
        workspace_id="private-gaas",
        calculation_path=relative,
        series_name="ionic_energy",
    )
    assert ionic.data["series"] is not None
    assert len(ionic.data["series"]["x"]) == expected["ionic_steps"]
    assert ionic.data["series"]["y"][-1] == pytest.approx(expected["e_toten"], abs=1e-5)

    scf = workbench.call(
        "vasp.extract_series",
        workspace_id="private-gaas",
        calculation_path=relative,
        series_name="scf_energy",
    )
    assert scf.data["series"] is not None
    assert len(scf.data["series"]["y"]) == expected["scf_records"]

    force = workbench.call(
        "vasp.extract_series",
        workspace_id="private-gaas",
        calculation_path=relative,
        series_name="force_summary",
    )
    if expected["force_valid"]:
        assert force.data["series"] is not None
        assert len(force.data["series"]["y"]) == expected["force_blocks"]
    else:
        assert force.data["series"] is None
        assert any("stress and forces are not correct" in warning for warning in force.warnings)


def test_private_compare_flags_kpoint_mesh_and_cell_volume(private_workbench: tuple[Workbench, Path]) -> None:
    workbench, _home = private_workbench

    kpoints = workbench.call(
        "vasp.compare_calculations",
        workspace_id="private-gaas",
        calculation_paths=["2-Ktest/k-points3", "2-Ktest/k-points11"],
    )
    # The default settings_audit reports a known sampling conflict as non-comparable.
    assert kpoints.data["comparability"] == "not_comparable"
    assert "KPOINTS mesh/shift/weights differ." in kpoints.data["differences"]

    volumes = workbench.call(
        "vasp.compare_calculations",
        workspace_id="private-gaas",
        calculation_paths=["4-lattice/scale-0.94", "4-lattice/scale-1.00"],
    )
    assert volumes.data["comparability"] == "not_comparable"
    assert "Full lattice matrix differs." in volumes.data["differences"]

    convergence = workbench.call(
        "vasp.compare_calculations",
        workspace_id="private-gaas",
        calculation_paths=["1-opt", "5-scf"],
    )
    assert convergence.data["comparability"] == "not_comparable"
    assert "Ionic convergence status differs." in convergence.data["differences"]

    settings = workbench.call(
        "vasp.compare_calculations",
        workspace_id="private-gaas",
        calculation_paths=["5-scf", "6-dos"],
    )
    assert settings.data["comparability"] == "not_comparable"
    assert "ICHARG differs." in settings.data["differences"]
    assert "Self-consistent and fixed-charge calculation semantics differ." in settings.data["differences"]
    assert any(item["code"] == "parameter.ICHARG" for item in settings.data["conflicts"])
    assert any(item["code"] == "scf_semantics" for item in settings.data["conflicts"])


@pytest.mark.subprocess
def test_private_three_entries_agree_on_real_inspection(private_workbench: tuple[Workbench, Path]) -> None:
    workbench, home = private_workbench
    calls = (
        ("vasp.inspect_calculation", "vasp_inspect_calculation", {"workspace_id": "private-gaas", "calculation_path": "1-opt"}),
        ("vasp.check_convergence", "vasp_check_convergence", {"workspace_id": "private-gaas", "calculation_path": "1-opt"}),
        (
            "vasp.extract_series",
            "vasp_extract_series",
            {
                "workspace_id": "private-gaas",
                "calculation_path": "1-opt",
                "series_name": "ionic_energy",
            },
        ),
        (
            "vasp.extract_series",
            "vasp_extract_series",
            {
                "workspace_id": "private-gaas",
                "calculation_path": "1-opt",
                "series_name": "scf_energy",
            },
        ),
        (
            "vasp.extract_series",
            "vasp_extract_series",
            {
                "workspace_id": "private-gaas",
                "calculation_path": "1-opt",
                "series_name": "force_summary",
            },
        ),
        (
            "vasp.extract_series",
            "vasp_extract_series",
            {
                "workspace_id": "private-gaas",
                "calculation_path": "6-dos",
                "series_name": "force_summary",
            },
        ),
    )
    for command, mcp_name, params in calls:
        python_payload = workbench.call(command, **params).to_jsonable()
        assert _cli_payload(home, command, params) == python_payload
        assert _mcp_payload(home, mcp_name, params) == python_payload


@pytest.mark.subprocess
def test_private_three_entries_agree_on_missing_calculation(private_workbench: tuple[Workbench, Path]) -> None:
    workbench, home = private_workbench
    params = {"workspace_id": "private-gaas", "calculation_path": "missing-calculation"}
    python_payload = workbench.call("vasp.inspect_calculation", **params).to_jsonable()
    assert python_payload["status"] == "invalid"
    assert python_payload["errors"][0]["code"] == "FILE_UNREADABLE"
    cli_payload = _cli_payload(home, "vasp.inspect_calculation", params, expected_returncode=2)
    mcp_payload = _mcp_payload(home, "vasp_inspect_calculation", params, expect_error=True)
    event_ids = [item["errors"][0]["details"]["event_id"] for item in (python_payload, cli_payload, mcp_payload)]
    assert len(set(event_ids)) == 3
    assert _without_event_ids(cli_payload) == _without_event_ids(python_payload)
    assert _without_event_ids(mcp_payload) == _without_event_ids(python_payload)


def _without_event_ids(payload: dict) -> dict:
    normalized = dict(payload)
    normalized["errors"] = []
    for item in payload.get("errors", []):
        error = dict(item)
        details = dict(error.get("details", {}))
        details.pop("event_id", None)
        error["details"] = details
        normalized["errors"].append(error)
    return normalized


def test_private_export_manifest_hash_and_readback(private_workbench: tuple[Workbench, Path]) -> None:
    workbench, home = private_workbench
    output_root = home / "output"
    token = uuid.uuid4().hex[:10]
    for fmt in ("csv", "json"):
        output_path = f"private-check/{token}/ionic_energy.{fmt}"
        result = workbench.call(
            "data_export.export",
            workspace_id="private-gaas",
            calculation_path="1-opt",
            series_name="ionic_energy",
            format=fmt,
            output_path=output_path,
        )
        assert result.status.value == "ok", result.warnings
        assert result.data["row_count"] == 3
        assert result.data["verification"]["values_match"] is True

        data_file = output_root / result.data["output_path"]
        manifest_file = output_root / result.data["manifest_path"]
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        assert manifest["status"] == "ok"
        assert manifest["dataset_kind"] == "vasp.ionic_energy"
        assert manifest["output_files"][0]["sha256"] == _sha256(data_file)
        assert manifest["output_files"][0]["size_bytes"] == data_file.stat().st_size

        validation = workbench.call("data_export.validate", manifest_path=result.data["manifest_path"])
        assert validation.status.value == "ok"
        assert validation.data["verified"] is True

        if fmt == "csv":
            with data_file.open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
            assert len(rows) == 3
            assert float(rows[-1]["free_energy_TOTEN_eV"]) == pytest.approx(-33.14075489, abs=1e-5)
        else:
            payload = json.loads(data_file.read_text(encoding="utf-8"))
            assert len(payload["rows"]) == 3
            assert payload["rows"][-1]["free_energy_TOTEN_eV"] == pytest.approx(-33.14075489, abs=1e-5)


@pytest.mark.parametrize("relative,fmt", SCF_EXPORT_CASES, ids=[f"{a}-{b}" for a, b in SCF_EXPORT_CASES])
def test_private_scf_export_matrix(
    private_workbench: tuple[Workbench, Path], relative: str, fmt: str
) -> None:
    workbench, home = private_workbench
    token = uuid.uuid4().hex[:10]
    output_path = f"private-series/{token}/{relative.replace('/', '-')}-scf.{fmt}"
    result = workbench.call(
        "data_export.export",
        workspace_id="private-gaas",
        calculation_path=relative,
        series_name="scf_energy",
        format=fmt,
        output_path=output_path,
    )
    raw = _raw_oszicar(ROOT / relative / "OSZICAR")
    rows = _assert_export_contract(
        workbench,
        home,
        result,
        expected_rows=len(raw["scf"]),
        expected_dataset="vasp.scf_energy",
        expected_columns=SCF_COLUMNS,
        expected_status="ok",
    )
    assert float(rows[0]["energy_eV"]) == pytest.approx(raw["scf"][0], abs=1e-8)
    assert float(rows[-1]["energy_eV"]) == pytest.approx(raw["scf"][-1], abs=1e-8)
    assert int(rows[-1]["ionic_step"]) == raw["ionic"][-1][0]


@pytest.mark.parametrize("relative,fmt", FORCE_EXPORT_CASES, ids=[f"{a}-{b}" for a, b in FORCE_EXPORT_CASES])
def test_private_force_export_matrix(
    private_workbench: tuple[Workbench, Path], relative: str, fmt: str
) -> None:
    workbench, home = private_workbench
    token = uuid.uuid4().hex[:10]
    output_path = f"private-series/{token}/{relative.replace('/', '-')}-force.{fmt}"
    result = workbench.call(
        "data_export.export",
        workspace_id="private-gaas",
        calculation_path=relative,
        series_name="force_summary",
        format=fmt,
        output_path=output_path,
    )
    raw_blocks = _raw_force_blocks(ROOT / relative / "OUTCAR")
    rows = _assert_export_contract(
        workbench,
        home,
        result,
        expected_rows=len(raw_blocks),
        expected_dataset="vasp.force_summary",
        expected_columns=FORCE_COLUMNS,
        expected_status=CASES[relative]["outcar_status"],
    )
    if CASES[relative]["outcar_status"] == "ok":
        assert not result.warnings
    else:
        assert "OUTCAR reports a warning." in result.warnings
    assert int(rows[-1]["block"]) == len(raw_blocks)
    assert int(rows[-1]["atom_count"]) == raw_blocks[-1]["atom_count"]
    assert float(rows[-1]["max_force_eV_per_A"]) == pytest.approx(raw_blocks[-1]["max_force"], abs=1e-10)
    assert float(rows[-1]["rms_force_eV_per_A"]) == pytest.approx(raw_blocks[-1]["rms_force"], abs=1e-10)


@pytest.mark.parametrize("relative", ["6-dos", "7-band"])
def test_private_invalid_force_export_writes_nothing(
    private_workbench: tuple[Workbench, Path], relative: str
) -> None:
    workbench, home = private_workbench
    token = uuid.uuid4().hex[:10]
    output_path = f"private-invalid/{token}/{relative}-force.csv"
    result = workbench.call(
        "data_export.export",
        workspace_id="private-gaas",
        calculation_path=relative,
        series_name="force_summary",
        format="csv",
        output_path=output_path,
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert not (home / "output" / output_path).exists()
    assert not (home / "output" / f"{output_path}.manifest.json").exists()
    assert not (home / "output" / "private-invalid" / token).exists()


def test_private_export_refuses_overwrite(private_workbench: tuple[Workbench, Path]) -> None:
    workbench, home = private_workbench
    token = uuid.uuid4().hex[:10]
    output_path = f"private-series/{token}/overwrite.csv"
    params = {
        "workspace_id": "private-gaas",
        "calculation_path": "1-opt",
        "series_name": "scf_energy",
        "format": "csv",
        "output_path": output_path,
    }
    first = workbench.call("data_export.export", **params)
    assert first.status.value == "ok"
    data_file = home / "output" / first.data["output_path"]
    manifest_file = home / "output" / first.data["manifest_path"]
    data_hash = _sha256(data_file)
    manifest_hash = _sha256(manifest_file)

    second = workbench.call("data_export.export", **params)
    assert second.status.value == "invalid"
    assert second.errors[0].code == "OUTPUT_EXISTS"
    assert _sha256(data_file) == data_hash
    assert _sha256(manifest_file) == manifest_hash


def test_private_run_header_and_xml_generator_agree_on_version_and_identity(
    private_workbench: tuple[Workbench, Path],
) -> None:
    workbench, _home = private_workbench
    calculation_paths = sorted(
        path.parent.relative_to(ROOT).as_posix() for path in ROOT.rglob("OUTCAR") if path.is_file()
    )
    assert len(calculation_paths) == 30
    for relative in calculation_paths:
        result = workbench.call(
            "vasp.inspect_calculation",
            workspace_id="private-gaas",
            calculation_path=relative,
        )
        evidence = result.data["version_evidence"]
        assert evidence["status"] == "observed_supported", relative
        assert evidence["reported_versions"] == ["6.5.0"], relative
        assert evidence["marker_count"] == 1, relative
        assert evidence["unrecognized_marker_count"] == 0, relative
        assert evidence["xml_unrecognized_count"] == 0, relative
        assert evidence["observations"] == [
            {
                "version": "6.5.0",
                "role": role,
                "source_file": f"{relative}/{role}",
                "sha256": _sha256(ROOT / relative / role),
            }
            for role in ("OUTCAR", "vasprun.xml")
        ], relative


def test_private_sources_are_unchanged(private_workbench: tuple[Workbench, Path]) -> None:
    workbench, _home = private_workbench
    files: list[Path] = []
    for relative in CASES:
        for name in P0_FILES:
            path = ROOT / relative / name
            if path.is_file():
                files.append(path)
    before = {str(path): _sha256(path) for path in files}
    for relative in CASES:
        workbench.call("vasp.inspect_calculation", workspace_id="private-gaas", calculation_path=relative)
        workbench.call("vasp.check_convergence", workspace_id="private-gaas", calculation_path=relative)
        for series_name in ("ionic_energy", "scf_energy", "force_summary"):
            workbench.call(
                "vasp.extract_series",
                workspace_id="private-gaas",
                calculation_path=relative,
                series_name=series_name,
            )
    after = {str(path): _sha256(path) for path in files}
    assert before == after
