"""Intermediate-frame atom-exchange verification reusing ADR 0025 assignment."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from .geometry import Cell, Vector, geometry_error, subtract
from .site_order import _assignment
from .trajectory_source import Snapshot

_MAX_GROUP = 128
_MAX_PAIRS_PER_STEP = 32_768
_MAX_TOTAL_PAIR_EVALS = 131_072
_MAX_REPORTED_EVENTS = 64


def _cycles(perm: list[int], site_indices: list[int]) -> list[list[int]]:
    """Return sorted disjoint cycles of length >= 2 using 1-based site indices."""
    seen = [False] * len(perm)
    found: list[list[int]] = []
    for start in range(len(perm)):
        if seen[start]:
            continue
        cur = start
        ring: list[int] = []
        while not seen[cur]:
            seen[cur] = True
            ring.append(site_indices[cur])
            cur = perm[cur]
        if len(ring) >= 2:
            min_pos = min(range(len(ring)), key=ring.__getitem__)
            found.append(ring[min_pos:] + ring[:min_pos])
    found.sort(key=lambda cycle: cycle[0])
    return found


def _evaluate_pair(
    start_positions: list[Vector],
    end_positions: list[Vector],
    cell: Cell,
    groups: dict[str, list[int]],
    indices: list[int],
) -> tuple[dict[str, Any], list[int] | None, set[str]]:
    file_squares = [
        cell.closest(subtract(end, start))[0].distance ** 2
        for start, end in zip(start_positions, end_positions, strict=True)
    ]
    file_rms = math.sqrt(math.fsum(file_squares) / len(indices))

    perm = list(range(len(indices)))
    min_squares: list[float] = []
    ambiguous: set[str] = set()
    reassigned = 0

    for element, group in groups.items():
        if len(group) == 1:
            idx = group[0]
            min_squares.append(file_squares[idx])
            continue
        costs = [
            [
                file_squares[i]
                if i == j
                else cell.closest(subtract(end_positions[j], start_positions[i]))[0].distance ** 2
                for j in group
            ]
            for i in group
        ]
        chosen, tied = _assignment(costs)
        if tied:
            ambiguous.add(element)
        for a, b in enumerate(chosen):
            min_squares.append(costs[a][b])
            perm[group[a]] = group[b]
            if a != b:
                reassigned += 1

    min_rms = math.sqrt(math.fsum(min_squares) / len(indices))
    if ambiguous:
        return (
            {
                "outcome": "ambiguous",
                "file_order_rms_A": file_rms,
                "minimum_rms_A": min_rms,
                "reassigned_sites": None,
                "ambiguous_elements": sorted(ambiguous),
                "cycles": [],
            },
            None,
            ambiguous,
        )
    if reassigned:
        return (
            {
                "outcome": "lower_rms",
                "file_order_rms_A": file_rms,
                "minimum_rms_A": min_rms,
                "reassigned_sites": reassigned,
                "ambiguous_elements": [],
                "cycles": _cycles(perm, indices),
            },
            perm,
            set(),
        )
    return (
        {
            "outcome": "file_order_minimum",
            "file_order_rms_A": file_rms,
            "minimum_rms_A": min_rms,
            "reassigned_sites": 0,
            "ambiguous_elements": [],
            "cycles": [],
        },
        perm,
        set(),
    )


def verify_site_exchanges(
    frames: list[Snapshot],
    elements: list[str],
    indices: list[int],
    *,
    all_sites_selected: bool,
    seam_frame_indices: set[int] | None = None,
    variable_cell: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any] | None], list[str]]:
    """Verify consecutive saved steps and endpoints for atom exchanges vs relabeling."""
    scope = "all_sites" if all_sites_selected else "selected_sites"
    groups: dict[str, list[int]] = defaultdict(list)
    for local_pos, element in enumerate(elements):
        groups[element].append(local_pos)

    if len(frames) < 2:
        summary = {
            "method": "intermediate_frame_minimum_squared_distance_v1",
            "scope": scope,
            "verdict": "not_applicable",
            "steps_checked": 0,
            "reassignment_step_count": 0,
            "ambiguous_step_count": 0,
            "reassignment_events": [],
            "events_truncated": False,
            "ambiguous_step_frames": [],
            "ambiguous_elements": [],
            "tracked_endpoint_cycles": None,
            "endpoint_check": None,
            "variable_cell": variable_cell,
        }
        return summary, [None] * len(frames), ["A single frame provides no step interval for site exchange verification."]

    if (
        any(len(group) > _MAX_GROUP for group in groups.values())
        or sum(len(group) ** 2 for group in groups.values()) > _MAX_PAIRS_PER_STEP
    ):
        raise geometry_error(
            "site_match_limit",
            "Site exchange check exceeds 128 sites per element or 32768 pairs per step. "
            "Narrow site_indices or retry without check_site_exchange.",
        )

    pairs_per_step = sum(len(group) ** 2 for group in groups.values() if len(group) > 1)
    if len(frames) * pairs_per_step > _MAX_TOTAL_PAIR_EVALS:
        raise geometry_error(
            "site_exchange_limit",
            "Site exchange check exceeds 131072 total pair evaluations across frames. "
            "Narrow the frame range or site_indices, or retry without check_site_exchange.",
        )

    seam_set = seam_frame_indices or set()
    tracked: list[int] | None = list(range(len(indices)))
    row_annotations: list[dict[str, Any] | None] = [None]
    reassignment_events: list[dict[str, Any]] = []
    ambiguous_step_frames: list[int] = []
    ambiguous_elements_all: set[str] = set()
    reassignment_step_count = 0
    ambiguous_step_count = 0
    events_truncated = False

    for step_idx in range(1, len(frames)):
        prev_frame = frames[step_idx - 1]
        cur_frame = frames[step_idx]
        step_summary, step_perm, step_ambiguous = _evaluate_pair(
            prev_frame.positions, cur_frame.positions, cur_frame.cell, groups, indices
        )
        row_annotations.append(
            {
                "outcome": step_summary["outcome"],
                "minimum_rms_A": step_summary["minimum_rms_A"],
                "reassigned_sites": step_summary["reassigned_sites"],
                "ambiguous_elements": step_summary["ambiguous_elements"],
                "cycles": step_summary["cycles"],
            }
        )
        if step_perm is None:
            tracked = None
            ambiguous_step_count += 1
            ambiguous_elements_all.update(step_ambiguous)
            if len(ambiguous_step_frames) < _MAX_REPORTED_EVENTS:
                ambiguous_step_frames.append(cur_frame.frame_index)
            else:
                events_truncated = True
        else:
            if tracked is not None:
                tracked = [step_perm[slot] for slot in tracked]
            if step_summary["outcome"] == "lower_rms":
                reassignment_step_count += 1
                if len(reassignment_events) < _MAX_REPORTED_EVENTS:
                    reassignment_events.append(
                        {
                            "frame_index": cur_frame.frame_index,
                            "from_frame_index": prev_frame.frame_index,
                            "at_segment_seam": cur_frame.frame_index in seam_set,
                            "file_order_rms_A": step_summary["file_order_rms_A"],
                            "minimum_rms_A": step_summary["minimum_rms_A"],
                            "reassigned_sites": step_summary["reassigned_sites"],
                            "cycles": step_summary["cycles"],
                        }
                    )
                else:
                    events_truncated = True

    endpoint_check, _endpoint_perm, endpoint_ambiguous = _evaluate_pair(
        frames[0].positions, frames[-1].positions, frames[-1].cell, groups, indices
    )
    ambiguous_elements_all.update(endpoint_ambiguous)

    if ambiguous_step_count > 0:
        verdict = "ambiguous_intermediate_step"
    elif reassignment_step_count > 0:
        verdict = "step_reassignment_detected"
    elif endpoint_check["outcome"] == "lower_rms":
        verdict = "physical_exchange_supported"
    elif endpoint_check["outcome"] == "ambiguous":
        verdict = "endpoint_ambiguous_steps_consistent"
    else:
        verdict = "no_exchange_detected"

    tracked_endpoint_cycles = None if tracked is None else _cycles(tracked, indices)

    warnings = [
        "Intermediate-frame site exchange verification depends on saved-frame sampling; "
        "rapid swaps between saved frames cannot be ruled out.",
    ]
    if not all_sites_selected:
        warnings.append(
            "Only selected site_indices were checked; exchanges involving unselected like-element sites are excluded."
        )
    if variable_cell:
        warnings.append(
            "The cell changes across the trajectory; step checks use arriving cells and the endpoint check uses the final cell."
        )
    if verdict == "physical_exchange_supported":
        warnings.append(
            "Endpoint positions match a non-trivial like-element permutation while every consecutive saved step keeps file order."
        )
    elif verdict == "step_reassignment_detected":
        warnings.append(
            "At least one consecutive saved step has a lower-RMS like-element permutation; inspect reassignment_events for relabeling or large jumps."
        )
    elif verdict == "ambiguous_intermediate_step":
        warnings.append(
            "At least one intermediate step has near-tied like-element assignments; tracked endpoint permutation is withheld."
        )
    elif verdict == "endpoint_ambiguous_steps_consistent":
        warnings.append(
            "Every intermediate step uniquely keeps file order, though the endpoint comparison is symmetric or near-tied."
        )

    summary = {
        "method": "intermediate_frame_minimum_squared_distance_v1",
        "scope": scope,
        "verdict": verdict,
        "steps_checked": len(frames) - 1,
        "reassignment_step_count": reassignment_step_count,
        "ambiguous_step_count": ambiguous_step_count,
        "reassignment_events": reassignment_events,
        "events_truncated": events_truncated,
        "ambiguous_step_frames": ambiguous_step_frames,
        "ambiguous_elements": sorted(ambiguous_elements_all),
        "tracked_endpoint_cycles": tracked_endpoint_cycles,
        "endpoint_check": endpoint_check,
        "variable_cell": variable_cell,
    }
    return summary, row_annotations, warnings
