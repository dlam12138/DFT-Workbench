"""OUTCAR reader for completion evidence, energies, forces, stress, and moments."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_FLOAT = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[Ee][-+]?\d+)?"
_ENERGY_RE = re.compile(r"free\s+energy\s+TOTEN\s*=\s*(" + _FLOAT + r")\s*eV", re.IGNORECASE)
_WITHOUT_ENTROPY_RE = re.compile(
    r"energy\s+without entropy\s*=\s*(" + _FLOAT + r").*?energy\(sigma->0\)\s*=\s*(" + _FLOAT + r")",
    re.IGNORECASE | re.DOTALL,
)
_ENERGY_RECORD_PATTERNS = {
    "free_energy_TOTEN_eV": re.compile(r"free\s+energy\s+TOTEN\s*=\s*(\S*)", re.IGNORECASE),
    "energy_without_entropy_eV": re.compile(r"energy\s+without entropy\s*=\s*(\S*)", re.IGNORECASE),
    "energy_sigma_to_zero_eV": re.compile(r"energy\s*\(sigma->0\)\s*=\s*(\S*)", re.IGNORECASE),
}
_ITERATION_SECTION_RE = re.compile(
    r"^[ \t-]*Iteration[ \t]+\d+[ \t]*\([ \t]*\d+[ \t]*\)[ \t-]*$", re.IGNORECASE
)
_ITERATION_STEP_RE = re.compile(
    r"^[ \t-]*Iteration[ \t]+(\d+)[ \t]*\([ \t]*\d+[ \t]*\)[ \t-]*$", re.IGNORECASE
)
_FREE_ENERGY_SECTION_RE = re.compile(
    r"^[ \t]*FREE[ \t]+ENERGIE[ \t]+OF[ \t]+THE[ \t]+ION-ELECTRON[ \t]+SYSTEM\b", re.IGNORECASE
)
_STRESS_RE = re.compile(r"in\s+kB\s+((?:" + _FLOAT + r"\s+){5}" + _FLOAT + r")")
_VERSION_HEADER_RE = re.compile(r"^[ \t]*vasp\.", re.IGNORECASE)
_VERSION_MARKER_TEXT_RE = re.compile(r"vasp\.", re.IGNORECASE)
_VERSION_TOKEN_RE = re.compile(r"[0-9]+(?:\.[0-9]+)+", re.ASCII)
_VERSION_TOKEN_DELIMITERS = frozenset(" \t\r\n\v\f,;()[]{}<>")
_MAX_VERSION_TOKEN_CHARS = 64
_POTCAR_MARKER_RE = re.compile(r"^[ \t]*POTCAR[ \t]*:(.*)$", re.IGNORECASE)
_POTCAR_TITEL_LINE_RE = re.compile(r"^[ \t]*TITEL\b", re.IGNORECASE)
_POTCAR_TITEL_RE = re.compile(r"^[ \t]*TITEL[ \t]*=[ \t]*(.{1,256}?)[ \t]*$", re.IGNORECASE)
_POTCAR_VRHFIN_LINE_RE = re.compile(r"^[ \t]*VRHFIN\b", re.IGNORECASE)
_POTCAR_VRHFIN_RE = re.compile(r"^[ \t]*VRHFIN[ \t]*=[ \t]*([A-Z][a-z]?)[ \t]*:", re.ASCII)
_POTCAR_ENMAX_LINE_RE = re.compile(r"^[ \t]*ENMAX\b", re.IGNORECASE)
_POTCAR_ENMAX_RE = re.compile(r"^[ \t]*ENMAX[ \t]*=[ \t]*(" + _FLOAT + r")(?=$|[ \t,;])", re.IGNORECASE)
_MAX_OUTCAR_POTCAR_BLOCKS = 32
_MAX_OUTCAR_POTCAR_PREFIXES = 64
_NIONS_RE = re.compile(r"NIONS\s*=\s*(\d+)")
_ELAPSED_RE = re.compile(r"Elapsed time \(sec\):\s*(" + _FLOAT + r")")
_NUMBER_ELECTRON_RE = re.compile(
    r"number of electron\s+(" + _FLOAT + r")\s+magnetization\s+(" + _FLOAT + r")(?=\s|$)", re.IGNORECASE
)
_TOTAL_MAG_RE = re.compile(r"total magnetization\s*=\s*(" + _FLOAT + r")", re.IGNORECASE)
_WARNING_PATTERNS = (
    (re.compile(r"\b(?:BRMIX|EDDDAV|ZHEGV)\b|sub-space-matrix", re.IGNORECASE),
     "OUTCAR reports an electronic minimization diagnostic (BRMIX, EDDDAV, ZHEGV or sub-space-matrix)."),
    (re.compile(r"\bZBRENT\b", re.IGNORECASE), "OUTCAR reports a ZBRENT ionic minimization diagnostic."),
    (re.compile(r"\bWARNING\b", re.IGNORECASE), "OUTCAR reports a warning."),
    (re.compile(r"\bERROR\b", re.IGNORECASE), "OUTCAR reports an error."),
)
_EDIFF_RE = re.compile(r"^[ \t-]*(?:aborting\s+loop\s+because\s+)?EDIFF\s+is\s+reached\b", re.IGNORECASE)
_NELM_RE = re.compile(r"^[ \t-]*aborting\s+loop\s+because\s+NELM\s+was\s+reached\b", re.IGNORECASE)
_FORCE_STRESS_INVALID = "stress and forces are not correct"


def is_safe_version_token(value: Any) -> bool:
    """Check a complete, bounded numeric version token without prefix matching."""
    return (
        type(value) is str
        and 0 < len(value) <= _MAX_VERSION_TOKEN_CHARS
        and _VERSION_TOKEN_RE.fullmatch(value) is not None
    )


def _version_headers(raw: bytes) -> Iterator[tuple[int, str | None]]:
    """Yield physical run-header offsets and safe tokens, including malformed headers."""
    offset = 0
    for raw_line in raw.splitlines(keepends=True):
        start_offset = offset
        offset += len(raw_line)
        if _VERSION_HEADER_RE.match(raw_line.decode("utf-8", errors="ignore")) is None:
            continue
        version_line = raw_line.decode("utf-8", errors="surrogateescape")
        header = _VERSION_HEADER_RE.match(version_line)
        if header is None:
            # Ignored decoding can assemble a header across undecodable bytes.
            yield start_offset, None
            continue
        start = end = header.end()
        while (
            end < len(version_line)
            and version_line[end] not in _VERSION_TOKEN_DELIMITERS
            and end - start <= _MAX_VERSION_TOKEN_CHARS
        ):
            end += 1
        token = version_line[start:end]
        yield start_offset, token if is_safe_version_token(token) else None


def _summarize_versions(headers: list[tuple[int, str | None]]) -> tuple[list[str], int, int]:
    versions = sorted({token for _, token in headers if token is not None})
    return versions, len(headers), sum(token is None for _, token in headers)


def _version_markers(raw: bytes) -> tuple[list[str], int, int]:
    return _summarize_versions(list(_version_headers(raw)))


@dataclass
class OutcarConvergence:
    """Terminal observations in one physical OUTCAR run segment."""

    electronic: bool | None = None
    ionic_accuracy: bool = False
    timing: bool = False
    iteration_seen: bool = False
    elapsed_sec: float | None = None

    def observe(self, line: str) -> None:
        if _ITERATION_SECTION_RE.match(line):
            if self.iteration_seen or self.timing:
                self.electronic = None
                self.ionic_accuracy = False
                self.timing = False
                self.elapsed_sec = None
            self.iteration_seen = True
        if _EDIFF_RE.match(line):
            self.electronic = True
        elif _NELM_RE.match(line):
            self.electronic = False
        normalized = line.lstrip(" -\t").lower()
        if normalized.startswith("reached required accuracy"):
            self.ionic_accuracy = True
        elif normalized.startswith("general timing and accounting"):
            self.timing = True
        elapsed = _ELAPSED_RE.search(line)
        if elapsed is not None:
            self.elapsed_sec = float(elapsed.group(1))

    @property
    def unfinished_iteration(self) -> bool:
        return self.iteration_seen and self.electronic is None and not self.timing


def _last_float(pattern: re.Pattern[str], text: str, group: int = 1) -> float | None:
    matches = list(pattern.finditer(text))
    if not matches:
        return None
    try:
        return float(matches[-1].group(group))
    except (TypeError, ValueError):
        return None


def _iter_lines_with_offsets(text: str) -> Iterator[tuple[int, str]]:
    offset = 0
    while offset < len(text):
        newline = text.find("\n", offset)
        end = len(text) if newline < 0 else newline + 1
        yield offset, text[offset:end]
        offset = end


def _energy_sections(text: str) -> list[int]:
    """Index explicit sections and later energy-label groups in print order."""
    section_offsets: list[int] = []
    energy_patterns = tuple(_ENERGY_RECORD_PATTERNS.values())
    previous_rank: int | None = None
    for line_offset, line in _iter_lines_with_offsets(text):
        if _FREE_ENERGY_SECTION_RE.match(line) or _ITERATION_SECTION_RE.match(line):
            section_offsets.append(line_offset)
            previous_rank = None
        events = sorted(
            (line_offset + match.start(), rank)
            for rank, pattern in enumerate(energy_patterns)
            for match in pattern.finditer(line)
        )
        for event_offset, rank in events:
            if not section_offsets or (previous_rank is not None and rank <= previous_rank):
                section_offsets.append(event_offset)
            previous_rank = rank
    return section_offsets


def _energy_summary_sections(text: str) -> tuple[list[tuple[int, int | None]], int, bool]:
    """Map explicit ionic energy summaries to physical-step ordinals."""
    boundaries: list[tuple[int, int | None]] = []
    reported_steps: list[int | None] = []
    current_iteration: int | None = None
    iteration_marker_seen = False
    for line_offset, line in _iter_lines_with_offsets(text):
        iteration = _ITERATION_STEP_RE.match(line)
        if iteration:
            iteration_marker_seen = True
            try:
                current_iteration = int(iteration.group(1))
            except ValueError:
                current_iteration = None
            boundaries.append((line_offset, None))
        if _FREE_ENERGY_SECTION_RE.match(line):
            step_index = len(reported_steps) + 1
            reported_steps.append(current_iteration)
            boundaries.append((line_offset, step_index))

    summary_count = len(reported_steps)
    expected_steps = list(range(1, summary_count + 1))
    if iteration_marker_seen:
        sequence_complete = summary_count > 0 and reported_steps == expected_steps
    else:
        sequence_complete = summary_count > 0
    return boundaries, summary_count, sequence_complete


def _energy_records(
    pattern: re.Pattern[str],
    text: str,
    selected_offsets: set[int],
    section_offsets: list[int],
    summary_boundaries: list[tuple[int, int | None]],
    summary_count: int,
    summary_steps_complete: bool,
) -> list[dict[str, Any]]:
    """Retain each labeled event and trace the legacy numeric selector without echoing tokens."""
    records: list[dict[str, Any]] = []
    section_cursor = 0
    summary_cursor = 0
    summary_step: int | None = None
    for offset, line in _iter_lines_with_offsets(text):
        for match in pattern.finditer(line):
            match_offset = offset + match.start(1)
            while section_cursor < len(section_offsets) and section_offsets[section_cursor] <= match_offset:
                section_cursor += 1
            while summary_cursor < len(summary_boundaries) and summary_boundaries[summary_cursor][0] <= match_offset:
                summary_step = summary_boundaries[summary_cursor][1]
                summary_cursor += 1
            token = match.group(1)
            try:
                value = float(token)
            except (TypeError, ValueError, OverflowError):
                value = None
            if value is not None and not math.isfinite(value):
                value = None
            records.append(
                {
                    "record_ordinal": len(records) + 1,
                    "value_eV": value,
                    "legacy_selected": match_offset in selected_offsets,
                    "output_section_index": section_cursor or None,
                    "ionic_step": summary_step if summary_steps_complete else None,
                }
            )
    count = len(records)
    summary_records = [record for record in records if type(record.get("ionic_step")) is int]
    expected_steps = list(range(1, summary_count + 1))
    sequence_complete = (
        summary_steps_complete
        and summary_count > 0
        and [record["ionic_step"] for record in summary_records] == expected_steps
        and all(record.get("value_eV") is not None for record in summary_records)
    )
    for record in records:
        record["record_count"] = count
        record["ionic_step_count"] = summary_count or None
        record["ionic_step_sequence_complete"] = sequence_complete
    return records


def _outcar_potcar_metadata(text: str) -> dict[str, Any]:
    """Extract only complete, bounded POTCAR-header metadata blocks from OUTCAR."""
    blocks: list[dict[str, Any]] = []
    prefixes: list[str] = []
    current: dict[str, Any] | None = None
    overflow = False

    def finish_block() -> None:
        nonlocal current, overflow
        if current is not None and any(current[key] is not None for key in ("titel", "vrhfin", "enmax")):
            if len(blocks) >= _MAX_OUTCAR_POTCAR_BLOCKS:
                overflow = True
            else:
                blocks.append(current)
        current = None

    def new_block() -> dict[str, Any]:
        return {"titel": None, "vrhfin": None, "enmax": None, "valid": True}

    for line in text.splitlines():
        marker = _POTCAR_MARKER_RE.match(line)
        if marker:
            finish_block()
            prefix = " ".join(marker.group(1).split())
            if (
                len(prefixes) >= _MAX_OUTCAR_POTCAR_PREFIXES
                or not prefix
                or len(prefix) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in prefix)
            ):
                overflow = True
            elif not overflow:
                prefixes.append(prefix)
            continue

        if _POTCAR_VRHFIN_LINE_RE.match(line):
            if current is not None and current["vrhfin"] is not None:
                finish_block()
            if current is None:
                if len(blocks) >= _MAX_OUTCAR_POTCAR_BLOCKS:
                    overflow = True
                    continue
                current = new_block()
            vrhfin = _POTCAR_VRHFIN_RE.match(line)
            if current["vrhfin"] is not None or vrhfin is None:
                current["valid"] = False
            else:
                current["vrhfin"] = vrhfin.group(1)
            continue

        if _POTCAR_TITEL_LINE_RE.match(line):
            titel = _POTCAR_TITEL_RE.match(line)
            if current is None:
                current = new_block()
            if current is not None:
                if current["titel"] is not None or titel is None:
                    current["valid"] = False
                else:
                    value = " ".join(titel.group(1).split())
                    current["titel"] = value if value and all(ord(char) >= 32 for char in value) else None
                    current["valid"] = current["valid"] and current["titel"] is not None
            continue

        if _POTCAR_ENMAX_LINE_RE.match(line):
            enmax = _POTCAR_ENMAX_RE.match(line)
            if current is None:
                current = new_block()
            if current is not None:
                if current["enmax"] is not None or enmax is None:
                    current["valid"] = False
                    continue
                try:
                    value = float(enmax.group(1))
                except (ValueError, OverflowError):
                    value = None
                current["enmax"] = value if value is not None and math.isfinite(value) and value > 0 else None
                current["valid"] = current["valid"] and current["enmax"] is not None

    finish_block()

    titles = [block["titel"] for block in blocks]
    normalized_prefixes = [" ".join(prefix.split()) for prefix in prefixes]
    prefixes_match = not prefixes or normalized_prefixes in (titles, titles * 2) or titles == normalized_prefixes * 2
    if overflow or not blocks or not prefixes_match or any(
        not block["valid"] or block["titel"] is None or block["vrhfin"] is None or block["enmax"] is None
        for block in blocks
    ):
        return {"status": "unknown", "titel": [], "enmax": [], "vrhfin_elements": [], "max_enmax": None}
    return {
        "status": "ok",
        "titel": titles,
        "enmax": [block["enmax"] for block in blocks],
        "vrhfin_elements": [block["vrhfin"] for block in blocks],
        "max_enmax": max(block["enmax"] for block in blocks),
    }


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

    # Bind final observations to the last physical run, while retaining all
    # safe versions as evidence for the comparison policy.
    raw = raw.removeprefix(b"\xef\xbb\xbf")
    headers = list(_version_headers(raw))
    version_matches, version_marker_count, version_unrecognized_count = _summarize_versions(headers)
    latest = raw[headers[-1][0]:] if headers else raw
    text = latest.decode("utf-8", errors="ignore").replace("\r\n", "\n").replace("\r", "\n")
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

    version_value = version_matches[0] if len(version_matches) == 1 and version_unrecognized_count == 0 else None
    energy_sections = _energy_sections(text)
    summary_boundaries, summary_count, summary_steps_complete = _energy_summary_sections(text)
    energy_records = {
        "free_energy_TOTEN_eV": _energy_records(
            _ENERGY_RECORD_PATTERNS["free_energy_TOTEN_eV"],
            text,
            {free_matches[-1].start(1)} if free_matches else set(),
            energy_sections,
            summary_boundaries,
            summary_count,
            summary_steps_complete,
        ),
        "energy_without_entropy_eV": _energy_records(
            _ENERGY_RECORD_PATTERNS["energy_without_entropy_eV"],
            text,
            {without[-1].start(1)} if without else set(),
            energy_sections,
            summary_boundaries,
            summary_count,
            summary_steps_complete,
        ),
        "energy_sigma_to_zero_eV": _energy_records(
            _ENERGY_RECORD_PATTERNS["energy_sigma_to_zero_eV"],
            text,
            {without[-1].start(2)} if without else set(),
            energy_sections,
            summary_boundaries,
            summary_count,
            summary_steps_complete,
        ),
    }
    force_blocks = _force_blocks(text) if force_stress_valid else []
    final_forces = force_blocks[-1] if force_blocks else None

    convergence = OutcarConvergence()
    warning_messages: set[str] = set()
    for line in text.splitlines():
        convergence.observe(line)
        if _VERSION_MARKER_TEXT_RE.search(line) is None:
            warning_messages.update(message for pattern, message in _WARNING_PATTERNS if pattern.search(line))
    warnings = [message for _, message in _WARNING_PATTERNS if message in warning_messages]
    if not force_stress_valid:
        warnings.insert(
            0, "OUTCAR reports that stress and forces are not correct; force and stress values were withheld."
        )
    if version_marker_count > 1:
        warnings.append("OUTCAR contains multiple run headers. Final observations come from the latest run.")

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
        "energy_summary_block_count": summary_count,
        "final_energy_output_section_index": len(energy_sections) or None,
        "potcar_metadata": _outcar_potcar_metadata(text),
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
            "reached_required_accuracy": convergence.ionic_accuracy,
            "general_timing_block": convergence.timing,
            "elapsed_time_sec": convergence.elapsed_sec,
        },
        "unfinished_iteration": convergence.unfinished_iteration,
        "electronic_converged": convergence.electronic,
        "warnings": warnings,
    }
