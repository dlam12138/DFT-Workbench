"""Frame-by-frame internal displacements, optional pair tracking, restart linking, and exchange verification."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .exchange import verify_site_exchanges
from .geometry import Vector, geometry_error, subtract
from .trajectory_source import LoadedSegment, Snapshot, Trajectory, load_segments

COMMAND = "structure_analysis.trajectory"
_DEFAULT_SEAM_TOLERANCE_A = 0.0001
_CELL_MATCH_TOLERANCE_A = 1e-6


@dataclass(frozen=True)
class _LinkedFrame:
    linked_index: int
    segment_index: int
    segment_frame_index: int
    frame: Snapshot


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


def _config_relation(prev_num: int, next_num: int) -> str:
    if next_num > prev_num:
        return "monotonic_continued"
    if next_num == prev_num:
        return "repeated_boundary_number"
    if next_num == 1:
        return "restarted_from_1"
    return "reset_or_nonmonotonic"


def _trajectory_linked(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    seam_tol = float(params.get("seam_overlap_tolerance_a", _DEFAULT_SEAM_TOLERANCE_A))
    deduplicate = bool(params.get("deduplicate_overlap", False))
    check_exchange = bool(params.get("check_site_exchange", False))
    pair = params.get("pair")
    if "end_frame" in params and params["start_frame"] > params["end_frame"]:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Choose an ordered frame range within the linked trajectory.")

    segments, indices, elements, _budget = load_segments(context, params)
    page_params: dict[str, Any] = {
        k: v for k, v in params.items() if k != "check_site_exchange" or check_exchange
    }
    page_params["seam_overlap_tolerance_a"] = seam_tol
    page_params["deduplicate_overlap"] = deduplicate

    selection = (
        tuple(seg.header["dataset_id"] for seg in segments),
        params["periodic_axes"],
        tuple(pair or ()),
        params["start_frame"],
        params.get("end_frame"),
        tuple(params.get("site_indices") or ()),
        deduplicate,
        seam_tol,
        check_exchange,
    )
    cache = context.temporary_storage
    cached = cache.get("trajectory_linked")
    if cached and cached["selection"] == selection:
        return paged_result(
            COMMAND, page_params, cached["metadata"], cached["rows"], status=Status.PARTIAL, warnings=cached["warnings"]
        )

    linked: list[_LinkedFrame] = []
    segment_summaries: list[dict[str, Any]] = []
    seam_summaries: list[dict[str, Any]] = []
    seam_frame_indices: set[int] = set()
    duplicate_sha_seen = False
    un_dedup_overlap_seen = False
    ambiguous_seam_seen = False
    cell_change_seam_seen = False

    def _append_segment(seg: LoadedSegment, skip_first: bool) -> tuple[int | None, int | None, int | None]:
        first_idx: int | None = None
        last_idx: int | None = None
        emitted_frames = seg.frames[1:] if skip_first else seg.frames
        for frame in emitted_frames:
            linked_idx = len(linked) + 1
            linked.append(
                _LinkedFrame(
                    linked_index=linked_idx,
                    segment_index=seg.segment_index,
                    segment_frame_index=frame.frame_index,
                    frame=frame,
                )
            )
            if first_idx is None:
                first_idx = linked_idx
            last_idx = linked_idx
        return first_idx, last_idx, len(emitted_frames)

    seg0 = segments[0]
    s0_start, s0_end, s0_emitted = _append_segment(seg0, skip_first=False)
    segment_summaries.append(
        {
            "segment_index": seg0.segment_index,
            "calculation_path": seg0.calculation_path,
            "sha256": seg0.source["sha256"],
            "frame_count": len(seg0.frames),
            "emitted_frame_count": s0_emitted,
            "linked_start_frame": s0_start,
            "linked_end_frame": s0_end,
            "first_configuration": seg0.header["first_configuration"],
            "last_configuration": seg0.header["last_configuration"],
            "variable_cell": seg0.header["variable_cell"],
        }
    )

    for prev_seg, next_seg in zip(segments, segments[1:], strict=False):
        prev_end = prev_seg.frames[-1]
        next_start = next_seg.frames[0]
        lattice_max_diff = max(
            abs(a - b)
            for row_a, row_b in zip(prev_end.cell.lattice, next_start.cell.lattice, strict=True)
            for a, b in zip(row_a, row_b, strict=True)
        )
        cell_changed = next_start.cell.lattice != prev_end.cell.lattice
        cell_match = lattice_max_diff <= _CELL_MATCH_TOLERANCE_A
        volume_delta = next_start.cell.volume - prev_end.cell.volume
        seam_step, _ = _motion(next_start, prev_end, indices, None)
        duplicate_sha = prev_seg.source["sha256"] == next_seg.source["sha256"]
        if duplicate_sha:
            duplicate_sha_seen = True
        if cell_match and seam_step["maximum_A"] <= seam_tol and seam_step["ambiguous_sites"] == 0:
            continuity_status = "overlap_duplicate"
        elif seam_step["ambiguous_sites"] > 0:
            continuity_status = "ambiguous_seam"
            ambiguous_seam_seen = True
        elif not cell_match:
            continuity_status = "cell_change_at_seam"
            cell_change_seam_seen = True
        else:
            continuity_status = "continued_step"

        did_dedup = bool(deduplicate and continuity_status == "overlap_duplicate")
        if continuity_status == "overlap_duplicate" and not did_dedup:
            un_dedup_overlap_seen = True
        sn_start, sn_end, sn_emitted = _append_segment(next_seg, skip_first=did_dedup)
        if sn_start is not None:
            seam_frame_indices.add(sn_start)
        segment_summaries.append(
            {
                "segment_index": next_seg.segment_index,
                "calculation_path": next_seg.calculation_path,
                "sha256": next_seg.source["sha256"],
                "frame_count": len(next_seg.frames),
                "emitted_frame_count": sn_emitted,
                "linked_start_frame": sn_start,
                "linked_end_frame": sn_end,
                "first_configuration": next_seg.header["first_configuration"],
                "last_configuration": next_seg.header["last_configuration"],
                "variable_cell": next_seg.header["variable_cell"],
            }
        )
        seam_summaries.append(
            {
                "from_segment": prev_seg.segment_index,
                "to_segment": next_seg.segment_index,
                "continuity_status": continuity_status,
                "deduplicated": did_dedup,
                "duplicate_source_sha256": duplicate_sha,
                "configuration_relation": _config_relation(prev_end.configuration, next_start.configuration),
                "from_configuration": prev_end.configuration,
                "to_configuration": next_start.configuration,
                "cell_changed": cell_changed,
                "lattice_max_diff_A": lattice_max_diff,
                "volume_delta_A3": volume_delta,
                "max_shift_A": seam_step["maximum_A"],
                "rms_shift_A": seam_step["rms_A"],
                "ambiguous_sites": seam_step["ambiguous_sites"],
                "seam_step_frame_index": sn_start,
            }
        )

    start_frame = params["start_frame"]
    end_frame = params.get("end_frame", len(linked))
    if not 1 <= start_frame <= end_frame <= len(linked):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Choose an ordered frame range within the linked trajectory.")
    sliced = linked[start_frame - 1 : end_frame]

    loc = (indices.index(pair[0]), indices.index(pair[1])) if pair else None
    previous: Snapshot | None = None
    net: list[Vector] | None = [(0.0, 0.0, 0.0)] * len(indices)
    path_length = 0.0
    variable = False
    tied_steps = tied_pairs = 0
    rows: list[dict[str, Any]] = []
    snapshots: list[Snapshot] = []

    for item in sliced:
        snap = Snapshot(
            frame_index=item.linked_index,
            configuration=item.frame.configuration,
            cell=item.frame.cell,
            positions=item.frame.positions,
        )
        step = None
        if previous is not None:
            if snap.cell.lattice != previous.cell.lattice:
                variable = True
                net = None
            step, net = _motion(snap, previous, indices, net)
            tied_steps += int(step["ambiguous_sites"] > 0)
            path_length += step["mean_A"]
        measured = _pair(snap, loc) if loc else None
        if measured and measured["nearest_image_count"] > 1:
            tied_pairs += 1
        msd = None if net is None else math.fsum(math.sumprod(v, v) for v in net) / len(indices)
        rows.append(
            {
                "frame_index": item.linked_index,
                "segment_index": item.segment_index,
                "segment_frame_index": item.segment_frame_index,
                "configuration_number": snap.configuration,
                "volume_A3": snap.cell.volume,
                "step": step,
                "mean_path_A": path_length,
                "unwrapped_msd_A2": msd,
                "pair": measured,
            }
        )
        if check_exchange:
            snapshots.append(snap)
        previous = snap

    warnings = [
        "Explicitly linked XDATCAR segments only. Check restart provenance, site order, and sampling. "
        "Minimum images can miss large moves between frames. No time axis, diffusion fit or convergence conclusion is inferred.",
    ]
    if len(rows) == 1:
        warnings.append("A single frame provides no displacement interval.")
    if duplicate_sha_seen:
        warnings.append("Adjacent segments share identical XDATCAR SHA-256 digests; verify restart directories.")
    if un_dedup_overlap_seen:
        warnings.append(
            "Overlap boundary frames were retained. Pass deduplicate_overlap=true to drop verified duplicate seam frames."
        )
    if ambiguous_seam_seen:
        warnings.append("At least one restart seam has ambiguous minimum-image site steps.")
    if cell_change_seam_seen or variable:
        warnings.append(
            "The cell changes. Steps remove homogeneous strain using the arriving cell. "
            "Unwrapped MSD is unavailable from the first lattice change."
        )
    if tied_steps or tied_pairs:
        warnings.append("Tied images have ambiguous directions. Unwrapped MSD stops at the first ambiguous site step.")

    exchange_summary: dict[str, Any] | None = None
    if check_exchange:
        exchange_summary, row_annotations, exchange_warnings = verify_site_exchanges(
            snapshots,
            elements,
            indices,
            all_sites_selected=(len(indices) == segments[0].header["atom_count"]),
            seam_frame_indices=seam_frame_indices,
            variable_cell=variable,
        )
        for row, annotation in zip(rows, row_annotations, strict=True):
            row["exchange_step"] = annotation
        warnings.extend(exchange_warnings)

    metadata: dict[str, Any] = {
        "layout_version": "trajectory-2",
        "source_type": "computed",
        "source_files": [seg.source for seg in segments],
        "source_dataset_ids": [seg.header["dataset_id"] for seg in segments],
        "mapping": "file_order",
        "reference": "previous_fractional_in_current_cell",
        "periodic_axes": params["periodic_axes"],
        "source_frame_count": len(linked),
        "start_frame": rows[0]["frame_index"],
        "end_frame": rows[-1]["frame_index"],
        "configuration_interval": None,
        "variable_cell": variable,
        "atom_count": segments[0].header["atom_count"],
        "selected_site_count": len(indices),
        "site_indices": params.get("site_indices"),
        "pair_indices": pair,
        "pair_elements": [elements[i] for i in loc] if loc else None,
        "ambiguous_step_count": tied_steps,
        "ambiguous_pair_count": tied_pairs,
        "mean_path_A": path_length if len(rows) > 1 else None,
        "final_unwrapped_msd_A2": rows[-1]["unwrapped_msd_A2"] if len(rows) > 1 else None,
        "elapsed_time_fs": None,
        "segment_continuity": {
            "segment_count": len(segments),
            "seam_overlap_tolerance_A": seam_tol,
            "deduplicate_overlap": deduplicate,
            "segments": segment_summaries,
            "seams": seam_summaries,
        },
    }
    if exchange_summary is not None:
        metadata["site_exchange_check"] = exchange_summary
    cache["trajectory_linked"] = {"selection": selection, "metadata": metadata, "rows": rows, "warnings": warnings}
    return paged_result(COMMAND, page_params, metadata, rows, status=Status.PARTIAL, warnings=warnings)


def trajectory(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    has_segments = "segment_paths" in params
    check_exchange = bool(params.get("check_site_exchange", False))
    deduplicate = bool(params.get("deduplicate_overlap", False))

    if not has_segments:
        if deduplicate:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "deduplicate_overlap requires segment_paths.")
        if "seam_overlap_tolerance_a" in params:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "seam_overlap_tolerance_a requires segment_paths.")
    else:
        if params.get("calculation_path", ".") != ".":
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID, "Provide either calculation_path or segment_paths, not both."
            )
        return _trajectory_linked(context, params)

    # Preserve exact dataset IDs and payloads for legacy single-segment calls.
    page_params = {
        k: v for k, v in params.items() if k != "deduplicate_overlap" and (k != "check_site_exchange" or check_exchange)
    }

    track = Trajectory(context, params)
    indices, header = track.indices, track.header
    pair = params.get("pair")
    # Trajectory has resolved the source again and checked its current page identity.
    cache = context.temporary_storage
    selection = (header["dataset_id"], params["periodic_axes"], tuple(pair or ()), check_exchange)
    cached = cache.get("trajectory")
    if cached and cached["selection"] == selection:
        return paged_result(
            COMMAND, page_params, cached["metadata"], cached["rows"], status=Status.PARTIAL, warnings=cached["warnings"],
        )
    loc = (indices.index(pair[0]), indices.index(pair[1])) if pair else None
    previous = None
    net: list[Vector] | None = [(0.0, 0.0, 0.0)] * len(indices)
    path_length = 0.0
    variable = False
    tied_steps = tied_pairs = 0
    rows = []
    snapshots: list[Snapshot] = []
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
        if check_exchange:
            snapshots.append(frame)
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
    metadata: dict[str, Any] = {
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
    if check_exchange:
        exchange_summary, row_annotations, exchange_warnings = verify_site_exchanges(
            snapshots,
            track.elements,
            indices,
            all_sites_selected=(len(indices) == header["atom_count"]),
            variable_cell=variable,
        )
        for row, annotation in zip(rows, row_annotations, strict=True):
            row["exchange_step"] = annotation
        metadata["site_exchange_check"] = exchange_summary
        warnings.extend(exchange_warnings)
    cache["trajectory"] = {"selection": selection, "metadata": metadata, "rows": rows, "warnings": warnings}
    return paged_result(
        COMMAND, page_params, metadata, rows, status=Status.PARTIAL, warnings=warnings,
    )
