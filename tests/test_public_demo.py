from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIRECTORY = REPOSITORY_ROOT / "examples" / "si650"
RUN_SCRIPT = EXAMPLE_DIRECTORY / "run.py"
EXPECTED_PATH = EXAMPLE_DIRECTORY / "expected.json"
ALLOWED_EXAMPLE_FILES = {"README.md", "case.json", "expected.json", "run.py"}
FORBIDDEN_RAW_NAMES = {
    "OUTCAR",
    "OSZICAR",
    "vasprun.xml",
    "DOSCAR",
    "EIGENVAL",
    "PROCAR",
    "POSCAR",
    "CONTCAR",
    "INCAR",
    "KPOINTS",
    "POTCAR",
}
ABSOLUTE_PATH_PATTERN = re.compile(
    r"(?i)(?:[A-Z]:[\\/]|\\\\[^\\\s]+[\\/]|/(?:home|users|mnt|private|tmp)/)"
)


def _sha256_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _run_demo(workdir: Path, *, with_sumo: bool = False, sumo_python: Path | None = None) -> dict[str, Any]:
    command = [sys.executable, str(RUN_SCRIPT), "--workdir", str(workdir), "--json"]
    if with_sumo:
        command.append("--with-sumo")
    if sumo_python is not None:
        command.extend(["--sumo-python", str(sumo_python)])
    completed = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
    assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    summary = json.loads(completed.stdout)
    assert summary["success"] is True
    assert summary["assertions"] == []
    return summary


def _assert_expected_results(summary: dict[str, Any], workdir: Path) -> None:
    expected = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))
    assert summary["case_id"] == expected["case_id"]
    assert summary["data_origin"] == "synthetic"
    assert summary["vasp_format_target"] == "6.5.0"
    assert summary["workspace_scan"]["calculation_count"] == 2
    assert summary["warnings"]["basic"] == expected["expected_warnings"]["basic"]
    assert summary["calculations"]["si-relax"]["convergence"] == expected["assertions"]["calculations"][
        "si-relax"
    ]["convergence"]
    assert summary["calculations"]["si-static"]["convergence"] == expected["assertions"]["calculations"][
        "si-static"
    ]["convergence"]

    for calculation in expected["assertions"]["calculations"]:
        for series in ("ionic_energy", "scf_energy"):
            assert summary["calculations"][calculation][series] == expected["assertions"]["calculations"][
                calculation
            ][series]

    electronic = expected["assertions"]["electronic_structure"]
    for dataset in ("dos", "pdos", "band_gap"):
        assert summary["electronic_structure"][dataset] == electronic[dataset]

    for name, expected_export in expected["assertions"]["exports"].items():
        assert summary["exports"][name] == expected_export
        assert summary["exports"][name]["verified"] is True

    output_root = workdir / "output"
    csv_exports = {
        "demo/si-relax/ionic-energy.csv": expected["assertions"]["exports"]["ionic_energy_csv"]["disk_row_count"],
        "demo/si-static/dos.csv": expected["assertions"]["exports"]["dos_csv"]["disk_row_count"],
    }
    for relative, expected_rows in csv_exports.items():
        export_path = output_root / relative
        assert export_path.is_file()
        with export_path.open(encoding="utf-8-sig", newline="") as handle:
            assert len(list(csv.DictReader(handle))) == expected_rows

    scf_json = json.loads((output_root / "demo/si-static/scf-energy.json").read_text(encoding="utf-8"))
    assert len(scf_json["rows"]) == expected["assertions"]["exports"]["scf_energy_json"]["disk_row_count"]

    integrity = summary["input_integrity"]
    assert integrity["verified"] is True
    if summary["sumo"] is not None:
        assert summary["warnings"]["sumo"] == expected["expected_warnings"]["sumo"]
    assert integrity["before_sha256"] == integrity["after_basic_sha256"] == _sha256_tree(workdir / "inbox")
    assert (workdir / "inbox" / "si-static" / "POSCAR").read_bytes() == (
        workdir / "inbox" / "si-relax" / "CONTCAR"
    ).read_bytes()


