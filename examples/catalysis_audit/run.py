"""Run the zero-raw-data catalysis stress audit in offline synthetic or live NOMAD mode."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()
REPOSITORY_ROOT = SCRIPT_PATH.parents[2]
REPOSITORY_OUTPUT_ROOT = REPOSITORY_ROOT / "output"
CATALOG_PATH = SCRIPT_PATH.with_name("catalog.json")

# Source-tree demonstrations should not create bytecode beside project source files.
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from dft_workbench import Workbench  # noqa: E402
from dft_workbench.core.config import Config  # noqa: E402

SYNTHETIC_POSCAR = """\
Catalysis fixture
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

SYNTHETIC_KPOINTS = """\
Gamma mesh
0
Gamma
2 2 1
0 0 0
"""

SYNTHETIC_VASPRUN = """\
<?xml version="1.0" encoding="ISO-8859-1"?>
<modeling>
  <generator>
    <i name="program" type="string">vasp</i>
    <i name="version" type="string">6.2.1</i>
  </generator>
  <incar>
    <i name="ENCUT" type="int">520</i>
    <i name="ISPIN" type="int">2</i>
    <i name="LDAU" type="logical"> T </i>
    <i name="LDAUTYPE" type="int">2</i>
    <i name="NSW" type="int">5</i>
    <i name="IBRION" type="int">2</i>
  </incar>
  <atominfo>
    <atoms>2</atoms>
    <types>2</types>
    <array name="atoms">
      <dimension dim="1">ion</dimension>
      <field type="string">element</field>
      <field type="int">atomtype</field>
      <set>
        <rc><c>Cu</c><c>1</c></rc>
        <rc><c>O</c><c>2</c></rc>
      </set>
    </array>
    <array name="atomtypes">
      <dimension dim="1">type</dimension>
      <field type="int">atomspertype</field>
      <field type="string">element</field>
      <field type="float">mass</field>
      <field type="float">valence</field>
      <field type="string">pseudopotential</field>
      <set>
        <rc><c>1</c><c>Cu</c><c>63.546</c><c>11</c><c>PAW_PBE Cu</c></rc>
        <rc><c>1</c><c>O</c><c>15.999</c><c>6</c><c>PAW_PBE O</c></rc>
      </set>
    </array>
  </atominfo>
  <parameters>
    <separator name="electronic">
      <i name="ENCUT" type="int">520</i>
      <i name="NELM" type="int">60</i>
      <i name="ISPIN" type="int">2</i>
      <i name="LDAU" type="logical"> T </i>
      <i name="LDAUTYPE" type="int">2</i>
      <v name="LDAUL" type="int">2 -1</v>
      <v name="LDAUU">3.9 0.0</v>
      <v name="LDAUJ">0.0 0.0</v>
      <i name="EDIFF" type="float">1e-5</i>
    </separator>
    <separator name="ionic">
      <i name="NSW" type="int">5</i>
      <i name="IBRION" type="int">2</i>
    </separator>
  </parameters>
  <structure name="initialpos">
    <crystal>
      <varray name="basis">
        <v>4.0 0.0 0.0</v>
        <v>0.0 4.0 0.0</v>
        <v>0.0 0.0 15.0</v>
      </varray>
    </crystal>
    <varray name="positions">
      <v>0.0 0.0 0.2</v>
      <v>0.0 0.0 0.35</v>
    </varray>
  </structure>
  <calculation>
    <scstep>
      <energy>
        <i name="e_fr_energy">-11.2</i>
        <i name="e_wo_entrp">-11.2</i>
        <i name="e_0_energy">-11.2</i>
      </energy>
    </scstep>
    <energy>
      <i name="e_fr_energy">-11.2</i>
      <i name="e_wo_entrp">-11.2</i>
      <i name="e_0_energy">-11.2</i>
    </energy>
    <structure>
      <crystal>
        <varray name="basis">
          <v>4.0 0.0 0.0</v>
          <v>0.0 4.0 0.0</v>
          <v>0.0 0.0 15.0</v>
        </varray>
      </crystal>
      <varray name="positions">
        <v>0.0 0.0 0.2</v>
        <v>0.0 0.0 0.35</v>
      </varray>
    </structure>
  </calculation>
</modeling>
"""


class CaseStudyError(RuntimeError):
    """A bounded, user-facing error raised by the catalysis audit workflow."""


