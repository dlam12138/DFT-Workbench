from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry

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

INCAR = """ENCUT = 400
NSW = 0
ISMEAR = 0
SIGMA = 0.05
"""

KPOINTS = """Automatic mesh
0
Gamma
1 1 1
0 0 0
"""

OSZICAR = """DAV:   1    -10.000000
DAV:   2    -10.100000
   1 F= -.101000E+02 E0= -.101000E+02 d E =-.100000E-03
"""

OUTCAR = """ vasp.6.4.2 08Apr24
 NIONS = 2
 POSITION                                       TOTAL-FORCE (eV/Angst)
 -----------------------------------------------------------------------------------
      0.00000      0.00000      0.00000         0.010000      0.000000      0.000000
      1.35750      1.35750      1.35750        -0.010000      0.000000      0.000000
 -----------------------------------------------------------------------------------
 in kB   1.0 2.0 3.0 0.0 0.0 0.0
 number of electron       8.0 magnetization       0.0
 reached required accuracy - stopping structural energy minimisation
 Elapsed time (sec): 12.3
 General timing and accounting informations for this job:
 free  energy   TOTEN  =      -10.100000 eV
 energy  without entropy=    -10.100000  energy(sigma->0) =    -10.100000
"""


def make_calc(root: Path, name: str = "calc-001") -> Path:
    calc = root / name
    calc.mkdir(parents=True)
    (calc / "POSCAR").write_text(POSCAR, encoding="utf-8")
    (calc / "CONTCAR").write_text(POSCAR, encoding="utf-8")
    (calc / "INCAR").write_text(INCAR, encoding="utf-8")
    (calc / "KPOINTS").write_text(KPOINTS, encoding="utf-8")
    (calc / "OSZICAR").write_text(OSZICAR, encoding="utf-8")
    (calc / "OUTCAR").write_text(OUTCAR, encoding="utf-8")
    return calc


def make_workbench(config: Config, root: Path) -> Workbench:
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    return Workbench(config=config)


def test_export_ionic_energy_csv_and_validate_manifest(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root)
    workbench = make_workbench(config, root)
    result = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="csv",
    )
    assert result.status.value == "ok", result.to_jsonable()
    data = result.data
    assert data["row_count"] == 1
    assert data["verification"]["values_match"] is True
    output = config.security.output_root / data["output_path"]
    assert output.is_file()
    with output.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [{"ionic_step": "1", "free_energy_TOTEN_eV": "-10.1"}]
    manifest = json.loads((config.security.output_root / data["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["dataset_kind"] == "vasp.ionic_energy"
    assert manifest["source_files"][0]["role"] == "OSZICAR"
    assert manifest["output_files"][0]["sha256"] == data["output_sha256"]

    validated = workbench.call("data_export.validate", manifest_path=data["manifest_path"])
    assert validated.status.value == "ok", validated.to_jsonable()
    assert validated.data["verified"] is True
    assert validated.data["output_checks"][0]["ok"] is True


def test_series_export_guards_a_registered_archive_under_output_root(config: Config, tmp_path: Path) -> None:
    archive = config.security.output_root / "archive"
    calc = make_calc(archive)
    original = {path.name: path.read_bytes() for path in calc.iterdir()}
    workbench = make_workbench(config, archive)
    args = {"workspace_id": "project", "calculation_path": "calc-001", "series_name": "ionic_energy", "format": "csv"}
    blocked = workbench.call("data_export.export", output_path="archive/calc-001/new/energy.csv", **args)
    assert blocked.status.value == "invalid"
    assert blocked.errors[0].code == "PATH_OUTSIDE_WORKSPACE"
    assert {path.name for path in calc.iterdir()} == original.keys()
    assert all((calc / name).read_bytes() == payload for name, payload in original.items())

    derived = workbench.call("data_export.export", output_path="derived/energy.csv", **args)
    assert derived.data["verification"]["publication_state"] == "committed"
    assert workbench.call("data_export.validate", manifest_path=derived.data["manifest_path"]).data["verified"]


def test_export_scf_energy_csv(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root)
    result = make_workbench(config, root).call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="scf_energy",
        format="csv",
    )
    assert result.status.value == "ok", result.to_jsonable()
    with (config.security.output_root / result.data["output_path"]).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [column["name"] for column in result.data["columns"]] == ["ionic_step", "scf_step", "energy_eV"]
    assert rows == [
        {"ionic_step": "1", "scf_step": "1", "energy_eV": "-10.0"},
        {"ionic_step": "1", "scf_step": "2", "energy_eV": "-10.1"},
    ]


def test_export_force_summary_json(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root)
    workbench = make_workbench(config, root)
    result = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="force_summary",
        format="json",
    )
    assert result.status.value == "ok", result.to_jsonable()
    payload = json.loads((config.security.output_root / result.data["output_path"]).read_text(encoding="utf-8"))
    assert payload["dataset_kind"] == "vasp.force_summary"
    assert payload["rows"][0]["max_force_eV_per_A"] == 0.01
    assert payload["rows"][0]["rms_force_eV_per_A"] == 0.01


@pytest.mark.parametrize("series_name", ["ionic_energy", "scf_energy"])
def test_export_propagates_unreadable_oszicar_without_publishing(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, series_name: str
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root)
    oszicar = calc / "OSZICAR"
    original_read_text = Path.read_text
    private_detail = "private ACL diagnostic"

    def deny_oszicar_read(path: Path, *args, **kwargs):
        if path == oszicar:
            raise PermissionError(5, private_detail, str(oszicar))
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_oszicar_read)
    output_path = config.security.output_root / "acl" / f"{series_name}.csv"
    result = make_workbench(config, root).call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name=series_name,
        format="csv",
        output_path=f"acl/{series_name}.csv",
    )

    assert result.status.value == "invalid"
    assert result.errors[0].code == "FILE_UNREADABLE"
    event_id = result.errors[0].details["event_id"]
    assert len(event_id) == 32
    assert all(character in "0123456789abcdef" for character in event_id)
    payload = json.dumps(result.to_jsonable())
    assert str(oszicar) not in payload
    assert private_detail not in payload
    assert not output_path.exists()
    assert not Path(f"{output_path}.manifest.json").exists()
    assert not output_path.parent.exists()


