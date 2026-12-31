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
_SCIENTIFIC_NUMBER_RE = re.compile(r"^[+-]?(?:(\d*)\.(\d+)|(\d+))[eE]([+-]?\d+)$")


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


def _oszicar_printed_resolution(token: str | None) -> float | None:
    """Return ULP resolution for valid finite E16.8-like scientific tokens (>= 8 sig figs)."""
    if token is None or _finite_token(token) is None:
        return None
    match = _SCIENTIFIC_NUMBER_RE.fullmatch(token.strip())
    if match is None:
        return None
    int_part = match.group(1) or match.group(3) or ""
    frac_part = match.group(2) or ""
    exponent = int(match.group(4))
    if abs(exponent) > 300:
        return None
    sig_digits = (int_part + frac_part).lstrip("0")
    if len(sig_digits) < 8:
        return None
    res = 10.0 ** (exponent - len(frac_part))
    return res if math.isfinite(res) and res > 0 else None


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
    nonfinite_energy_seen = False
    for line in text.splitlines():
        # Keep F/E0 markers even if the compatibility ionic-row parser skips this line.
        energy_marker = _IONIC_ENERGY_MARKER_RE.match(line)
        if energy_marker:
            ionic_step = int(energy_marker.group(1))
            sigma_marker = _E0_MARKER_RE.search(line)
            energy_marker_token = energy_marker.group(2)
            sigma_marker_token = sigma_marker.group(1) if sigma_marker else None
            free_marker_val = _finite_token(energy_marker_token)
            sigma_marker_val = _finite_token(sigma_marker_token)
            free_res = _oszicar_printed_resolution(energy_marker_token) if free_marker_val is not None else None
            sigma_res = _oszicar_printed_resolution(sigma_marker_token) if sigma_marker_val is not None else None
            if free_marker_val is None or (sigma_marker is not None and sigma_marker_val is None):
                nonfinite_energy_seen = True
            energy_records["free_energy_TOTEN_eV"].append(
                {
                    "ionic_step": ionic_step,
                    "value_eV": free_marker_val,
                    "printed_resolution_eV": free_res,
                    "legacy_selected": False,
                }
            )
            energy_records["energy_sigma_to_zero_eV"].append(
                {
                    "ionic_step": ionic_step,
                    "value_eV": sigma_marker_val,
                    "printed_resolution_eV": sigma_res,
                    "legacy_selected": False,
                }
            )
        scf_match = _SCF_RE.match(line)
        if scf_match:
            energy = _finite_token(scf_match.group(2))
            if energy is None:
                nonfinite_energy_seen = True
                continue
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
            free_val = _finite_token(ionic_match.group(2))
            sigma_val = _finite_token(ionic_match.group(3))
            delta_val = _finite_token(ionic_match.group(4))
            if free_val is None or sigma_val is None or delta_val is None:
                nonfinite_energy_seen = True
                current_ionic = step_index + 1
                current_scf = []
                continue
            for records in energy_records.values():
                if records and records[-1]["ionic_step"] == step_index:
                    records[-1]["legacy_selected"] = True
            ionic_steps.append(
                {
                    "ionic_step": step_index,
                    "free_energy_TOTEN_eV": free_val,
                    "energy_sigma_to_zero_eV": sigma_val,
                    "delta_e_eV": delta_val,
                    "scf_energies_eV": current_scf,
                }
            )
            current_ionic = step_index + 1
            current_scf = []

    for records in energy_records.values():
        selected_record = next((record for record in reversed(records) if record["legacy_selected"]), None)
        count = len(records)
        for record in records:
            record["record_count"] = count
            record["legacy_selected"] = record is selected_record

    warnings: list[str] = []
    if nonfinite_energy_seen:
        warnings.append("OSZICAR contains a non-finite or overflowed energy record; affected rows were skipped.")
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
