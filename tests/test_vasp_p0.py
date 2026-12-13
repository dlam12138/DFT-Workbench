from __future__ import annotations

import json
import os
from hashlib import sha256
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


def make_calc(root: Path, name: str, *, encut: int = 400, with_vasprun: bool = False) -> Path:
    calc = root / name
    calc.mkdir(parents=True)
    (calc / "POSCAR").write_text(POSCAR, encoding="utf-8")
    (calc / "CONTCAR").write_text(POSCAR, encoding="utf-8")
    (calc / "INCAR").write_text(INCAR.replace("400", str(encut)), encoding="utf-8")
    (calc / "KPOINTS").write_text(KPOINTS, encoding="utf-8")
    (calc / "OSZICAR").write_text(OSZICAR, encoding="utf-8")
    (calc / "OUTCAR").write_text(OUTCAR, encoding="utf-8")
    if with_vasprun:
        (calc / "vasprun.xml").write_text("<modeling/>", encoding="utf-8")
    return calc


def make_workbench(config: Config, root: Path) -> Workbench:
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    return Workbench(config=config)


def _assert_file_unreadable(result, path: Path, private_detail: str) -> None:
    assert result.status.value == "invalid"
    assert result.errors[0].code == "FILE_UNREADABLE"
    event_id = result.errors[0].details["event_id"]
    assert len(event_id) == 32
    assert all(character in "0123456789abcdef" for character in event_id)
    payload = json.dumps(result.to_jsonable())
    assert str(path) not in payload
    assert private_detail not in payload
    assert "Traceback" not in payload


def test_p0_inspect_reads_inputs_and_outputs(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )
    assert result.status.value == "partial"
    data = result.data
    assert data["structure_initial"]["formula"] == "Si2"
    assert data["parameters"]["ENCUT"] == 400.0
    assert data["kpoints"]["kpts"] == [[1, 1, 1]]
    assert data["energies"]["free_energy_TOTEN_eV"] == -10.1
    assert data["force_summary"]["max_force_eV_per_A"] == 0.01
    assert data["stress"]["kbar"] == [1.0, 2.0, 3.0, 0.0, 0.0, 0.0]
    assert data["magnetization"]["total_magnetization_muB"] == 0.0
    assert data["convergence"]["ionic"] == "not_applicable"
    assert any("vasprun.xml" in warning for warning in result.warnings)


def test_scan_and_series(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    make_calc(root, "calc-002", encut=500)
    workbench = make_workbench(config, root)
    scanned = workbench.call("vasp.scan_workspace", workspace_id="project")
    assert scanned.status.value == "ok"
    assert scanned.data["count"] == 2
    assert scanned.data["calculations"][0]["file_sizes_bytes"]["OUTCAR"] > 0
    ionic = workbench.call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
    )
    assert ionic.status.value == "ok"
    assert ionic.data["series"]["y"] == [-10.1]
    force = workbench.call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="force_summary",
    )
    assert force.data["series"]["y"] == [0.01]


@pytest.mark.parametrize("series_name", ["ionic_energy", "scf_energy"])
def test_extract_series_reports_unreadable_oszicar_open(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, series_name: str
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    oszicar = calc / "OSZICAR"
    original_read_text = Path.read_text
    private_detail = "private ACL diagnostic"

    def deny_oszicar_read(path: Path, *args, **kwargs):
        if path == oszicar:
            raise PermissionError(5, private_detail, str(oszicar))
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_oszicar_read)
    result = make_workbench(config, root).call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name=series_name,
    )

    _assert_file_unreadable(result, oszicar, private_detail)


@pytest.mark.parametrize("series_name", ["ionic_energy", "scf_energy"])
def test_extract_series_keeps_oszicar_disappearance_as_missing(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, series_name: str
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    oszicar = calc / "OSZICAR"
    original_read_text = Path.read_text

    def lose_oszicar_read(path: Path, *args, **kwargs):
        if path == oszicar:
            raise FileNotFoundError(2, "file disappeared", str(oszicar))
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", lose_oszicar_read)
    result = make_workbench(config, root).call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name=series_name,
    )

    assert not result.errors
    if series_name == "ionic_energy":
        assert result.data["series"]["x"] == [0]
        assert result.data["series"]["y"] == [-10.1]
    else:
        assert result.status.value == "unknown"
        assert result.data["series"] is None


