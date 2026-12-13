"""Synthetic trajectory fixtures for fixed and repeated cells."""

from __future__ import annotations

TITLE = "test-trajectory-private-title"
CUBE = "1 0 0\n0 1 0\n0 0 1"
START = [(0.9, 0, 0), (0.5, 0, 0)]
MIDDLE = [(0.1, 0, 0), (0.6, 0, 0)]
END = [(0.4, 0, 0), (0.6, 0, 0)]


def xdatcar(
    frames=(START, MIDDLE, END), *, group="H He\n1 1", lattice=CUBE, scale="10",
    numbers=None, repeated=False, lattices=None, labels=None,
):
    lines = []
    for i, frame in enumerate(frames):
        if i == 0 or repeated or lattices:
            lines.extend([TITLE, scale, lattices[i] if lattices else lattice, group])
        number = numbers[i] if numbers else i + 1
        lines.append(f" Direct configuration=      {number}")
        for j, site in enumerate(frame):
            fields = [f"{v:.8f}" for v in site]
            if labels:
                fields.append(labels[j])
            lines.append("  ".join(fields))
    return "\n".join(lines) + "\n"
