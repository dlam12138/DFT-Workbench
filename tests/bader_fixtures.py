"""Synthetic, independently parameterized ACF.dat and VASP geometry examples."""

from __future__ import annotations

import math

SITES = [(5, 5, 5), (5.7, 5.5, 5), (4.3, 5.5, 5)]
GEOMETRY = """private-structure-tag
1
10 0 0
0 10 0
0 0 10
O H
1 2
Direct
0.50 0.50 0.50
0.57 0.55 0.50
0.43 0.55 0.50
"""
MATCH_ARGS = {"source": "CONTCAR", "length_unit": "angstrom", "density_kind": "electron_density"}


def acf(
    charge=(6.2, 0.8, 0.9), volume=(500, 250, 249), sites=SITES, *, unit=1, vacuum=0.1,
    vacuum_volume=1, total=None, precision=6, footer=True,
):
    lines = ["    #         X    Y    Z   CHARGE    MIN DIST   ATOMIC VOL", "-" * 73]
    for i, (point, q, v) in enumerate(zip(sites, charge, volume, strict=True), 1):
        row = [*(x / unit for x in point), q, 0.4 / unit, v / unit**3]
        lines.append(f"{i:5d}  " + "  ".join(f"{x:.{precision}f}" for x in row))
    lines.append("-" * 73)
    if footer:
        lines.extend([f" VACUUM CHARGE: {vacuum:.6f}", f" VACUUM VOLUME: {vacuum_volume / unit**3:.6f}"])
    if total is None:
        total = math.fsum(charge) + vacuum
    lines.append(f" NUMBER OF ELECTRONS: {total:.6f}")
    return "\n".join(lines) + "\n"
