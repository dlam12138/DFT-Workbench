"""vasprun.xml reader using pymatgen's structured parser when available."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from ....core.errors import ErrorCode, WorkbenchError
from .outcar import is_safe_version_token
from .util import jsonable

_REPORTED_VASPRUN_CLASSES: WeakKeyDictionary[type, type] = WeakKeyDictionary()


def _reported_vasprun_class(base_cls: type) -> type:
    cached = _REPORTED_VASPRUN_CLASSES.get(base_cls)
    if cached is not None:
        return cached

    class ReportedVasprun(base_cls):
        def _parse_params(self, elem):
            # Some pymatgen versions look up *INCAR* on malformed numeric
            # vectors. Only during parameter conversion, deny path access on
            # this parser instance. Nested groups restore their caller's guard.
            original = self.filename
            try:
                self.filename = _NoInputFallback()
                return super()._parse_params(elem)
            finally:
                self.filename = original

    _REPORTED_VASPRUN_CLASSES[base_cls] = ReportedVasprun
    return ReportedVasprun


def _float_or_none(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


class _XmlSource:
    """Use the guarded path for file I/O and a fixed name in pymatgen diagnostics."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def __fspath__(self) -> str:
        return str(self._path)

    def __str__(self) -> str:
        return "vasprun.xml"

    def __repr__(self) -> str:
        return repr(str(self))


class _NoInputFallback:
    """Fail closed if a vector parser tries to discover a sibling file."""

    def __fspath__(self) -> str:
        raise ValueError("XML parameter recovery from another file is disabled.")


def parse_vasprun(path: Path, *, static_terms: bool = False) -> dict[str, Any]:
    try:
        from pymatgen.io.vasp.outputs import Vasprun
    except ImportError:
        raise WorkbenchError(
            ErrorCode.PLUGIN_DEPENDENCY_MISSING, "pymatgen is required to parse vasprun.xml."
        ) from None

    reported_cls = _reported_vasprun_class(Vasprun)
    try:
        run = reported_cls(
            _XmlSource(path),
            parse_dos=False,
            parse_eigen=False,
            parse_projected_eigen=False,
            parse_potcar_file=False,
            exception_on_bad_xml=static_terms,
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
                    "source_file": "vasprun.xml",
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
    static_evidence: dict[str, Any] = {}
    if static_terms:
        grid = getattr(run, "kpoints", None)
        static_evidence = {
            "requested": jsonable(getattr(run, "incar", {})),
            "potential_titles": list(getattr(run, "potcar_symbols", [])),
            "kpoints": {
                "style": str(getattr(grid, "style", "")),
                "kpts": jsonable(getattr(grid, "kpts", None)),
                "kpts_shift": jsonable(getattr(grid, "kpts_shift", None)),
            },
        }
    return {
        **static_evidence,
        "status": "ok",
        "vasp_version": version,
        "vasp_version_unrecognized": raw_version is not None and version is None,
        "final_energy_eV": _float_or_none(getattr(run, "final_energy", None)),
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
