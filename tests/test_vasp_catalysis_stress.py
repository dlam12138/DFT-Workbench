"""Anonymized regression tests for dirty-data VASP hardening and catalysis stress scenarios."""

from __future__ import annotations

import json
import math
from pathlib import Path

from dft_workbench import Workbench
from dft_workbench.core.config import Config

BASE_POSCAR = """\
Catalysis slab fixture
1.0
  4.0 0.0 0.0
  0.0 4.0 0.0
  0.0 0.0 15.0
Cu O
1 1
Direct
  0.0 0.0 0.2
  0.0 0.0 0.35
"""

CLEAN_INCAR = """\
ENCUT = 400
EDIFF = 1E-6
IBRION = 2
NSW = 10
ISPIN = 2
"""

STATIC_KPOINTS = """\
Gamma mesh
0
Gamma
2 2 1
0 0 0
"""

OSZICAR_CLEAN = """\
       N       E                     dE             d eps       ncg     rms          rms(c)
DAV:   1    -1.000000000000E+01   -1.00000E+01   -1.00000E-01    16   1.000E-02
   1 F= -.10000000E+02 E0= -.10000000E+02  d E =-.100000E+02
"""

OUTCAR_TEMPLATE = """\
 vasp.{version}
 NIONS = 2
 NSW = {nsw} number of steps for IOM
 IBRION = {ibrion} ionic relax: 0-MD 1-quasi-New 2-CG
 Iteration 1( 1)
 aborting loop because EDIFF is reached
{body}
 {timing}
"""

VALID_FORCE_BLOCK = """\
 POSITION                                       TOTAL-FORCE (eV/Angst)
 -----------------------------------------------------------------------------------
      0.00000      0.00000      3.00000         0.010000      0.000000      0.000000
      0.00000      0.00000      5.25000         0.000000      0.020000      0.000000
 -----------------------------------------------------------------------------------
"""

VALID_STRESS_LINE = "  in kB       1.00000   2.00000   3.00000   0.00000   0.00000   0.00000\n"
ENERGY_LINES = (
    "  free  energy   TOTEN  =      -10.000000 eV\n"
    "  energy  without entropy=    -10.000000  energy(sigma->0) =    -10.000000\n"
)
TIMING_BLOCK = (
    " reached required accuracy - stopping structural energy minimisation\n"
    " Elapsed time (sec): 12.3\n"
    " General timing and accounting informations for this job:\n"
)


def _make_wb(tmp_path: Path, data_root: Path, plugins: list[str] | None = None) -> Workbench:
    home = tmp_path / "home"
    out = tmp_path / "output"
    home.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    enabled = plugins or ["vasp", "thermodynamics", "structure_analysis"]
    cfg_path = home / "config.toml"
    cfg_path.write_text(
        "[security]\n"
        f'output_root = "{out.as_posix()}"\n'
        "\n[plugins]\n"
        f"enabled = {json.dumps(enabled)}\n",
        encoding="utf-8",
    )
    cfg = Config.load(home=home, config_path=cfg_path)
    cfg.set_enabled_plugins(enabled)
    wb = Workbench(config=cfg)
    wb.runtime.workspaces.add(name="Catalysis Stress", path=data_root, workspace_id="cat")
    return wb


def _write_calc(
    root: Path,
    name: str,
    *,
    outcar: str | None = None,
    oszicar: str | None = OSZICAR_CLEAN,
    incar: str = CLEAN_INCAR,
    poscar: str = BASE_POSCAR,
    contcar: str | None = BASE_POSCAR,
    kpoints: str = STATIC_KPOINTS,
    vasprun: str | None = None,
) -> Path:
    calc = root / name
    calc.mkdir(parents=True, exist_ok=True)
    (calc / "INCAR").write_text(incar, encoding="utf-8")
    (calc / "KPOINTS").write_text(kpoints, encoding="utf-8")
    (calc / "POSCAR").write_text(poscar, encoding="utf-8")
    if contcar is not None:
        (calc / "CONTCAR").write_text(contcar, encoding="utf-8")
    if oszicar is not None:
        (calc / "OSZICAR").write_text(oszicar, encoding="utf-8")
    if outcar is not None:
        (calc / "OUTCAR").write_text(outcar, encoding="utf-8")
    if vasprun is not None:
        (calc / "vasprun.xml").write_text(vasprun, encoding="utf-8")
    return calc