def test_export_rejects_output_escape(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root)
    result = make_workbench(config, root).call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="csv",
        output_path="../escape.csv",
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "PATH_INVALID"


def test_export_rejects_missing_series_data(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    (root / "calc-001").mkdir()
    (root / "calc-001" / "POSCAR").write_text(POSCAR, encoding="utf-8")
    result = make_workbench(config, root).call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="csv",
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"


def test_validate_rejects_bad_manifest(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    output_root = config.security.output_root
    output_root.mkdir(parents=True, exist_ok=True)
    (output_root / "bad.manifest.json").write_text("{not json", encoding="utf-8")
    result = make_workbench(config, root).call("data_export.validate", manifest_path="bad.manifest.json")
    assert result.status.value == "invalid"
    assert result.errors[0].code == "EXPORT_MANIFEST_INVALID"


def test_validate_detects_tampered_output(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root)
    workbench = make_workbench(config, root)
    exported = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="csv",
    )
    data_path = config.security.output_root / exported.data["output_path"]
    data_path.write_text(data_path.read_text(encoding="utf-8") + "tampered\n", encoding="utf-8")
    validated = workbench.call("data_export.validate", manifest_path=exported.data["manifest_path"])
    assert validated.status.value == "partial"
    assert validated.data["verified"] is False
    assert any("differs" in warning for warning in validated.warnings)

@pytest.mark.parametrize("marker", [
    "ACF.dat", "pw.out", "pwscf.out", "qe.out", "aiida.out", "scf.out", "relax.out", "vc-relax.out",
])
def test_export_rejects_other_archive_markers_before_mkdir(config: Config, tmp_path: Path, marker: str) -> None:
    incoming = tmp_path / "source"
    make_calc(incoming)
    workspace = config.security.output_root / "archive"
    other = workspace / "separate"
    other.mkdir(parents=True)
    (other / marker).write_bytes(b"sentinel")
    workbench = make_workbench(config, incoming)
    workbench.runtime.workspaces.add(name="other", path=workspace, workspace_id="other")
    args = {"workspace_id": "project", "calculation_path": "calc-001", "series_name": "ionic_energy", "format": "csv"}
    blocked = workbench.call("data_export.export", output_path="archive/separate/nested/out.csv", **args)
    assert blocked.status.value == "invalid" and blocked.errors[0].code == "PATH_OUTSIDE_WORKSPACE"
    assert not (other / "nested").exists()
    assert (other / marker).read_bytes() == b"sentinel"
    assert not list(config.security.output_root.glob(".dftw-export-*"))
    derived = workbench.call("data_export.export", output_path="archive/derived/out.csv", **args)
    assert derived.data["verification"]["values_match"] is True


def test_v2_hash_and_parser_use_one_open(config: Config, tmp_path: Path, monkeypatch) -> None:
    make_calc(tmp_path / "data")
    workbench = make_workbench(config, tmp_path / "data")
    exported = workbench.call(
        "data_export.export", workspace_id="project", calculation_path="calc-001", series_name="ionic_energy", format="csv",
    )
    target = config.security.output_root / exported.data["output_path"]
    original = Path.open
    opens = []

    def observed(path, *args, **kwargs):
        if path == target:
            opens.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observed)
    result = workbench.call("data_export.validate", manifest_path=exported.data["manifest_path"])
    assert result.data["verified"] and opens == [target]