@pytest.mark.parametrize("failure_phase", ["metadata", "open"])
@pytest.mark.parametrize("series_name", ["ionic_energy", "scf_energy"])
def test_extract_series_preserves_other_oszicar_os_error_semantics_by_phase(
    config: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_phase: str,
    series_name: str,
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    oszicar = calc / "OSZICAR"
    private_detail = "private generic filesystem diagnostic"
    if failure_phase == "metadata":
        original_stat = Path.stat

        def fail_oszicar_stat(path: Path, *args, **kwargs):
            if path == oszicar:
                raise OSError(private_detail)
            return original_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", fail_oszicar_stat)
    else:
        original_read_text = Path.read_text

        def fail_oszicar_read(path: Path, *args, **kwargs):
            if path == oszicar:
                raise OSError(private_detail)
            return original_read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fail_oszicar_read)

    result = make_workbench(config, root).call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name=series_name,
    )

    assert private_detail not in json.dumps(result.to_jsonable())
    if failure_phase == "metadata":
        assert result.status.value == "error"
        assert result.errors[0].code == "INTERNAL_ERROR"
        event_id = result.errors[0].details["event_id"]
        assert len(event_id) == 32
        assert str(oszicar) not in json.dumps(result.to_jsonable())
        assert "Traceback" not in json.dumps(result.to_jsonable())
        return

    assert not result.errors
    if series_name == "ionic_energy":
        assert result.data["series"]["x"] == [0]
        assert result.data["series"]["y"] == [-10.1]
    else:
        assert result.status.value == "unknown"
        assert result.data["series"] is None


@pytest.mark.parametrize("series_name", ["ionic_energy", "scf_energy"])
def test_extract_series_reports_unreadable_oszicar_metadata(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, series_name: str
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    oszicar = calc / "OSZICAR"
    original_stat = Path.stat
    private_detail = "private ACL metadata diagnostic"

    def deny_oszicar_stat(path: Path, *args, **kwargs):
        if path == oszicar:
            raise PermissionError(5, private_detail, str(oszicar))
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny_oszicar_stat)
    result = make_workbench(config, root).call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name=series_name,
    )

    _assert_file_unreadable(result, oszicar, private_detail)


@pytest.mark.parametrize("series_name", ["ionic_energy", "scf_energy"])
def test_extract_series_guard_rechecks_oszicar_size_after_metadata_probe(
    dftw_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    series_name: str,
) -> None:
    dftw_home.mkdir(parents=True, exist_ok=True)
    (dftw_home / "config.toml").write_text("[security]\nmax_file_size_mb = 1\n", encoding="utf-8")
    config = Config.load(home=dftw_home)
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    oszicar = calc / "OSZICAR"
    original_resolve = WorkspaceRegistry.resolve
    grew_after_probe = False

    def grow_before_guard(registry, workspace_id: str, relative_path: str, *args, **kwargs):
        nonlocal grew_after_probe
        if relative_path == "calc-001/OSZICAR" and kwargs.get("must_exist") is True and not grew_after_probe:
            oszicar.write_text(" 1 F= -10.0 E0= -10.0 d E = 0\n" + ("x" * (1024 * 1024 + 1)), encoding="utf-8")
            grew_after_probe = True
        return original_resolve(registry, workspace_id, relative_path, *args, **kwargs)

    workbench = make_workbench(config, root)
    monkeypatch.setattr(WorkspaceRegistry, "resolve", grow_before_guard)
    result = workbench.call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name=series_name,
    )

    assert grew_after_probe
    assert result.status.value == "invalid"
    assert result.errors[0].code == "FILE_TOO_LARGE"
    assert len(result.errors[0].details["event_id"]) == 32


