"""PWSCF printed values, Cartesian force blocks and stress consistency checks."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .reader import Output, invalid

# CODATA 2022. PWSCF reports total energy in Rydberg atomic units.
RY_EV = 13.605693122990
BOHR_A = 0.529177210544
FORCE_EV_A = RY_EV / BOHR_A
STRESS_KBAR = RY_EV / BOHR_A**3 * 1602.176634
MAX_ATOMS = 4096
NUMBER = r"[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+|[0-9]+)(?:[eEdD][+-]?[0-9]+)?"
_NUMBER = re.compile(NUMBER, re.ASCII)
_FORCE = re.compile(r"atom ([0-9]+) type ([0-9]+) force = (\S+) (\S+) (\S+)", re.ASCII)
_NORM = re.compile(r"Total force\s*=\s*(\S+)(?: Total SCF correction\s*=\s*(\S+))?", re.ASCII)
_COMPONENTS = {
    "The non-local contrib. to forces", "The ionic contribution to forces",
    "The local contribution to forces", "The core correction contribution to forces",
    "The Hubbard contrib. to forces", "The SCF correction term to forces",
}
_STRESS = re.compile(r"total stress \(Ry/bohr\*\*3\) \(kbar\) P=\s*(\S+)", re.ASCII)
_INT_9_RE = re.compile(r"[0-9]{1,9}")
_NONZERO_DIGIT_RE = re.compile("[1-9]")


def number(token: str, *, minimum: float = -1e12) -> float:
    if len(token) > 64 or not _NUMBER.fullmatch(token):
        raise invalid("pw_number", "PWSCF output contains an invalid number or overflow marker.")
    text = token.lower().replace("d", "e")
    value = float(text)
    if (
        not minimum <= value <= 1e12
        or (value and abs(value) < 1e-100)
        or (not value and _NONZERO_DIGIT_RE.search(text.partition("e")[0]))
    ):
        raise invalid("pw_number", "A PWSCF number is outside the supported range.")
    return value


def positive(token: str) -> float:
    value = number(token, minimum=0)
    if not value:
        raise invalid("pw_number", "Expected a positive PWSCF number.")
    return value


def integer(token: str, maximum: int, *, minimum: int = 1) -> int:
    if _INT_9_RE.fullmatch(token) is None or not minimum <= int(token) <= maximum:
        raise invalid("pw_count", "A PWSCF count or index is outside the supported range.")
    return int(token)


def _nonblank(reader: Output) -> str:
    while not (line := reader.required()):
        pass
    return " ".join(line.split())


@dataclass(slots=True)
class Forces:
    atoms: list[tuple[int, float, float, float]]
    total: float
    correction: float | None
    components: int

    @property
    def max_component(self) -> float:
        return max(abs(v) for row in self.atoms for v in row[1:])

    @property
    def consistent(self) -> bool:
        # PWSCF prints Cartesian forces before applying if_pos, then reports
        # a scalar norm after masking. Allow for F*.8 and F*.6 roundoff.
        norm = math.hypot(*(v for row in self.atoms for v in row[1:]))
        return abs(norm - self.total) <= 5e-7 + math.sqrt(3 * len(self.atoms)) * 5e-9

    def summary(self) -> dict:
        norms: list[float] = []
        max_comp = 0.0
        max_norm = -1.0
        max_site = 1
        for idx, (_kind, x, y, z) in enumerate(self.atoms, 1):
            norm = math.hypot(x, y, z)
            norms.append(norm)
            if norm > max_norm:
                max_norm = norm
                max_site = idx
            comp = max(abs(x), abs(y), abs(z))
            if comp > max_comp:
                max_comp = comp
        all_norm = math.hypot(*norms)
        rms = math.sqrt(math.sumprod(norms, norms) / len(norms))
        consistent = abs(all_norm - self.total) <= 5e-7 + math.sqrt(3 * len(self.atoms)) * 5e-9
        return {
            "atom_count": len(norms),
            "reported_norm_matches_all_components": consistent,
            "maximum_component_Ry_per_bohr": max_comp,
            "all_components_norm_Ry_per_bohr": all_norm,
            "maximum_site_index": max_site,
            "maximum_Ry_per_bohr": max_norm,
            "maximum_eV_per_A": max_norm * FORCE_EV_A,
            "rms_Ry_per_bohr": rms,
            "rms_eV_per_A": rms * FORCE_EV_A,
            "reported_total_Ry_per_bohr": self.total,
            "reported_scf_correction_Ry_per_bohr": self.correction,
            "component_blocks_ignored": self.components,
        }

    def rows(self) -> list[dict]:
        return [
            {
                "site_index": i,
                "type_index": kind,
                "force_Ry_per_bohr": [x, y, z],
                "force_eV_per_A": [v * FORCE_EV_A for v in (x, y, z)],
                "norm_eV_per_A": math.hypot(x, y, z) * FORCE_EV_A,
            }
            for i, (kind, x, y, z) in enumerate(self.atoms, 1)
        ]


def read_forces(reader: Output, count: int, types: int) -> Forces:
    # A verbose output lists several decompositions after the combined forces.
    # Validate their shape and atom order, but never add them to the total.
    atoms = []
    seen = set()
    while True:
        for index in range(1, count + 1):
            match = _FORCE.fullmatch(_nonblank(reader))
            if not match or integer(match[1], count) != index:
                raise invalid("pw_force_order", "Expected one ordered force row per atom.")
            kind = integer(match[2], types)
            x, y, z = (number(v) for v in match.groups()[2:])
            if not seen:
                atoms.append((kind, x, y, z))
            elif atoms[index - 1][0] != kind:
                raise invalid("pw_force_type", "Atom types disagree between force blocks.")
        label = _nonblank(reader)
        if match := _NORM.fullmatch(label):
            return Forces(
                atoms, number(match[1], minimum=0),
                number(match[2], minimum=0) if match[2] else None, len(seen),
            )
        if label not in _COMPONENTS or label in seen:
            raise invalid("pw_force_block", "Missing total force or unexpected force decomposition.")
        seen.add(label)


def read_stress(reader: Output, line: str) -> dict | None:
    match = _STRESS.fullmatch(line)
    if not match:
        raise invalid("pw_stress_units", "Expected stress in Ry/bohr**3 and kbar.")
    pressure = number(match[1])
    matrix = []
    for _ in range(3):
        values = reader.required().split()
        if len(values) != 6:
            raise invalid("pw_stress_shape", "Expected two complete three-column stress tensors.")
        matrix.append([number(v) for v in values])
    # Printed Ry/bohr^3, kbar and P are independently rounded. Slight differences
    # between physical constants in PWSCF versions are possible.
    if any(
        not math.isclose(row[i] * STRESS_KBAR, row[i + 3], abs_tol=0.006, rel_tol=2e-5)
        for row in matrix for i in range(3)
    ):
        return None
    if abs(math.fsum(row[i + 3] for i, row in enumerate(matrix)) / 3 - pressure) > 0.010001:
        return None
    return {
        "pressure_kbar": pressure,
        "pressure_GPa": pressure * 0.1,
        "tensor_Ry_per_bohr3": [row[:3] for row in matrix],
        "tensor_kbar": [row[3:] for row in matrix],
    }