def _assert_finite_json(payload: object) -> str:
    return json.dumps(payload, allow_nan=False)


def test_outcar_star_overflow_force_block_withheld_single_and_step2(tmp_path: Path) -> None:
    data = tmp_path / "data"
    corrupted_block = (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      3.00000         0.010000      0.000000      0.000000\n"
        "      0.00000      0.00000      5.25000      *********      0.000000      0.000000\n"
        " -----------------------------------------------------------------------------------\n"
    )
    _write_calc(
        data,
        "single",
        outcar=OUTCAR_TEMPLATE.format(
            version="6.5.0 16Dec24", nsw=0, ibrion=-1, body=corrupted_block + ENERGY_LINES, timing=TIMING_BLOCK
        ),
    )
    _write_calc(
        data,
        "step2",
        outcar=OUTCAR_TEMPLATE.format(
            version="6.5.0 16Dec24",
            nsw=10,
            ibrion=2,
            body=VALID_FORCE_BLOCK + corrupted_block + ENERGY_LINES,
            timing=TIMING_BLOCK,
        ),
    )
    wb = _make_wb(tmp_path, data)
    for name, expected_series in (("single", None), ("step2", [0.02])):
        insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path=name).to_jsonable()
        _assert_finite_json(insp)
        assert insp["data"]["force_summary"] is None
        assert any("non-finite or overflowed force block" in w for w in insp["warnings"])

        series = wb.call(
            "vasp.extract_series", workspace_id="cat", calculation_path=name, series_name="force_summary"
        ).to_jsonable()
        _assert_finite_json(series)
        if expected_series is None:
            assert series["data"]["series"] is None
        else:
            assert len(series["data"]["series"]["y"]) == 1
            assert math.isclose(series["data"]["series"]["y"][0], expected_series[0], abs_tol=1e-12)


def test_outcar_empty_force_block_resets_state_machine(tmp_path: Path) -> None:
    data = tmp_path / "data"
    body = (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        " -----------------------------------------------------------------------------------\n"
        "  1.0 2.0 3.0 99.0 99.0 99.0\n"
        + ENERGY_LINES
    )
    _write_calc(
        data,
        "empty-force",
        outcar=OUTCAR_TEMPLATE.format(version="6.5.0 16Dec24", nsw=0, ibrion=-1, body=body, timing=TIMING_BLOCK),
    )
    wb = _make_wb(tmp_path, data)
    insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path="empty-force").to_jsonable()
    _assert_finite_json(insp)
    assert insp["data"]["force_summary"] is None
    series = wb.call(
        "vasp.extract_series", workspace_id="cat", calculation_path="empty-force", series_name="force_summary"
    ).to_jsonable()
    assert series["data"]["series"] is None


def test_outcar_nan_and_square_overflow_force_block_withheld(tmp_path: Path) -> None:
    data = tmp_path / "data"
    nan_block = (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      3.00000           NaN      0.000000      0.000000\n"
        " -----------------------------------------------------------------------------------\n"
    )
    huge_block = (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      3.00000     1.000e+200     0.000000      0.000000\n"
        " -----------------------------------------------------------------------------------\n"
    )
    for name, block in (("nan-force", nan_block), ("huge-force", huge_block)):
        _write_calc(
            data,
            name,
            outcar=OUTCAR_TEMPLATE.format(
                version="6.5.0 16Dec24", nsw=0, ibrion=-1, body=block + ENERGY_LINES, timing=TIMING_BLOCK
            ),
        )
    wb = _make_wb(tmp_path, data)
    for name in ("nan-force", "huge-force"):
        insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path=name).to_jsonable()
        _assert_finite_json(insp)
        assert insp["data"]["force_summary"] is None
        assert any("non-finite or overflowed force block" in w for w in insp["warnings"])