@pytest.mark.parametrize(
    ("oszicar_text",),
    [(None,), ("readable file with no VASP energy records\n",)],
    ids=["missing", "no-records"],
)
def test_extract_series_preserves_missing_and_empty_oszicar_semantics(
    config: Config, tmp_path: Path, oszicar_text: str | None
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    if oszicar_text is None:
        (calc / "OSZICAR").unlink()
    else:
        (calc / "OSZICAR").write_text(oszicar_text, encoding="utf-8")
    workbench = make_workbench(config, root)

    ionic = workbench.call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
    )
    assert ionic.data["series"]["x"] == [0]
    assert ionic.data["series"]["y"] == [-10.1]

    scf = workbench.call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="scf_energy",
    )
    assert scf.status.value == "unknown"
    assert scf.data["series"] is None
    assert not scf.errors


def test_extract_ionic_series_falls_back_to_vasprun_when_oszicar_and_outcar_are_missing(
    config: Config, tmp_path: Path
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "OSZICAR").unlink()
    (calc / "OUTCAR").unlink()
    (calc / "vasprun.xml").write_text(
        (Path(__file__).parent / "vasprun_min.xml").read_text(encoding="utf-8"), encoding="utf-8"
    )

    result = make_workbench(config, root).call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
    )

    assert result.data["series"]["x"] == [1]
    assert result.data["series"]["y"] == [-10.1]


def test_inspect_keeps_independent_data_when_oszicar_read_is_denied(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    oszicar = calc / "OSZICAR"
    original_read_text = Path.read_text

    def deny_oszicar_read(path: Path, *args, **kwargs):
        if path == oszicar:
            raise PermissionError(5, "private ACL diagnostic", str(oszicar))
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_oszicar_read)
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )

    assert result.status.value == "partial"
    assert not result.errors
    assert result.data["structure_initial"]["formula"] == "Si2"
    assert result.data["energies"]["free_energy_TOTEN_eV"] == -10.1


def test_convergence_and_comparison(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    make_calc(root, "calc-002", encut=500)
    workbench = make_workbench(config, root)
    convergence = workbench.call("vasp.check_convergence", workspace_id="project", calculation_path="calc-001")
    assert convergence.data["convergence"]["completed"] == "converged"
    comparison = workbench.call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-001", "calc-002"],
    )
    # Default settings_audit describes a known ENCUT conflict; it does not authorize a scan.
    assert comparison.data["comparability"] == "not_comparable"
    assert "ENCUT differs." in comparison.data["differences"]


@pytest.mark.parametrize("new_iteration", [" vasp.6.4.2\n Iteration 1( 1)\n", " Iteration 2( 1)\n"])
def test_p0_convergence_uses_latest_run_and_ionic_step(config: Config, tmp_path: Path, new_iteration: str) -> None:
    calc = make_calc(tmp_path, "calc")
    path = calc / "OUTCAR"
    first_run = OUTCAR.replace(
        " NIONS = 2\n", " NIONS = 2\n Iteration 1( 1)\n aborting loop because EDIFF is reached\n",
    )
    path.write_text(first_run, encoding="utf-8")
    workbench = make_workbench(config, tmp_path)
    args = {"workspace_id": "project", "calculation_path": "calc"}
    baseline = workbench.call("vasp.check_convergence", **args)
    assert baseline.data["convergence"]["electronic"] == baseline.data["convergence"]["completed"] == "converged"
    (calc / "vasprun.xml").write_bytes(Path(__file__).with_name("vasprun_min.xml").read_bytes())
    path.write_text(first_run + new_iteration, encoding="utf-8")
    continued = workbench.call("vasp.check_convergence", **args)
    assert continued.data["convergence"]["electronic"] == continued.data["convergence"]["completed"] == "unknown"
    assert continued.data["completion"]["general_timing_block"] is False


def test_p0_convergence_reports_conflicting_xml_and_outcar(config: Config, tmp_path: Path) -> None:
    calc = make_calc(tmp_path, "calc")
    (calc / "OUTCAR").write_text(
        OUTCAR.replace(" NIONS = 2\n", " NIONS = 2\n aborting loop because EDIFF is reached\n"), encoding="utf-8",
    )
    xml = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    (calc / "vasprun.xml").write_text(xml.replace('>60</i>', '>1</i>'), encoding="utf-8")
    result = make_workbench(config, tmp_path).call(
        "vasp.check_convergence", workspace_id="project", calculation_path="calc",
    )
    assert result.data["convergence"]["electronic"] == "unknown"
    assert result.data["convergence"]["evidence_conflicts"] == ["electronic"]
    assert result.data["convergence"]["completed"] == "converged"


