"""Pure DOS selection and integration helpers for the analysis plugin."""

from __future__ import annotations

import math

ORBITAL_COMPONENTS: dict[str, tuple[str, ...]] = {
    "s": ("s",),
    "p": ("p", "px", "py", "pz"),
    "px": ("px",),
    "py": ("py",),
    "pz": ("pz",),
    "d": ("d", "dxy", "dyz", "dz2", "dxz", "dx2-y2"),
    "dxy": ("dxy",),
    "dyz": ("dyz",),
    "dz2": ("dz2",),
    "dxz": ("dxz",),
    "dx2-y2": ("dx2-y2",),
}


def canonical_orbital(value: str) -> str:
    lowered = value.lower()
    return {"x2-y2": "dx2-y2", "d_x2-y2": "dx2-y2", "d_z2": "dz2", "dz^2": "dz2"}.get(
        lowered, lowered
    )


def expand_orbitals(requested: list[str], available: list[str]) -> tuple[list[str], list[str]]:
    """Expand parent selectors into printed channels and report missing ones."""
    canonical_available = [canonical_orbital(item) for item in available]
    if len(set(canonical_available)) != len(canonical_available):
        raise ValueError("duplicate available orbitals")
    selectors = [canonical_orbital(item) for item in requested]
    if len(set(selectors)) != len(selectors) or any(item not in ORBITAL_COMPONENTS for item in selectors):
        raise ValueError("invalid orbital selector")
    expansions = [set(ORBITAL_COMPONENTS[item]) for item in selectors]
    for left_index, left in enumerate(expansions):
        if any(left & right for right in expansions[left_index + 1 :]):
            raise ValueError("overlapping orbital selectors")
    actual: list[str] = []
    missing: list[str] = []
    for selector, components in zip(selectors, expansions, strict=True):
        matched = [name for name in canonical_available if name in components]
        if matched:
            actual.extend(matched)
        else:
            missing.append(selector)
    return actual, missing


def finite_number(value: object) -> bool:
    return type(value) in {int, float} and math.isfinite(value)


def piecewise_linear_moments(
    energies: list[float], densities: list[float], e_min: float, e_max: float
) -> tuple[float, float, int, int, str | None]:
    """Integrate a sampled spectrum with exact moments for linear segments.

    Returns M0, M1, the number of original samples in the closed window, the
    number of clipped/interior intervals, and a fixed null-result reason.
    """
    if (
        not finite_number(e_min)
        or not finite_number(e_max)
        or e_min >= e_max
        or len(energies) != len(densities)
        or len(energies) < 2
        or any(not finite_number(value) for value in energies)
        or any(not finite_number(value) for value in densities)
        or any(right <= left for left, right in zip(energies, energies[1:], strict=False))
        or e_min < energies[0]
        or e_max > energies[-1]
    ):
        raise ValueError("invalid integration window or spectrum")

    inside = [index for index, energy in enumerate(energies) if e_min <= energy <= e_max]

    def interpolate(x: float) -> float:
        lo = 0
        hi = len(energies) - 1
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if energies[mid] <= x:
                lo = mid
            else:
                hi = mid
        if x == energies[lo]:
            return float(densities[lo])
        if x == energies[hi]:
            return float(densities[hi])
        width = energies[hi] - energies[lo]
        ratio = (x - energies[lo]) / width
        return float(densities[lo] + ratio * (densities[hi] - densities[lo]))

    knots_x: list[float] = []
    knots_y: list[float] = []
    if not inside:
        knots_x = [e_min, e_max]
        knots_y = [interpolate(e_min), interpolate(e_max)]
    else:
        if energies[inside[0]] > e_min:
            knots_x.append(e_min)
            knots_y.append(interpolate(e_min))
        for index in inside:
            knots_x.append(energies[index])
            knots_y.append(float(densities[index]))
        if energies[inside[-1]] < e_max:
            knots_x.append(e_max)
            knots_y.append(interpolate(e_max))
    if any(not math.isfinite(value) for value in knots_y):
        raise ValueError("non-finite interpolation")
    if any(value < 0.0 for value in knots_y):
        return 0.0, 0.0, len(inside), max(0, len(knots_x) - 1), "negative_density"

    m0_parts: list[float] = []
    m1_parts: list[float] = []
    for x0, x1, rho0, rho1 in zip(knots_x[:-1], knots_x[1:], knots_y[:-1], knots_y[1:], strict=True):
        width = x1 - x0
        if width <= 0:
            raise ValueError("non-increasing clipped spectrum")
        m0_parts.append(width * (rho0 + rho1) / 2.0)
        m1_parts.append(width * ((2.0 * x0 + x1) * rho0 + (x0 + 2.0 * x1) * rho1) / 6.0)
    m0 = math.fsum(m0_parts)
    m1 = math.fsum(m1_parts)
    if not math.isfinite(m0) or not math.isfinite(m1):
        raise ValueError("non-finite moments")
    if m0 == 0.0:
        return m0, m1, len(inside), len(m0_parts), "zero_weight"
    center = m1 / m0
    if not math.isfinite(center):
        raise ValueError("non-finite center")
    return m0, m1, len(inside), len(m0_parts), None


__all__ = [
    "ORBITAL_COMPONENTS",
    "canonical_orbital",
    "expand_orbitals",
    "finite_number",
    "piecewise_linear_moments",
]
