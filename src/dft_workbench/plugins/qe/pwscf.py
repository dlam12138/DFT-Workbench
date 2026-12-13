"""One PWSCF text run. Keep ionic optimization and electronic evidence distinct."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ...core.models import ConvergenceAssessment, Status
from .cycles import MAX_ITERATIONS, Cycle
from .optimization import criteria, energy_consistent, screen
from .reader import Output, invalid
from .records import BOHR_A, MAX_ATOMS, RY_EV, integer, number, positive

_MAX_CYCLES = 8192
_MAX_FORCE_ROWS = 131_072
_BANNER = re.compile(r"Program PWSCF v\.([0-9]{1,3}(?:\.[0-9]{1,3}){1,3})(?: \([^()]{1,96}\))? starts on .+")
_BFGS = re.compile(r"bfgs converged in ([0-9]+) scf cycles? and ([0-9]+) bfgs steps?", re.I)
_FINAL = re.compile(r"Final (energy|enthalpy)\s*=\s*(\S+) Ry")
_ELECTRONS = re.compile(r"(\S+)(?: \(up: (\S+), down: (\S+)\))?")
_K_POINTS = re.compile(
    r"([0-9]+)(?: \(tetrahedron method\)| (?:Gaussian|Marzari-Vanderbilt|Methfessel-Paxton|Fermi-Dirac)"
    r" smearing, width \(Ry\)=\s*(\S+))?"
)
_ORPHAN = re.compile(r"atom \S+ type \S+ force.*|Total force\s*=.*|The .+ to forces")
_VOLUME = re.compile(r"unit-cell volume\s*=\s*(\S+) \(a\.u\.\)\^3")
_INTEGERS = {
    "number of atoms/cell": ("atom_count", MAX_ATOMS),
    "number of atomic types": ("type_count", MAX_ATOMS),
    "number of Kohn-Sham states": ("band_count", 10_000_000),
    "number of k points": ("reported_k_point_count", 10_000_000),
}
_SETTINGS = {
    "number of electrons": "electron_count",
    "kinetic-energy cutoff": "wavefunction_cutoff_Ry",
    "charge density cutoff": "density_cutoff_Ry",
    "scf convergence threshold": "scf_threshold_Ry",
    "convergence threshold": "scf_threshold_Ry",
}
_SCF_LINES = (
    "! total energy", "total energy =", "total energy=", "estimated scf accuracy", "convergence has been achieved",
    "convergence NOT achieved", "the Fermi energy", "highest occupied level", "highest occupied, lowest unoccupied",
    "total magnetization =", "absolute magnetization =", "the spin up/dw Fermi energies",
)
_DIAGNOSTICS = {
    "final_eigenvalue_warning": "The last iteration of an SCF cycle reported unconverged eigenvalues.",
    "optimization_energy_conflict": "The BFGS value disagrees with the optimization SCF total or the supplied P V term.",
    "final_volume_missing": "Review the final cell volume before using the supplied nonzero pressure.",
    "pressure_target_missing": "Supply target_pressure_kbar from the run input to check variable-cell pressure.",
    "pressure_outside_tolerance": "Pressure exceeds the BFGS threshold for the supplied target.",
    "pressure_unconfirmed": "Pressure is missing, inconsistent or close to the printed convergence limit.",
    "force_unconfirmed": "Check the final printed forces, rounding and any fixed coordinates before using the geometry.",
    "force_mask_possible": "Site forces differ from the reported norm. Constrained components may have been masked.",
    "final_scf_unconfirmed": "The final self-consistency cycle after variable-cell optimization is missing.",
    "unsupported_electronic": "Additional electronic optimization or field evidence requires separate review.",
    "no_cycle": "No supported self-consistency cycle was found.",
    "non_scf": "Band or non-self-consistent output cannot establish a self-consistent total energy.",
    "unsupported_dynamics": "Only static self-consistency and BFGS optimization evidence are supported.",
    "electric_field": "An applied electric field is indicated. Check the physical meaning of the printed energy.",
    "walltime": "The calculation reached its CPU time limit.",
    "execution_error": "PWSCF reported an execution error.",
    "no_job_done": "The PWSCF completion marker is missing.",
    "unexpected_footer": "Additional output followed the completion marker. Check the archive.",
    "scf_not_converged": "At least one electronic cycle explicitly failed to converge.",
    "scf_unconfirmed": "At least one electronic cycle lacks consistent convergence evidence.",
    "no_marked_energy": "At least one cycle lacks a marked self-consistent total energy.",
    "unbound_total": "An energy outside a supported SCF cycle was withheld.",
    "step_limit": "The optimizer reached its maximum step count.",
    "bfgs_history": "A BFGS history failure was reported. Do not infer a relaxed structure.",
    "bfgs_conflict": "Inconsistent BFGS evidence. Check the final geometry and optimizer messages.",
    "bfgs_unconfirmed": "Ionic convergence could not be verified.",
    "stress_inconsistent": "The printed stress units or pressure disagree. Affected stress values were withheld.",
    "missing_dimensions": "No complete atom and type counts were reported.",
}


def _limit():
    return invalid("record_limit", "PWSCF output exceeds the cycle, iteration or atomic force budget.")


@dataclass(slots=True)
class Run:
    target_pressure: float | None = None
    version: str | None = None
    settings: dict = field(default_factory=dict)
    cycles: list[Cycle] = field(default_factory=list)
    diagnostics: set[str] = field(default_factory=set)
    job_done: bool = False
    bfgs: bool = False
    bfgs_end: bool = False
    optimum_cycle: int | None = None
    optimization_steps: int | None = None
    final_kind: str | None = None
    optimization_value: float | None = None
    limits: dict | None = None
    checks: list[dict] = field(default_factory=list)
    final_scf_announced: bool = False
    final_volume: float | None = None
    optimization_consistent: bool | None = None
    iterations: int = 0
    force_rows: int = 0

    @property
    def last(self) -> Cycle | None:
        return self.cycles[-1] if self.cycles else None

    def _setting(self, name: str, raw: str) -> None:
        parts = raw.split()
        if not parts:
            raise invalid("pw_setting", "A PWSCF setting has no value.")
        if name in _INTEGERS:
            key, maximum = _INTEGERS[name]
            value = integer(parts[0], maximum)
            if key == "reported_k_point_count":
                match = _K_POINTS.fullmatch(raw.strip())
                if not match:
                    raise invalid("pw_setting", "Unexpected PWSCF k-point count or occupation suffix.")
                if match[2]:
                    number(match[2], minimum=0)
            elif len(parts) != 1:
                raise invalid("pw_setting", "Unexpected text following a PWSCF count.")
        else:
            key = _SETTINGS[name]
            if key.endswith("cutoff_Ry") and parts[1:] != ["Ry"]:
                raise invalid("pw_setting_units", "Expected a PWSCF cutoff in Ry.")
            if key == "scf_threshold_Ry" and len(parts) != 1:
                raise invalid("pw_setting_units", "Unexpected units for a PWSCF SCF threshold.")
            if key == "electron_count":
                match = _ELECTRONS.fullmatch(raw.strip())
                if not match:
                    raise invalid("pw_setting", "Unexpected PWSCF electron count.")
                if match[2] and abs(number(match[2], minimum=0) + number(match[3], minimum=0)
                                    - number(match[1])) > 0.015001:
                    raise invalid("pw_setting_conflict", "Spin electron counts disagree with the reported total.")
            value = positive(parts[0])
        if self.settings.get(key, value) != value and (
            key in ("atom_count", "type_count", "electron_count") or not self.bfgs_end
        ):
            raise invalid("pw_setting_conflict", "Conflicting settings in the PWSCF run.")
        self.settings[key] = value

    def _optimization(self, line: str) -> bool:
        if line == "BFGS Geometry Optimization":
            if self.bfgs:
                self.diagnostics.add("bfgs_conflict")
            self.bfgs = True
        elif line == "End of BFGS Geometry Optimization":
            if not self.bfgs or self.bfgs_end:
                self.diagnostics.add("bfgs_conflict")
            self.bfgs_end = True
        elif match := _BFGS.fullmatch(line):
            cycle = integer(match[1], _MAX_CYCLES)
            steps = integer(match[2], _MAX_CYCLES, minimum=0)
            if (not self.bfgs or self.bfgs_end or self.optimum_cycle is not None
                    or cycle != len(self.cycles) or steps > cycle):
                self.diagnostics.add("bfgs_conflict")
            self.optimum_cycle, self.optimization_steps = cycle, steps
        elif line.lower().startswith("bfgs converged"):
            self.diagnostics.add("bfgs_conflict")
        elif line.startswith("(criteria:"):
            if self.limits or not self.optimum_cycle or self.bfgs_end:
                self.diagnostics.add("bfgs_conflict")
            self.limits = criteria(line)
        elif line.lower().startswith(("final scf calculation at", "a final scf calculation at")):
            if self.final_scf_announced or not self.bfgs_end or self.optimum_cycle != len(self.cycles):
                self.diagnostics.add("bfgs_conflict")
            self.final_scf_announced = True
        elif self.final_scf_announced and line.startswith("unit-cell volume"):
            match = _VOLUME.fullmatch(line)
            if not match or self.final_volume is not None or self.optimum_cycle != len(self.cycles):
                raise invalid("pw_final_volume", "Expected one final SCF volume in cubic bohr.")
            self.final_volume = positive(match[1])
        elif match := _FINAL.fullmatch(line):
            if not self.bfgs_end or self.final_kind is not None:
                self.diagnostics.add("bfgs_conflict")
            self.final_kind, self.optimization_value = match[1], number(match[2])
        elif line.startswith(("Final energy", "Final enthalpy")):
            raise invalid("pw_final_units", "Expected a final energy or enthalpy in Ry.")
        elif "maximum number of steps has been reached" in line.lower():
            self.diagnostics.add("step_limit")
        elif "history already reset at previous step" in line.lower():
            self.diagnostics.add("bfgs_history")
        else:
            return False
        return True

    def observe(self, reader: Output, line: str) -> None:
        if line.startswith("Program PWSCF"):
            if self.version:
                raise invalid("pw_multiple_runs", "Separate concatenated PWSCF runs before inspection.")
            if not (match := _BANNER.fullmatch(line)):
                raise invalid("pw_version", "Unsupported or missing PWSCF version banner.")
            self.version = match[1]
            return
        if self.job_done:
            if line == "JOB DONE." or line.startswith(("Self-consistent Calculation", "iteration #", "! total energy")):
                raise invalid("pw_multiple_runs", "Unexpected PWSCF records after the completion marker.")
            if line.strip("=- "):
                self.diagnostics.add("unexpected_footer")
            return
        if not self.version:
            if line in ("Self-consistent Calculation", "JOB DONE.") or line.startswith(("! total energy", "iteration #")):
                raise invalid("pw_banner", "Expected a PWSCF version banner before calculation evidence.")
            return
        if line == "JOB DONE.":
            self.job_done = True
            return
        low = line.lower()
        if line.startswith(("Maximum CPU time exceeded", "Maximum wall time exceeded")):
            self.diagnostics.add("walltime")
        elif line.startswith(("Error in routine", "MPI_ABORT", "SIGSEGV", "Calculation stopped", "stopping ...")):
            self.diagnostics.add("execution_error")
        elif low in ("band structure calculation", "non-scf calculation", "non-scf calculation of bands",
                              "non-self-consistent calculation", "end of band structure calculation"):
            self.diagnostics.add("non_scf")
        elif low.startswith(("molecular dynamics", "entering dynamics", "damped dynamics", "verlet dynamics")):
            self.diagnostics.add("unsupported_dynamics")
        elif low.startswith((
            "using berry phase electric field", "electric field correction", "electric enthalpy",
            "dipole correction", "external electric field", "saw-like potential", "electric dipole",
        )):
            self.diagnostics.add("electric_field")
        elif low.startswith((
            "exx ", "exx:", "calculation (exx)", "the conduction fermi energy", "est. exchange err",
        )):
            self.diagnostics.add("unsupported_electronic")
        elif self._optimization(line):
            return
        elif line == "Self-consistent Calculation":
            if len(self.cycles) >= _MAX_CYCLES:
                raise _limit()
            if self.optimum_cycle and (not self.bfgs_end or not self.final_kind):
                self.diagnostics.add("bfgs_conflict")
            self.cycles.append(Cycle(len(self.cycles) + 1, self.settings.copy()))
        elif line.startswith((
            "number of ", "kinetic-energy cutoff", "charge density cutoff", "scf convergence threshold",
            "convergence threshold",
        )):
            name, _, value = line.partition("=")
            name = name.strip()
            if name in _INTEGERS or name in _SETTINGS:
                self._setting(name, value)
        elif line.startswith("iteration #"):
            if self.last is None:
                raise invalid("pw_scf_sequence", "Iteration outside a supported self-consistency cycle.")
            if self.iterations >= MAX_ITERATIONS:
                raise _limit()
            self.last.add_iteration(line)
            self.iterations += 1
        elif line == "End of self-consistent calculation":
            if self.last is None:
                raise invalid("pw_scf_sequence", "SCF end marker without a corresponding cycle.")
            self.last.end()
        elif line.startswith("Forces acting on atoms"):
            if self.last is None:
                raise invalid("pw_force_header", "Atomic forces outside a supported self-consistency cycle.")
            self.force_rows += self.last.settings.get("atom_count", 0)
            if self.force_rows > _MAX_FORCE_ROWS:
                raise _limit()
            self.last.add_forces(reader, line)
        elif line.startswith("total stress"):
            if self.last is None:
                raise invalid("pw_stress_header", "Stress outside a supported self-consistency cycle.")
            self.last.add_stress(reader, line)
        elif line.startswith(_SCF_LINES) or (line.startswith("c_bands:") and "not converged" in line):
            if self.last is not None and "non_scf" not in self.diagnostics:
                self.last.observe(line)
            elif line.startswith("! total energy"):
                self.diagnostics.add("unbound_total")
        elif low.startswith((
            "!", "total energy =", "end of self-consistent", "convergence not", "convergence has",
            "self-consistent calculation", "iteration #", "forces acting on atoms", "total stress",
            "final enthalpy", "final energy", "estimated scf accuracy", "the fermi energy",
        )) or _ORPHAN.fullmatch(line):
            raise invalid("pw_scf_format", "Malformed or misplaced PWSCF evidence.")

    def finish(self) -> None:
        if not self.version:
            raise invalid("pw_banner", "Expected one PWSCF version banner.")
        if not self.job_done:
            self.diagnostics.add("no_job_done")
        if not self.cycles:
            self.diagnostics.add("no_cycle")
        if any(not self.settings.get(k) for k in ("atom_count", "type_count")):
            self.diagnostics.add("missing_dimensions")
        for cycle in self.cycles:
            if not cycle.settings.get("atom_count") or not cycle.settings.get("type_count"):
                self.diagnostics.add("missing_dimensions")
            if cycle.forces and not cycle.forces.consistent:
                self.diagnostics.add("force_mask_possible")
            if cycle.iterations and cycle.iterations[-1].eigenvalue_warnings:
                self.diagnostics.add("final_eigenvalue_warning")
            if cycle.failed:
                self.diagnostics.add("scf_not_converged")
            if cycle.electronic == "unknown":
                self.diagnostics.add("scf_unconfirmed")
            if cycle.total is None:
                self.diagnostics.add("no_marked_energy")
            if cycle.stress_seen and cycle.stress is None:
                self.diagnostics.add("stress_inconsistent")
        if self.optimum_cycle and self.diagnostics & {"bfgs_history", "step_limit"}:
            self.diagnostics.add("bfgs_conflict")
        if not self.bfgs and len(self.cycles) > 1:
            self.diagnostics.add("unsupported_dynamics")
        if self.bfgs:
            self._check_geometry()
            if self.ionic == "unknown":
                self.diagnostics.add("bfgs_unconfirmed")

    def _check_geometry(self) -> None:
        if not self.optimum_cycle or not self.bfgs_end or not self.final_kind or not self.limits:
            self.diagnostics.add("bfgs_unconfirmed")
            return
        extra = len(self.cycles) - self.optimum_cycle
        variable = self.limits["cell_pressure_kbar"] is not None
        if variable != (self.final_kind == "enthalpy") or extra not in (0, 1):
            self.diagnostics.add("bfgs_conflict")
            return
        if (variable or self.final_scf_announced) and not extra:
            self.diagnostics.add("final_scf_unconfirmed")
        if extra and not self.final_scf_announced:
            self.diagnostics.add("bfgs_conflict")
        self.optimization_consistent = energy_consistent(
            self.cycles[self.optimum_cycle - 1].total, self.optimization_value,
            self.target_pressure if variable else 0.0, self.final_volume,
        )
        if self.optimization_consistent is False:
            self.diagnostics.add("optimization_energy_conflict")
        if variable and self.target_pressure and self.final_volume is None:
            self.diagnostics.add("final_volume_missing")
        for cycle in self.cycles[self.optimum_cycle - 1:]:
            self.checks.append(screen(cycle, self.limits, self.target_pressure, self.diagnostics))

    @property
    def completed(self) -> str:
        if self.diagnostics & {"execution_error", "walltime"}:
            return "not_converged"
        return "converged" if self.job_done and "unexpected_footer" not in self.diagnostics else "unknown"

    @property
    def electronic(self) -> str:
        if self.last is None:
            return "not_applicable" if "non_scf" in self.diagnostics else "unknown"
        return self.last.electronic

    @property
    def ionic(self) -> str:
        if self.diagnostics & {
            "bfgs_conflict", "unsupported_dynamics", "unsupported_electronic", "unbound_total", "electric_field",
        }:
            return "unknown"
        if self.diagnostics & {"step_limit", "bfgs_history"}:
            return "not_converged"
        if self.bfgs:
            if self.diagnostics & {
                "optimization_energy_conflict", "final_volume_missing",
                "bfgs_unconfirmed", "pressure_target_missing", "pressure_unconfirmed", "force_unconfirmed",
                "force_mask_possible", "final_scf_unconfirmed", "non_scf", "missing_dimensions",
            }:
                return "unknown"
            if "pressure_outside_tolerance" in self.diagnostics:
                return "not_converged"
            if (self.bfgs_end and self.optimum_cycle and self.final_kind and self.completed == "converged"
                    and all(c.electronic == "converged" and c.total is not None for c in self.cycles)):
                return "converged"
            return "unknown"
        if self.completed == "converged" and (
            (len(self.cycles) == 1 and self.electronic == "converged") or "non_scf" in self.diagnostics
        ):
            return "not_applicable"
        return "unknown"

    def metadata(self, identity: dict) -> dict:
        evidence = []
        if self.job_done:
            evidence.append("job_done")
        if self.last:
            if self.last.ended:
                evidence.append("last_scf_end")
            if self.last.converged:
                evidence.append("last_scf_converged")
            if self.last.failed:
                evidence.append("last_scf_failed")
        if self.optimum_cycle:
            evidence.append("bfgs_convergence_marker")
        if self.bfgs_end:
            evidence.append("bfgs_end")
        diagnostics = sorted(self.diagnostics)
        convergence = ConvergenceAssessment(
            electronic=self.electronic, ionic=self.ionic, completed=self.completed,
            evidence=evidence, warnings=diagnostics,
        )
        return {
            "engine": "qe", "program": "PWSCF", "program_version": self.version,
            "source_files": [identity],
            "conversion": {"eV_per_Ry": RY_EV, "angstrom_per_bohr": BOHR_A, "constants": "CODATA_2022"},
            "target_pressure_kbar": self.target_pressure,
            "job_done": self.job_done, "bfgs_observed": self.bfgs, "cycle_count": len(self.cycles),
            "iteration_count": self.iterations,
            "convergence": convergence.model_dump(mode="json"), "diagnostics": diagnostics,
        }

    def summary(self, identity: dict) -> dict:
        # The last electronic total, BFGS final energy and BFGS final enthalpy
        # refer to distinct printed records. Never substitute one for another.
        last = self.last
        valid = (
            last and self.completed == "converged" and self.electronic == "converged"
            and self.ionic in {"converged", "not_applicable"}
            and not self.diagnostics.intersection({
                "non_scf", "unsupported_dynamics", "unbound_total", "electric_field", "missing_dimensions",
                "scf_not_converged", "scf_unconfirmed", "no_marked_energy", "final_eigenvalue_warning",
            })
        )
        total = last.total if valid else None
        return {
            **self.metadata(identity),
            "layout_version": "qe-inspection-1",
            "last_cycle": last.row() if last else None,
            "final_scf_energy_Ry": total,
            "final_scf_energy_eV": total * RY_EV if total is not None else None,
            "optimization": {
                "reported_criteria": self.limits,
                "geometry_checks": self.checks,
                "final_scf_announced": self.final_scf_announced,
                "final_scf_volume_bohr3": self.final_volume,
                "optimization_value_consistent": self.optimization_consistent,
                "reported_scf_cycles": self.optimum_cycle,
                "reported_bfgs_steps": self.optimization_steps,
                "reported_final_energy_Ry": self.optimization_value if self.final_kind == "energy" else None,
                "reported_final_enthalpy_Ry": self.optimization_value if self.final_kind == "enthalpy" else None,
            } if self.bfgs else None,
        }

    def warnings(self) -> list[str]:
        return [_DIAGNOSTICS[key] for key in sorted(self.diagnostics)]

    def status(self) -> Status:
        if not self.cycles:
            return Status.UNKNOWN
        return Status.PARTIAL if self.diagnostics else Status.OK


def parse(reader: Output, target_pressure: float | None = None) -> Run:
    run = Run(target_pressure=target_pressure)
    while (line := reader.line()) is not None:
        if line:
            stripped = line.strip()
            if not stripped:
                continue
            clean = (
                stripped
                if ("  " not in stripped and "\t" not in stripped and "\r" not in stripped and "\f" not in stripped and "\v" not in stripped)
                else " ".join(stripped.split())
            )
            run.observe(reader, clean)
    run.finish()
    return run
