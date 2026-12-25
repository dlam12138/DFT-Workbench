"""Per-cell harmonic oscillator and single-molecule ideal-gas partition functions."""

from __future__ import annotations

import math

# Defining SI constants. The atomic mass constant is the 2022 CODATA value.
_BOLTZMANN_J_K = 1.380649e-23
_PLANCK_J_S = 6.62607015e-34
_SPEED_OF_LIGHT_M_S = 299792458.0
_MASS_KG = 1.66053906892e-27
KB_EV_K = _BOLTZMANN_J_K / 1.602176634e-19
CM_INV_TO_EV = _PLANCK_J_S * _SPEED_OF_LIGHT_M_S * 100.0 / 1.602176634e-19


def _oscillator(quantum_eV: float, thermal_eV: float) -> tuple[float, float, float]:
    """Thermal energy above ZPE, entropy and constant-volume heat capacity."""
    if not thermal_eV:
        return 0.0, 0.0, 0.0
    x = quantum_eV / thermal_eV
    if x > 700.0:
        return 0.0, 0.0, 0.0
    # Avoid subtracting nearly equal numbers at low frequency, or losing the
    # small entropy contribution to log(1) at high frequency.
    occupation_term = x / math.expm1(x)
    denominator = -math.expm1(-x)
    log_term = math.log(denominator) if x < 1 else math.log1p(-math.exp(-x))
    return (
        thermal_eV * occupation_term,
        KB_EV_K * (occupation_term - log_term),
        KB_EV_K * math.exp(-x) * (x / denominator) ** 2,
    )


def harmonic_entropy(quanta_eV: list[float], temperature: float) -> float:
    if not quanta_eV or not all(math.isfinite(value) and value > 0 for value in quanta_eV):
        raise ValueError("Harmonic quanta must be positive.")
    thermal = KB_EV_K * temperature
    if not thermal:
        return 0.0
    return math.fsum(_oscillator(value, thermal)[1] for value in quanta_eV)


def harmonic_terms(
    quanta_eV: list[float],
    temperature: float,
    *,
    entropy_floor_eV: float | None = None,
) -> dict[str, float]:
    if not quanta_eV or not all(math.isfinite(value) and value > 0 for value in quanta_eV):
        raise ValueError("Harmonic quanta must be positive.")
    if entropy_floor_eV is not None and (not math.isfinite(entropy_floor_eV) or entropy_floor_eV <= 0):
        raise ValueError("Entropy floor must be positive and finite.")
    thermal = KB_EV_K * temperature
    zpe = 0.5 * math.fsum(quanta_eV)
    energy, raw_entropy, heat = map(math.fsum, zip(
        *(_oscillator(value, thermal) for value in quanta_eV), strict=True
    ))
    if entropy_floor_eV is not None and thermal:
        entropy = math.fsum(_oscillator(max(value, entropy_floor_eV), thermal)[1] for value in quanta_eV)
    else:
        entropy = raw_entropy
    return {
        "zpe_eV": zpe,
        "thermal_vibrational_energy_eV": energy,
        "vibrational_internal_energy_eV": zpe + energy,
        "vibrational_entropy_eV_per_K": entropy,
        "vibrational_heat_capacity_eV_per_K": heat,
        "vibrational_TS_eV": temperature * entropy,
        "vibrational_helmholtz_eV": zpe + energy - temperature * entropy,
    }


def gas_terms(
    vibrations: dict[str, float],
    geometry: dict,
    temperature: float,
    pressure_pa: float,
    symmetry_number: int,
    degeneracy: int,
) -> dict[str, float]:
    """Classical rotation, translation and ground-state electronic multiplicity."""
    kbt = KB_EV_K * temperature
    kbt_j = _BOLTZMANN_J_K * temperature
    translation = (
        1.5 * math.log(2 * math.pi * geometry["mass_u"] * _MASS_KG * kbt_j / _PLANCK_J_S**2)
        + math.log(kbt_j / pressure_pa)
    )
    # Rotation factors use the moment in u Å², converted to kg m².
    factor = 8 * math.pi**2 * kbt_j * _MASS_KG * 1e-20 / _PLANCK_J_S**2
    if geometry["rotation_rank"] == 2:
        rotation = math.log(factor * geometry["linear_moment_u_A2"]) - math.log(symmetry_number)
        rotational_dof = 2
    else:
        rotation = 0.5 * (
            math.log(math.pi) + 3 * math.log(factor) + math.log(geometry["moment_product_u3_A6"])
        ) - math.log(symmetry_number)
        rotational_dof = 3
    s_trans = KB_EV_K * (translation + 2.5)
    s_rot = KB_EV_K * (rotation + rotational_dof * 0.5)
    s_elec = KB_EV_K * math.log(degeneracy)
    entropy = math.fsum([s_trans, s_rot, s_elec, vibrations["vibrational_entropy_eV_per_K"]])
    enthalpy = vibrations["vibrational_internal_energy_eV"] + (2.5 + 0.5 * rotational_dof) * kbt
    return {
        "translational_energy_eV": 1.5 * kbt,
        "rotational_energy_eV": 0.5 * rotational_dof * kbt,
        "pV_eV": kbt,
        "translational_entropy_eV_per_K": s_trans,
        "rotational_entropy_eV_per_K": s_rot,
        "electronic_entropy_eV_per_K": s_elec,
        "total_entropy_eV_per_K": entropy,
        "enthalpy_correction_eV": enthalpy,
        "gibbs_correction_eV": enthalpy - temperature * entropy,
    }