def test_v2_rejects_change_during_readback(config: Config, tmp_path: Path, monkeypatch) -> None:
    from dft_workbench.plugins.data_export import manifest

    make_calc(tmp_path / "data")
    workbench = make_workbench(config, tmp_path / "data")
    exported = workbench.call(
        "data_export.export", workspace_id="project", calculation_path="calc-001", series_name="ionic_energy", format="json",
    )
    target = config.security.output_root / exported.data["output_path"]
    parse = manifest.parse_data_bytes

    def changed(*args, **kwargs):
        rows = parse(*args, **kwargs)
        with target.open("ab") as handle:
            handle.write(b" ")
        return rows

    monkeypatch.setattr(manifest, "parse_data_bytes", changed)
    result = workbench.call("data_export.validate", manifest_path=exported.data["manifest_path"])
    assert result.status.value == "partial" and result.data["verified"] is False


def test_v2_data_limit_applies_to_p0_before_open(config: Config, tmp_path: Path, monkeypatch) -> None:
    from dft_workbench.plugins.data_export.manifest import validate_manifest_file

    make_calc(tmp_path / "data")
    workbench = make_workbench(config, tmp_path / "data")
    exported = workbench.call(
        "data_export.export", workspace_id="project", calculation_path="calc-001", series_name="ionic_energy", format="csv",
    )
    target = config.security.output_root / exported.data["output_path"]
    target.write_bytes(b"x" * 8193)
    original = Path.open

    def guard(path, *args, **kwargs):
        assert path != target
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    result = validate_manifest_file(config.security.output_root, exported.data["manifest_path"], max_file_size_bytes=8192)
    assert result.status.value == "partial" and not result.data["verified"]
    assert result.data["output_checks"][0]["reason"] == "file_too_large"

def test_p0_export_respects_manifest_limit_before_publication(config: Config, tmp_path: Path, monkeypatch) -> None:
    make_calc(tmp_path / "data")
    monkeypatch.setattr(type(config.security), "max_file_size_bytes", property(lambda self: 1024))
    workbench = make_workbench(config, tmp_path / "data")
    result = workbench.call(
        "data_export.export", workspace_id="project", calculation_path="calc-001", series_name="ionic_energy",
        format="csv", output_path="small/series.csv",
    )
    assert result.status.value == "invalid" and result.errors[0].code == "FILE_TOO_LARGE"
    assert not (config.security.output_root / "small" / "series.csv").exists()
    assert not list(config.security.output_root.rglob("*.manifest.json"))
    assert not list(config.security.output_root.glob(".dftw-export-*"))

@pytest.mark.parametrize("change", ["table", "source", "parser"])
def test_p0_manifest_cannot_claim_an_unrelated_table_contract(config, tmp_path, change):
    root = tmp_path / "data"
    make_calc(root)
    wb = make_workbench(config, root)
    result = wb.call_dict(
        "data_export.export", workspace_id="project", calculation_path="calc-001",
        series_name="ionic_energy", format="csv",
    )
    name = result["data"]["manifest_path"]
    path = config.security.output_root / name
    meta = json.loads(path.read_bytes())
    if change == "table":
        meta["table"] = None
    elif change == "source":
        meta["source_files"][0].update(role="pwscf_stdout", relative_path="calc-001/pw.out")
    else:
        meta["parser_name"] = "qe"
    path.write_text(json.dumps(meta), encoding="utf-8")
    rejected = wb.call_dict("data_export.validate", manifest_path=name)
    assert rejected["errors"][0]["code"] == "EXPORT_MANIFEST_INVALID"
