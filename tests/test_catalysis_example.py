"""Checks for the zero-raw-data catalysis_audit example package."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = REPOSITORY_ROOT / "examples" / "catalysis_audit"
ALLOWED_FILES = {"README.md", "catalog.json", "run.py"}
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
    "XDATCAR",
    "WAVECAR",
    "CHGCAR",
    "CHG",
}
ABSOLUTE_PATH_PATTERN = re.compile(
    r"(?i)(?:(?<![A-Za-z0-9])[A-Z]:[\\/]|\\\\[^\\\s]+[\\/]|/(?:home|users|mnt|private)/)"
)


def test_catalysis_example_contains_no_raw_files_or_absolute_paths() -> None:
    entries = {p.name for p in EXAMPLE_DIR.iterdir()}
    assert entries == ALLOWED_FILES
    for child in EXAMPLE_DIR.rglob("*"):
        assert child.name not in FORBIDDEN_RAW_NAMES
        if child.is_file():
            text = child.read_text(encoding="utf-8")
            assert "\r\n" not in text
            assert ABSOLUTE_PATH_PATTERN.search(text) is None, f"Absolute path in {child.name}"

    catalog = json.loads((EXAMPLE_DIR / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["case_id"] == "catalysis_audit"
    assert len(catalog["entries"]) == 5
    for entry in catalog["entries"]:
        assert entry["license"] == "CC BY 4.0"
        assert entry["entry_id"]
        assert entry["upload_id"]
        assert entry["raw_dir"]


def test_catalysis_example_synthetic_mode_runs_cleanly(tmp_path: Path) -> None:
    workdir = tmp_path / "cat-demo"
    completed = subprocess.run(
        [sys.executable, str(EXAMPLE_DIR / "run.py"), "--mode", "synthetic", "--workdir", str(workdir), "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    summary = json.loads(completed.stdout)
    assert summary["case_id"] == "catalysis_audit"
    assert summary["mode"] == "synthetic"
    assert summary["success"] is True
    assert summary["assertions"] == []
    assert summary["inbox_hashes_unchanged"] is True
    assert summary["calculations"]["dirty-overflow-outcar"]["force_summary"] is None
    assert summary["calculations"]["dirty-overflow-outcar"]["stress_kbar"] is None
    assert summary["calculations"]["dirty-overflow-outcar"]["energy_evidence_toten_oszicar_state"] == "invalid_final_record"
    assert summary["calculations"]["legacy-saa-spin"]["reported_versions"] == ["5.4.4.18"]
    assert summary["calculations"]["legacy-saa-spin"]["version_status"] == "unsupported"
    assert summary["calculations"]["oxide-ldau-xml-only"]["vasprun_final_energy_eV"] == -11.2
    assert summary["comparisons"]["mxene-650-clean_vs_legacy-saa-spin"]["comparability"] == "not_comparable"
    assert summary["comparisons"]["mxene-650-clean_vs_legacy-saa-spin"]["version_mismatch"] is True