@pytest.mark.parametrize(
    ("suffix", "reports_error"),
    [
        ("", False),
        ("\n ERROR: electronic diagonalization failed", True),
        (" ERROR: electronic diagonalization failed", True),
    ],
    ids=["correction-only", "separate-error", "same-line-error"],
)
def test_p0_distinguishes_eatom_correction_from_outcar_error(
    config: Config, tmp_path: Path, suffix: str, reports_error: bool,
) -> None:
    calc = make_calc(tmp_path, "calc")
    correction = " kinetic energy error for atom=    0.0007 (will be added to EATOM!!)"
    (calc / "OUTCAR").write_text(
        OUTCAR.replace(" NIONS = 2\n", f" NIONS = 2\n{correction}{suffix}\n"), encoding="utf-8",
    )

    with make_workbench(config, tmp_path) as workbench:
        result = workbench.call("vasp.check_convergence", workspace_id="project", calculation_path="calc")

    assert not result.errors
    assert ("OUTCAR reports an error." in result.data["convergence"]["warnings"]) is reports_error


def write_xml_stage_settings(calc: Path, *, nsw: int, ibrion: int) -> None:
    xml = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    xml = xml.replace('name="IBRION" type="int">0', f'name="IBRION" type="int">{ibrion}')
    xml = xml.replace('<separator name="electronic">',
                      f'<separator name="electronic"><i name="NSW" type="int">{nsw}</i>')
    (calc / "vasprun.xml").write_text(xml, encoding="utf-8")


@pytest.mark.parametrize("source", ["OUTCAR", "vasprun.xml"])
def test_execution_defaults_determine_static_ionic_status(config: Config, tmp_path: Path, source: str) -> None:
    calc = make_calc(tmp_path, "calc")
    (calc / "INCAR").write_text("ENCUT = 400\n", encoding="utf-8")
    if source == "OUTCAR":
        headers = (
            "INCAR:\n NSW = 15\n IBRION = 2\n"
            " NSW = 0 number of steps for IOM\n IBRION = -1 ionic relax: 0-MD 1-quasi-New 2-CG\n"
        )
        (calc / "OUTCAR").write_text(OUTCAR.replace(" NIONS = 2\n", " NIONS = 2\n" + headers), encoding="utf-8")
    else:
        write_xml_stage_settings(calc, nsw=0, ibrion=-1)

    workbench = make_workbench(config, tmp_path)
    args = {"workspace_id": "project", "calculation_path": "calc"}
    inspection = workbench.call("vasp.inspect_calculation", **args).data
    context = workbench.call("vasp.read_electronic_context", **args).data
    assert inspection["parameters_source"] == "INCAR"
    assert "NSW" not in inspection["parameters"]
    assert "NSW=0 from " + source + "." in inspection["convergence"]["evidence"]
    assert context["parameters"]["reported"]["NSW"] == 0
    assert inspection["convergence"]["ionic"] == context["convergence"]["ionic"] == "not_applicable"


def test_conflicting_execution_stage_preserves_unknown(config: Config, tmp_path: Path) -> None:
    calc = make_calc(tmp_path, "calc")
    report = " NSW = 15 number of steps for IOM\n IBRION = 2 ionic relax: 0-MD 1-quasi-New 2-CG\n"
    (calc / "OUTCAR").write_text(OUTCAR.replace(" NIONS = 2\n", " NIONS = 2\n" + report), encoding="utf-8")
    write_xml_stage_settings(calc, nsw=0, ibrion=2)
    workbench = make_workbench(config, tmp_path)
    args = {"workspace_id": "project", "calculation_path": "calc"}
    for command in ("vasp.check_convergence", "vasp.read_electronic_context"):
        convergence = workbench.call(command, **args).data["convergence"]
        assert convergence["evidence_conflicts"] == ["ionic"]
        assert convergence["ionic"] == "unknown"