def test_outcar_stress_overflow_and_nan_clear_stale_stress(tmp_path: Path) -> None:
    data = tmp_path / "data"
    for name, bad_line in (
        ("star-stress", "  in kB     *********   0.00000   0.00000   0.00000   0.00000   0.00000\n"),
        ("nan-stress", "  in kB         NaN   0.00000   0.00000   0.00000   0.00000   0.00000\n"),
    ):
        _write_calc(
            data,
            name,
            outcar=OUTCAR_TEMPLATE.format(
                version="6.5.0 16Dec24",
                nsw=10,
                ibrion=2,
                body=VALID_STRESS_LINE + bad_line + ENERGY_LINES,
                timing=TIMING_BLOCK,
            ),
        )
    wb = _make_wb(tmp_path, data)
    for name in ("star-stress", "nan-stress"):
        insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path=name).to_jsonable()
        _assert_finite_json(insp)
        assert insp["data"]["stress"]["kbar"] is None
        assert insp["data"]["stress"]["GPa"] is None
        assert any("non-finite or overflowed stress tensor" in w for w in insp["warnings"])


def test_truncated_outcar_and_oszicar_overflow_honest_status(tmp_path: Path) -> None:
    data = tmp_path / "data"
    bad_oszicar = (
        "       N       E                     dE             d eps       ncg     rms          rms(c)\n"
        "DAV:   1    -1.000000000000E+01   -1.00000E+01   -1.00000E-01    16   1.000E-02\n"
        "DAV:   2     1.000000000000E+400  -1.00000E+01   -1.00000E-01    16   1.000E-02\n"
        "   1 F= -.10000000E+02 E0= -.10000000E+02  d E =-.100000E+02\n"
        "   2 F= ******** E0= ********  d E =********\n"
    )
    truncated_outcar = (
        " vasp.6.5.0 16Dec24\n"
        " NIONS = 2\n"
        " NSW = 10 number of steps for IOM\n"
        " IBRION = 2 ionic relax: 0-MD 1-quasi-New 2-CG\n"
        " Iteration 1( 1)\n"
    )
    _write_calc(data, "trunc-overflow", outcar=truncated_outcar, oszicar=bad_oszicar)
    wb = _make_wb(tmp_path, data)

    insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path="trunc-overflow").to_jsonable()
    _assert_finite_json(insp)
    assert insp["data"]["convergence"]["electronic"] == "unknown"
    assert insp["data"]["convergence"]["completed"] != "converged"
    assert any("non-finite or overflowed energy record" in w for w in insp["warnings"])
    osz_status = next(
        s["status"]
        for s in insp["data"]["energy_evidence"]["free_energy_TOTEN_eV"]["source_availability"]
        if s["role"] == "OSZICAR"
    )
    assert osz_status == "invalid_final_record"

    scf = wb.call(
        "vasp.extract_series", workspace_id="cat", calculation_path="trunc-overflow", series_name="scf_energy"
    ).to_jsonable()
    _assert_finite_json(scf)
    assert scf["data"]["series"]["y"] == [-10.0]


def test_legacy_versions_parsed_and_refused_against_650(tmp_path: Path) -> None:
    data = tmp_path / "data"
    specs = {
        "v650": "6.5.0 16Dec24",
        "v541": "5.4.1 05Feb16",
        "v544-space": "5.4.4.18 Apr17 complex parallel",
        "v621": "6.2.1 16May21",
    }
    for name, ver in specs.items():
        _write_calc(
            data,
            name,
            outcar=OUTCAR_TEMPLATE.format(
                version=ver, nsw=0, ibrion=-1, body=VALID_FORCE_BLOCK + ENERGY_LINES, timing=TIMING_BLOCK
            ),
        )
    wb = _make_wb(tmp_path, data)

    insp_space = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path="v544-space").to_jsonable()
    assert insp_space["data"]["version_evidence"]["reported_versions"] == ["5.4.4.18"]
    assert insp_space["data"]["version_evidence"]["status"] == "unsupported"

    for other in ("v541", "v544-space", "v621"):
        cmp_res = wb.call(
            "vasp.compare_calculations",
            workspace_id="cat",
            calculation_paths=["v650", other],
            purpose="energy_ranking",
        ).to_jsonable()
        _assert_finite_json(cmp_res)
        assert cmp_res["data"]["comparability"] == "not_comparable"
        assert cmp_res["data"]["evidence_grade"] == "INVALID_FOR_STATED_PURPOSE"
        assert any(c["code"] == "version.mismatch" for c in cmp_res["data"]["checks"])


