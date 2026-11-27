"""OUTCAR reader for completion evidence, energies, forces, stress, and moments."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

_FLOAT = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[Ee][-+]?\d+)?"
_ENERGY_RE = re.compile(r"free\s+energy\s+TOTEN\s*=\s*(" + _FLOAT + r")\s*eV", re.IGNORECASE)
_WITHOUT_ENTROPY_RE = re.compile(
    r"energy\s+without entropy\s*=\s*(" + _FLOAT + r").*?energy\(sigma->0\)\s*=\s*(" + _FLOAT + r")",
    re.IGNORECASE | re.DOTALL,
)
_STRESS_RE = re.compile(r"in\s+kB\s+((?:" + _FLOAT + r"\s+){5}" + _FLOAT + r")")
_VERSION_HEADER_RE = re.compile(r"^[ \t]*vasp\.", re.IGNORECASE)
_VERSION_MARKER_TEXT_RE = re.compile(r"vasp\.", re.IGNORECASE)
_VERSION_TOKEN_RE = re.compile(r"[0-9]+(?:\.[0-9]+)+", re.ASCII)
_VERSION_TOKEN_DELIMITERS = frozenset(" \t\r\n\v\f,;()[]{}<>")
_MAX_VERSION_TOKEN_CHARS = 64
_NIONS_RE = re.compile(r"NIONS\s*=\s*(\d+)")
_ELAPSED_RE = re.compile(r"Elapsed time \(sec\):\s*(" + _FLOAT + r")")
_NUMBER_ELECTRON_RE = re.compile(
    r"number of electron\s+(" + _FLOAT + r")\s+magnetization\s+(" + _FLOAT + r")", re.IGNORECASE
)
_TOTAL_MAG_RE = re.compile(r"total magnetization\s*=\s*(" + _FLOAT + r")", re.IGNORECASE)
_WARNING_RE = re.compile(r"WARNING|ERROR|ZBRENT|BRMIX|EDDDAV|ZHEGV|sub-space-matrix", re.IGNORECASE)
_FORCE_STRESS_INVALID = "stress and forces are not correct"


def is_safe_version_token(value: Any) -> bool:
    """Check a complete, bounded numeric version token without prefix matching."""
    return (
        type(value) is str
        and 0 < len(value) <= _MAX_VERSION_TOKEN_CHARS
        and _VERSION_TOKEN_RE.fullmatch(value) is not None
    )


def _version_markers(raw: bytes) -> tuple[list[str], int, int]:
    """Read only OUTCAR run headers, never body references to `vasp.`.

    A run header begins a physical line with optional ASCII space/tab before
    the marker. The ignored-decoding view detects the header shape, while the
    surrogate-escaped view keeps malformed bytes inside it fail-closed.
    """
    versions: set[str] = set()
    marker_count = 0
    unrecognized = 0
    for raw_line in raw.splitlines():
        if _VERSION_HEADER_RE.match(raw_line.decode("utf-8", errors="ignore")) is None:
            continue
        marker_count += 1
        version_line = raw_line.decode("utf-8", errors="surrogateescape")
        header = _VERSION_HEADER_RE.match(version_line)
        if header is None:
            # errors="ignore" can assemble a header across undecodable octets.
            # Count that as fixed uncertainty; never trust the joined token.
            unrecognized += 1
            continue
        start = header.end()
        if start >= len(version_line) or not ("0" <= version_line[start] <= "9"):
            unrecognized += 1
            continue
        end = start
        while (
            end < len(version_line)
            and version_line[end] not in _VERSION_TOKEN_DELIMITERS
            and end - start <= _MAX_VERSION_TOKEN_CHARS
        ):
            end += 1
        token = version_line[start:end]
        if not is_safe_version_token(token):
            unrecognized += 1
            continue
        versions.add(token)
    return sorted(versions), marker_count, unrecognized


def _last_float(pattern: re.Pattern[str], text: str, group: int = 1) -> float | None:
    matches = list(pattern.finditer(text))
    if not matches:
        return None
    try:
        return float(matches[-1].group(group))
    except (TypeError, ValueError):
        return None


def _force_blocks(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    blocks: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if "POSITION" in line and "TOTAL-FORCE" in line:
            index += 1
            while index < len(lines) and not lines[index].lstrip().startswith("---"):
                index += 1
            forces: list[list[float]] = []
            while index < len(lines):
                current = lines[index].strip()
                if current.startswith("---"):
                    if forces:
                        break
                    index += 1
                    continue
                numbers = re.findall(_FLOAT, current)
                if len(numbers) >= 6:
                    try:
                        forces.append([float(value) for value in numbers[3:6]])
                    except ValueError:
                        pass
                index += 1
            if forces:
                norms = [math.sqrt(sum(component * component for component in force)) for force in forces]
                blocks.append(
                    {
                        "block": len(blocks) + 1,
                        "atom_count": len(forces),
                        "max_force_eV_per_A": max(norms),
                        "rms_force_eV_per_A": math.sqrt(sum(value * value for value in norms) / len(norms)),
                        "forces_eV_per_A": forces,
                    }
                )
        index += 1
    return blocks


def parse_outcar(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError:
        return {
            "status": "unreadable",
            "warnings": ["OUTCAR could not be read."],
            "force_blocks": [],
        }

    # Keep the legacy ignored-decoding view for non-version parsing. Version
    # detection uses the raw bytes so undecodable octets stay fail-closed.
    text = raw.decode("utf-8", errors="ignore").replace("\r\n", "\n").replace("\r", "\n")
    free_matches = list(_ENERGY_RE.finditer(text))
    without = list(_WITHOUT_ENTROPY_RE.finditer(text))
    energy_without = float(without[-1].group(1)) if without else None
    energy_sigma = float(without[-1].group(2)) if without else None
    force_stress_valid = _FORCE_STRESS_INVALID not in text.lower()
    stress_match = list(_STRESS_RE.finditer(text))
    stress_kbar = None
    if stress_match and force_stress_valid:
        try:
            stress_kbar = [float(value) for value in stress_match[-1].group(1).split()]
        except ValueError:
            stress_kbar = None

    version_matches, version_marker_count, version_unrecognized_count = _version_markers(raw)
    version_value = version_matches[0] if len(version_matches) == 1 and version_unrecognized_count == 0 else None
    energy_records = {
        "free_energy_TOTEN_eV": [
            {"ionic_step": index, "record_count": len(free_matches), "value_eV": float(match.group(1))}
            for index, match in enumerate(free_matches, start=1)
        ],
        "energy_without_entropy_eV": [
            {"ionic_step": index, "record_count": len(without), "value_eV": float(match.group(1))}
            for index, match in enumerate(without, start=1)
        ],
        "energy_sigma_to_zero_eV": [
            {"ionic_step": index, "record_count": len(without), "value_eV": float(match.group(2))}
            for index, match in enumerate(without, start=1)
        ],
    }
    force_blocks = _force_blocks(text) if force_stress_valid else []
    final_forces = force_blocks[-1] if force_blocks else None

    electronic_hits = [match.start() for match in re.finditer(r"aborting loop because EDIFF is reached", text)]
    nelm_hits = [match.start() for match in re.finditer(r"aborting loop because NELM was reached", text)]
    electronic_converged = None
    if electronic_hits or nelm_hits:
        electronic_converged = bool(electronic_hits) and (not nelm_hits or max(electronic_hits) > max(nelm_hits))

    warnings: list[str] = []
    if not force_stress_valid:
        warnings.append(
            "OUTCAR reports that stress and forces are not correct; force and stress values were withheld."
        )
    for line in text.splitlines():
        # Do not re-emit arbitrary or malformed version-marker text through warnings.
        if _VERSION_MARKER_TEXT_RE.search(line):
            continue
        if _WARNING_RE.search(line):
            cleaned = line.strip()
            if cleaned and cleaned not in warnings:
                warnings.append(cleaned)
            if len(warnings) >= 20:
                break

    total_mag = _last_float(_TOTAL_MAG_RE, text)
    number_electron = None
    if _NUMBER_ELECTRON_RE.search(text):
        match = list(_NUMBER_ELECTRON_RE.finditer(text))[-1]
        number_electron = float(match.group(1))
        total_mag = float(match.group(2)) if total_mag is None else total_mag

    return {
        "status": "ok" if any(value is not None for value in (energy_without, energy_sigma)) else "partial",
        "vasp_version": version_value,
        "vasp_versions": version_matches,
        "vasp_version_marker_count": version_marker_count,
        "vasp_version_unrecognized_count": version_unrecognized_count,
        "nions": int(_NIONS_RE.search(text).group(1)) if _NIONS_RE.search(text) else None,
        "free_energy_TOTEN_eV": _last_float(_ENERGY_RE, text),
        "energy_without_entropy_eV": energy_without,
        "energy_sigma_to_zero_eV": energy_sigma,
        "energy_records": energy_records,
        "stress_kbar": stress_kbar,
        "stress_GPa": [value / 10.0 for value in stress_kbar] if stress_kbar else None,
        "force_blocks": force_blocks,
        "force_stress_valid": force_stress_valid,
        "force_summary": {
            "max_force_eV_per_A": final_forces["max_force_eV_per_A"],
            "rms_force_eV_per_A": final_forces["rms_force_eV_per_A"],
            "atom_count": final_forces["atom_count"],
        }
        if final_forces
        else None,
        "magnetization": {
            "number_of_electron": number_electron,
            "total_magnetization_muB": total_mag,
        }
        if number_electron is not None or total_mag is not None
        else None,
        "completion": {
            "reached_required_accuracy": "reached required accuracy" in text,
            "general_timing_block": "General timing and accounting" in text,
            "elapsed_time_sec": _last_float(_ELAPSED_RE, text),
        },
        "electronic_converged": electronic_converged,
        "warnings": warnings,
    }
