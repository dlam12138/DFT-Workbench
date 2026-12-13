"""Cross-check printed BFGS evidence without assuming pressure or constraints."""

from __future__ import annotations

import math
import re

from .cycles import Cycle
from .reader import invalid
from .records import NUMBER, STRESS_KBAR, positive

_CRITERIA = re.compile(
    rf"\(criteria: energy < ({NUMBER})\s*Ry, force < ({NUMBER})\s*Ry/Bohr"
    rf"(?:, cell < ({NUMBER})\s*kbar)?\)"
)


def criteria(line: str) -> dict:
    match = _CRITERIA.fullmatch(line)
    if not match:
        raise invalid("pw_criteria", "Expected BFGS criteria in Ry, Ry/Bohr and optional kbar.")
    return {
        "energy_change_Ry": positive(match[1]),
        "force_component_Ry_per_bohr": positive(match[2]),
        "cell_pressure_kbar": positive(match[3]) if match[3] else None,
    }


def _below(value: float, tolerance: float, uncertainty: float) -> bool | None:
    # Avoid a pass or fail decision when printed precision straddles the threshold.
    if value + uncertainty < tolerance:
        return True
    if value - uncertainty >= tolerance:
        return False
    return None


def screen(
    cycle: Cycle, limits: dict, target: float | None, diagnostics: set[str],
) -> dict:
    """Compare raw force components and scalar pressure at one geometry.

    PWSCF may mask fixed coordinates *after* printing site forces. A large
    unmasked component alone cannot disprove constrained convergence.
    """
    usable = cycle.electronic == "converged" and cycle.total is not None
    forces = cycle.forces if usable else None
    maximum = forces.max_component if forces else None
    checked = _below(maximum, limits["force_component_Ry_per_bohr"], 5e-9) if maximum is not None else None
    if checked is not True:
        diagnostics.add("force_unconfirmed")
    pressure = cycle.stress["pressure_kbar"] if cycle.stress and usable else None
    difference = None
    within = None
    cell = limits["cell_pressure_kbar"]
    if cell is not None:
        if target is None:
            diagnostics.add("pressure_target_missing")
        elif pressure is not None:
            difference = abs(pressure - target)
            within = _below(difference, cell, 0.005)
        if within is False:
            diagnostics.add("pressure_outside_tolerance")
        elif within is None and target is not None:
            diagnostics.add("pressure_unconfirmed")
    return {
        "cycle_index": cycle.index,
        "maximum_force_component_Ry_per_bohr": maximum,
        "force_components_below_limit": checked,
        "pressure_kbar": pressure,
        "absolute_pressure_difference_kbar": difference,
        "pressure_within_limit": within,
    }

def energy_consistent(
    total: float | None, final: float | None, target: float | None, volume: float | None,
) -> bool | None:
    """Check the BFGS value against the optimization cycle, never a later SCF."""
    if total is None or final is None or target is None or (target and volume is None):
        return None
    pv = target * volume / STRESS_KBAR if target else 0.0
    # SCF F*.8 and BFGS F*.10, volume F*.4, plus unit-conversion roundoff.
    tolerance = 5.1e-9 + abs(target) * 5e-5 / STRESS_KBAR + abs(pv) * 2e-5
    return abs(math.fsum((final, -total, -pv))) <= tolerance + math.ulp(total) + math.ulp(final)
