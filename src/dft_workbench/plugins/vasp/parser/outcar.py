"""OUTCAR reader for completion evidence, energies, forces, stress, and moments."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_FLOAT = r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[Ee][-+]?\d+)?"
_ENERGY_RE = re.compile(r"free\s+energy\s+TOTEN\s*=\s*(" + _FLOAT + r")\s*eV", re.IGNORECASE)
_WITHOUT_ENTROPY_RE = re.compile(
    r"energy\s+without entropy\s*=\s*(" + _FLOAT + r").*?energy\(sigma->0\)\s*=\s*(" + _FLOAT + r")",
    re.IGNORECASE | re.DOTALL,
)
_WITHOUT_ENTROPY_ONLY_RE = re.compile(r"energy\s+without entropy\s*=\s*(" + _FLOAT + r")", re.IGNORECASE)
_SIGMA_ZERO_ONLY_RE = re.compile(r"energy\(sigma->0\)\s*=\s*(" + _FLOAT + r")", re.IGNORECASE)
_ENERGY_RECORD_PATTERNS = {
    "free_energy_TOTEN_eV": re.compile(r"free\s+energy\s+TOTEN\s*=\s*(\S*)", re.IGNORECASE),
    "energy_without_entropy_eV": re.compile(r"energy\s+without entropy\s*=\s*(\S*)", re.IGNORECASE),
    "energy_sigma_to_zero_eV": re.compile(r"energy\s*\(sigma->0\)\s*=\s*(\S*)", re.IGNORECASE),
}
_ENERGY_PATTERN_ITEMS = tuple(_ENERGY_RECORD_PATTERNS.items())
_ITERATION_SECTION_RE = re.compile(
    r"^[ \t-]*Iteration[ \t]+\d+[ \t]*\([ \t]*\d+[ \t]*\)[ \t-]*$", re.IGNORECASE
)
_ITERATION_STEP_RE = re.compile(
    r"^[ \t-]*Iteration[ \t]+(\d+)[ \t]*\([ \t]*\d+[ \t]*\)[ \t-]*$", re.IGNORECASE
)
_FREE_ENERGY_SECTION_RE = re.compile(
    r"^[ \t]*FREE[ \t]+ENERGIE[ \t]+OF[ \t]+THE[ \t]+ION-ELECTRON[ \t]+SYSTEM\b", re.IGNORECASE
)
_STRESS_LINE_RE = re.compile(r"^\s*in\s+kB\s+(.*)$")
_STRESS_RE = re.compile(r"in\s+kB\s+((?:" + _FLOAT + r"\s+){5}" + _FLOAT + r")")
_NONFINITE_TOKEN_RE = re.compile(r"(?i)(?<![A-Za-z0-9_])(?:nan|inf|infinity)(?![A-Za-z0-9_])")
_VERSION_HEADER_RE = re.compile(r"^[ \t]*vasp\.", re.IGNORECASE)
_VERSION_MARKER_TEXT_RE = re.compile(r"vasp\.", re.IGNORECASE)
_VERSION_TOKEN_RE = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+)+|5\.4\.4\.18Apr17(?:-[0-9]+-g[0-9a-f]{7,40})?)", re.ASCII
)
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
_MAGNETIZATION_RE = re.compile(
    r"^[ \t]*(?:total magnetization[ \t]*=|"
    r"number of electron[ \t]+(?P<electrons>\S+)[ \t]+magnetization(?=[ \t]|$))"
    r"(?P<components>.*)$",
    re.IGNORECASE | re.ASCII,
)
_SPINOR_MODE_RE = re.compile(
    r"^[ \t]*(?:LSORBIT|LNONCOLLINEAR)[ \t]*=[ \t]*(?:T|TRUE|\.TRUE\.)(?=[ \t;]|$)",
    re.IGNORECASE | re.ASCII,
)
_MAGNETIC_NUMBER_RE = re.compile(_FLOAT, re.ASCII)
_EATOM_CORRECTION_RE = re.compile(
    rf"[ \t]*kinetic energy error for atom[ \t]*=[ \t]*{_FLOAT}"
    r"[ \t]+\(will be added to EATOM!!\)[ \t]*",
    re.IGNORECASE | re.ASCII,
)
_WARNING_PATTERNS = (
    (re.compile(r"\b(?:BRMIX|EDDDAV|ZHEGV)\b|sub-space-matrix", re.IGNORECASE),
     "OUTCAR reports an electronic minimization diagnostic (BRMIX, EDDDAV, ZHEGV or sub-space-matrix)."),
    (re.compile(r"\bZBRENT\b", re.IGNORECASE), "OUTCAR reports a ZBRENT ionic minimization diagnostic."),
    (re.compile(r"\bWARNING\b", re.IGNORECASE), "OUTCAR reports a warning."),
    (re.compile(r"\bERROR\b", re.IGNORECASE), "OUTCAR reports an error."),
)
_WARNING_GATE_RE = re.compile(r"brmix|edddav|zhegv|sub-space-matrix|zbrent|warning|error")
_EDIFF_RE = re.compile(r"^[ \t-]*(?:aborting\s+loop\s+because\s+)?EDIFF\s+is\s+reached\b", re.IGNORECASE)
_NELM_RE = re.compile(r"^[ \t-]*aborting\s+loop\s+because\s+NELM\s+was\s+reached\b", re.IGNORECASE)
_FORCE_STRESS_INVALID = "stress and forces are not correct"
_IONIC_REPORT_RE = re.compile(
    r"^[ \t]*(?:NSW[ \t]*=[ \t]*([+-]?[0-9]{1,10})[ \t]+number of steps for IOM\b"
    r"|IBRION[ \t]*=[ \t]*([+-]?[0-9]{1,10})[ \t]+ionic relax:"
    r"|IVDW[ \t]*=[ \t]*([+-]?[0-9]{1,6})[ \t]+specifies the selected vdW correction\b)",
    re.IGNORECASE | re.ASCII,
)
_ZVAL_LINE_RE = re.compile(r"^[ \t]*ZVAL[ \t]*=[ \t]*(.*)$", re.IGNORECASE)
_IONS_PER_TYPE_RE = re.compile(r"^[ \t]*ions[ \t]+per[ \t]+type[ \t]*=[ \t]*(.*)$", re.IGNORECASE)
_NEUTRAL_INT_RE = re.compile(r"[0-9]+", re.ASCII)
_NEUTRAL_FLOAT_RE = re.compile(_FLOAT, re.ASCII)


def is_safe_version_token(value: Any) -> bool:
    """Check a complete, bounded numeric or recognized legacy version token."""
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
class OutcarIonicSettings:
    """Read the execution report, which can differ from the echoed INCAR."""

    parameters: dict[str, int] = field(default_factory=dict)
    conflicts: set[str] = field(default_factory=set)

    def observe(self, line: str) -> None:
        report = _IONIC_REPORT_RE.match(line)
        if report is None:
            return
        if report[1] is not None:
            name, value = "NSW", int(report[1])
        elif report[2] is not None:
            name, value = "IBRION", int(report[2])
        else:
            name, value = "IVDW", int(report[3])
        if name in self.parameters and self.parameters[name] != value:
            self.conflicts.add(name)
        self.parameters[name] = value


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
        if "elapsed time" in normalized:
            elapsed = _ELAPSED_RE.search(line)
            if elapsed is not None:
                self.elapsed_sec = float(elapsed.group(1))

    @property
    def unfinished_iteration(self) -> bool:
        return self.iteration_seen and self.electronic is None and not self.timing


def _magnetic_number(token: str) -> float | None:
    if len(token) > 64 or _MAGNETIC_NUMBER_RE.fullmatch(token) is None:
        return None
    value = float(token)
    return value if math.isfinite(value) else None


@dataclass
class OutcarMagnetization:
    """Track the cell moment reported in the latest run and iteration."""

    number_of_electron: float | None = None
    _explicit: list[float] = field(default_factory=list)
    _electron_moment: list[float] = field(default_factory=list)
    _spinor: bool = False

    def observe(self, line: str) -> None:
        if _VERSION_HEADER_RE.match(line):
            self._spinor = False
            self._clear_iteration()
        elif _ITERATION_SECTION_RE.match(line):
            self._clear_iteration()
        elif _SPINOR_MODE_RE.match(line):
            self._spinor = True
        elif match := _MAGNETIZATION_RE.match(line):
            tokens = match["components"].split(maxsplit=3)
            self._spinor |= len(tokens) == 3
            values = [_magnetic_number(token) for token in tokens] if len(tokens) in {1, 3} else []
            components = [] if None in values else [value for value in values if value is not None]
            if (electron_token := match["electrons"]) is None:
                self._explicit = components
            else:
                self.number_of_electron = _magnetic_number(electron_token)
                self._electron_moment = components if self.number_of_electron is not None else []

    def _clear_iteration(self) -> None:
        self.number_of_electron = None
        self._explicit = []
        self._electron_moment = []

    def result(self) -> dict[str, Any] | None:
        count = 3 if self._spinor else 1
        components = next((values for values in (self._explicit, self._electron_moment) if len(values) == count), [])
        if self.number_of_electron is None and not components:
            return None
        vector = components if len(components) == 3 else None
        return {
            "number_of_electron": self.number_of_electron,
            "total_magnetization_muB": components[0] if len(components) == 1 else None,
            "total_magnetization_vector_muB": vector,
            "magnetization_vector_basis": "vasp_spinor" if vector is not None else None,
        }


def _parse_neutral_vector(rows: list[str], *, integer: bool = False) -> list[int | float] | None:
    if len(rows) != 1:
        return None
    fields = rows[0].split()
    if not 1 <= len(fields) <= _MAX_OUTCAR_POTCAR_BLOCKS:
        return None
    pattern = _NEUTRAL_INT_RE if integer else _NEUTRAL_FLOAT_RE
    result: list[int | float] = []
    for token in fields:
        if len(token) > 24 or pattern.fullmatch(token) is None:
            return None
        value: int | float = int(token) if integer else float(token)
        if not math.isfinite(value) or value <= 0:
            return None
        result.append(value)
    return result


def parse_outcar_with_identity(
    path: Path, *, static_terms: bool = False
) -> tuple[dict[str, Any], int | None, str | None]:
    try:
        raw_bytes = path.read_bytes()
    except OSError:
        return (
            {
                "status": "unreadable",
                "warnings": ["OUTCAR could not be read."],
                "force_blocks": [],
            },
            None,
            None,
        )

    size_bytes = len(raw_bytes)
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    # Bind final observations to the last physical run, while retaining all
    # safe versions as evidence for the comparison policy.
    raw = raw_bytes.removeprefix(b"\xef\xbb\xbf")
    headers = list(_version_headers(raw))
    version_matches, version_marker_count, version_unrecognized_count = _summarize_versions(headers)
    version_value = version_matches[0] if len(version_matches) == 1 and version_unrecognized_count == 0 else None
    latest = raw[headers[-1][0]:] if headers else raw

    try:
        strict_text = latest.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        text = latest.decode("utf-8", errors="ignore")
        evidence_text = latest.decode("utf-8", errors="surrogateescape")
    else:
        text = strict_text
        evidence_text = strict_text

    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    text_lines = text.split("\n")
    if evidence_text is text:
        evidence_lines = latest.splitlines()
        same_decode = "\x0b" not in text and "\x0c" not in text
        if same_decode:
            raw_split_lines = text_lines[:-1] if text.endswith("\n") else text_lines
            evidence_lines_str: list[str] = raw_split_lines
        else:
            evidence_lines_str = [item.decode("utf-8", errors="strict") for item in evidence_lines]
    else:
        evidence_lines_str = [item.decode("utf-8", errors="surrogateescape") for item in latest.splitlines()]
        ignore_split_lines = [item.decode("utf-8", errors="ignore") for item in latest.splitlines()]
    if evidence_text is text and len(evidence_lines_str) == len(text_lines) - (1 if text.endswith("\n") else 0):
        obs_pairs: list[tuple[str, str]] | None = None
    else:
        if evidence_text is text:
            ignore_split_lines = evidence_lines_str
        obs_pairs = list(zip(ignore_split_lines, evidence_lines_str, strict=False))

    # Single streaming pass over text_lines for energies, sections, summary steps,
    # stress, force statistics, nions, POTCAR metadata, and convergence/warnings.
    nions: int | None = None
    free_energy_last: float | None = None
    free_energy_selected_offset: int | None = None
    without_selected: tuple[int, float, int, float] | None = None
    pending_without: tuple[int, float] | None = None
    force_stress_valid = True
    last_stress_text: str | None = None
    stress_overflow_seen = False

    section_count = 0
    previous_rank: int | None = None
    summary_reported_steps: list[int | None] = []
    current_iteration: int | None = None
    iteration_marker_seen = False
    summary_step: int | None = None

    raw_records: dict[str, list[tuple[int, float | None, int | None, int | None]]] = {
        key: [] for key in _ENERGY_RECORD_PATTERNS
    }

    force_blocks: list[dict[str, Any]] = []
    force_state = 0  # 0=idle, 1=awaiting dashes, 2=reading force rows
    force_atom_count = 0
    force_max_sq = 0.0
    force_sum_sq = 0.0
    force_block_corrupted = False
    last_force_block_corrupted = False
    corrupted_force_block_seen = False

    potcar_blocks: list[dict[str, Any]] = []
    potcar_prefixes: list[str] = []
    potcar_current: dict[str, Any] | None = None
    potcar_overflow = False

    def finish_potcar_block() -> None:
        nonlocal potcar_current, potcar_overflow
        if potcar_current is not None and any(
            potcar_current[key] is not None for key in ("titel", "vrhfin", "enmax")
        ):
            if len(potcar_blocks) >= _MAX_OUTCAR_POTCAR_BLOCKS:
                potcar_overflow = True
            else:
                potcar_blocks.append(potcar_current)
        potcar_current = None

    convergence = OutcarConvergence()
    ionic_settings = OutcarIonicSettings()
    magnetization = OutcarMagnetization()
    warning_messages: set[str] = set()
    zval_rows: list[str] = []
    ions_per_type_rows: list[str] = []

    def observe_evidence_pair(line: str, evidence_line: str) -> None:
        ionic_settings.observe(evidence_line)
        magnetization.observe(evidence_line)
        convergence.observe(line)
        if _VERSION_MARKER_TEXT_RE.search(line) or _EATOM_CORRECTION_RE.fullmatch(evidence_line):
            return
        if _WARNING_GATE_RE.search(line.lower()):
            warning_messages.update(message for pattern, message in _WARNING_PATTERNS if pattern.search(line))
        if static_terms:
            low_ev = evidence_line.lower()
            if "zval" in low_ev:
                if match := _ZVAL_LINE_RE.match(evidence_line):
                    zval_rows.append(match.group(1))
            if "ions" in low_ev:
                if match := _IONS_PER_TYPE_RE.match(evidence_line):
                    ions_per_type_rows.append(match.group(1))

    if obs_pairs is not None:
        for line_item, ev_item in obs_pairs:
            observe_evidence_pair(line_item, ev_item)

    char_offset = 0
    num_text_lines = len(text_lines)
    trailing_empty = text.endswith("\n")
    for line_idx, line in enumerate(text_lines):
        line_start = char_offset
        char_offset += len(line) + 1
        low = line.lower()

        if obs_pairs is None and not (trailing_empty and line_idx == num_text_lines - 1):
            observe_evidence_pair(line, line)

        if nions is None and "NIONS" in line:
            nions_match = _NIONS_RE.search(line)
            if nions_match is not None:
                nions = int(nions_match.group(1))

        if force_stress_valid and _FORCE_STRESS_INVALID in low:
            force_stress_valid = False

        if "kb" in low:
            if _STRESS_LINE_RE.match(line) is not None:
                stress_match = _STRESS_RE.search(line)
                valid_stress = False
                if stress_match is not None and "*" not in line and _NONFINITE_TOKEN_RE.search(line) is None:
                    try:
                        parsed_stress = [float(value) for value in stress_match.group(1).split()]
                    except (ValueError, OverflowError):
                        parsed_stress = []
                    valid_stress = len(parsed_stress) == 6 and all(math.isfinite(value) for value in parsed_stress)
                if valid_stress and stress_match is not None:
                    last_stress_text = stress_match.group(1)
                else:
                    last_stress_text = None
                    stress_overflow_seen = True
            else:
                for stress_match in _STRESS_RE.finditer(line):
                    try:
                        parsed_stress = [float(value) for value in stress_match.group(1).split()]
                    except (ValueError, OverflowError):
                        parsed_stress = []
                    if len(parsed_stress) == 6 and all(math.isfinite(value) for value in parsed_stress):
                        last_stress_text = stress_match.group(1)

        if "iteration" in low:
            iteration_match = _ITERATION_STEP_RE.match(line)
            if iteration_match is not None:
                iteration_marker_seen = True
                try:
                    current_iteration = int(iteration_match.group(1))
                except ValueError:
                    current_iteration = None
                summary_step = None
            if _ITERATION_SECTION_RE.match(line) is not None:
                section_count += 1
                previous_rank = None

        if "free energie" in low and _FREE_ENERGY_SECTION_RE.match(line) is not None:
            section_count += 1
            previous_rank = None
            step_index = len(summary_reported_steps) + 1
            summary_reported_steps.append(current_iteration)
            summary_step = step_index

        has_toten = "toten" in low
        has_without = "entropy" in low
        has_sigma = "sigma->0" in low

        if has_toten:
            for match in _ENERGY_RE.finditer(line):
                free_energy_last = float(match.group(1))
                free_energy_selected_offset = line_start + match.start(1)

        if has_without or has_sigma or pending_without is not None:
            scan_pos = 0
            if pending_without is not None and has_sigma:
                sigma_match = _SIGMA_ZERO_ONLY_RE.search(line)
                if sigma_match is not None:
                    without_selected = (
                        pending_without[0],
                        pending_without[1],
                        line_start + sigma_match.start(1),
                        float(sigma_match.group(1)),
                    )
                    pending_without = None
                    scan_pos = sigma_match.end()
            if has_without or has_sigma:
                for match in _WITHOUT_ENTROPY_RE.finditer(line, scan_pos):
                    without_selected = (
                        line_start + match.start(1),
                        float(match.group(1)),
                        line_start + match.start(2),
                        float(match.group(2)),
                    )
                    scan_pos = match.end()
            if pending_without is None and has_without:
                tail_without = _WITHOUT_ENTROPY_ONLY_RE.search(line, scan_pos)
                if tail_without is not None:
                    pending_without = (line_start + tail_without.start(1), float(tail_without.group(1)))

        if has_toten or has_without or has_sigma:
            events: list[tuple[int, int, str, int, str]] = []
            for rank, (key_name, pattern) in enumerate(_ENERGY_PATTERN_ITEMS):
                if (rank == 0 and not has_toten) or (rank == 1 and not has_without) or (rank == 2 and not has_sigma):
                    continue
                for match in pattern.finditer(line):
                    events.append((line_start + match.start(), rank, key_name, line_start + match.start(1), match.group(1)))
            if len(events) > 1:
                events.sort(key=lambda item: (item[0], item[1]))
            for _event_offset, rank, key_name, match_offset, token in events:
                if section_count == 0 or (previous_rank is not None and rank <= previous_rank):
                    section_count += 1
                previous_rank = rank
                try:
                    value = float(token)
                except (TypeError, ValueError, OverflowError):
                    value = None
                if value is not None and not math.isfinite(value):
                    value = None
                raw_records[key_name].append((match_offset, value, section_count or None, summary_step))

        # Force blocks tracking
        if force_state == 0:
            if "POSITION" in line and "TOTAL-FORCE" in line:
                force_state = 1
                force_atom_count = 0
                force_max_sq = 0.0
                force_sum_sq = 0.0
                force_block_corrupted = False
        elif force_state == 1:
            if line.lstrip().startswith("---"):
                force_state = 2
        else:
            stripped = line.strip()
            if stripped.startswith("---"):
                if force_block_corrupted:
                    last_force_block_corrupted = True
                    corrupted_force_block_seen = True
                elif force_atom_count:
                    force_blocks.append(
                        {
                            "block": len(force_blocks) + 1,
                            "atom_count": force_atom_count,
                            "max_force_eV_per_A": math.sqrt(force_max_sq),
                            "rms_force_eV_per_A": math.sqrt(force_sum_sq / force_atom_count),
                        }
                    )
                    last_force_block_corrupted = False
                force_state = 0
            elif stripped:
                if "*" in stripped or _NONFINITE_TOKEN_RE.search(stripped) is not None:
                    force_block_corrupted = True
                else:
                    numbers = _MAGNETIC_NUMBER_RE.findall(stripped)
                    if len(numbers) < 6:
                        force_block_corrupted = True
                    else:
                        try:
                            px, py, pz, fx, fy, fz = (float(numbers[i]) for i in range(6))
                        except (ValueError, OverflowError):
                            force_block_corrupted = True
                        else:
                            sq = fx * fx + fy * fy + fz * fz
                            new_sum_sq = force_sum_sq + sq
                            if not all(math.isfinite(val) for val in (px, py, pz, fx, fy, fz, sq, new_sum_sq)):
                                force_block_corrupted = True
                            else:
                                force_atom_count += 1
                                if sq > force_max_sq:
                                    force_max_sq = sq
                                force_sum_sq = new_sum_sq

        # POTCAR header metadata tracking
        if "potcar" in low:
            marker = _POTCAR_MARKER_RE.match(line)
            if marker:
                finish_potcar_block()
                prefix = " ".join(marker.group(1).split())
                if (
                    len(potcar_prefixes) >= _MAX_OUTCAR_POTCAR_PREFIXES
                    or not prefix
                    or len(prefix) > 256
                    or any(ord(char) < 32 or ord(char) == 127 for char in prefix)
                ):
                    potcar_overflow = True
                elif not potcar_overflow:
                    potcar_prefixes.append(prefix)
                continue
        if "vrhfin" in low and _POTCAR_VRHFIN_LINE_RE.match(line):
            if potcar_current is not None and potcar_current["vrhfin"] is not None:
                finish_potcar_block()
            if potcar_current is None:
                if len(potcar_blocks) >= _MAX_OUTCAR_POTCAR_BLOCKS:
                    potcar_overflow = True
                    continue
                potcar_current = {"titel": None, "vrhfin": None, "enmax": None, "valid": True}
            vrhfin = _POTCAR_VRHFIN_RE.match(line)
            if potcar_current["vrhfin"] is not None or vrhfin is None:
                potcar_current["valid"] = False
            else:
                potcar_current["vrhfin"] = vrhfin.group(1)
            continue
        if "titel" in low and _POTCAR_TITEL_LINE_RE.match(line):
            titel = _POTCAR_TITEL_RE.match(line)
            if potcar_current is None:
                potcar_current = {"titel": None, "vrhfin": None, "enmax": None, "valid": True}
            if potcar_current is not None:
                if potcar_current["titel"] is not None or titel is None:
                    potcar_current["valid"] = False
                else:
                    val = " ".join(titel.group(1).split())
                    potcar_current["titel"] = val if val and all(ord(char) >= 32 for char in val) else None
                    potcar_current["valid"] = potcar_current["valid"] and potcar_current["titel"] is not None
            continue
        if "enmax" in low and _POTCAR_ENMAX_LINE_RE.match(line):
            enmax = _POTCAR_ENMAX_RE.match(line)
            if potcar_current is None:
                potcar_current = {"titel": None, "vrhfin": None, "enmax": None, "valid": True}
            if potcar_current is not None:
                if potcar_current["enmax"] is not None or enmax is None:
                    potcar_current["valid"] = False
                    continue
                try:
                    enmax_val: float | None = float(enmax.group(1))
                except (ValueError, OverflowError):
                    enmax_val = None
                potcar_current["enmax"] = enmax_val if enmax_val is not None and math.isfinite(enmax_val) and enmax_val > 0 else None
                potcar_current["valid"] = potcar_current["valid"] and potcar_current["enmax"] is not None

    if force_state == 2:
        if force_block_corrupted:
            last_force_block_corrupted = True
            corrupted_force_block_seen = True
        elif force_atom_count:
            force_blocks.append(
                {
                    "block": len(force_blocks) + 1,
                    "atom_count": force_atom_count,
                    "max_force_eV_per_A": math.sqrt(force_max_sq),
                    "rms_force_eV_per_A": math.sqrt(force_sum_sq / force_atom_count),
                }
            )
            last_force_block_corrupted = False
    if not force_stress_valid:
        force_blocks = []

    finish_potcar_block()
    titles = [block["titel"] for block in potcar_blocks]
    normalized_prefixes = [" ".join(prefix.split()) for prefix in potcar_prefixes]
    prefixes_match = not potcar_prefixes or normalized_prefixes in (titles, titles * 2) or titles == normalized_prefixes * 2
    if potcar_overflow or not potcar_blocks or not prefixes_match or any(
        not block["valid"] or block["titel"] is None or block["vrhfin"] is None or block["enmax"] is None
        for block in potcar_blocks
    ):
        potcar_metadata = {"status": "unknown", "titel": [], "enmax": [], "vrhfin_elements": [], "max_enmax": None}
    else:
        potcar_metadata = {
            "status": "ok",
            "titel": titles,
            "enmax": [block["enmax"] for block in potcar_blocks],
            "vrhfin_elements": [block["vrhfin"] for block in potcar_blocks],
            "max_enmax": max(block["enmax"] for block in potcar_blocks),
        }

    energy_without = without_selected[1] if without_selected is not None else None
    energy_sigma = without_selected[3] if without_selected is not None else None
    stress_kbar = None
    if last_stress_text is not None and force_stress_valid:
        try:
            parsed_stress = [float(value) for value in last_stress_text.split()]
        except (ValueError, OverflowError):
            stress_kbar = None
        else:
            if len(parsed_stress) == 6 and all(math.isfinite(value) for value in parsed_stress):
                stress_kbar = parsed_stress

    summary_count = len(summary_reported_steps)
    expected_steps = list(range(1, summary_count + 1))
    summary_steps_complete = (
        summary_count > 0 and summary_reported_steps == expected_steps
        if iteration_marker_seen
        else summary_count > 0
    )

    selected_sets = {
        "free_energy_TOTEN_eV": {free_energy_selected_offset} if free_energy_selected_offset is not None else set(),
        "energy_without_entropy_eV": {without_selected[0]} if without_selected is not None else set(),
        "energy_sigma_to_zero_eV": {without_selected[2]} if without_selected is not None else set(),
    }

    energy_records: dict[str, list[dict[str, Any]]] = {}
    for key_name, items in raw_records.items():
        count = len(items)
        selected_offsets = selected_sets[key_name]
        built: list[dict[str, Any]] = []
        summary_vals: list[float | None] = []
        summary_steps_found: list[int] = []
        for idx, (match_offset, value, sec_idx, raw_step) in enumerate(items, start=1):
            step = raw_step if summary_steps_complete else None
            if type(step) is int:
                summary_steps_found.append(step)
                summary_vals.append(value)
            built.append(
                {
                    "record_ordinal": idx,
                    "value_eV": value,
                    "legacy_selected": match_offset in selected_offsets,
                    "output_section_index": sec_idx,
                    "ionic_step": step,
                }
            )
        seq_complete = (
            summary_steps_complete
            and summary_count > 0
            and summary_steps_found == expected_steps
            and all(val is not None for val in summary_vals)
        )
        for record in built:
            record["record_count"] = count
            record["ionic_step_count"] = summary_count or None
            record["ionic_step_sequence_complete"] = seq_complete
        energy_records[key_name] = built

    final_forces = None if (not force_blocks or last_force_block_corrupted) else force_blocks[-1]
    warnings = [message for _, message in _WARNING_PATTERNS if message in warning_messages]
    if stress_overflow_seen and force_stress_valid:
        warnings.append(
            "OUTCAR contains a non-finite or overflowed stress tensor record; affected stress values were withheld."
        )
    if corrupted_force_block_seen and force_stress_valid:
        warnings.append(
            "OUTCAR contains a non-finite or overflowed force block; affected force values were withheld."
        )
    if not force_stress_valid:
        warnings.insert(
            0, "OUTCAR reports that stress and forces are not correct; force and stress values were withheld."
        )
    if version_marker_count > 1:
        warnings.append("OUTCAR contains multiple run headers. Final observations come from the latest run.")

    return (
        {
            "status": "ok" if any(value is not None for value in (energy_without, energy_sigma)) else "partial",
            **(
                {
                    "neutral_cell": {
                        "valence": _parse_neutral_vector(zval_rows),
                        "counts": _parse_neutral_vector(ions_per_type_rows, integer=True),
                    }
                }
                if static_terms
                else {}
            ),
            "vasp_version": version_value,
            "vasp_versions": version_matches,
            "vasp_version_marker_count": version_marker_count,
            "vasp_version_unrecognized_count": version_unrecognized_count,
            "nions": nions,
            "free_energy_TOTEN_eV": free_energy_last,
            "energy_without_entropy_eV": energy_without,
            "energy_sigma_to_zero_eV": energy_sigma,
            "energy_records": energy_records,
            "energy_summary_block_count": summary_count,
            "final_energy_output_section_index": section_count or None,
            "potcar_metadata": potcar_metadata,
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
            "magnetization": magnetization.result(),
            "completion": {
                "reached_required_accuracy": convergence.ionic_accuracy,
                "general_timing_block": convergence.timing,
                "elapsed_time_sec": convergence.elapsed_sec,
            },
            "unfinished_iteration": convergence.unfinished_iteration,
            "electronic_converged": convergence.electronic,
            "parameters": ionic_settings.parameters,
            "parameter_conflicts": sorted(ionic_settings.conflicts),
            "warnings": warnings,
        },
        size_bytes,
        sha256_hex,
    )


def parse_outcar(path: Path, *, static_terms: bool = False) -> dict[str, Any]:
    return parse_outcar_with_identity(path, static_terms=static_terms)[0]