def test_new_run_does_not_inherit_execution_stage(config: Config, tmp_path: Path) -> None:
    calc = make_calc(tmp_path, "calc")
    (calc / "INCAR").write_text("ENCUT = 400\n", encoding="utf-8")
    earlier = OUTCAR.replace(" NIONS = 2\n", " NIONS = 2\n NSW = 0 number of steps for IOM\n")
    (calc / "OUTCAR").write_text(earlier + " vasp.6.4.2\n Iteration 1( 1)\n", encoding="utf-8")
    write_xml_stage_settings(calc, nsw=0, ibrion=-1)
    workbench = make_workbench(config, tmp_path)
    args = {"workspace_id": "project", "calculation_path": "calc"}
    for command in ("vasp.check_convergence", "vasp.read_electronic_context"):
        assert workbench.call(command, **args).data["convergence"]["ionic"] == "unknown"


def test_legacy_build_token_is_observed_without_admitting_comparison(config: Config, tmp_path: Path) -> None:
    calc = make_calc(tmp_path, "legacy")
    make_calc(tmp_path, "reviewed")
    token = "5.4.4.18Apr17-6-g0abcd123"
    path = calc / "OUTCAR"
    path.write_text(OUTCAR.replace("6.4.2 08Apr24", token), encoding="utf-8")
    workbench = make_workbench(config, tmp_path)
    args = {"workspace_id": "project", "calculation_path": "legacy"}
    version = workbench.call("vasp.inspect_calculation", **args).data["version_evidence"]
    assert version["status"] == "unsupported"
    assert version["reported_versions"] == [token]
    assert version["observations"][0]["sha256"] == sha256(path.read_bytes()).hexdigest()
    context = workbench.call("vasp.read_electronic_context", **args).data["version_evidence"]
    assert context["status"] == "unsupported"
    assert context["reported_versions"] == [token]
    comparison = workbench.call("vasp.compare_calculations", workspace_id="project", calculation_paths=["legacy", "reviewed"])
    assert comparison.data["comparability"] == "not_comparable"
    assert any(check["code"] == "version.mismatch" for check in comparison.data["checks"])

    path.write_text(OUTCAR.replace("6.4.2 08Apr24", token + "-dirty"), encoding="utf-8")
    version = workbench.call("vasp.inspect_calculation", **args).data["version_evidence"]
    assert version["status"] == "unrecognized"
    assert version["reported_versions"] == []


