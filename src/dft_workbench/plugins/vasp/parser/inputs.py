"""INCAR, KPOINTS, POSCAR/CONTCAR, and POTCAR metadata readers."""

from __future__ import annotations

import importlib.metadata
import math
import re
from pathlib import Path
from typing import Any

from ....core.models import Structure
from .util import jsonable

__all__ = [
    "parse_incar",
    "parse_incar_text",
    "parse_kpoints",
    "parse_kpoints_text",
    "parse_potcar_metadata",
    "parse_structure",
    "parse_structure_text",
    "pymatgen_version",
]


def pymatgen_version() -> str:
    try:
        return importlib.metadata.version("pymatgen")
    except importlib.metadata.PackageNotFoundError:
        return "missing"


def parse_structure(path: Path) -> Structure:
    return parse_structure_text(path.read_text(encoding="utf-8"), source_name=path.name)


def parse_structure_text(text: str, *, source_name: str = "POSCAR") -> Structure:
    from pymatgen.io.vasp.inputs import Poscar

    poscar = Poscar.from_str(text)
    structure = poscar.structure
    return Structure(
        formula=structure.composition.formula.replace(" ", ""),
        atom_count=len(structure),
        lattice=[[float(value) for value in row] for row in structure.lattice.matrix],
        species=[site.species_string for site in structure],
        fractional_coordinates=[[float(value) for value in row] for row in structure.frac_coords],
        cartesian_coordinates=[[float(value) for value in row] for row in structure.cart_coords],
        coordinate_system="fractional",
        source_file=source_name,
    )


def parse_incar(path: Path) -> dict[str, Any]:

    return parse_incar_text(path.read_text(encoding="utf-8"))


def parse_incar_text(text: str) -> dict[str, Any]:
    from pymatgen.io.vasp.inputs import Incar

    return jsonable(dict(Incar.from_str(text)))


def parse_kpoints(path: Path) -> dict[str, Any]:

    return parse_kpoints_text(path.read_text(encoding="utf-8"))


def parse_kpoints_text(text: str) -> dict[str, Any]:
    from pymatgen.io.vasp.inputs import Kpoints

    kpoints = Kpoints.from_str(text)
    style = getattr(kpoints.style, "name", str(kpoints.style))
    result = {
        "comment": kpoints.comment,
        "style": style,
        "num_kpts": kpoints.num_kpts,
        "kpts": jsonable(kpoints.kpts),
        "kpts_shift": jsonable(kpoints.kpts_shift),
        "kpts_weights": jsonable(getattr(kpoints, "kpts_weights", None)),
        "coord_type": getattr(kpoints, "coord_type", None),
    }
    result["endpoints"] = _line_mode_endpoints(text, result)
    return result


def _line_mode_endpoints(text: str, parsed: dict[str, Any]) -> list[dict[str, Any]]:
    lines = text.splitlines()
    if len(lines) < 4 or "line" not in lines[2].lower():
        return []
    try:
        points_per_segment = int(lines[1].strip())
    except ValueError:
        return []
    if points_per_segment < 1:
        return []
    endpoints: list[dict[str, Any]] = []
    for raw in lines[4:]:
        stripped = raw.strip()
        if not stripped:
            continue
        coordinates, separator, label = stripped.partition("!")
        if not separator:
            coordinates, separator, label = stripped.partition("#")
        fields = coordinates.split()
        if len(fields) < 3:
            continue
        try:
            xyz = [float(item) for item in fields[:3]]
        except ValueError:
            continue
        if any(not math.isfinite(item) for item in xyz):
            continue
        endpoints.append({"coordinates": xyz, "label": label.strip()[:128] if separator else ""})
        if len(endpoints) > 512:
            raise ValueError("KPOINTS contains too many line-mode endpoints")
    if len(endpoints) < 2 or len(endpoints) % 2:
        return []
    return [
        {
            "segment_index": index // 2 + 1,
            "start": endpoints[index],
            "end": endpoints[index + 1],
            "points": points_per_segment,
        }
        for index in range(0, len(endpoints), 2)
    ]


def parse_potcar_metadata(path: Path) -> dict[str, Any]:
    """Read only TITEL/ENMAX metadata; never return or copy POTCAR body text."""
    titles: list[str] = []
    enmax: list[float] = []
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as handle:
            for line in handle:
                # VASP indents TITEL/ENMAX inside POTCAR; matching the raw line
                # silently produced empty metadata for real files.
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith("TITEL"):
                    _, separator, value = stripped.partition("=")
                    if separator and value.strip():
                        titles.append(value.strip())
                elif stripped.startswith("ENMAX"):
                    match = re.search(r"ENMAX\s*=\s*([0-9.]+)", stripped)
                    if match:
                        enmax.append(float(match.group(1)))
    except OSError:
        return {"status": "unreadable", "titel": [], "enmax": [], "max_enmax": None}
    return {
        "status": "ok" if titles else "unknown",
        "titel": titles,
        "enmax": enmax,
        "max_enmax": max(enmax) if enmax else None,
    }
