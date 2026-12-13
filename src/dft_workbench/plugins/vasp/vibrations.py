"""Read one complete VASP normal-mode table and its optional mass-divided repeat."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .parser.electronic_common import (
    BoundedLineReader,
    invalid,
    positive_integer,
)
from .parser.outcar import _FORCE_STRESS_INVALID, _NELM_RE, _version_headers
from .parser.rigid import RigidMotions
from .table_reader import read_table

COMMAND = "vasp.read_vibrations"
_MAX_FILE_BYTES = 128 * 1024 * 1024
_MAX_IONS = 1024
_HEADING = "Eigenvectors and eigenvalues of the dynamical matrix"
_REPEAT = "Eigenvectors after division by SQRT(mass)"
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][-+]?[0-9]+)?"
_TOKEN = re.compile(_NUMBER)
_MODE = re.compile(
    rf"([0-9]{{1,6}})\s+(f(?:/i)?)\s*=\s*({_NUMBER})\s+THz\s+({_NUMBER})\s+2PiTHz"
    rf"\s+({_NUMBER})\s+cm-1\s+({_NUMBER})\s+meV", re.ASCII
)
_NIONS = re.compile(r"\bNIONS\s*=\s*([0-9]+)\b", re.ASCII)
_IBRION = re.compile(r"^IBRION\s*=\s*([+-]?[0-9]{1,4})\b", re.ASCII)
_DOF = re.compile(r"\bDOF\s*=\s*([0-9]+)\b", re.ASCII)
_COUNTS = re.compile(r"^ions\s+per\s+type\s*=\s*(.*)$", re.ASCII)
_MASSES = re.compile(r"^POMASS\s*=\s*([^;]+)$", re.ASCII)

_POTENTIAL_MASS = re.compile(
    rf"^POMASS\s*=\s*({_NUMBER})\s*;\s*ZVAL\s*=\s*{_NUMBER}(?:\s+mass and valenz)?$", re.ASCII,
)
_TITEL_EQ_RE = re.compile(r"^TITEL\s*=")
_POMASS_RE = re.compile(r"^POMASS\b")
_NONZERO_DIGIT_RE = re.compile("[1-9]")
_MODE_PREFIX_RE = re.compile(r"^\d+\s+f(?:/i)?\s*=", re.ASCII)
_MASS_ASSUMPTION = (
    "No run mass summary. Projections assume unmodified potential masses from OUTCAR headers. "
    "Check the mass settings independently before using any correction."
)


@dataclass
class PotentialDefaults:
    """Collect only unambiguous per-type mass defaults from the OUTCAR preamble."""

    values: list[float] = field(default_factory=list)
    awaiting_mass: bool = False
    ambiguous: bool = False

    def observe(self, line: str, *, preamble: bool) -> None:
        if self.ambiguous:
            return
        if "incompatible" in line.casefold() and "mass on potcar and incar are incompatible" in " ".join(
            line.casefold().split()
        ):
            self.ambiguous = True
        elif line.startswith("TITEL") and _TITEL_EQ_RE.match(line):
            self.ambiguous = self.awaiting_mass or not preamble or not line.partition("=")[2].strip()
            self.awaiting_mass = True
        elif line.startswith("POMASS") and _POMASS_RE.match(line):
            match = _POTENTIAL_MASS.fullmatch(line)
            if not (preamble and self.awaiting_mass and match and len(self.values) < _MAX_IONS):
                self.ambiguous = True
                return
            value = float(match[1]) if len(match[1]) <= 64 else 0
            if not 1e-30 <= value <= 1e5:
                self.ambiguous = True
                return
            self.values.append(value)
            self.awaiting_mass = False

    def available(self, counts: list[int] | None) -> bool:
        return bool(counts and not self.ambiguous and not self.awaiting_mass and len(counts) == len(self.values))


def _numeric(token: str) -> float:
    if len(token) > 64 or not _TOKEN.fullmatch(token):
        raise invalid("vibration_number", "A vibration record contains an invalid number.")
    value = float(token)
    if (not math.isfinite(value) or abs(value) > 1e8 or 0 < abs(value) < 1e-30
            or (value == 0 and _NONZERO_DIGIT_RE.search(token.lower().split("e")[0]))):
        raise invalid("vibration_number", "A vibration record contains a non-finite or out-of-range value.")
    return value


def _frequency(match: re.Match[str], index: int) -> dict[str, Any]:
    if int(match[1]) != index:
        raise invalid("mode_sequence", "Mode indices must be contiguous and start at one.")
    freq, angular, inverse_cm, mev = map(_numeric, match.groups()[2:])
    if min(freq, angular, inverse_cm, mev) < 0:
        raise invalid("mode_sign", "VASP mode magnitudes must be nonnegative. Imaginary modes use f/i.")
    # VASP prints six decimals and older releases use slightly different
    # conversion constants. A rounded zero in one column need not be exact.
    for printed, ratio in (
        (angular, 2 * math.pi),
        (inverse_cm, 1e10 / 299792458),
        (mev, 6.62607015e-34 * 1e15 / 1.602176634e-19),
    ):
        if not math.isclose(printed, freq * ratio, rel_tol=1e-5, abs_tol=(ratio + 1) * 1e-6):
            raise invalid("mode_units", "Frequency columns disagree beyond their printed precision.")
    return {
        "mode_index": index, "kind": "imaginary" if match[2] == "f/i" else "real",
        "frequency_THz": freq, "angular_frequency_rad_per_ps": angular,
        "wavenumber_cm_inverse": inverse_cm, "energy_meV": mev,
    }


def _vectors(reader: BoundedLineReader, nions: int) -> tuple[list[list[float]], list[float]]:
    if reader.require_line()[2].split() != ["X", "Y", "Z", "dx", "dy", "dz"]:
        raise invalid("mode_vector_header", "Expected the six columns of a VASP normal-mode table.")
    positions, vector = [], []
    for _ in range(nions):
        fields = reader.require_line()[2].split()
        if len(fields) != 6:
            raise invalid("mode_vector_shape", "Incomplete atomic displacement row in a vibration mode.")
        values = list(map(_numeric, fields))
        positions.append(values[:3])
        vector.extend(values[3:])
    if not any(vector):
        raise invalid("mode_zero_vector", "A mode has no reported nonzero displacement.")
    reader.count_numbers(6 * nions)
    return positions, vector


@dataclass
class Table:
    assume_defaults: bool = False
    defaults: PotentialDefaults = field(default_factory=PotentialDefaults)
    assumed: bool = False
    nions: int | None = None
    ibrion: int | None = None
    dof: int | None = None
    counts: list[int] | None = None
    masses: list[float] | None = None
    positions: list[list[float]] | None = None
    motions: RigidMotions | None = None
    rows: list[dict[str, Any]] = field(default_factory=list)
    repeat_count: int = 0
    section: int = 0
    complete: bool = False

    def observe_header(self, line: str) -> None:
        if match := _NIONS.search(line):
            count = positive_integer(match[1], _MAX_IONS)
            if self.nions not in (None, count):
                raise invalid("mode_atom_count", "Conflicting NIONS in OUTCAR.")
            self.nions = count
        if match := _IBRION.match(line):
            mode = int(match[1])
            if self.ibrion not in (None, mode):
                raise invalid("mode_method_conflict", "OUTCAR has inconsistent IBRION values.")
            self.ibrion = mode
        if match := _DOF.search(line):
            dof = positive_integer(match[1], 3 * _MAX_IONS)
            if self.dof not in (None, dof):
                raise invalid("mode_dof_conflict", "Conflicting displacement counts in OUTCAR.")
            self.dof = dof
        if match := _COUNTS.match(line):
            counts = [positive_integer(v, _MAX_IONS) for v in match[1].split()]
            if self.counts is not None or not counts or sum(counts) > _MAX_IONS:
                raise invalid("mode_atom_count", "Invalid per-species atom counts in OUTCAR.")
            self.counts = counts
        if match := _MASSES.match(line):
            masses = [_numeric(v) for v in match[1].split()]
            if self.masses is not None or not masses or not all(0 < m <= 1e5 for m in masses):
                raise invalid("mode_mass", "Invalid or repeated POMASS summary in OUTCAR.")
            self.masses = masses

    def start(self) -> None:
        if self.section or self.complete or not self.nions:
            raise invalid("mode_table_header", "Expected one dynamical matrix after a valid NIONS.")
        if self.ibrion not in (5, 6, 7, 8):
            raise invalid("mode_method", "Require an OUTCAR with reported IBRION 5, 6, 7 or 8.")
        if self.counts and (sum(self.counts) != self.nions or
                            (self.masses and len(self.counts) != len(self.masses))):
            raise invalid("mode_mass_mapping", "The mass and ion counts disagree.")
        if not self.masses and self.assume_defaults and self.defaults.available(self.counts):
            self.masses = self.defaults.values
            self.assumed = True
        self.section = 1

    def add(self, reader: BoundedLineReader, match: re.Match[str]) -> None:
        if not self.section or not self.nions or self.complete:
            raise invalid("mode_outside_table", "A vibration mode is outside the reported table.")
        index = (len(self.rows) if self.section == 1 else self.repeat_count) + 1
        if index > 3 * self.nions:
            raise invalid("mode_count", "The number of vibrational modes exceeds 3N.")
        row = _frequency(match, index)
        sites, vector = _vectors(reader, self.nions)
        if self.positions is None:
            self.positions = sites
            if self.masses and self.counts:
                expanded = [mass for mass, n in zip(self.masses, self.counts, strict=True) for _ in range(n)]
                self.motions = RigidMotions.from_sites(sites, expanded)
        elif self.positions != sites:
            raise invalid("mode_positions", "Mode rows do not share a common ordered geometry.")
        if self.section == 2:
            if index > len(self.rows) or any(self.rows[index - 1][key] != value for key, value in row.items()):
                raise invalid("mode_repeat_conflict", "The mass-divided frequency repeat disagrees.")
            self.repeat_count += 1
            return
        translation, rigid = self.motions.project(vector) if self.motions else (None, None)
        row.update(translation_fraction=translation, rigid_motion_fraction=rigid)
        self.rows.append(row)

    def finish(self) -> None:
        if not self.rows or not self.nions:
            raise invalid("mode_table_missing", "No complete OUTCAR normal-mode table was found.")
        expected = self.dof if self.ibrion == 5 and self.dof else 3 * self.nions
        if len(self.rows) != expected or (self.section == 2 and self.repeat_count != expected):
            raise invalid("mode_count", "Normal-mode count does not match the expected degrees of freedom.")


def _parse(reader: BoundedLineReader, relative: str, *, assume_defaults: bool) -> tuple[dict[str, Any], list[dict]]:
    table = Table(assume_defaults=assume_defaults)
    versions = []
    diagnostics = set()
    while (record := reader.readline()) is not None:
        line = record[2].strip()
        if not line:
            continue
        table.defaults.observe(line, preamble=table.nions is None)
        if line.lower().startswith("vasp."):
            versions.extend(token for _, token in _version_headers(record[1].removeprefix(b"\xef\xbb\xbf")))
            if len(versions) > 1:
                raise invalid("mode_multiple_runs", "Separate concatenated VASP runs before reading modes.")
        if _NELM_RE.match(line):
            diagnostics.add("nelm_reached")
        if _FORCE_STRESS_INVALID in line.lower():
            diagnostics.add("unreliable_forces")
        if line == _HEADING:
            table.start()
        elif line == _REPEAT:
            if table.section != 1 or table.complete:
                raise invalid("mode_repeat", "An unexpected mass-divided repeat was found.")
            table.section = 2
        elif line.startswith("General timing and accounting"):
            table.complete = True
        elif match := _MODE.fullmatch(line):
            table.add(reader, match)
        elif "2PiTHz" in line or _MODE_PREFIX_RE.match(line):
            raise invalid("mode_format", "Invalid normal-mode frequency row.")
        elif not table.section:
            table.observe_header(line)
    table.finish()
    if table.assumed and not table.defaults.available(table.counts):
        # Late contradictory evidence invalidates even an otherwise complete table.
        table.motions = None
        for row in table.rows:
            row.update(translation_fraction=None, rigid_motion_fraction=None)
    source = "unavailable"
    if table.motions:
        source = "assumed_potential_defaults" if table.assumed else "outcar_summary"
        table.motions.summary.update(
            translation_coverage_error=table.motions.coverage_error(translations_only=True),
            rigid_coverage_error=table.motions.coverage_error(translations_only=False),
        )
    full = len(table.rows) == 3 * table.nions
    return {
        "layout_version": "vibrations-1",
        "source_files": [reader.source_identity("OUTCAR", relative)],
        "vasp_version": versions[0] if versions else None,
        "ibrion": table.ibrion,
        "atom_count": table.nions,
        "mode_scope": "full_3N" if full else "reported_subspace",
        "completed": table.complete,
        "diagnostics": sorted(diagnostics),
        "imaginary_count": sum(row["kind"] == "imaginary" for row in table.rows),
        "zero_energy_count": sum(row["energy_meV"] == 0 for row in table.rows),
        "mass_divided_repeat": table.section == 2,
        "mass_evidence": {
            "source": source,
            "ions_per_type": table.counts,
            "species_masses_u": table.masses if table.motions else None,
            "defaults_available": table.defaults.available(table.counts),
        },
        "rigid_motion": table.motions.summary if table.motions else None,
    }, table.rows


def read_vibrations(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    assume_defaults = params["assume_default_masses"]
    metadata, rows = read_table(
        context, params, "vibrations", _MAX_FILE_BYTES, partial(_parse, assume_defaults=assume_defaults),
        variant="allow_defaults" if assume_defaults else "require_summary",
    )
    warnings = []
    if metadata["mass_evidence"]["source"] == "assumed_potential_defaults":
        warnings.append(_MASS_ASSUMPTION)
    elif assume_defaults and not metadata["rigid_motion"]:
        warnings.append("No usable run mass summary or complete, consistent potential headers were found.")
    if metadata["diagnostics"]:
        warnings.append("OUTCAR reports an electronic iteration limit or unreliable forces. Review diagnostics.")
    if not metadata["completed"]:
        warnings.append("The OUTCAR timing block is missing. Do not use these modes for a correction.")
    if metadata["imaginary_count"]:
        warnings.append("Imaginary modes are labeled f/i. Their positive printed energies are magnitudes.")
    if metadata["zero_energy_count"]:
        warnings.append("Zero printed energies must be reviewed before computing entropy.")
    if metadata["mode_scope"] != "full_3N":
        warnings.append("Only the reported subspace of the Hessian is present.")
    return paged_result(
        COMMAND, params, metadata, rows, status=Status.PARTIAL if warnings else Status.OK, warnings=warnings,
    )