def test_inspection_does_not_adopt_placeholder_species(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    calc = make_calc(root, "unlabelled")
    unnamed = POSCAR.replace("Si\n2\n", "1 1\n")
    for name in ("POSCAR", "CONTCAR"):
        (calc / name).write_text(unnamed, encoding="utf-8")
    workbench = make_workbench(config, root)
    result = workbench.call("vasp.inspect_calculation", workspace_id="project", calculation_path="unlabelled")
    assert result.status.value == "partial"
    assert result.data["structure_initial"] is None
    assert result.data["structure_final"] is None
    for name in ("POSCAR", "CONTCAR"):
        assert any(name in warning and "element labels" in warning for warning in result.warnings)
    assert result.data["energies"]["free_energy_TOTEN_eV"] == -10.1

    make_calc(root, "labelled")
    comparison = workbench.call(
        "vasp.compare_calculations", workspace_id="project", calculation_paths=["unlabelled", "labelled"]
    )
    assert comparison.data["calculations"][0]["formula"] is None
    assert any(item["code"] == "composition" for item in comparison.data["unknowns"])
    assert "Chemical composition differs." not in comparison.data["differences"]


def test_unlabelled_structures_fall_back_to_identified_xml(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    calc = make_calc(root, "fallback")
    for name in ("POSCAR", "CONTCAR"):
        (calc / name).write_text(POSCAR.replace("Si\n2\n", "2\n"), encoding="utf-8")
    (calc / "vasprun.xml").write_bytes(Path(__file__).with_name("vasprun_min.xml").read_bytes())
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="fallback"
    )
    assert result.status.value == "partial"
    for key in ("structure_initial", "structure_final"):
        assert result.data[key]["source_file"] == "vasprun.xml"
        assert result.data[key]["species"] == ["Si", "Si"]


def test_compare_different_composition_is_not_comparable(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    make_calc(root, "calc-002")
    different = POSCAR.replace("Si\n2\n", "Si\n1\n").replace("0.25 0.25 0.25\n", "")
    (root / "calc-002" / "POSCAR").write_text(different, encoding="utf-8")
    (root / "calc-002" / "CONTCAR").write_text(different, encoding="utf-8")
    result = make_workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-001", "calc-002"],
    )
    assert result.data["comparability"] == "not_comparable"
    assert "Chemical composition differs." in result.data["differences"]


def test_compare_detects_kpoint_mesh_difference(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    make_calc(root, "calc-002")
    (root / "calc-002" / "KPOINTS").write_text("Automatic mesh\n0\nGamma\n3 3 3\n0 0 0\n", encoding="utf-8")

    result = make_workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-001", "calc-002"],
    )

    assert "KPOINTS mesh/shift/weights differ." in result.data["differences"]
    assert result.data["comparability"] == "not_comparable"


def test_compare_detects_full_lattice_difference(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    make_calc(root, "calc-002")
    larger = POSCAR.replace("5.43", "5.50")
    (root / "calc-002" / "POSCAR").write_text(larger, encoding="utf-8")
    (root / "calc-002" / "CONTCAR").write_text(larger, encoding="utf-8")

    result = make_workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-001", "calc-002"],
    )

    assert "Full lattice matrix differs." in result.data["differences"]
    assert result.data["comparability"] == "not_comparable"


def test_static_ibrion_minus_one_is_not_applicable_even_with_nsw(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "INCAR").write_text("ENCUT = 400\nNSW = 100\nIBRION = -1\n", encoding="utf-8")

    result = make_workbench(config, root).call(
        "vasp.check_convergence", workspace_id="project", calculation_path="calc-001"
    )

    assert result.data["convergence"]["ionic"] == "not_applicable"
    assert any("IBRION=-1" in item for item in result.data["convergence"]["evidence"])


def test_compare_flags_different_ionic_convergence_status(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    make_calc(root, "calc-002")
    calc = root / "calc-002"
    (calc / "INCAR").write_text("ENCUT = 400\nNSW = 2\n", encoding="utf-8")
    (calc / "OSZICAR").write_text(
        "DAV:   1    -10.000000\n"
        "   1 F= -.100000E+02 E0= -.100000E+02 d E =-.100000E-03\n"
        "DAV:   1    -10.200000\n"
        "   2 F= -.102000E+02 E0= -.102000E+02 d E =-.200000E-03\n",
        encoding="utf-8",
    )
    (calc / "OUTCAR").write_text(
        OUTCAR.replace(" reached required accuracy - stopping structural energy minimisation\n", ""),
        encoding="utf-8",
    )

    result = make_workbench(config, root).call(
        "vasp.compare_calculations",
        workspace_id="project",
        calculation_paths=["calc-001", "calc-002"],
    )

    assert result.data["comparability"] == "not_comparable"
    assert "Ionic convergence status differs." in result.data["differences"]


def test_path_traversal_is_invalid(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    make_calc(root, "calc-001")
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="../secret"
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "PATH_INVALID"


def test_no_vasp_files_is_invalid(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    result = make_workbench(config, root).call("vasp.inspect_calculation", workspace_id="project", calculation_path=".")
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"


def test_inspect_uses_vasprun_energy_fallback(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "OUTCAR").unlink()
    (calc / "OSZICAR").unlink()
    (calc / "INCAR").unlink()
    (calc / "vasprun.xml").write_text(
        (Path(__file__).parent / "vasprun_min.xml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )
    assert result.data["energies"]["free_energy_TOTEN_eV"] == -10.1
    assert result.data["energies"]["vasprun_final_energy_eV"] == -10.1
    assert result.data["parameters_source"] == "vasprun.xml"
    assert result.data["parameters"]["ENCUT"] == 400.0
    assert result.data["convergence"]["electronic"] == "converged"


def test_multi_ionic_step_series_and_nonconvergence(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "INCAR").write_text("ENCUT = 400\nNSW = 2\n", encoding="utf-8")
    (calc / "OSZICAR").write_text(
        "DAV:   1    -10.000000\n"
        "   1 F= -.100000E+02 E0= -.100000E+02 d E =-.100000E-03\n"
        "DAV:   1    -10.200000\n"
        "   2 F= -.102000E+02 E0= -.102000E+02 d E =-.200000E-03\n",
        encoding="utf-8",
    )
    (calc / "OUTCAR").write_text(
        " vasp.6.4.2 08Apr24\n"
        " NIONS = 2\n"
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "  0.0 0.0 0.0 0.010 0.0 0.0\n"
        "  1.0 1.0 1.0 -0.010 0.0 0.0\n"
        " -----------------------------------------------------------------------------------\n"
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "  0.0 0.0 0.0 0.020 0.0 0.0\n"
        "  1.0 1.0 1.0 -0.020 0.0 0.0\n"
        " -----------------------------------------------------------------------------------\n"
        " General timing and accounting informations for this job:\n",
        encoding="utf-8",
    )
    workbench = make_workbench(config, root)
    series = workbench.call(
        "vasp.extract_series", workspace_id="project", calculation_path="calc-001", series_name="ionic_energy"
    )
    assert series.data["series"]["x"] == [1, 2]
    assert series.data["series"]["y"] == [-10.0, -10.2]
    convergence = workbench.call("vasp.check_convergence", workspace_id="project", calculation_path="calc-001")
    assert convergence.data["convergence"]["ionic"] == "not_converged"
    assert convergence.data["convergence"]["completed"] == "converged"


def test_convergence_without_outcar_reports_unknown(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "OUTCAR").unlink()
    result = make_workbench(config, root).call(
        "vasp.check_convergence", workspace_id="project", calculation_path="calc-001"
    )
    assert result.data["convergence"]["electronic"] == "unknown"
    assert result.data["convergence"]["ionic"] == "not_applicable"
    assert result.data["convergence"]["completed"] == "unknown"


def test_inspect_rejects_oversized_p0_file(dftw_home: Path, tmp_path: Path) -> None:
    dftw_home.mkdir(parents=True, exist_ok=True)
    (dftw_home / "config.toml").write_text("[security]\nmax_file_size_mb = 1\n", encoding="utf-8")
    config = Config.load(home=dftw_home)
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "OUTCAR").write_text("x" * (1024 * 1024 + 32), encoding="utf-8")
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "FILE_TOO_LARGE"


def test_inspect_reads_indented_potcar_metadata_without_body(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "POTCAR").write_text(
        "  PAW_PBE Si 05Jan2001\n"
        "   TITEL  = PAW_PBE Si 05Jan2001\n"
        "   ENMAX  =  245.345\n"
        "  parameters from file:\n"
        "   RCORE  =  1.312\n",
        encoding="utf-8",
    )

    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )

    assert result.data["potcar_metadata"]["titel"] == ["PAW_PBE Si 05Jan2001"]
    assert result.data["potcar_metadata"]["enmax"] == [245.345]
    encoded = json.dumps(result.to_jsonable(), ensure_ascii=False)
    assert "parameters from file" not in encoded
    assert "RCORE" not in encoded


def test_inspect_withholds_force_and_stress_when_outcar_marks_them_invalid(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    (calc / "OUTCAR").write_text(
        OUTCAR.replace(
            "General timing and accounting informations for this job:",
            " WARNING: stress and forces are not correct\n General timing and accounting informations for this job:",
        ),
        encoding="utf-8",
    )

    workbench = make_workbench(config, root)
    result = workbench.call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )
    assert result.data["force_summary"] is None
    assert result.data["stress"]["kbar"] is None
    assert result.data["stress"]["GPa"] is None
    assert any("stress and forces are not correct" in warning for warning in result.warnings)

    series = workbench.call(
        "vasp.extract_series",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="force_summary",
    )
    assert series.data["series"] is None
    assert any("stress and forces are not correct" in warning for warning in series.warnings)


def test_inspect_rejects_symlinked_p0_file(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    calc = make_calc(root, "calc-001")
    outside = tmp_path / "outside-outcar"
    outside.write_text(OUTCAR, encoding="utf-8")
    (calc / "OUTCAR").unlink()
    try:
        os.symlink(outside, calc / "OUTCAR")
    except (OSError, NotImplementedError):
        pytest.skip("file symlink creation is unavailable on this host")
    result = make_workbench(config, root).call(
        "vasp.inspect_calculation", workspace_id="project", calculation_path="calc-001"
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "PATH_SYMLINK_DENIED"
