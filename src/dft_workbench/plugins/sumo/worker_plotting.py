"""Configure figures and capture the numeric data behind plotted artists."""

from __future__ import annotations

import json
import math
from pathlib import Path

from .artifact_validation import source_panel
from .worker_input_validation import OperationFailure

MAX_PLOT_POINTS = 250_000


MAX_PLOT_ARTISTS = 10_000


def _style(value):
    if value is None:
        return None
    allowed = {"classic", "default", "ggplot", "dark_background", "bmh", "fast", "seaborn-v0_8-whitegrid"}
    if not isinstance(value, list) or any(item not in allowed for item in value):
        raise OperationFailure("CALCULATION_INVALID", "style_not_allowed")
    return list(value)


def _fonts(value):
    if value is None:
        return None
    allowed = {"DejaVu Sans", "Liberation Sans", "Arial", "serif", "sans-serif", "monospace"}
    if not isinstance(value, list) or any(item not in allowed for item in value):
        raise OperationFailure("CALCULATION_INVALID", "font_not_allowed")
    return list(value)


def _layout(p):
    width, height, dpi = float(p.get("width", 8)), float(p.get("height", 6)), int(p.get("dpi", 400))
    pixels = math.ceil(width * dpi) * math.ceil(height * dpi)
    if width <= 0 or height <= 0 or width > 12 or height > 12 or dpi < 72 or dpi > 600 or pixels > 25_000_000:
        raise OperationFailure("CALCULATION_INVALID", "plot_pixel_limit")


def _plotting(p: dict, *, axes=1, band_dos=False):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    width = float(p.get("width", 8))
    height = float(p.get("height", 6))
    if band_dos:
        # Sumo reuses a supplied figure without applying its own subplot layout.
        layout = {"nrows": 1, "ncols": 2, "sharey": True,
                  "gridspec_kw": {"width_ratios": [3, 1], "wspace": 0}}
    else:
        layout = {"nrows": axes, "ncols": 1}
    plt.subplots(
        figsize=(width, height),
        dpi=p.get("dpi", 400),
        squeeze=False,
        **layout,
    )
    return plt


