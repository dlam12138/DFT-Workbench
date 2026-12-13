"""Keep electronic iteration numbers local to each observed self-consistency cycle."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .reader import Output, invalid
from .records import RY_EV, Forces, integer, number, positive, read_forces, read_stress

MAX_ITERATIONS = 65_536
_ITERATION = re.compile(r"iteration #\s*([0-9]+)(?: ecut=\s*(\S+) Ry(?: beta=\s*(\S+))?)?")
_EIGEN_WARNING = re.compile(r"c_bands: ([0-9]+) eigenvalues? not converged", re.I)
_TOTAL = re.compile(r"(! )?total energy\s*=\s*(\S+) Ry")
_ACCURACY = re.compile(r"estimated scf accuracy\s*([<=])\s*(\S+) Ry")
_CONVERGED = re.compile(r"convergence has been achieved in ([0-9]+) iterations?")
_FAILED = re.compile(r"convergence NOT achieved after ([0-9]+) iterations?(?:: stopping)?", re.I)
_FERMI = re.compile(r"the Fermi energy is (\S+) ev", re.I)
_SPIN_FERMI = re.compile(r"the spin up/dw Fermi energies are (\S+) (\S+) ev", re.I)
_OCCUPIED = re.compile(r"highest occupied level \(ev\):\s*(\S+)", re.I)
_EDGES = re.compile(r"highest occupied, lowest unoccupied level \(ev\):\s*(\S+) (\S+)", re.I)
_MAGNETIZATION = re.compile(r"(total|absolute) magnetization\s*=\s*(\S+) Bohr mag/cell")
_VECTOR = re.compile(r"total magnetization\s*=\s*(\S+) (\S+) (\S+) Bohr mag/cell")
_FORCE_BANNERS = {"Forces acting on atoms (cartesian axes, Ry/au):", "Forces acting on atoms (Ry/au):"}


def _sequence():
    return invalid("pw_scf_sequence", "Inconsistent PWSCF iteration, energy or convergence sequence.")


@dataclass(slots=True)
class Iteration:
    index: int
    energy: float | None = None
    is_total: bool = False
    eigenvalue_warnings: int = 0
    accuracy: float | None = None
    operator: str | None = None
    total_magnetization: float | None = None
    magnetization_vector: list[float] | None = None
    absolute_magnetization: float | None = None

    def row(self, cycle: int) -> dict:
        return {
            "cycle_index": cycle, "iteration_index": self.index,
            "energy_Ry": self.energy,
            "energy_eV": self.energy * RY_EV if self.energy is not None else None,
            "marked_total": self.is_total,
            "eigenvalue_warning_count": self.eigenvalue_warnings,
            "estimated_accuracy_Ry": self.accuracy,
            "accuracy_operator": self.operator,
            "total_magnetization_muB": self.total_magnetization,
            "magnetization_vector_muB": self.magnetization_vector,
            "absolute_magnetization_muB": self.absolute_magnetization,
        }


@dataclass(slots=True)
class Cycle:
    index: int
    settings: dict
    iterations: list[Iteration] = field(default_factory=list)
    ended: bool = False
    converged: bool = False
    failed: bool = False
    fermi: float | None = None
    spin_fermi: list[float] | None = None
    highest_occupied: float | None = None
    lowest_unoccupied: float | None = None
    forces: Forces | None = None
    stress_seen: bool = False
    stress: dict | None = None

    @property
    def electronic(self) -> str:
        if self.converged and self.failed:
            return "unknown"
        if self.failed:
            return "not_converged"
        if self.iterations and self.iterations[-1].eigenvalue_warnings:
            return "unknown"
        if self.ended and self.converged:
            return "converged"
        return "unknown"

    @property
    def total(self) -> float | None:
        last = self.iterations[-1] if self.iterations else None
        return last.energy if last and last.is_total else None

    def add_iteration(self, line: str) -> None:
        match = _ITERATION.fullmatch(line)
        if (not match or self.ended or self.converged or self.failed
                or integer(match[1], MAX_ITERATIONS) != len(self.iterations) + 1):
            raise _sequence()
        if match[2] is not None:
            positive(match[2])
        if match[3] is not None:
            number(match[3], minimum=0)
        self.iterations.append(Iteration(len(self.iterations) + 1))

    def end(self) -> None:
        if self.ended or not self.iterations:
            raise _sequence()
        self.ended = True

    def observe(self, line: str) -> None:
        if not self.iterations:
            raise _sequence()
        current = self.iterations[-1]
        if match := _EIGEN_WARNING.fullmatch(line):
            integer(match[1], 10_000_000)
            current.eigenvalue_warnings += 1
        elif match := _TOTAL.fullmatch(line):
            marked = bool(match[1])
            if self.converged or self.failed or current.energy is not None or marked != self.ended:
                raise _sequence()
            current.is_total = marked
            current.energy = number(match[2])
        elif match := _ACCURACY.fullmatch(line):
            if current.accuracy is not None or self.converged or self.failed:
                raise _sequence()
            current.accuracy, current.operator = number(match[2], minimum=0), match[1]
        elif match := _CONVERGED.fullmatch(line):
            if self.converged or not self.ended or integer(match[1], MAX_ITERATIONS) != current.index:
                raise _sequence()
            self.converged = True
        elif match := _FAILED.fullmatch(line):
            if self.failed or integer(match[1], MAX_ITERATIONS) != current.index:
                raise _sequence()
            self.failed = True
        elif match := _SPIN_FERMI.fullmatch(line):
            if self.fermi is not None or self.spin_fermi is not None or self.highest_occupied is not None:
                raise _sequence()
            self.spin_fermi = [number(match[1]), number(match[2])]
        elif match := _FERMI.fullmatch(line):
            if self.fermi is not None or self.spin_fermi is not None or self.highest_occupied is not None:
                raise _sequence()
            self.fermi = number(match[1])
        elif match := _EDGES.fullmatch(line):
            if self.highest_occupied is not None or self.fermi is not None or self.spin_fermi is not None:
                raise _sequence()
            self.highest_occupied, self.lowest_unoccupied = number(match[1]), number(match[2])
        elif match := _OCCUPIED.fullmatch(line):
            if self.highest_occupied is not None or self.fermi is not None or self.spin_fermi is not None:
                raise _sequence()
            self.highest_occupied = number(match[1])
        elif match := _VECTOR.fullmatch(line):
            if current.total_magnetization is not None or current.magnetization_vector is not None:
                raise _sequence()
            current.magnetization_vector = [number(x) for x in match.groups()]
        elif match := _MAGNETIZATION.fullmatch(line):
            if match[1] == "total":
                if current.total_magnetization is not None or current.magnetization_vector is not None:
                    raise _sequence()
                current.total_magnetization = number(match[2])
            else:
                if current.absolute_magnetization is not None:
                    raise _sequence()
                current.absolute_magnetization = number(match[2], minimum=0)
        else:
            raise invalid("pw_scf_format", "Unsupported or malformed PWSCF energy or iteration evidence.")

    def add_forces(self, reader: Output, line: str) -> None:
        if (line not in _FORCE_BANNERS or not self.ended or self.forces is not None
                or not self.settings.get("atom_count") or not self.settings.get("type_count")):
            raise invalid("pw_force_header", "Expected a single Cartesian force block in Ry/au after SCF.")
        self.forces = read_forces(reader, self.settings["atom_count"], self.settings["type_count"])

    def add_stress(self, reader: Output, line: str) -> None:
        if self.stress_seen or not self.ended:
            raise invalid("pw_stress_header", "Expected at most one stress block after SCF.")
        self.stress_seen = True
        self.stress = read_stress(reader, line)

    def row(self) -> dict:
        last = self.iterations[-1] if self.iterations else None
        usable = self.electronic == "converged" and self.total is not None
        return {
            "cycle_index": self.index,
            "iteration_count": len(self.iterations),
            "eigenvalue_warning_count": sum(step.eigenvalue_warnings for step in self.iterations),
            "end_marker": self.ended,
            "positive_convergence_marker": self.converged,
            "negative_convergence_marker": self.failed,
            "electronic": self.electronic,
            "reported_total_energy_Ry": self.total,
            "reported_total_energy_eV": self.total * RY_EV if self.total is not None else None,
            "estimated_accuracy_Ry": last.accuracy if last else None,
            "accuracy_operator": last.operator if last else None,
            "fermi_energy_eV": self.fermi,
            "spin_fermi_up_down_eV": self.spin_fermi,
            "highest_occupied_eV": self.highest_occupied,
            "lowest_unoccupied_eV": self.lowest_unoccupied,
            "total_magnetization_muB": last.total_magnetization if last else None,
            "magnetization_vector_muB": last.magnetization_vector if last else None,
            "absolute_magnetization_muB": last.absolute_magnetization if last else None,
            "force_summary": self.forces.summary() if usable and self.forces else None,
            "stress": self.stress if usable else None,
            "stress_consistent": self.stress is not None if self.stress_seen else None,
            "settings": self.settings,
        }
