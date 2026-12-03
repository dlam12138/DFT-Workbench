"""Run the fixed optical response operation."""

from __future__ import annotations

import math

from .worker_input_validation import OperationFailure
from .worker_parameters import _colours, _paths
from .worker_plotting import _fonts, _plot_data, _plotting, _style


def _run_optplot(p, inputs, output):
    operation = "optplot"
    from sumo.cli.optplot import optplot
    plt = _plotting(p, axes=len(p.get("modes", ["absorption"])))

    filenames = _paths(inputs, "filenames") or []
    if not filenames:
        raise OperationFailure("CALCULATION_INVALID", "optical_files_required")
    gaps = p.get("band_gap_values") if p.get("band_gap_values") is not None else p.get("band_gaps")
    if gaps == ["auto"]:
        gaps = []
    elif gaps:
        from pymatgen.io.vasp.outputs import Vasprun
        codes = p.get("codes", ["vasp"])
        if len(codes) == 1:
            codes = codes * len(filenames)
        staged_gaps = dict(zip(inputs.get("band_gap_indices", []), inputs.get("band_gap_files", []), strict=True))
        resolved = []
        for index, gap in enumerate(gaps):
            if gap is None:
                resolved.append(None)
            elif gap == "auto":
                resolved.append(Vasprun(filenames[index], parse_potcar_file=False).get_band_structure().get_band_gap()["energy"] if codes[index] == "vasp" else None)
            elif index in staged_gaps:
                resolved.append(Vasprun(staged_gaps[index], parse_potcar_file=False).get_band_structure().get_band_gap()["energy"])
            else:
                resolved.append(float(gap))
        gaps = resolved
        if any(item is not None and (not math.isfinite(item) or abs(item) > 100) for item in gaps):
            raise OperationFailure("CALCULATION_INVALID", "band_gaps_invalid")
    kwargs = {
        "modes": p.get("modes", ["absorption"]),
        "filenames": filenames,
        "codes": p.get("codes", ["vasp"]),
        "prefix": "sumo",
        "directory": str(output),
        "gaussian": p.get("gaussian"),
        "band_gaps": gaps,
        "labels": p.get("labels"),
        "average": p.get("average", True),
        "height": p.get("height", 6),
        "width": p.get("width", 6),
        "xmin": p.get("xmin", 0),
        "xmax": p.get("xmax"),
        "ymin": [None if item in (None, "auto") else float(item) for item in p["ymin_series"]] if p.get("ymin_series") is not None else p.get("ymin", 0),
        "ymax": [None if item in (None, "auto") else float(item) for item in p["ymax_series"]] if p.get("ymax_series") is not None else p.get("ymax", 100000),
        "colours": _colours(p.get("colours")),
        "style": _style(p.get("style")),
        "no_base_style": p.get("no_base_style", False),
        "image_format": p.get("image_format", "pdf"),
        "dpi": p.get("dpi", 400),
        "fonts": _fonts(p.get("fonts")),
        "units": p.get("units", "eV"),
        "plt": plt,
    }
    if len(kwargs["codes"]) not in {1, len(filenames)}:
        raise OperationFailure("CALCULATION_INVALID", "optical_code_count_mismatch")
    optplot(**kwargs)
    _plot_data(plt, operation, p, output)
    return {"api": "sumo.cli.optplot.optplot", "units": {"x": p.get("units", "eV"), "y": "mode_specific_upstream_units"}, "energy_zero": None, "band_gaps_eV": gaps, "ymin": kwargs["ymin"], "ymax": kwargs["ymax"]}
