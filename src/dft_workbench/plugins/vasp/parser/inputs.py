"""INCAR, KPOINTS, POSCAR/CONTCAR, and POTCAR metadata readers."""

from __future__ import annotations

import importlib.metadata
import math
import re
import warnings
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from ....core.models import Structure
from .util import jsonable

__all__ = [
    "MissingSpeciesError",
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


class MissingSpeciesError(ValueError):
    """A POSCAR-style file supplies geometry but no reliable element labels."""

    def __init__(self, atom_count: int, lattice: list[list[float]]) -> None:
        super().__init__("Missing element labels.")
        self.atom_count = atom_count
        self.lattice = lattice


def parse_structure(path: Path) -> Structure:
    return parse_structure_text(path.read_text(encoding="utf-8"), source_name=path.name)


def parse_structure_text(text: str, *, source_name: str = "POSCAR") -> Structure:
    from pymatgen.io.vasp.inputs import BadPoscarWarning, Poscar

    # pymatgen assigns consecutive elements when it lacks names. Use its
    # explicit flag, since H and He can also be genuine input labels.
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message=r"^Elements in POSCAR cannot be determined\.", category=BadPoscarWarning
        )
        poscar = Poscar.from_str(text)
    structure = poscar.structure
    lattice = [[float(value) for value in row] for row in structure.lattice.matrix]
    if not poscar.true_names:
        raise MissingSpeciesError(len(structure), lattice)
    return Structure(
        formula=structure.composition.formula.replace(" ", ""),
        atom_count=len(structure),
        lattice=lattice,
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


def _strip_kpoints_comment(line: str) -> str:
    markers = [position for marker in ("!", "#") if (position := line.find(marker)) >= 0]
    return line[: min(markers)] if markers else line


def _pymatgen_kpoints_text(text: str) -> str:
    """Normalize comments and the G/M shorthand only for automatic numeric grids."""
    lines = text.splitlines()
    if len(lines) < 4:
        return text
    count_fields = _strip_kpoints_comment(lines[1]).split()
    mode_fields = _strip_kpoints_comment(lines[2]).split()
    try:
        count = int(count_fields[0])
    except (IndexError, ValueError):
        return text
    if len(count_fields) != 1 or count != 0 or not mode_fields:
        return text
    mode = mode_fields[0].casefold()
    if mode[0] not in {"g", "m"}:
        return text
    mesh_fields = _strip_kpoints_comment(lines[3]).split()
    if len(mesh_fields) != 3:
        return text
    try:
        if any(int(value) <= 0 for value in mesh_fields):
            return text
    except ValueError:
        return text

    # Keep the title verbatim and give pymatgen a clean view of the declared grid.
    lines[1] = _strip_kpoints_comment(lines[1])
    lines[2] = "Gamma" if mode[0] == "g" else "Monkhorst-Pack"
    lines[3] = _strip_kpoints_comment(lines[3])
    if len(lines) > 4:
        lines[4] = _strip_kpoints_comment(lines[4])
    return "\n".join(lines)


def parse_kpoints_text(text: str) -> dict[str, Any]:
    from pymatgen.io.vasp.inputs import Kpoints

    kpoints = Kpoints.from_str(_pymatgen_kpoints_text(text))
    style = getattr(kpoints.style, "name", str(kpoints.style))
    automatic_shift = None
    if style in {"Gamma", "Monkhorst"} and kpoints.num_kpts == 0:
        automatic_shift = _verified_automatic_shift(text, style)
    result = {
        "comment": kpoints.comment,
        "style": style,
        "num_kpts": kpoints.num_kpts,
        "kpts": jsonable(kpoints.kpts),
        "kpts_shift": automatic_shift if style in {"Gamma", "Monkhorst"} and kpoints.num_kpts == 0 else jsonable(kpoints.kpts_shift),
        "kpts_weights": jsonable(getattr(kpoints, "kpts_weights", None)),
        "coord_type": getattr(kpoints, "coord_type", None),
    }
    result["endpoints"] = _line_mode_endpoints(text, result)
    if style == "Gamma":
        result["unshifted_gamma_verified"] = automatic_shift is not None and all(value == 0 for value in automatic_shift)
    return result


def _verified_automatic_shift(text: str, style: str) -> list[float] | None:
    """Read a finite automatic-grid shift from the same KPOINTS content as pymatgen."""
    lines = text.splitlines()
    if len(lines) < 4:
        return None
    count_fields = _strip_kpoints_comment(lines[1]).split()
    style_fields = _strip_kpoints_comment(lines[2]).split()
    mesh_fields = _strip_kpoints_comment(lines[3]).split()
    try:
        count = int(count_fields[0])
    except (IndexError, ValueError):
        return None
    if len(count_fields) != 1 or count != 0:
        return None
    declared_style = " ".join(style_fields).casefold()
    if not declared_style or (style == "Gamma" and declared_style[0] != "g"):
        return None
    if style == "Monkhorst" and declared_style[0] != "m":
        return None
    if len(mesh_fields) != 3:
        return None
    try:
        if any(int(value) <= 0 for value in mesh_fields):
            return None
    except ValueError:
        return None

    shift_fields = _strip_kpoints_comment(lines[4]).split() if len(lines) > 4 else []
    if any(_strip_kpoints_comment(line).strip() for line in lines[5:]):
        return None
    if not shift_fields:
        return [0.0, 0.0, 0.0]
    if len(shift_fields) != 3:
        return None
    try:
        values = [Decimal(value) for value in shift_fields]
    except InvalidOperation:
        return None
    if any(not value.is_finite() for value in values):
        return None
    shift: list[float] = []
    for value in values:
        component = float(value)
        if not math.isfinite(component) or (not value.is_zero() and component == 0.0):
            return None
        shift.append(0.0 if value.is_zero() else component)
    return shift


def _line_mode_endpoints(text: str, parsed: dict[str, Any]) -> list[dict[str, Any]]:
    lines = text.splitlines()
    if len(lines) < 4 or parsed["style"] != "Line_mode":
        return []
    try:
        points_per_segment = int(_strip_kpoints_comment(lines[1]).strip())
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
        fields = coordinates.split(maxsplit=3)
        if len(fields) < 3:
            continue
        try:
            xyz = [float(item) for item in fields[:3]]
        except ValueError:
            continue
        if any(not math.isfinite(item) for item in xyz):
            continue
        if not separator and len(fields) == 4:
            label = fields[3]
        endpoints.append({"coordinates": xyz, "label": label.strip()[:128]})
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
