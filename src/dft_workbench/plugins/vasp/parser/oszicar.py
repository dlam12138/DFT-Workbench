"""OSZICAR reader for ionic and SCF energy sequences."""

from __future__ import annotations

import errno
import math
import re
from pathlib import Path
from typing import Any

_IONIC_RE = re.compile(r"^\s*(\d+)\s+F=\s*([-+0-9.Ee]+)\s+E0=\s*([-+0-9.Ee]+)\s+d\s*E\s*=\s*([-+0-9.Ee]+)")
_SCF_RE = re.compile(r"^\s*(?:DAV|RMM|DIA|CG|DMP|EDD|SDA|BSE|CGA|LDIAG):\s*(\d+)\s+([-+0-9.Ee]+)")
_IONIC_ENERGY_MARKER_RE = re.compile(r"^\s*(\d+)\s+F\s*=\s*(\S*)")
_E0_MARKER_RE = re.compile(r"\bE0\s*=\s*(\S*)")


def _is_access_denied(error: OSError) -> bool:
    return (
        isinstance(error, PermissionError)
        or error.errno in {errno.EACCES, errno.EPERM}
        or getattr(error, "winerror", None) == 5
    )


def _finite_token(token: str | None) -> float | None:
    try:
        value = float(token) if token is not None else None
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value is not None and math.isfinite(value) else None


def parse_oszicar(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError:
        # Keep the existing unreadable status used by inspect; series extraction
        # uses this internal reason to preserve disappearance/fallback behavior.
        return {
            "status": "unreadable",
            "failure_kind": "missing",
            "ionic_steps": [],
            "energy_records": {},
            "scf_series": [],
            "warnings": ["OSZICAR could not be read."],
        }
    except OSError as exc:
        return {
            "status": "unreadable",
            "failure_kind": "access_denied" if _is_access_denied(exc) else "other",
            "ionic_steps": [],
            "energy_records": {},
            "scf_series": [],
            "warnings": ["OSZICAR could not be read."],
        }

    ionic_steps: list[dict[str, Any]] = []
    energy_records: dict[str, list[dict[str, Any]]] = {
        "free_energy_TOTEN_eV": [],
        "energy_sigma_to_zero_eV": [],
    }
    scf_series: list[dict[str, Any]] = []
    current_scf: list[float] = []
    current_ionic = 1
    for line in text.splitlines():
        # Keep F/E0 markers even if the compatibility ionic-row parser skips this line.
        energy_marker = _IONIC_ENERGY_MARKER_RE.match(line)
        if energy_marker:
            ionic_step = int(energy_marker.group(1))
            sigma_marker = _E0_MARKER_RE.search(line)
            energy_records["free_energy_TOTEN_eV"].append(
                {"ionic_step": ionic_step, "value_eV": _finite_token(energy_marker.group(2)), "legacy_selected": False}
            )
            energy_records["energy_sigma_to_zero_eV"].append(
                {
                    "ionic_step": ionic_step,
                    "value_eV": _finite_token(sigma_marker.group(1) if sigma_marker else None),
                    "legacy_selected": False,
                }
            )
        scf_match = _SCF_RE.match(line)
        if scf_match:
            energy = float(scf_match.group(2))
            current_scf.append(energy)
            scf_series.append(
                {
                    "ionic_step": current_ionic,
                    "scf_step": int(scf_match.group(1)),
                    "energy_eV": energy,
                }
            )
            continue
        ionic_match = _IONIC_RE.match(line)
        if ionic_match:
            step_index = int(ionic_match.group(1))
            for records in energy_records.values():
                if records and records[-1]["ionic_step"] == step_index:
                    records[-1]["legacy_selected"] = True
            ionic_steps.append(
                {
                    "ionic_step": step_index,
                    "free_energy_TOTEN_eV": float(ionic_match.group(2)),
                    "energy_sigma_to_zero_eV": float(ionic_match.group(3)),
                    "delta_e_eV": float(ionic_match.group(4)),
                    "scf_energies_eV": current_scf,
                }
            )
            current_ionic = int(ionic_match.group(1)) + 1
            current_scf = []

    for records in energy_records.values():
        selected_record = next((record for record in reversed(records) if record["legacy_selected"]), None)
        count = len(records)
        for record in records:
            record["record_count"] = count
            record["legacy_selected"] = record is selected_record

    warnings: list[str] = []
    if not ionic_steps:
        warnings.append("OSZICAR contained no recognized ionic-step records.")
    if not scf_series:
        warnings.append("OSZICAR contained no recognized SCF energy records.")
    return {
        "status": "ok" if ionic_steps else "partial",
        "ionic_steps": ionic_steps,
        "energy_records": energy_records,
        "scf_series": scf_series,
        "warnings": warnings,
    }
