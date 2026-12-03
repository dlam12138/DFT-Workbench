"""vasprun.xml reader using pymatgen's structured parser when available."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ....core.errors import ErrorCode, WorkbenchError
from .outcar import is_safe_version_token
from .util import jsonable


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_vasprun(path: Path) -> dict[str, Any]:
    try:
        from pymatgen.io.vasp.outputs import Vasprun
    except ImportError:
        raise WorkbenchError(
            ErrorCode.PLUGIN_DEPENDENCY_MISSING, "pymatgen is required to parse vasprun.xml."
        ) from None
    try:
        run = Vasprun(
            str(path),
            parse_dos=False,
            parse_eigen=False,
            parse_projected_eigen=False,
            parse_potcar_file=False,
            exception_on_bad_xml=False,
        )
    except Exception:
        return {
            "status": "partial",
            "warnings": ["vasprun.xml could not be parsed by pymatgen; other files may still be usable."],
            "structures": [],
        }

    structures = getattr(run, "structures", []) or []
    serialized_structures = []
    selected_structures = structures if len(structures) <= 2 else [structures[0], structures[-1]]
    for structure in selected_structures:
        try:
            serialized_structures.append(
                {
                    "formula": structure.composition.formula.replace(" ", ""),
                    "atom_count": len(structure),
                    "lattice": [[float(value) for value in row] for row in structure.lattice.matrix],
                    "species": [site.species_string for site in structure],
                    "fractional_coordinates": [[float(value) for value in row] for row in structure.frac_coords],
                }
            )
        except (AttributeError, TypeError, ValueError):
            continue
    ionic_steps = getattr(run, "ionic_steps", []) or []
    serialized_steps = []
    for index, step in enumerate(ionic_steps):
        if not isinstance(step, dict):
            continue
        serialized_steps.append(
            {
                "ionic_step": index + 1,
                "free_energy_TOTEN_eV": _float_or_none(step.get("e_fr_energy")),
                "energy_without_entropy_eV": _float_or_none(step.get("e_wo_entrp")),
                "energy_sigma_to_zero_eV": _float_or_none(step.get("e_0_energy")),
            }
        )
    raw_version = getattr(run, "vasp_version", None)
    version = raw_version if is_safe_version_token(raw_version) else None
    return {
        "status": "ok",
        "vasp_version": version,
        "vasp_version_unrecognized": raw_version is not None and version is None,
        "final_energy_eV": float(run.final_energy) if getattr(run, "final_energy", None) is not None else None,
        "converged_electronic": getattr(run, "converged_electronic", None),
        "converged_ionic": getattr(run, "converged_ionic", None),
        "run_type": getattr(run, "run_type", None),
        "is_spin": getattr(run, "is_spin", None),
        "parameters": jsonable(getattr(run, "parameters", {})),
        "structures": serialized_structures,
        "ionic_steps": serialized_steps,
        "ionic_step_count": len(ionic_steps),
        "warnings": [],
    }