def test_public_demo_files_are_synthetic_and_contain_no_raw_or_local_paths() -> None:
    all_paths = sorted(EXAMPLE_DIRECTORY.rglob("*"))
    entries = [
        path
        for path in all_paths
        if "__pycache__" not in path.parts and path.suffix != ".pyc"
    ]
    assert all(entry.is_file() for entry in entries)
    assert {entry.relative_to(EXAMPLE_DIRECTORY).as_posix() for entry in entries} == ALLOWED_EXAMPLE_FILES
    assert not {path.name.casefold() for path in all_paths} & {
        name.casefold() for name in FORBIDDEN_RAW_NAMES
    }

    for path in entries:
        content = path.read_text(encoding="utf-8")
        assert ABSOLUTE_PATH_PATTERN.search(content) is None, f"Local absolute path found in {path.name}"

    case = json.loads((EXAMPLE_DIRECTORY / "case.json").read_text(encoding="utf-8"))
    assert case["data_origin"] == "synthetic"
    assert case["vasp_format_target"] == "6.5.0"
    assert case["generated_files"]["potcar_file"] is False
    assert case["generated_files"]["potcar_body"] is False


def test_public_demo_runs_base_workflow_and_preserves_generated_inputs(tmp_path: Path) -> None:
    workdir = tmp_path / "si650-base"
    summary = _run_demo(workdir)
    _assert_expected_results(summary, workdir)


def test_public_demo_runs_under_ignored_repository_output(tmp_path: Path) -> None:
    repository_output = REPOSITORY_ROOT / "output"
    created_output_root = not repository_output.exists()
    repository_output.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="si650-public-demo-", dir=repository_output) as workdir_text:
            workdir = Path(workdir_text) / "work"
            summary = _run_demo(workdir)
            _assert_expected_results(summary, workdir)

            resolved_inbox = (workdir / "inbox").resolve()
            resolved_home = (workdir / "home").resolve()
            resolved_output = (workdir / "output").resolve()
            resolved_directories = (resolved_inbox, resolved_home, resolved_output)
            for index, directory in enumerate(resolved_directories):
                assert all(
                    not directory.is_relative_to(other) and not other.is_relative_to(directory)
                    for other_index, other in enumerate(resolved_directories)
                    if index != other_index
                )
    finally:
        if created_output_root:
            try:
                repository_output.rmdir()
            except OSError:
                pass


@pytest.mark.parametrize(
    "tracked_path",
    [RUN_SCRIPT, REPOSITORY_ROOT / "src" / "dft_workbench" / "__init__.py"],
)
def test_public_demo_rejects_workdirs_inside_tracked_directories(tracked_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, str(RUN_SCRIPT), "--workdir", str(tracked_path), "--json"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 1
    summary = json.loads(completed.stdout)
    assert summary["success"] is False
    assert summary["error"] == (
        "Choose a work directory outside the repository checkout or inside its ignored output directory."
    )


def _find_sumo_python() -> Path:
    configured = os.environ.get("DFTW_SUMO_PYTHON")
    if configured:
        python = Path(configured).expanduser().resolve()
        assert python.is_file(), "DFTW_SUMO_PYTHON does not point to a Python executable"
        return python

    bundled = REPOSITORY_ROOT / ".venv-sumo" / "Scripts" / "python.exe"
    if bundled.is_file():
        return bundled
    pytest.skip("No DFTW_SUMO_PYTHON or repository .venv-sumo Python is available.")


def test_public_demo_sumo_workflow_when_backend_can_write_to_isolated_temp(tmp_path: Path) -> None:
    sumo_python = _find_sumo_python()
    imports = subprocess.run(
        [str(sumo_python), "-I", "-c", "import sumo; from pymatgen.io.vasp.outputs import Vasprun"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if imports.returncode != 0:
        pytest.skip("The configured Sumo Python cannot import Sumo and pymatgen.")

    write_directory = tmp_path / "sumo-write-probe"
    write_directory.mkdir()
    write_probe = subprocess.run(
        [str(sumo_python), "-I", "-c", "from pathlib import Path; Path('probe.txt').write_text('ok', encoding='utf-8')"],
        cwd=write_directory,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if write_probe.returncode != 0:
        pytest.skip("The installed Sumo Python cannot write to pytest's isolated temporary work directory.")

    workdir = tmp_path / "si650-sumo"
    summary = _run_demo(workdir, with_sumo=True, sumo_python=sumo_python)
    _assert_expected_results(summary, workdir)
    assert summary["sumo"]["png_generated"] is True
    assert summary["sumo"]["manifest_verified"] is True
    assert summary["sumo"]["verified"] is True
    assert summary["input_integrity"]["after_sumo_sha256"] == _sha256_tree(workdir / "inbox")

    manifest_path = workdir / "output" / summary["sumo"]["manifest_path"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["verified"] is True
    assert any(item["relative_path"].lower().endswith(".png") for item in manifest["output_files"])
    assert any(item["relative_path"] == "si-static/KPOINTS" for item in manifest["source_files"])