def test_xml_only_spin_ldau_fallback(tmp_path: Path) -> None:
    data = tmp_path / "data"
    incar = (
        "ENCUT = 520\n"
        "ISPIN = 2\n"
        "LDAU = .TRUE.\n"
        "LDAUTYPE = 2\n"
        "LDAUL = 2 -1\n"
        "LDAUU = 3.9 0.0\n"
        "LDAUJ = 0.0 0.0\n"
        "IBRION = 2\n"
        "NSW = 5\n"
    )
    xml = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    _write_calc(data, "ldau-xml-only", outcar=None, oszicar=None, incar=incar, vasprun=xml)
    wb = _make_wb(tmp_path, data)

    insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path="ldau-xml-only").to_jsonable()
    _assert_finite_json(insp)
    assert insp["status"] in {"ok", "partial"}
    assert insp["data"]["energies"]["vasprun_final_energy_eV"] is not None
    assert insp["data"]["parameters"].get("LDAU") is True


def test_non_ascii_incar_comments_and_ibrion5_vibrations_without_xml(tmp_path: Path) -> None:
    data = tmp_path / "data"
    incar = (
        "ENCUT = 415 ! Límit de energia per ones planes\n"
        "IBRION = 5 ! Algoritme de optimització atòmica\n"
        "POTIM = 0.03\n"
        "NSW = 101 ! Nombre màxim de passos atòmics\n"
        "EDIFF = 1E-6\n"
    )
    vib_body = (
        " DOF = 2\n"
        " Eigenvectors and eigenvalues of the dynamical matrix\n"
        " ----------------------------------------------------\n"
        "   1 f  =   10.000000 THz    62.831853 2PiTHz  333.564095 cm-1    41.356677 meV\n"
        "             X         Y         Z           dx          dy          dz\n"
        "      0.000000  0.000000  3.000000     0.000000    0.000000    0.707107\n"
        "      0.000000  0.000000  5.250000     0.000000    0.000000   -0.707107\n"
        "   2 f/i=    2.000000 THz    12.566371 2PiTHz   66.712819 cm-1     8.271335 meV\n"
        "             X         Y         Z           dx          dy          dz\n"
        "      0.000000  0.000000  3.000000     0.707107    0.000000    0.000000\n"
        "      0.000000  0.000000  5.250000    -0.707107    0.000000    0.000000\n"
        " ----------------------------------------------------\n"
        + ENERGY_LINES
    )
    _write_calc(
        data,
        "utf8-vib",
        incar=incar,
        outcar=OUTCAR_TEMPLATE.format(
            version="5.4.4.18 Apr17 complex parallel", nsw=101, ibrion=5, body=vib_body, timing=TIMING_BLOCK
        ),
        vasprun=None,
    )
    wb = _make_wb(tmp_path, data)

    vib = wb.call("vasp.read_vibrations", workspace_id="cat", calculation_path="utf8-vib").to_jsonable()
    _assert_finite_json(vib)
    assert vib["status"] in {"ok", "partial"}
    assert vib["data"]["total_rows"] == 2
    assert vib["data"]["imaginary_count"] == 1
    assert any(mode.get("kind") == "imaginary" for mode in vib["data"]["rows"])

    insp = wb.call("vasp.inspect_calculation", workspace_id="cat", calculation_path="utf8-vib").to_jsonable()
    _assert_finite_json(insp)
    assert insp["data"]["parameters"].get("IBRION") == 5
