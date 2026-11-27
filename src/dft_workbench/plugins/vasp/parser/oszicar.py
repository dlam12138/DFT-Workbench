"""OSZICAR reader for ionic and SCF energy sequences."""

from __future__ import annotations

import errno
import re
from pathlib import Path
from typing import Any

_IONIC_RE = re.compile(r"^\s*(\d+)\s+F=\s*([-+0-9.Ee]+)\s+E0=\s*([-+0-9.Ee]+)\s+d\s*E\s*=\s*([-+0-9.Ee]+)")
_SCF_RE = re.compile(r"^\s*(?:DAV|RMM|DIA|CG|DMP|EDD|SDA|BSE|CGA|LDIAG):\s*(\d+)\s+([-+0-9.Ee]+)")


def _is_access_denied(error: OSError) -> bool:
    return (
        isinstance(error, PermissionError)
        or error.errno in {errno.EACCES, errno.EPERM}
        or getattr(error, "winerror", None) == 5
    )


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
            "scf_series": [],
            "warnings": ["OSZICAR could not be read."],
        }
    except OSError as exc:
        return {
            "status": "unreadable",
            "failure_kind": "access_denied" if _is_access_denied(exc) else "other",
            "ionic_steps": [],
            "scf_series": [],
            "warnings": ["OSZICAR could not be read."],
        }

    ionic_steps: list[dict[str, Any]] = []
    scf_series: list[dict[str, Any]] = []
    current_scf: list[float] = []
    current_ionic = 1
    for line in text.splitlines():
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
            ionic_steps.append(
                {
                    "ionic_step": int(ionic_match.group(1)),
                    "free_energy_TOTEN_eV": float(ionic_match.group(2)),
                    "energy_sigma_to_zero_eV": float(ionic_match.group(3)),
                    "delta_e_eV": float(ionic_match.group(4)),
                    "scf_energies_eV": current_scf,
                }
            )
            current_ionic = int(ionic_match.group(1)) + 1
            current_scf = []

    warnings: list[str] = []
    if not ionic_steps:
        warnings.append("OSZICAR contained no recognized ionic-step records.")
    if not scf_series:
        warnings.append("OSZICAR contained no recognized SCF energy records.")
    return {
        "status": "ok" if ionic_steps else "partial",
        "ionic_steps": ionic_steps,
        "scf_series": scf_series,
        "warnings": warnings,
    }
