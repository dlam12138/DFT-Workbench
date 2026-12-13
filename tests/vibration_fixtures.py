"""Small synthetic normal-mode tables. No licensed potential data."""

from __future__ import annotations

import math

H2_SITES = [(-0.37, 0, 0), (0.37, 0, 0)]
H2_MODES = [
    (-1, 0, 0, 1, 0, 0), (0, -1, 0, 0, 1, 0), (0, 0, -1, 0, 0, 1),
    (1, 0, 0, 1, 0, 0), (0, 1, 0, 0, 1, 0), (0, 0, 1, 0, 0, 1),
]
GAS = dict(
    temperature_k=298.15, pressure_pa=100000, geometry="linear",
    symmetry_number=2, electronic_degeneracy=1, rigid_modes=[2, 3, 4, 5, 6],
)


def modes_text(
    quanta=(500, 3, 2, 0, -0.1, -0.2), *, sites=H2_SITES, vectors=H2_MODES, masses=(1.008,),
    counts=(2,), ibrion=5, repeat=False, completed=True, dof=None,
):
    header = [
        " vasp.6.4.3  arbitrary",
        " SYSTEM = never-copy-this-marker",
        f" NIONS = {len(sites)}",
        f" IBRION = {ibrion} ionic relax:",
        f" Degrees of freedom DOF = {len(quanta) if dof is None else dof}",
        " ions per type = " + " ".join(map(str, counts)),
        " POMASS = 1.008; ZVAL = 1.0",
    ]
    if masses:
        header.append(" POMASS = " + " ".join(map(str, masses)))
    header.append(" Eigenvectors and eigenvalues of the dynamical matrix")
    lines = []
    for i, energy in enumerate(quanta, start=1):
        f = abs(energy) / 4.135667696
        label = "f/i" if energy < 0 else "f"
        lines.extend([
            "", f" {i} {label} = {f:.6f} THz {f * 2 * math.pi:.6f} 2PiTHz"
            f" {f * 33.3564095198:.6f} cm-1 {abs(energy):.6f} meV",
            " X Y Z dx dy dz",
        ])
        for n, point in enumerate(sites):
            values = [*point, *vectors[i - 1][3 * n:3 * n + 3]]
            lines.append(" ".join(f"{v:.8f}" for v in values))
    output = [*header, *lines]
    if repeat:
        output.extend([" Eigenvectors after division by SQRT(mass)", *lines])
    if completed:
        output.append(" General timing and accounting informations for this job:")
    return "\n".join(output) + "\n"

def modes_with_defaults(**params):
    headers = " TITEL = never-copy-this-marker\n POMASS = 1.008; ZVAL = 1.0 mass and valenz\n"
    return (
        modes_text(**{"masses": (), **params})
        .replace(" POMASS = 1.008; ZVAL = 1.0\n", "")
        .replace(" NIONS =", headers + " NIONS =")
    )
