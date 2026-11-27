"""Opt-in, read-only checks of the native VASP electronic readers on GaAs."""

from __future__ import annotations

import builtins
import hashlib
import io
import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry

_PRIVATE_ROOT = os.environ.get("DFTW_PRIVATE_GAAS_ROOT")
if not _PRIVATE_ROOT:
    pytest.skip("DFTW_PRIVATE_GAAS_ROOT is not configured", allow_module_level=True)

ROOT = Path(_PRIVATE_ROOT).resolve()
if not ROOT.is_dir():
    pytest.skip("DFTW_PRIVATE_GAAS_ROOT is not a directory", allow_module_level=True)

ALLOWED_NAMES = ("INCAR", "POSCAR", "KPOINTS", "OUTCAR", "vasprun.xml", "DOSCAR", "EIGENVAL", "PROCAR")
CASES = {
    "5-scf": {"nedos": 301, "nkpts": 112, "nbands": 32, "projection": False},
    "6-dos": {"nedos": 3000, "nkpts": 112, "nbands": 32, "projection": True},
    "7-band": {"nedos": 301, "nkpts": 100, "nbands": 32, "projection": True},
}


@pytest.fixture(scope="module")
def private_workbench(tmp_path_factory: pytest.TempPathFactory) -> Workbench:
    config = Config.load(home=tmp_path_factory.mktemp("gaas-electronic-home"))
    config.set_enabled_plugins(["vasp", "data_export", "electronic_structure"])
    WorkspaceRegistry(config).add(name="private-gaas", workspace_id="private-gaas", path=ROOT)
    return Workbench(config=config)


def _allowed_paths() -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for calculation in CASES:
        for name in ALLOWED_NAMES:
            path = ROOT / calculation / name
            if path.is_file():
                paths[path.relative_to(ROOT).as_posix()] = path
    for name in ("TDOS.dat", "PDOS_Ga.dat", "PDOS_As.dat"):
        path = ROOT / "6-dos" / name
        if path.is_file():
            paths[path.relative_to(ROOT).as_posix()] = path
    return paths


def _hash_allowed(paths: dict[str, Path]) -> dict[str, tuple[int, str]]:
    result: dict[str, tuple[int, str]] = {}
    for relative, path in paths.items():
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                size += len(chunk)
                digest.update(chunk)
        result[relative] = (size, digest.hexdigest())
    return result


def _install_private_open_guard(
    monkeypatch: pytest.MonkeyPatch, allowed: set[str]
) -> tuple[set[str], set[str]]:
    opened: set[str] = set()
    violations: set[str] = set()

    def record(file: Any) -> None:
        if not isinstance(file, (str, os.PathLike)):
            return
        try:
            path = Path(file).resolve()
            relative = path.relative_to(ROOT).as_posix()
        except (OSError, ValueError):
            return
        opened.add(relative)
        if relative not in allowed:
            violations.add(relative)

    original_builtin_open = builtins.open
    original_io_open = io.open
    original_path_open = Path.open

    def guarded_builtin_open(file: Any, *args: Any, **kwargs: Any):
        record(file)
        return original_builtin_open(file, *args, **kwargs)

    def guarded_io_open(file: Any, *args: Any, **kwargs: Any):
        record(file)
        return original_io_open(file, *args, **kwargs)

    def guarded_path_open(path: Path, *args: Any, **kwargs: Any):
        record(path)
        return original_path_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_builtin_open)
    monkeypatch.setattr(io, "open", guarded_io_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)
    return opened, violations


