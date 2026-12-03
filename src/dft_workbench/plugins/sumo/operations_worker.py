"""Dispatch fixed Sumo operations from the isolated worker."""

from __future__ import annotations

import importlib.metadata
import inspect
import json
import math
from pathlib import Path

from .worker_artifacts import _readback, _visible_outputs
from .worker_electronic import _run_bandplot, _run_bandstats, _run_dosplot
from .worker_input_validation import OperationFailure, _finite_tree
from .worker_kgen import _run_kgen
from .worker_optical import _run_optplot
from .worker_phonon import _run_phonon_bandplot
from .worker_plotting import _layout

_OPERATIONS = {
    "bandplot": _run_bandplot,
    "dosplot": _run_dosplot,
    "phonon_bandplot": _run_phonon_bandplot,
    "optplot": _run_optplot,
    "bandstats": _run_bandstats,
    "kgen": _run_kgen,
}


_PLOT_OPERATIONS = {"bandplot", "dosplot", "phonon_bandplot", "optplot"}


def _call(operation, p, inputs, output):
    return _OPERATIONS[operation](p, inputs, output)


def run(request: dict) -> dict:
    operation = request.get("operation")
    if operation not in _OPERATIONS:
        raise OperationFailure("CALCULATION_INVALID", "operation_unknown")
    p = request.get("parameters", {})
    inputs = request.get("inputs", {})
    output = Path(request["output_root"]).resolve()
    if not output.is_dir() or output != Path.cwd().resolve():
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "output_root_invalid")
    _finite_tree(p)
    if operation in _PLOT_OPERATIONS:
        _layout(p)
    for value in p.values():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
            raise OperationFailure("CALCULATION_INVALID", "non_finite_value")
    metadata = _call(operation, p, inputs, output)
    files = _readback(operation, output, p)
    validation = {
        "schema": "dftw.sumo.validation/2",
        **files,
        "operation": operation,
        "numeric_readback": True,
        "scientific_status": "not_assessed",
        "verified": True,
    }
    with (output / "validation.json").open("x", encoding="utf-8") as handle:
        json.dump(validation, handle, allow_nan=False, indent=2)
    return {
        "ok": True,
        "operation": operation,
        "files": [item.relative_to(output).as_posix() for item in _visible_outputs(output)],
        "warnings": ["Numerical readback and file integrity do not establish scientific correctness."],
        "versions": _versions(),
        "metadata": metadata,
        "numeric_readback": files,
        "scientific_status": "not_assessed",
        "visual_reviewed": False if operation in _PLOT_OPERATIONS else None,
    }


def _versions():
    versions = {}
    for name in ("sumo", "pymatgen", "phonopy", "numpy", "matplotlib"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "missing"
    return versions


def probe() -> dict:
    result = {"sumo_version": None, "operations": {}, "phonopy_compatibility": {}}
    try:
        result["sumo_version"] = importlib.metadata.version("sumo")
    except importlib.metadata.PackageNotFoundError:
        return {"available": False, "reason_code": "sumo_distribution_missing", **result}
    module_names = {
        "bandplot": "sumo.cli.bandplot",
        "dosplot": "sumo.cli.dosplot",
        "phonon_bandplot": "sumo.cli.phonon_bandplot",
        "optplot": "sumo.cli.optplot",
        "bandstats": "sumo.cli.bandstats",
        "kgen": "sumo.cli.kgen",
    }
    for operation, module_name in module_names.items():
        try:
            module = __import__(module_name, fromlist=[operation])
            fn_name = "phonon_bandplot" if operation == "phonon_bandplot" else operation
            function = getattr(module, fn_name)
            result["operations"][operation] = {
                "available": callable(function),
                "python_parameters": list(inspect.signature(function).parameters),
            }
        except Exception:
            result["operations"][operation] = {"available": False, "reason_code": "api_import_failed"}
    try:
        from phonopy import Phonopy

        result["phonopy_compatibility"] = {
            "version": importlib.metadata.version("phonopy"),
            "set_mesh": hasattr(Phonopy, "set_mesh"),
            "set_total_DOS": hasattr(Phonopy, "set_total_DOS"),
            "run_mesh": hasattr(Phonopy, "run_mesh"),
            "run_total_dos": hasattr(Phonopy, "run_total_dos"),
            "get_total_DOS": hasattr(Phonopy, "get_total_DOS"),
            "compatibility_adapter": (
                "phonopy-4.10.0-public-run_total_dos"
                if importlib.metadata.version("phonopy") == "4.10.0" and hasattr(Phonopy, "run_total_dos")
                else None
            ),
            "note": "The fixed 4.10 adapter uses public Phonopy methods and does not patch installed modules.",
        }
    except Exception:
        result["phonopy_compatibility"] = {"available": False}
    result["available"] = any(item.get("available") for item in result["operations"].values())
    result["complete"] = all(item.get("available") for item in result["operations"].values())
    return result