def _plot_data(plt, operation: str, p: dict, output: Path, context=None) -> None:
    """Serialize scientific artists only; decorations cannot satisfy readback."""
    import numpy as np
    from matplotlib.collections import LineCollection, PathCollection
    from matplotlib.colors import to_rgba

    figure = plt.gcf()
    if not figure.axes:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "plot_has_no_axes")
    figure.canvas.draw()
    artists, axes = [], []
    point_count, matched = 0, 0
    max_error = 0.0
    context = context or {}
    reference_series = context.get("series", [])
    panel_roles = {}
    if reference_series:
        panel_for = source_panel
        for row in [*reference_series, *(context.get("render_series") or [])]:
            row["panel"] = panel_for(operation, p, row["channel"])
            panel_roles[row["panel"]["axis"]] = row["panel"]["role"]
    band_lookup = {}
    if p.get("projection_selection"):
        for row in reference_series:
            if row["channel"]["observable"] != "band":
                continue
            ref = row["points"]
            if len(ref) > 2:
                distances = np.linspace(ref[0, 0], ref[-1, 0], len(ref) * p.get("interpolate_factor", 4))
                coords = np.column_stack((distances, np.interp(distances, ref[:, 0], ref[:, 1])))
            else:
                coords = ref
            for x, y in coords:
                band_lookup.setdefault((round(float(x), 7), round(float(y), 7)), row["channel"])

    projection_selection = bool(p.get("projection_selection"))
    single_spin = "multiple_or_degenerate"
    if band_lookup:
        source_spins = {
            row["channel"]["spin"] for row in reference_series if row["channel"]["observable"] == "band"
        }
        if len(source_spins) == 1:
            single_spin = next(iter(source_spins))
    exact_refs_by_axis_len: dict[tuple[int, int], list[dict]] = {}
    refs_by_axis: dict[int, list[tuple[dict, np.ndarray, bool, bool, float, float]]] = {}
    if reference_series:
        for row in reference_series:
            ref = row["points"]
            if len(ref) < 2:
                continue
            axis = row["panel"]["axis"]
            if not projection_selection:
                exact_refs_by_axis_len.setdefault((axis, len(ref)), []).append(row)
            else:
                is_band = row["channel"]["observable"] == "band"
                if is_band:
                    x_vals = ref[:, 0]
                    is_mono = bool(np.all(np.diff(x_vals) >= 0))
                    x_min = float(np.min(x_vals))
                    x_max = float(np.max(x_vals))
                else:
                    is_mono = False
                    x_min = 0.0
                    x_max = 0.0
                refs_by_axis.setdefault(axis, []).append((row, ref, is_band, is_mono, x_min, x_max))

    def channel_for(points, axis_index, attributes):
        nonlocal matched, max_error
        if reference_series:
            if band_lookup and axis_index == 0 and all((round(float(x), 7), round(float(y), 7)) in band_lookup for x, y in points):
                matched += len(points)
                channels = [band_lookup[(round(float(x), 7), round(float(y), 7))] for x, y in points]
                return {"observable": "projected_band", "spin": single_spin, "source_bands": sorted({row["band"] for row in channels})}
            if not projection_selection:
                for row in exact_refs_by_axis_len.get((axis_index, len(points)), ()):
                    ref = row["points"]
                    if np.allclose(points, ref, atol=1e-7, rtol=0):
                        matched += len(points)
                        max_error = max(max_error, float(np.max(np.abs(points - ref))))
                        return row["channel"]
                return None
            pts_x_min = float(np.min(points[:, 0]))
            pts_x_max = float(np.max(points[:, 0]))
            for row, ref, is_band, is_mono, x_min, x_max in refs_by_axis.get(axis_index, ()):
                if len(points) == len(ref) and np.allclose(points, ref, atol=1e-7, rtol=0):
                    matched += len(points)
                    max_error = max(max_error, float(np.max(np.abs(points - ref))))
                    return {**row["channel"], "observable": "projected_band"} if row["channel"]["observable"] == "band" else row["channel"]
                if not is_band:
                    continue
                if is_mono and pts_x_min >= x_min - 1e-8 and pts_x_max <= x_max + 1e-8:
                    expected = np.interp(points[:, 0], ref[:, 0], ref[:, 1])
                    if np.allclose(points[:, 1], expected, atol=1e-7, rtol=0):
                        matched += len(points)
                        max_error = max(max_error, float(np.max(np.abs(points[:, 1] - expected))))
                        return {**row["channel"], "observable": "projected_band"}
            return None
        if operation == "optplot":
            return {"observable": "optical_response", "mode": p.get("modes", ["absorption"])[axis_index]}
        return {"observable": "phonon_dos" if p.get("dos_mode", "none") != "none" and axis_index == len(figure.axes) - 1 else "phonon_band"}

    def add(axis_index, artist_index, kind, label, values, attributes):
        nonlocal point_count
        array = np.ma.asarray(values)
        projected_scatter = kind == "points" and bool(band_lookup)
        minimum = 1 if projected_scatter else 2
        if array.ndim != 2 or array.shape[1] < 2 or len(array) < minimum:
            return
        points = np.asarray(array[:, :2].filled(np.nan), dtype=float)
        if not np.isfinite(points).all():
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "non_finite_scientific_artist")
        channel = channel_for(points, axis_index, attributes)
        if channel is None:
            # Data-coordinate vertical guides and off-plot projection legend
            # proxies are decorations. A real unrecognized curve fails closed.
            if (not projected_scatter and np.ptp(points[:, 0]) == 0) or np.max(points[:, 0]) < -1000:
                return
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "scientific_artist_source_mismatch")
        if not reference_series and np.ptp(points[:, 0]) == 0:
            return
        point_count += len(points)
        if point_count > MAX_PLOT_POINTS or len(artists) >= MAX_PLOT_ARTISTS:
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "plot_point_or_artist_limit")
        artists.append({"axis": axis_index, "artist": artist_index, "kind": kind, "label": str(label)[:160],
                        "points": points.tolist(), "scientific": True, "transform": "data", "channel": channel,
                        "attributes": attributes})

    for axis_index, axis in enumerate(figure.axes):
        role = panel_roles.get(axis_index)
        if operation == "dosplot" or role == "electronic_dos":
            density_unit = "upstream/native; normalization unverified" if p.get("code") == "questaal" else "states/eV/cell"
            units = {"energy": "eV", "density": density_unit}
        elif operation == "bandplot":
            units = {"energy": "eV", "distance": "1/angstrom"}
        elif operation == "optplot":
            units = {"photon_axis": p.get("units", "eV"), "response": p.get("modes", ["absorption"])[axis_index]}
        else:
            units = {"frequency": p.get("units", "THz"), "distance": "reciprocal_lattice"}
        axes.append({"xlim": list(axis.get_xlim()), "ylim": list(axis.get_ylim()), "xlabel": axis.get_xlabel(), "ylabel": axis.get_ylabel(), "units": units})
        if role is not None:
            axes[-1]["role"] = role
        for index, line in enumerate(axis.lines):
            if line.get_transform() != axis.transData:
                continue
            add(axis_index, index, "line", line.get_label(), np.column_stack((line.get_xdata(orig=False), line.get_ydata(orig=False))),
                {"rgba": [list(to_rgba(line.get_color(), line.get_alpha()))], "linestyle": str(line.get_linestyle()), "linewidth": float(line.get_linewidth())})
        for index, collection in enumerate(axis.collections):
            attributes = {"rgba": collection.get_facecolors().tolist(), "edge_rgba": collection.get_edgecolors().tolist()}
            if isinstance(collection, LineCollection) and collection.get_transform() == axis.transData:
                attributes["rgba"] = collection.get_colors().tolist()
                attributes["linestyle"] = "dashed" if collection.get_linestyles()[0][1] is not None else "solid"
                segments = collection.get_segments()
                for segment_index, segment in enumerate(segments):
                    attrs = {**attributes, "rgba": [attributes["rgba"][segment_index % len(attributes["rgba"])]] if attributes["rgba"] else [], "edge_rgba": [attributes["edge_rgba"][segment_index % len(attributes["edge_rgba"])]] if attributes["edge_rgba"] else [], "segment_index": segment_index}
                    add(axis_index, index, "segments", collection.get_label(), segment, attrs)
            elif isinstance(collection, PathCollection) and collection.get_offset_transform() == axis.transData:
                attributes["sizes"] = collection.get_sizes().tolist()
                add(axis_index, index, "points", collection.get_label(), collection.get_offsets(), attributes)
        # Filled areas duplicate scientific lines and are intentionally excluded.
    if not artists:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "plot_numeric_artists_missing")
    data = {"schema": "dftw.sumo.plot-data/2", "operation": operation, "axes_count": len(figure.axes),
            "axes": axes, "point_count": point_count, "artists": artists,
            "energy_reference": context.get("energy_reference"),
            "source_coordinate_check": {"status": "verified", "matched_points": matched, "max_abs_error": max_error} if reference_series else {"status": "unknown", "reason": "Only scientific renderer coordinates and attributes were read back for this family."},
            "projection_weight_check": {"status": "not_assessed", "scope": "Rendered RGBA/sizes retained; orbital-weight normalization and physics require independent review."} if p.get("projection_selection") else None}
    with (output / "plot_data.json").open("x", encoding="utf-8") as handle:
        json.dump(data, handle, allow_nan=False, separators=(",", ":"))
    if reference_series:
        canonical = {"schema": "dftw.sumo.source-series/1", "operation": operation,
                     "energy_reference": context.get("energy_reference"),
                     "interpolate_factor": p.get("interpolate_factor", 4) if p.get("projection_selection") else None,
                     "series": [{**row, "points": row["points"].tolist()} for row in reference_series],
                     "render_series": [{**row, "points": row["points"].tolist()} for row in context["render_series"]] if context.get("render_series") is not None else None,
                     "coverage_policy": "bidirectional-panel-v3", "frequency_unit": p.get("units", "THz") if operation == "phonon_bandplot" else None}
        with (output / "source_data.json").open("x", encoding="utf-8") as handle:
            json.dump(canonical, handle, allow_nan=False, separators=(",", ":"))
    for image_format in p.get("image_formats") or p.get("_server_image_formats") or [p.get("image_format", "pdf")]:
        if image_format not in {"png", "pdf", "svg", "jpg"}:
            raise OperationFailure("CALCULATION_INVALID", "image_format_not_allowed")
        figure.savefig(output / f"sumo_{operation}.{image_format}", format=image_format, dpi=p.get("dpi", 400), bbox_inches="tight")
    plt.close(figure)
