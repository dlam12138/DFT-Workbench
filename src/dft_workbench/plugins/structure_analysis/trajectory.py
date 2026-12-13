"""Frame-by-frame internal displacements and optional pair tracking."""

from __future__ import annotations

import math
from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .geometry import Vector, geometry_error, subtract
from .trajectory_source import Snapshot, Trajectory

COMMAND = "structure_analysis.trajectory"


def _motion(
    current: Snapshot, previous: Snapshot, indices: list[int], net: list[Vector] | None,
) -> tuple[dict, list[Vector] | None]:
    lengths = []
    ties = 0
    for i, (end, start) in enumerate(zip(current.positions, previous.positions, strict=True)):
        item, count = current.cell.closest(subtract(end, start))
        lengths.append(item.distance)
        if count > 1:
            ties += 1
            net = None
        if net is not None:
            a, b, c = net[i]
            x, y, z = item.cartesian
            net[i] = (a + x, b + y, c + z)
    largest = max(range(len(lengths)), key=lengths.__getitem__)
    return {
        "rms_A": math.sqrt(math.fsum(d * d for d in lengths) / len(indices)),
        "mean_A": math.fsum(lengths) / len(indices),
        "maximum_A": lengths[largest],
        "maximum_site": indices[largest],
        "ambiguous_sites": ties,
    }, net


def _pair(snapshot: Snapshot, pair: tuple[int, int]) -> dict:
    a, b = pair
    image, count = snapshot.cell.closest(subtract(snapshot.positions[b], snapshot.positions[a]))
    return {
        "distance_A": image.distance,
        "nearest_image_count": count,
        "image": image.shift if count == 1 else None,
    }


def trajectory(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    track = Trajectory(context, params)
    indices, header = track.indices, track.header
    pair = params.get("pair")
    # Trajectory has resolved the source again and checked its current page identity.
    cache = context.temporary_storage
    selection = (header["dataset_id"], params["periodic_axes"], tuple(pair or ()))
    cached = cache.get("trajectory")
    if cached and cached["selection"] == selection:
        return paged_result(
            COMMAND, params, cached["metadata"], cached["rows"], status=Status.PARTIAL, warnings=cached["warnings"],
        )
    loc = (indices.index(pair[0]), indices.index(pair[1])) if pair else None
    previous = None
    net: list[Vector] | None = [(0.0, 0.0, 0.0)] * len(indices)
    path_length = 0.0
    variable = False
    tied_steps = tied_pairs = 0
    rows = []
    for frame in track.frames():
        step = None
        if previous is not None:
            if frame.cell.lattice != previous.cell.lattice:
                if not header["variable_cell"]:
                    raise geometry_error("trajectory_page_invalid", "The reported trajectory cell history disagrees.")
                variable = True
                net = None
            step, net = _motion(frame, previous, indices, net)
            tied_steps += int(step["ambiguous_sites"] > 0)
            path_length += step["mean_A"]
        measured = _pair(frame, loc) if loc else None
        if measured and measured["nearest_image_count"] > 1:
            tied_pairs += 1
        msd = None if net is None else math.fsum(math.sumprod(v, v) for v in net) / len(indices)
        rows.append({
            "frame_index": frame.frame_index,
            "configuration_number": frame.configuration,
            "volume_A3": frame.cell.volume,
            "step": step,
            "mean_path_A": path_length,
            "unwrapped_msd_A2": msd,
            "pair": measured,
        })
        previous = frame

    warnings = [
        "Saved frames only. Check site order and sampling. Minimum images can miss large moves between frames. "
        "No time axis, diffusion fit or convergence conclusion is inferred.",
    ]
    if len(rows) == 1:
        warnings.append("A single frame provides no displacement interval.")
    if header["frame_count"] > 1 and header.get("configuration_interval") is None:
        warnings.append("The source has irregular configuration intervals.")
    if variable:
        warnings.append("The cell changes. Steps remove homogeneous strain using the arriving cell. "
                        "Unwrapped MSD is unavailable from the first lattice change.")
    if tied_steps or tied_pairs:
        warnings.append("Tied images have ambiguous directions. Unwrapped MSD stops at the first ambiguous site step.")
    metadata = {
        "layout_version": "trajectory-1",
        "source_type": "computed",
        "source_files": [track.source],
        "source_dataset_id": header["dataset_id"],
        "mapping": "file_order",
        "reference": "previous_fractional_in_current_cell",
        "periodic_axes": params["periodic_axes"],
        "source_frame_count": header["frame_count"],
        "start_frame": rows[0]["frame_index"],
        "end_frame": rows[-1]["frame_index"],
        "configuration_interval": header.get("configuration_interval"),
        "variable_cell": variable,
        "atom_count": header["atom_count"],
        "selected_site_count": len(indices),
        "site_indices": params.get("site_indices"),
        "pair_indices": pair,
        "pair_elements": [track.elements[i] for i in loc] if loc else None,
        "ambiguous_step_count": tied_steps,
        "ambiguous_pair_count": tied_pairs,
        "mean_path_A": path_length if len(rows) > 1 else None,
        "final_unwrapped_msd_A2": rows[-1]["unwrapped_msd_A2"] if len(rows) > 1 else None,
        "elapsed_time_fs": None,
    }
    cache["trajectory"] = {"selection": selection, "metadata": metadata, "rows": rows, "warnings": warnings}
    return paged_result(COMMAND, params, metadata, rows, status=Status.PARTIAL, warnings=warnings)