def _load_catalog() -> dict[str, Any]:
    value = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("entries"), list):
        raise CaseStudyError("Invalid catalog.json format.")
    return value


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _reject_link_chain(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        if _is_link(current):
            raise CaseStudyError("The work directory path contains a symbolic link or junction.")


def _is_git_ignored(relative_path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "check-ignore", "--quiet", "--no-index", "--", relative_path.as_posix()],
            cwd=REPOSITORY_ROOT,
            capture_output=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _is_allowed_repository_output_path(path: Path) -> bool:
    try:
        relative_to_output = path.relative_to(REPOSITORY_OUTPUT_ROOT)
    except ValueError:
        return False
    if not relative_to_output.parts:
        return False
    return _is_git_ignored(Path("output")) and _is_git_ignored(Path("output") / relative_to_output)


def _choose_workdir(value: str | None) -> Path:
    if value is None:
        requested = Path(tempfile.mkdtemp(prefix="dftw-catalysis-"))
    else:
        requested = Path(value).expanduser()
    requested_path = requested if requested.is_absolute() else Path.cwd() / requested
    _reject_link_chain(requested_path)
    root = requested.resolve()
    try:
        root.relative_to(REPOSITORY_ROOT)
    except ValueError:
        pass
    else:
        if not _is_allowed_repository_output_path(root):
            raise CaseStudyError(
                "Choose a work directory outside the repository checkout or inside its ignored output directory."
            )
    return root


def _prepare_workdir(root: Path) -> tuple[Path, Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    _reject_link_chain(root)
    inbox = root / "inbox"
    home = root / "home"
    output = root / "output"
    for directory in (inbox, home, output):
        _reject_link_chain(directory)
        if directory.exists() and _is_link(directory):
            raise CaseStudyError("The inbox, home, and output directories must not be links.")
        if directory.exists() and any(directory.iterdir()):
            raise CaseStudyError(f"The {directory.name} directory already contains files; choose a fresh work directory.")
        directory.mkdir(parents=True, exist_ok=True)
        _reject_link_chain(directory)
    resolved_dirs = [d.resolve() for d in (inbox, home, output)]
    for i, d in enumerate(resolved_dirs):
        if any(d.is_relative_to(o) or o.is_relative_to(d) for j, o in enumerate(resolved_dirs) if i != j):
            raise CaseStudyError("The inbox, home, and output directories must be physically separate.")
    return inbox, home, output


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): _sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _set_read_only(path: Path) -> None:
    try:
        current = path.stat().st_mode
        path.chmod(current & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    except OSError:
        pass


def _write_fixture_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    _set_read_only(path)


def _generate_synthetic_inbox(inbox: Path) -> list[str]:
    clean_osz = (
        "       N       E                     dE             d eps       ncg     rms          rms(c)\n"
        "DAV:   1    -1.000000000000E+01   -1.00000E+01   -1.00000E-01    16   1.000E-02\n"
        "   1 F= -.10000000E+02 E0= -.10000000E+02  d E =-.100000E+02\n"
    )
    dirty_osz = (
        "       N       E                     dE             d eps       ncg     rms          rms(c)\n"
        "DAV:   1    -1.000000000000E+01   -1.00000E+01   -1.00000E-01    16   1.000E-02\n"
        "DAV:   2     1.000000000000E+400  -1.00000E+01   -1.00000E-01    16   1.000E-02\n"
        "   1 F= -.10000000E+02 E0= -.10000000E+02  d E =-.100000E+02\n"
        "   2 F= ******** E0= ********  d E =********\n"
    )
    force_ok = (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      3.00000         0.010000      0.000000      0.000000\n"
        "      0.00000      0.00000      5.25000         0.000000      0.020000      0.000000\n"
        " -----------------------------------------------------------------------------------\n"
    )
    force_bad = (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      3.00000      *********      0.000000      0.000000\n"
        "      0.00000      0.00000      5.25000         0.000000      0.020000      0.000000\n"
        " -----------------------------------------------------------------------------------\n"
    )
    energies = (
        "  free  energy   TOTEN  =      -10.000000 eV\n"
        "  energy  without entropy=    -10.000000  energy(sigma->0) =    -10.000000\n"
    )
    timing = (
        " reached required accuracy - stopping structural energy minimisation\n"
        " Elapsed time (sec): 8.5\n"
        " General timing and accounting informations for this job:\n"
    )

    def make_outcar(version: str, nsw: int, ibrion: int, body: str, include_timing: bool = True) -> str:
        return (
            f" vasp.{version}\n"
            " NIONS = 2\n"
            f" NSW = {nsw} number of steps for IOM\n"
            f" IBRION = {ibrion} ionic relax: 0-MD 1-quasi-New 2-CG\n"
            " Iteration 1( 1)\n"
            + (" aborting loop because EDIFF is reached\n" if include_timing else "")
            + body
            + (timing if include_timing else "")
        )

    # 1. Legacy spin-polarized single-atom-alloy fixture
    d1 = inbox / "legacy-saa-spin"
    _write_fixture_file(d1 / "INCAR", "ENCUT = 400\nISPIN = 2\nGGA = MK\nIBRION = 1\nNSW = 60\n")
    _write_fixture_file(d1 / "KPOINTS", SYNTHETIC_KPOINTS)
    _write_fixture_file(d1 / "POSCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d1 / "CONTCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d1 / "OSZICAR", clean_osz)
    _write_fixture_file(d1 / "OUTCAR", make_outcar("5.4.4.18 Apr17 complex parallel", 60, 1, force_ok + energies))

    # 2. Oxide LDA+U XML-only fixture (no OUTCAR)
    d2 = inbox / "oxide-ldau-xml-only"
    _write_fixture_file(
        d2 / "INCAR",
        "ENCUT = 520\nISPIN = 2\nLDAU = .TRUE.\nLDAUTYPE = 2\nLDAUL = 2 -1\nLDAUU = 3.9 0.0\nIBRION = 2\nNSW = 5\n",
    )
    _write_fixture_file(d2 / "KPOINTS", SYNTHETIC_KPOINTS)
    _write_fixture_file(d2 / "POSCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d2 / "CONTCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d2 / "vasprun.xml", SYNTHETIC_VASPRUN)

    # 3. Clean VASP 6.5.0 surface fixture
    d3 = inbox / "mxene-650-clean"
    _write_fixture_file(d3 / "INCAR", "ENCUT = 415\nISPIN = 1\nGGA = PE\nIVDW = 12\nIBRION = -1\nNSW = 0\n")
    _write_fixture_file(d3 / "KPOINTS", SYNTHETIC_KPOINTS)
    _write_fixture_file(d3 / "POSCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d3 / "CONTCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d3 / "OSZICAR", clean_osz)
    _write_fixture_file(d3 / "OUTCAR", make_outcar("6.5.0 16Dec24", 0, -1, force_ok + energies))

    # 4. Dirty truncated overflow fixture
    d4 = inbox / "dirty-overflow-outcar"
    _write_fixture_file(d4 / "INCAR", "ENCUT = 400\nISPIN = 2\nIBRION = 2\nNSW = 10\n")
    _write_fixture_file(d4 / "KPOINTS", SYNTHETIC_KPOINTS)
    _write_fixture_file(d4 / "POSCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d4 / "CONTCAR", SYNTHETIC_POSCAR)
    _write_fixture_file(d4 / "OSZICAR", dirty_osz)
    stress_ok = "  in kB       1.00000   2.00000   3.00000   0.00000   0.00000   0.00000\n"
    stress_bad = "  in kB     *********   0.00000   0.00000   0.00000   0.00000   0.00000\n"
    _write_fixture_file(
        d4 / "OUTCAR",
        make_outcar("6.5.0 16Dec24", 10, 2, stress_ok + stress_bad + force_bad, include_timing=False),
    )

    return ["legacy-saa-spin", "oxide-ldau-xml-only", "mxene-650-clean", "dirty-overflow-outcar"]


def _download_nomad_file(url: str, dest: Path, max_bytes: int) -> int:
    tmp = dest.with_suffix(dest.suffix + ".part")
    total = 0
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=60) as resp, tmp.open("wb") as out:
            while chunk := resp.read(256 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise CaseStudyError(f"File {dest.name} exceeded max_file_mb limit.")
                out.write(chunk)
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    _set_read_only(dest)
    return total


def _fetch_nomad_inbox(
    inbox: Path, catalog: dict[str, Any], selected_slugs: list[str] | None, max_file_mb: int
) -> tuple[list[str], dict[str, Any]]:
    allowlist = set(catalog["plain_text_allowlist"])
    max_bytes = max_file_mb * 1024 * 1024
    by_slug = {item["slug"]: item for item in catalog["entries"]}
    if selected_slugs:
        unknown = [s for s in selected_slugs if s not in by_slug]
        if unknown:
            raise CaseStudyError(f"Unknown catalog entry slug(s): {', '.join(unknown)}")
        chosen = [by_slug[s] for s in selected_slugs]
    else:
        chosen = list(catalog["entries"])

    downloaded_slugs: list[str] = []
    fetch_summary: dict[str, Any] = {}
    for entry in chosen:
        slug = entry["slug"]
        uid = entry["upload_id"]
        rel = entry["raw_dir"]
        dest_dir = inbox / slug
        dest_dir.mkdir(parents=True, exist_ok=True)
        encoded_rel = urllib.parse.quote(rel, safe="/")
        rawdir_url = f"https://nomad-lab.eu/prod/v1/api/v1/uploads/{uid}/rawdir/{encoded_rel}?page_size=100"
        req = urllib.request.Request(rawdir_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            listing = json.loads(resp.read().decode("utf-8"))
        items = listing.get("directory_metadata", {}).get("content", [])
        downloaded: dict[str, int] = {}
        skipped: list[str] = []
        oversized: list[str] = []
        for it in items:
            if not it.get("is_file"):
                continue
            name = str(it["name"])
            size = int(it.get("size") or 0)
            if name not in allowlist:
                skipped.append(name)
                continue
            if size > max_bytes:
                oversized.append(name)
                continue
            url = f"https://nomad-lab.eu/prod/v1/api/v1/uploads/{uid}/raw/{urllib.parse.quote(rel + '/' + name, safe='/')}"
            written = _download_nomad_file(url, dest_dir / name, max_bytes)
            downloaded[name] = written
        fetch_summary[slug] = {
            "entry_id": entry["entry_id"],
            "license": entry["license"],
            "downloaded_files": downloaded,
            "skipped_count": len(skipped),
            "oversized": oversized,
        }
        if downloaded:
            downloaded_slugs.append(slug)
    return downloaded_slugs, fetch_summary


def _run_audit(
    mode: str, inbox: Path, home: Path, output: Path, slugs: list[str], fetch_summary: dict[str, Any]
) -> dict[str, Any]:
    os.environ.pop("DFTW_HOME", None)
    os.environ.pop("DFTW_CONFIG", None)

    before_hashes = _hash_tree(inbox)
    config_path = home / "config.toml"
    plugins = ["vasp", "structure_analysis", "thermodynamics", "catalysis", "data_export"]
    config_path.write_text(
        "[security]\n"
        f'output_root = "{output.as_posix()}"\n'
        "max_file_size_mb = 64\n"
        "\n[plugins]\n"
        f"enabled = {json.dumps(plugins)}\n",
        encoding="utf-8",
    )
    cfg = Config.load(home=home, config_path=config_path)
    cfg.set_enabled_plugins(plugins)
    wb = Workbench(config=cfg)
    wb.runtime.workspaces.add(name="Catalysis Audit", path=inbox, workspace_id="cat_audit")

    scan = wb.call("vasp.scan_workspace", workspace_id="cat_audit", fingerprint="none").to_jsonable()
    calculations: dict[str, Any] = {}
    for slug in slugs:
        insp = wb.call("vasp.inspect_calculation", workspace_id="cat_audit", calculation_path=slug).to_jsonable()
        conv = wb.call("vasp.check_convergence", workspace_id="cat_audit", calculation_path=slug).to_jsonable()
        force_series = wb.call(
            "vasp.extract_series", workspace_id="cat_audit", calculation_path=slug, series_name="force_summary"
        ).to_jsonable()
        insp_data = insp.get("data") or {}
        conv_data = conv.get("data") or {}
        conv_inner = conv_data.get("convergence") or {}
        version_ev = insp_data.get("version_evidence") or {}
        toten_sources = (
            ((insp_data.get("energy_evidence") or {}).get("free_energy_TOTEN_eV") or {})
            .get("source_availability")
            or []
        )
        oszicar_state = next(
            (src.get("status") for src in toten_sources if isinstance(src, dict) and src.get("role") == "OSZICAR"),
            None,
        )
        calculations[slug] = {
            "inspect_status": insp.get("status"),
            "reported_versions": version_ev.get("reported_versions"),
            "version_status": version_ev.get("status"),
            "vasprun_final_energy_eV": (insp_data.get("energies") or {}).get("vasprun_final_energy_eV"),
            "force_summary": insp_data.get("force_summary"),
            "stress_kbar": (insp_data.get("stress") or {}).get("kbar") if isinstance(insp_data.get("stress"), dict) else None,
            "convergence": {k: conv_inner.get(k) for k in ("electronic", "ionic", "completed")},
            "warnings": insp.get("warnings", []),
            "force_series_count": len(((force_series.get("data") or {}).get("series") or {}).get("y") or []),
            "energy_evidence_toten_oszicar_state": oszicar_state,
        }

    comparisons: dict[str, Any] = {}
    if mode == "synthetic":
        cmp_res = wb.call(
            "vasp.compare_calculations",
            workspace_id="cat_audit",
            calculation_paths=["mxene-650-clean", "legacy-saa-spin"],
            purpose="energy_ranking",
        ).to_jsonable()
        cmp_data = cmp_res.get("data") or {}
        comparisons["mxene-650-clean_vs_legacy-saa-spin"] = {
            "status": cmp_res.get("status"),
            "comparability": cmp_data.get("comparability"),
            "evidence_grade": cmp_data.get("evidence_grade"),
            "version_mismatch": any(
                isinstance(c, dict) and c.get("code") == "version.mismatch" for c in (cmp_data.get("checks") or [])
            ),
        }
    elif "ti3c2o2_vasp650" in slugs:
        for slug in slugs:
            if slug == "ti3c2o2_vasp650":
                continue
            cmp_res = wb.call(
                "vasp.compare_calculations",
                workspace_id="cat_audit",
                calculation_paths=["ti3c2o2_vasp650", slug],
                purpose="energy_ranking",
            ).to_jsonable()
            cmp_data = cmp_res.get("data") or {}
            comparisons[f"ti3c2o2_vasp650_vs_{slug}"] = {
                "status": cmp_res.get("status"),
                "comparability": cmp_data.get("comparability"),
                "evidence_grade": cmp_data.get("evidence_grade"),
                "version_mismatch": any(
                    isinstance(c, dict) and c.get("code") == "version.mismatch" for c in (cmp_data.get("checks") or [])
                ),
            }

    after_hashes = _hash_tree(inbox)
    assertions: list[str] = []
    if before_hashes != after_hashes:
        assertions.append("Inbox file hashes changed during read-only audit.")
    if mode == "synthetic":
        dirty = calculations["dirty-overflow-outcar"]
        if dirty["force_summary"] is not None:
            assertions.append("Expected dirty-overflow-outcar force_summary to be withheld.")
        if dirty["stress_kbar"] is not None:
            assertions.append("Expected dirty-overflow-outcar stress_kbar to be withheld.")
        if dirty["energy_evidence_toten_oszicar_state"] != "invalid_final_record":
            assertions.append("Expected dirty-overflow-outcar OSZICAR state invalid_final_record.")
        if calculations["legacy-saa-spin"]["reported_versions"] != ["5.4.4.18"]:
            assertions.append("Expected legacy-saa-spin reported_versions ['5.4.4.18'].")
        if calculations["oxide-ldau-xml-only"]["vasprun_final_energy_eV"] is None:
            assertions.append("Expected oxide-ldau-xml-only XML fallback to parse final energy.")
        cmp_check = comparisons["mxene-650-clean_vs_legacy-saa-spin"]
        if cmp_check["comparability"] != "not_comparable" or cmp_check["version_mismatch"] is not True:
            assertions.append("Expected mixed 6.5.0 vs 5.4.4.18 energy ranking to be refused.")

    summary = {
        "case_id": "catalysis_audit",
        "mode": mode,
        "data_origin": "synthetic" if mode == "synthetic" else "nomad_cc_by_4_0",
        "success": not assertions,
        "assertions": assertions,
        "inbox_file_count": len(after_hashes),
        "inbox_hashes_unchanged": before_hashes == after_hashes,
        "workspace_scan_count": len((scan.get("data") or {}).get("calculations", [])),
        "calculations": calculations,
        "comparisons": comparisons,
    }
    if fetch_summary:
        summary["fetch_summary"] = fetch_summary
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the zero-raw-data catalysis stress audit case study.")
    parser.add_argument("--mode", choices=("synthetic", "nomad"), default="synthetic")
    parser.add_argument("--workdir", default=None, help="Fresh directory outside repo or under ignored output/.")
    parser.add_argument("--entries", nargs="*", default=None, help="Catalog slugs to fetch in nomad mode.")
    parser.add_argument("--max-file-mb", type=int, default=64, help="Per-file download cap in MiB (nomad mode).")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON summary to stdout.")
    args = parser.parse_args()

    try:
        if args.max_file_mb <= 0 or args.max_file_mb > 256:
            raise CaseStudyError("--max-file-mb must be between 1 and 256.")
        root = _choose_workdir(args.workdir)
        inbox, home, output = _prepare_workdir(root)
        catalog = _load_catalog()
        fetch_summary: dict[str, Any] = {}
        if args.mode == "synthetic":
            slugs = _generate_synthetic_inbox(inbox)
        else:
            slugs, fetch_summary = _fetch_nomad_inbox(inbox, catalog, args.entries, args.max_file_mb)
        summary = _run_audit(args.mode, inbox, home, output, slugs, fetch_summary)
    except CaseStudyError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False)
    print(text if args.json else f"mode={summary['mode']} success={summary['success']} files={summary['inbox_file_count']}")
    return 0 if summary["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