def _read_all_pages(workbench: Workbench, command: str, params: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Exercise nested native calls so a complete reader index is reused across pages."""
    runtime = workbench.runtime
    token = runtime._call_storage.set({})
    rows: list[dict[str, Any]] = []
    offset = 0
    expected_id: str | None = None
    first_data: dict[str, Any] | None = None
    try:
        while True:
            page_params = {**params, "offset": offset, "limit": 256}
            if expected_id is not None:
                page_params["expected_id"] = expected_id
            result = runtime.call_native(command, page_params)
            assert result.status.value == "ok", result.to_jsonable()
            data = result.data
            if first_data is None:
                first_data = data
                expected_id = data["dataset_id"]
            assert data["dataset_id"] == expected_id
            assert data["offset"] == offset
            assert data["returned_rows"] == len(data["rows"])
            rows.extend(data["rows"])
            next_offset = data["next_offset"]
            if next_offset is None:
                break
            assert next_offset > offset
            offset = next_offset
        assert first_data is not None
        assert len(rows) == first_data["total_rows"]
        return rows, first_data
    finally:
        runtime._call_storage.reset(token)


def _close(actual: float, expected: float, tolerance: float, *, label: str) -> None:
    assert math.isfinite(actual) and math.isfinite(expected), label
    assert math.isclose(actual, expected, rel_tol=0.0, abs_tol=tolerance), (label, actual, expected, tolerance)


def _analysis_pages(workbench: Workbench, command: str, params: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    dataset_id: str | None = None
    first: dict[str, Any] | None = None
    while True:
        page_params = {**params, "offset": offset, "limit": 256}
        if dataset_id is not None:
            page_params["expected_id"] = dataset_id
        page = workbench.call(command, **page_params)
        assert page.status.value in {"ok", "partial"}, page.to_jsonable()
        data = page.data
        if first is None:
            first = data
            dataset_id = data["dataset_id"]
        assert data["dataset_id"] == dataset_id
        assert data["total_rows"] == first["total_rows"]
        assert data["analysis"] == first["analysis"]
        assert data["source_files"] == first["source_files"]
        assert data["offset"] == offset
        assert data["returned_rows"] == len(data["rows"])
        rows.extend(data["rows"])
        if data["next_offset"] is None:
            break
        assert data["next_offset"] > offset
        offset = data["next_offset"]
    assert first is not None and len(rows) == first["total_rows"]
    return rows, first


def _numeric_table(path: Path) -> tuple[list[str], list[list[float]]]:
    header: list[str] | None = None
    rows: list[list[float]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            fields = line.split()
            if not fields:
                continue
            try:
                values = [float(item) for item in fields]
            except ValueError:
                header = [item.lstrip("#") for item in fields]
                continue
            rows.append(values)
    assert header and rows, f"No numeric table was found in {path.name}."
    return header, rows


def _piecewise_moment_oracle(points: list[tuple[float, float]], low: float, high: float) -> tuple[float, float]:
    """Independent closed-form integration over a linearly interpolated table."""
    def interpolate(x: float) -> float:
        for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
            if x0 <= x <= x1:
                fraction = (x - x0) / (x1 - x0)
                return y0 + fraction * (y1 - y0)
        raise AssertionError(f"Energy {x} is outside the comparison table.")

    knots = [low, *(x for x, _ in points if low < x < high), high]
    densities = [interpolate(x) for x in knots]
    m0_parts: list[float] = []
    m1_parts: list[float] = []
    for x0, x1, rho0, rho1 in zip(knots[:-1], knots[1:], densities[:-1], densities[1:], strict=True):
        width = x1 - x0
        m0_parts.append(width * (rho0 + rho1) / 2)
        m1_parts.append(width * ((2 * x0 + x1) * rho0 + (x0 + 2 * x1) * rho1) / 6)
    return math.fsum(m0_parts), math.fsum(m1_parts)


def _spin_map(spin_name: str, spin_up: Any, spin_down: Any) -> Any:
    if spin_name in {"sum", "up"}:
        return spin_up
    assert spin_name == "down"
    return spin_down


def _orbital_name(orbital: Any) -> str:
    return str(orbital.name).replace("_", "-")


def _resolution(token: str) -> float:
    mantissa, separator, exponent_text = token.lower().partition("e")
    exponent = int(exponent_text) if separator else 0
    decimals = len(mantissa.partition(".")[2])
    return 10.0 ** (exponent - decimals)


def _rounded_close(actual: float, expected: float, actual_token: str, expected_token: str, *, label: str) -> None:
    tolerance = 0.5 * (_resolution(actual_token) + _resolution(expected_token))
    tolerance += max(abs(actual), abs(expected), 1.0) * 1e-12
    _close(actual, expected, tolerance, label=label)


def _doscar_tokens(path: Path, *, nedos: int) -> tuple[list[list[str]], list[list[list[str]]]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    total = [line.split() for line in lines[6:6 + nedos]]
    site_rows: list[list[list[str]]] = []
    cursor = 6 + nedos
    while cursor < len(lines):
        while cursor < len(lines) and not lines[cursor].strip():
            cursor += 1
        if cursor >= len(lines):
            break
        cursor += 1  # One projected-block header.
        rows = [lines[cursor + index].split() for index in range(nedos)]
        site_rows.append(rows)
        cursor += nedos
    return total, site_rows


def _xml_dos_tokens(path: Path) -> tuple[dict[str, list[list[str]]], list[dict[str, list[list[str]]]]]:
    for _, element in ET.iterparse(path, events=("end",)):
        if element.tag.rsplit("}", 1)[-1] != "dos":
            continue
        total_root = element.find("total/array/set")
        if total_root is None:
            continue
        total = {
            spin.attrib["comment"]: [row.text.split() for row in spin.findall("r") if row.text]
            for spin in total_root.findall("set")
        }
        partial_root = element.find("partial/array/set")
        partial: list[dict[str, list[list[str]]]] = []
        if partial_root is not None:
            for site in partial_root.findall("set"):
                partial.append({
                    spin.attrib["comment"]: [row.text.split() for row in spin.findall("r") if row.text]
                    for spin in site.findall("set")
                })
        element.clear()
        return total, partial
    raise AssertionError(f"No complete DOS section in {path.name}.")


def _procar_ion_tokens(path: Path) -> dict[tuple[int, int, int, int], dict[str, str]]:
    aliases = {"x2-y2": "dx2-y2", "d_x2-y2": "dx2-y2", "dz^2": "dz2", "d_z2": "dz2"}
    result: dict[tuple[int, int, int, int], dict[str, str]] = {}
    spin = 1
    kpoint = band = 0
    orbitals: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        if match := re.match(r"spin component\s+(\d+)", text, re.IGNORECASE):
            spin = int(match.group(1))
            continue
        if match := re.match(r"k-point\s+(\d+)\s*:", text, re.IGNORECASE):
            kpoint = int(match.group(1))
            band = 0
            continue
        if match := re.match(r"band\s+(\d+)\s+#", text, re.IGNORECASE):
            band = int(match.group(1))
            continue
        if text.lower().startswith("ion "):
            fields = text.split()
            orbitals = [aliases.get(item.lower(), item.lower()) for item in fields[1:-1]]
            continue
        fields = text.split()
        if spin and kpoint and band and orbitals and fields[0].isdigit():
            site = int(fields[0])
            values = fields[1:1 + len(orbitals)]
            assert len(values) == len(orbitals)
            result[(spin, kpoint, band, site)] = dict(zip(orbitals, values, strict=True))
    return result


def _procar_band_tokens(path: Path) -> dict[tuple[int, int, int, int], tuple[str, str]]:
    result: dict[tuple[int, int, int, int], tuple[str, str]] = {}
    spin = 1
    kpoint = band = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if match := re.match(r"spin component\s+(\d+)", text, re.IGNORECASE):
            spin = int(match.group(1))
            continue
        if match := re.match(r"k-point\s+(\d+)\s*:", text, re.IGNORECASE):
            kpoint = int(match.group(1))
            continue
        if match := re.match(r"band\s+(\d+)\s+#\s*energy\s+(\S+)\s+#\s*occ\.\s*(\S+)", text, re.IGNORECASE):
            band = int(match.group(1))
            result[(spin, kpoint, band, 0)] = (match.group(2), match.group(3))
    return result


def _xml_projected_tokens(path: Path) -> dict[str, list[list[list[list[str]]]]]:
    for _, element in ET.iterparse(path, events=("end",)):
        if element.tag.rsplit("}", 1)[-1] != "projected":
            continue
        root = element.find("array/set")
        if root is None:
            continue
        result: dict[str, list[list[list[list[str]]]]] = {}
        for spin in root.findall("set"):
            result[spin.attrib["comment"]] = [
                [
                    [row.text.split() for row in band.findall("r") if row.text]
                    for band in kpoint.findall("set")
                ]
                for kpoint in spin.findall("set")
            ]
        element.clear()
        return result
    raise AssertionError(f"No projected eigenvalue section in {path.name}.")


def test_private_gaas_native_electronic_data_matches_xml_and_pymatgen(
    private_workbench: Workbench, monkeypatch: pytest.MonkeyPatch
) -> None:
    pymatgen_outputs = pytest.importorskip("pymatgen.io.vasp.outputs")
    electronic_core = pytest.importorskip("pymatgen.electronic_structure.core")
    Vasprun = pymatgen_outputs.Vasprun
    Eigenval = pymatgen_outputs.Eigenval
    Procar = pymatgen_outputs.Procar
    Spin = electronic_core.Spin
    Orbital = electronic_core.Orbital

    paths = _allowed_paths()
    allowed = set(paths)
    opened, violations = _install_private_open_guard(monkeypatch, allowed)
    before = _hash_allowed(paths)

    for calculation, expected in CASES.items():
        context = private_workbench.call(
            "vasp.read_electronic_context", workspace_id="private-gaas", calculation_path=calculation
        )
        assert context.status.value == "ok", context.to_jsonable()
        summary = context.data
        assert summary["version_evidence"]["reported_versions"] == ["6.5.0"]
        assert summary["nions"] == 8
        assert summary["formula"] == "Ga4As4"
        assert summary["convergence"]["electronic"] == "converged"
        assert summary["electronic_fermi_observations"]

        xml_path = ROOT / calculation / "vasprun.xml"
        parse_projected_eigen = calculation == "7-band"
        vasprun = Vasprun(
            xml_path,
            parse_dos=True,
            parse_eigen=True,
            parse_projected_eigen=parse_projected_eigen,
            parse_potcar_file=False,
        )
        eigenval = Eigenval(ROOT / calculation / "EIGENVAL")

        native_states, state_page = _read_all_pages(
            private_workbench,
            "vasp.read_eigenval",
            {"workspace_id": "private-gaas", "calculation_path": calculation, "view": "states"},
        )
        assert state_page["total_rows"] == expected["nkpts"] * expected["nbands"]
        assert len(native_states) == expected["nkpts"] * expected["nbands"]
        assert (eigenval.nkpt, eigenval.nbands) == (expected["nkpts"], expected["nbands"])
        for row in native_states:
            spin = _spin_map(row["spin"], Spin.up, Spin.down)
            kpoint = row["k_index"] - 1
            band = row["band_index"] - 1
            reference = eigenval.eigenvalues[spin][kpoint, band]
            _close(row["energy_eV"], float(reference[0]), 5.1e-7, label=f"{calculation} EIGENVAL energy")
            _close(row["occupation_raw"], float(reference[1]), 5.1e-7, label=f"{calculation} EIGENVAL occupation")
            xml_values = vasprun.eigenvalues[spin][kpoint, band]
            _close(row["energy_eV"], float(xml_values[0]), 5.1e-4, label=f"{calculation} XML eigenvalue")
            _close(row["occupation_raw"], float(xml_values[1]), 5.1e-4, label=f"{calculation} XML occupation")

        dos_summary = private_workbench.call(
            "vasp.read_doscar", workspace_id="private-gaas", calculation_path=calculation
        )
        assert dos_summary.status.value == "ok", dos_summary.errors
        assert dos_summary.data["nedos"] == expected["nedos"]
        assert dos_summary.data["ions"] == 8
        assert dos_summary.data["projection_available"] is expected["projection"]
        native_dos, dos_page = _read_all_pages(
            private_workbench,
            "vasp.read_doscar",
            {"workspace_id": "private-gaas", "calculation_path": calculation, "view": "total"},
        )
        assert len(native_dos) == expected["nedos"]
        assert dos_page["total_rows"] == expected["nedos"]
        assert len(vasprun.tdos.energies) == expected["nedos"]
        assert vasprun.idos is not None
        doscar_total_tokens, doscar_site_tokens = _doscar_tokens(ROOT / calculation / "DOSCAR", nedos=expected["nedos"])
        xml_total_tokens, all_xml_site_tokens = _xml_dos_tokens(xml_path)
        assert len(doscar_total_tokens) == len(xml_total_tokens["spin 1"])
        for row in native_dos:
            index = row["energy_index"] - 1
            _rounded_close(
                row["energy_raw_eV"], float(vasprun.tdos.energies[index]),
                doscar_total_tokens[index][0], xml_total_tokens["spin 1"][index][0],
                label=f"{calculation} DOS energy",
            )
            spin = _spin_map(row["spin"], Spin.up, Spin.down)
            channel = 0 if spin == Spin.up else 1
            _rounded_close(
                row["dos_states_per_eV"], float(vasprun.tdos.densities[spin][index]),
                doscar_total_tokens[index][1 + channel], xml_total_tokens["spin 1" if channel == 0 else "spin 2"][index][1],
                label=f"{calculation} total DOS",
            )
            _rounded_close(
                row["integrated_states"], float(vasprun.idos.densities[spin][index]),
                doscar_total_tokens[index][2 + channel], xml_total_tokens["spin 1" if channel == 0 else "spin 2"][index][2],
                label=f"{calculation} integrated DOS",
            )

        if calculation == "5-scf":
            missing_projection = private_workbench.call(
                "vasp.read_doscar", workspace_id="private-gaas", calculation_path=calculation,
                view="site", site_index=1,
            )
            assert missing_projection.status.value == "invalid"
            assert missing_projection.errors[0].details["reason"] == "unsupported_layout"
            missing_procar = private_workbench.call(
                "vasp.read_procar", workspace_id="private-gaas", calculation_path=calculation
            )
            assert missing_procar.status.value == "invalid"
            assert missing_procar.errors[0].details["reason"] == "missing_source"

        if calculation == "6-dos":
            assert len(vasprun.pdos) == 8
            assert all(set(site) for site in vasprun.pdos)
            for site_index in range(1, 9):
                native_site, site_page = _read_all_pages(
                    private_workbench,
                    "vasp.read_doscar",
                    {
                        "workspace_id": "private-gaas",
                        "calculation_path": calculation,
                        "view": "site",
                        "site_index": site_index,
                    },
                )
                xml_site = vasprun.pdos[site_index - 1]
                site_xml_tokens = all_xml_site_tokens[site_index - 1]
                assert site_page["total_rows"] == len(native_site)
                assert native_site
                for row in native_site:
                    orbital = next(key for key in xml_site if _orbital_name(key) == row["orbital"])
                    spin = _spin_map(row["spin"], Spin.up, Spin.down)
                    orbital_index = next(index for index, key in enumerate(Orbital) if _orbital_name(key) == row["orbital"])
                    _rounded_close(
                        row["pdos_states_per_eV"],
                        float(xml_site[orbital][spin][row["energy_index"] - 1]),
                        doscar_site_tokens[site_index - 1][row["energy_index"] - 1][1 + orbital_index],
                        site_xml_tokens["spin 1"][row["energy_index"] - 1][1 + orbital_index],
                        label=f"6-dos site {site_index} {row['orbital']} PDOS",
                    )

        if calculation == "6-dos":
            procar_summary = private_workbench.call(
                "vasp.read_procar", workspace_id="private-gaas", calculation_path=calculation
            )
            assert procar_summary.status.value == "ok", procar_summary.to_jsonable()
            assert (procar_summary.data["nkpts"], procar_summary.data["nbands"], procar_summary.data["nions"]) == (112, 32, 8)

        if calculation == "7-band":
            pymatgen_procar = Procar(ROOT / calculation / "PROCAR")
            assert 0 < pymatgen_procar.nkpoints <= expected["nkpts"]
            assert pymatgen_procar.nbands == expected["nbands"]
            assert pymatgen_procar.nions == 8
            projected = vasprun.projected_eigenvalues
            assert projected is not None and set(projected) == {Spin.up}
            xml_projected_tokens = _xml_projected_tokens(xml_path)["spin1"]
            procar_tokens = _procar_ion_tokens(ROOT / calculation / "PROCAR")
            procar_band_tokens = _procar_band_tokens(ROOT / calculation / "PROCAR")
            native_weights, weight_page = _read_all_pages(
                private_workbench,
                "vasp.read_procar",
                {"workspace_id": "private-gaas", "calculation_path": calculation, "view": "weights"},
            )
            ion_rows = [row for row in native_weights if row["row_kind"] == "ion"]
            block_rows = [row for row in native_weights if row["row_kind"] == "block_total"]
            assert weight_page["total_rows"] == expected["nkpts"] * expected["nbands"] * 9
            assert len(ion_rows) == expected["nkpts"] * expected["nbands"] * 8
            assert len(block_rows) == expected["nkpts"] * expected["nbands"]
            assert len(vasprun.projected_eigenvalues[Spin.up]) == expected["nkpts"]
            assert len(pymatgen_procar.data[Spin.up]) == pymatgen_procar.nkpoints
            pymatgen_by_coordinate = {
                tuple(round(float(value), 5) for value in point): index
                for index, point in enumerate(pymatgen_procar.kpoints)
            }
            first_native_k_by_coordinate: dict[tuple[float, float, float], int] = {}
            for row in ion_rows:
                if row["band_index"] == 1 and row["site_index"] == 1:
                    coordinate = tuple(round(float(row[key]), 5) for key in ("kx_fractional", "ky_fractional", "kz_fractional"))
                    first_native_k_by_coordinate.setdefault(coordinate, row["k_index"] - 1)
            assert set(first_native_k_by_coordinate) == set(pymatgen_by_coordinate)
            for row in ion_rows:
                kpoint = row["k_index"] - 1
                band = row["band_index"] - 1
                site = row["site_index"] - 1
                coordinate = tuple(round(float(row[key]), 5) for key in ("kx_fractional", "ky_fractional", "kz_fractional"))
                pymatgen_kpoint = pymatgen_by_coordinate[coordinate]
                compare_unique_procar_point = kpoint == first_native_k_by_coordinate[coordinate]
                source_tokens = procar_tokens[(1, row["k_index"], row["band_index"], row["site_index"])]
                xml_ion_tokens = xml_projected_tokens[kpoint][band][site]
                for orbital_name, weight in row["orbital_weights"].items():
                    orbital_index = next(index for index, key in enumerate(Orbital) if _orbital_name(key) == orbital_name)
                    xml_token = xml_ion_tokens[orbital_index]
                    if len(xml_ion_tokens) == len(row["orbital_weights"]) + 1:
                        xml_token = xml_ion_tokens[orbital_index + 1]
                    procar_token = source_tokens[orbital_name]
                    _rounded_close(
                        weight,
                        float(projected[Spin.up][kpoint, band, site, orbital_index]),
                        procar_token,
                        xml_token,
                        label=f"7-band XML projection {kpoint + 1}/{band + 1}/{site + 1}/{orbital_name}",
                    )
                    if compare_unique_procar_point:
                        pymatgen_weight = float(pymatgen_procar.data[Spin.up][pymatgen_kpoint, band, site, orbital_index])
                        _close(weight, pymatgen_weight, 1e-12, label=f"7-band PROCAR {kpoint + 1}/{band + 1}/{site + 1}/{orbital_name}")
                xml_eigen = vasprun.eigenvalues[Spin.up][kpoint, band]
                procar_energy, procar_occupation = procar_band_tokens[(1, row["k_index"], row["band_index"], 0)]
                _rounded_close(
                    row["energy_eV"], float(procar_energy), procar_energy, procar_energy,
                    label="7-band PROCAR printed energy",
                )
                _rounded_close(
                    row["occupation_raw"], float(procar_occupation), procar_occupation, procar_occupation,
                    label="7-band PROCAR raw occupation",
                )
                if compare_unique_procar_point:
                    _close(row["energy_eV"], float(pymatgen_procar.eigenvalues[Spin.up][pymatgen_kpoint, band]), 1e-12, label="7-band PROCAR energy")
                    _close(row["occupation_raw"], float(pymatgen_procar.occupancies[Spin.up][pymatgen_kpoint, band]), 1e-12, label="7-band PROCAR occupation")
                _close(row["energy_eV"], float(xml_eigen[0]), 5.1e-4, label="7-band XML/PROCAR energy")
            assert any(any(value != 0.0 for value in row["orbital_weights"].values()) for row in ion_rows)

    after = _hash_allowed(paths)
    assert after == before, "Allow-listed private calculation sources changed during read-only validation."
    assert opened <= allowed
    assert not violations, f"Reader opened files outside the explicit allow-list: {sorted(violations)}"


def test_private_gaas_electronic_analysis_and_export_matches_independent_tables(
    private_workbench: Workbench, monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _allowed_paths()
    assert all(f"6-dos/{name}" in paths for name in ("TDOS.dat", "PDOS_Ga.dat", "PDOS_As.dat"))
    allowed = set(paths)
    opened, violations = _install_private_open_guard(monkeypatch, allowed)
    before = _hash_allowed(paths)

    tdos_header, tdos_values = _numeric_table(paths["6-dos/TDOS.dat"])
    assert tdos_header[:2] == ["Energy", "TDOS"]
    native_5_scf, _ = _read_all_pages(
        private_workbench, "vasp.read_doscar",
        {"workspace_id": "private-gaas", "calculation_path": "5-scf", "view": "total"},
    )
    analysis_5_scf, _ = _analysis_pages(
        private_workbench, "electronic_structure.dos",
        {"workspace_id": "private-gaas", "calculation_path": "5-scf", "energy_reference": "file"},
    )
    assert len(analysis_5_scf) == len(native_5_scf) == CASES["5-scf"]["nedos"]
    for actual, native in zip(analysis_5_scf, native_5_scf, strict=True):
        assert actual["energy_index"] == native["energy_index"]
        _close(actual["dos_states_per_eV"], native["dos_states_per_eV"], 1e-12, label="5-scf analyzed/native DOS")

    dos_rows, dos_page = _analysis_pages(
        private_workbench, "electronic_structure.dos",
        {"workspace_id": "private-gaas", "calculation_path": "6-dos", "energy_reference": "calculation_fermi"},
    )
    native_dos, native_dos_page = _read_all_pages(
        private_workbench, "vasp.read_doscar",
        {"workspace_id": "private-gaas", "calculation_path": "6-dos", "view": "total"},
    )
    assert len(dos_rows) == len(native_dos) == len(tdos_values) == CASES["6-dos"]["nedos"]
    for actual, native, oracle in zip(dos_rows, native_dos, tdos_values, strict=True):
        _close(actual["energy_raw_eV"], native["energy_raw_eV"], 1e-12, label="6-dos raw energy")
        _close(actual["dos_states_per_eV"], native["dos_states_per_eV"], 1e-12, label="6-dos analysis/native DOS")
        _close(actual["energy_eV"], oracle[0], 6e-6, label="6-dos TDOS.dat EF-relative energy")
        _close(actual["dos_states_per_eV"], oracle[1], 6e-6, label="6-dos TDOS.dat DOS")
    assert dos_page["analysis"]["dataset"] == "dos"
    assert native_dos_page["total_rows"] == CASES["6-dos"]["nedos"]

    projected_tables: dict[str, tuple[list[str], list[list[float]]]] = {}
    for element in ("Ga", "As"):
        header, table = _numeric_table(paths[f"6-dos/PDOS_{element}.dat"])
        projected_tables[element] = (header, table)
        pdos_rows, pdos_page = _analysis_pages(
            private_workbench, "electronic_structure.dos",
            {"workspace_id": "private-gaas", "calculation_path": "6-dos", "kind": "pdos",
             "elements": [element], "group_by": "element", "energy_reference": "calculation_fermi"},
        )
        assert len(pdos_rows) == len(table) == CASES["6-dos"]["nedos"]
        assert pdos_page["analysis"]["groups"][0]["element"] == element
        for row, reference in zip(pdos_rows, table, strict=True):
            _close(row["energy_eV"], reference[0], 6e-6, label=f"6-dos PDOS_{element}.dat EF-relative energy")
            _close(row["pdos_states_per_eV"], reference[-1], 2e-5, label=f"6-dos PDOS_{element}.dat total")

    d_band = private_workbench.call(
        "electronic_structure.d_band_center", workspace_id="private-gaas", calculation_path="6-dos",
        e_min=-6.0, e_max=0.0, energy_reference="calculation_fermi", group_by="element", limit=64,
    )
    assert d_band.status.value == "ok", d_band.to_jsonable()
    d_rows = {item["element"]: item for item in d_band.data["analysis"]["groups"]}
    d_centers = {row["group_id"]: row for row in d_band.data["rows"]}
    fermi_calc = d_band.data["analysis"]["energy_reference"]["value_eV"]
    _close(fermi_calc, 2.29970890, 1e-8, label="6-dos calculation Fermi zero")
    assert set(d_rows) == {"Ga", "As"}
    for element, group in d_rows.items():
        header, table = projected_tables[element]
        orbital_index = {name: index for index, name in enumerate(header)}
        d_columns = [orbital_index[name] for name in ("dxy", "dyz", "dz2", "dxz", "dx2-y2")]
        samples = [
            # PDOS_Ga/As.dat already uses the calculation-Fermi-relative axis,
            # as verified above against the analysis energy_eV column.
            (line[0], math.fsum(line[index] for index in d_columns))
            for line in table
        ]
        m0, m1 = _piecewise_moment_oracle(samples, -6.0, 0.0)
        observed = d_centers[group["group_id"]]
        _close(observed["integral_states"], m0, 3e-4, label=f"6-dos {element} d-band M0")
        _close(observed["moment_eV_states"], m1, 3e-4, label=f"6-dos {element} d-band M1")
        _close(observed["center_eV"], m1 / m0, 1e-4, label=f"6-dos {element} d-band center")

    scf_rows, scf_page = _analysis_pages(
        private_workbench, "electronic_structure.dos",
        {"workspace_id": "private-gaas", "calculation_path": "6-dos", "energy_reference": "scf_fermi",
         "scf_path": "5-scf"},
    )
    zero_calc = dos_page["analysis"]["energy_reference"]["value_eV"]
    zero_scf = scf_page["analysis"]["energy_reference"]["value_eV"]
    _close(zero_scf - zero_calc, 0.02217783, 2e-8, label="6-dos SCF Fermi zero shift")
    for calc_row, scf_row in zip(dos_rows, scf_rows, strict=True):
        _close(scf_row["energy_eV"] - calc_row["energy_eV"], -0.02217783, 2e-8, label="6-dos shifted energy")

    gap = private_workbench.call(
        "electronic_structure.band_gap", workspace_id="private-gaas", calculation_path="7-band",
        energy_reference="calculation_fermi",
    )
    assert gap.status.value in {"ok", "partial", "unknown"}, gap.to_jsonable()
    assert gap.data["band_gap"]["scope"] == "sampled_path"
    assert "not extrapolated" in gap.data["band_gap"]["interpretation"]
    assert gap.data["band_gap"]["vbm"]["count"] >= len(gap.data["band_gap"]["vbm"]["positions"])
    band_states, _band_state_page = _read_all_pages(
        private_workbench, "vasp.read_eigenval",
        {"workspace_id": "private-gaas", "calculation_path": "7-band", "view": "states"},
    )
    expected_thermal_tail = sum(
        (row["occupation_raw"] > 0.5 + 1e-6 and row["occupation_raw"] < 1.0 - 1e-3)
        or (row["occupation_raw"] < 0.5 - 1e-6 and row["occupation_raw"] > 1e-3)
        for row in band_states
    )
    assert expected_thermal_tail == 25
    assert gap.data["band_gap"]["occupation_counts"]["thermal_tail"] == expected_thermal_tail

    projected_bands = private_workbench.call(
        "electronic_structure.bands", workspace_id="private-gaas", calculation_path="7-band",
        energy_reference="file", with_projections=True,
        k_first=1, k_last=1, band_first=1, band_last=CASES["7-band"]["nbands"], limit=64,
    )
    assert projected_bands.status.value in {"ok", "partial"}, projected_bands.to_jsonable()
    procar_tokens = _procar_ion_tokens(ROOT / "7-band" / "PROCAR")
    for row in projected_bands.data["rows"]:
        expected_weight = math.fsum(
            float(value)
            for site in range(1, 9)
            for value in procar_tokens[(1, row["k_index"], row["band_index"], site)].values()
        )
        _close(row["projection_weight"], expected_weight, 1e-6, label="7-band projected analysis weight")

    dos_export = private_workbench.call(
        "data_export.export_electronic", workspace_id="private-gaas", calculation_path="6-dos",
        dataset="dos", format="csv", energy_reference="calculation_fermi",
        output_path="private-gaas/6-dos.csv",
    )
    assert dos_export.status.value == "ok", dos_export.to_jsonable()
    assert private_workbench.call("data_export.validate", manifest_path=dos_export.data["manifest_path"]).data["verified"] is True
    bands_export = private_workbench.call(
        "data_export.export_electronic", workspace_id="private-gaas", calculation_path="7-band",
        dataset="bands", format="json", energy_reference="file", k_first=1, k_last=1,
        band_first=1, band_last=8, output_path="private-gaas/7-band.json",
    )
    assert bands_export.status.value == "ok", bands_export.to_jsonable()
    assert private_workbench.call("data_export.validate", manifest_path=bands_export.data["manifest_path"]).data["verified"] is True

    after = _hash_allowed(paths)
    assert after == before, "Private electronic sources or comparison tables changed during analysis/export."
    assert opened <= allowed
    assert not violations, f"Electronic analysis opened files outside the explicit allow-list: {sorted(violations)}"
