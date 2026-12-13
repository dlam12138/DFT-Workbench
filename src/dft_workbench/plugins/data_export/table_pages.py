"""Collect bounded public plugin pages and project their selected scalar fields."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.security import safe_relative_path
from .manifest import SourceRecord, validate_source_records
from .table_columns import MAX_BYTES, MAX_ROWS, TABLE_COLUMNS, normalize, number, require
from .table_contract import SPECS, TableEvidence, canonical, check_selection, check_sources
from .table_validation import trajectory_volume

_PAGE_FIELDS = {"rows", "offset", "returned_rows", "next_offset"}
_UNAVAILABLE = {ErrorCode.COMMAND_UNKNOWN, ErrorCode.PLUGIN_DISABLED, ErrorCode.PLUGIN_NOT_FOUND}


@dataclass
class Table:
    name: str
    rows: list[dict]
    sources: list[SourceRecord]
    evidence: dict
    warnings: list[str]
    status: Status


def _pick(obj: dict, keys: str) -> dict:
    return {key: obj[key] for key in keys.split()}


def _facts(dataset: str, data: dict, options: dict) -> dict:
    if dataset == "structure":
        return _pick(data, "atom_count lattice_A input_coordinates selective_dynamics constraint_basis parser_version")
    if dataset == "relaxation":
        require(data["mapping"] == "file_order" and data["reference"] == "initial_fractional_in_final_cell")
        require(data["periodic_axes"] == options.get("periodic_axes", "abc"))
        require(data["constraints"]["tolerance"] == options.get("constraint_tolerance", 1e-6))
        return {
            **_pick(data, "atom_count lattice_A initial_lattice_A initial_volume_A3 final_volume_A3 "
                          "volume_change_fraction max_displacement_A max_displacement_site rms_displacement_A "
                          "ambiguous_images"),
            **_pick(data["constraints"], "fixed_components violated_components changed_mask_sites"),
        }
    if dataset == "xdatcar":
        require(data["selected_frame_count"] * data["blocks_per_frame"] == data["total_rows"])
        return {
            **_pick(data, "atom_count frame_count start_frame selected_site_count variable_cell "
                          "configuration_interval stride blocks_per_frame first_configuration last_configuration"),
            "last_frame": data["last_selected_frame"],
        }
    if dataset == "trajectory":
        require(data["periodic_axes"] == options.get("periodic_axes", "abc"))
        require(data["site_indices"] == options.get("site_indices") and data["pair_indices"] == options.get("pair"))
        require(data["mapping"] == "file_order" and data["reference"] == "previous_fractional_in_current_cell")
        return {
            **_pick(data, "atom_count start_frame selected_site_count variable_cell configuration_interval "
                          "ambiguous_step_count ambiguous_pair_count mean_path_A final_unwrapped_msd_A2"),
            "frame_count": data["source_frame_count"], "last_frame": data["end_frame"],
        }
    if dataset == "bader":
        require(data["length_unit"] is data["density_kind"] is data["charge_transfer_e"] is None)
        return _pick(data, "atom_count charge_balance charge_residual vacuum_charge reported_total atomic_charge_sum "
                     "atomic_volume_sum vacuum_volume charge_rounding_bound reported_total_rounding_bound "
                     "vacuum_charge_rounding_bound vacuum_volume_rounding_bound volume_with_vacuum volume_rounding_bound")
    if dataset == "bader_sites":
        require(data["structure_source"] == options["source"] and data["mapping"] == "file_order")
        require(data["declared_length_unit"] == options["length_unit"])
        require(data["declared_density_kind"] == options["density_kind"])
        require(data["periodic_axes"] == options.get("periodic_axes", "abc") and data["charge_transfer_e"] is None)
        require(data["blocking_reasons"] == [] and data["atom_count"] == data["basin_count"])
        return _pick(data, "atom_count charge_balance charge_residual vacuum_charge reported_total "
                     "maximum_position_error_A position_tolerance_A cell_volume_A3 volume_with_vacuum_A3 "
                     "volume_residual_A3 volume_relative_tolerance density_source_verified")
    if dataset == "vibrations":
        mass = data["mass_evidence"]
        return {
            **_pick(data, "atom_count vasp_version ibrion mode_scope completed imaginary_count zero_energy_count diagnostics"),
            "mass_source": mass["source"],
            **_pick(mass, "ions_per_type species_masses_u defaults_available"),
        }
    require(data["engine"] == "qe" and data["program"] == "PWSCF")
    require(data["target_pressure_kbar"] == options.get("target_pressure_kbar"))
    require(data["conversion"] == {
        "eV_per_Ry": 13.605693122990, "angstrom_per_bohr": 0.529177210544, "constants": "CODATA_2022",
    })
    facts = {
        **_pick(data, "program_version cycle_count iteration_count diagnostics job_done bfgs_observed"),
        **_pick(data["convergence"], "electronic ionic completed"),
    }
    if dataset == "qe_forces":
        facts.update(_pick(data, "cycle_index cycle_electronic"))
        facts.update(_pick(data["force_summary"], "maximum_site_index maximum_eV_per_A rms_eV_per_A "
                           "reported_total_Ry_per_bohr reported_norm_matches_all_components component_blocks_ignored"))
        require(data["force_summary"]["atom_count"] == data["total_rows"])
    else:
        require(data["view"] == dataset.removeprefix("qe_"))
    return facts


def _split(name: str, values, axes: str = "xyz") -> dict:
    require(values is None or (type(values) in (list, tuple) and len(values) == 3))
    return {f"{name}_{a}": values[i] if values is not None else None for i, a in enumerate(axes)}


def _mask(flags):
    if flags is None:
        return None
    require(type(flags) in (list, tuple) and len(flags) == 3 and all(type(v) is bool for v in flags))
    return "".join("T" if value else "F" for value in flags)


def _positions(data: dict, row: dict, options: dict, index: int):
    chosen = options.get("site_indices", range(1, data["atom_count"] + 1))
    block = index % data["blocks_per_frame"]
    offset = 128 * block
    require(type(row["site_offset"]) is int and row["site_offset"] == offset)
    require(row["site_indices"] == list(chosen[offset:offset + 128]))
    matrix = row["lattice_A"]
    require(type(matrix) in (list, tuple) and len(matrix) == 3 and number(row["volume_A3"]) and row["volume_A3"] > 0)
    require(all(type(v) in (list, tuple) and len(v) == 3 and all(number(x) for x in v) for v in matrix))
    require(math.isclose(row["volume_A3"], trajectory_volume(matrix), rel_tol=1e-9))
    common = _pick(row, "frame_index configuration_number")
    for axis, vector in zip("abc", matrix, strict=True):
        common.update(_split("lattice_" + axis, vector))
    for site, element, position in zip(row["site_indices"], row["elements"], row["fractional"], strict=True):
        yield {**common, "site_index": site, "element": element, **_split("fractional", position, "abc")}


def _project(dataset: str, row: dict, data: dict) -> dict:
    if dataset == "structure":
        return {**_pick(row, "site_index element"), **_split("fractional", row["fractional"], "abc"),
                **_split("cartesian", row["cartesian_A"]), "movable_abc": _mask(row["movable"])}
    if dataset == "relaxation":
        fixed = row["fixed_delta_fractional"]
        require(type(fixed) is dict and fixed.keys() <= set("abc") and type(row["violated_axes"]) is list)
        return {
            **_pick(row, "site_index element displacement_norm_A nearest_image_count"),
            **_split("image", row["image"], "abc"), **_split("displacement", row["displacement_A"]),
            "initial_movable_abc": _mask(row["initial_movable"]), "final_movable_abc": _mask(row["final_movable"]),
            **{f"fixed_delta_{axis}": fixed.get(axis) for axis in "abc"},
            "violated_axes": "".join(row["violated_axes"]) or None,
        }
    if dataset == "trajectory":
        step, pair = row["step"], row["pair"]
        keys = "rms_A mean_A maximum_A maximum_site ambiguous_sites"
        return {
            **_pick(row, "frame_index configuration_number volume_A3 mean_path_A unwrapped_msd_A2"),
            **(_pick(step, keys) if step is not None else dict.fromkeys(keys.split())),
            "pair_distance_A": pair["distance_A"] if pair is not None else None,
            "nearest_image_count": pair["nearest_image_count"] if pair is not None else None,
            **_split("image", pair["image"] if pair is not None else None, "abc"),
        }
    if dataset == "bader":
        return {
            **_pick(row, "site_index charge minimum_distance atomic_volume coordinate_rounding_bound "
                        "charge_rounding_bound volume_rounding_bound"),
            **_split("position", row["position"]),
        }
    if dataset == "bader_sites":
        require(row["charge_transfer_e"] is None)
        return {
            **_pick(row, "site_index element position_error_A integral atomic_volume_A3 minimum_distance_A"),
            **_split("image", row["image"], "abc"),
        }
    if dataset == "vibrations":
        return row
    if dataset == "qe_forces":
        return {
            "cycle_index": data["cycle_index"],
            **_pick(row, "site_index type_index norm_eV_per_A"),
            **_split("force_Ry_per_bohr", row["force_Ry_per_bohr"]),
            **_split("force_eV_per_A", row["force_eV_per_A"]),
        }
    common = {
        **_pick(row, "cycle_index estimated_accuracy_Ry eigenvalue_warning_count"),
        "accuracy_operator": {"<": "lt", "=": "eq", None: None}[row["accuracy_operator"]],
    }
    if dataset == "qe_iterations":
        return {
            **common,
            **_pick(row, "iteration_index energy_Ry energy_eV marked_total total_magnetization_muB "
                        "absolute_magnetization_muB"),
            **_split("magnetization", row["magnetization_vector_muB"]),
        }
    force, stress = row["force_summary"], row["stress"]
    return {
        **common,
        **_pick(row, "iteration_count electronic reported_total_energy_Ry reported_total_energy_eV "
                    "fermi_energy_eV highest_occupied_eV lowest_unoccupied_eV"),
        "maximum_eV_per_A": force["maximum_eV_per_A"] if force is not None else None,
        "rms_eV_per_A": force["rms_eV_per_A"] if force is not None else None,
        "pressure_kbar": stress["pressure_kbar"] if stress is not None else None,
        "pressure_GPa": stress["pressure_GPa"] if stress is not None else None,
        "scf_threshold_Ry": row["settings"].get("scf_threshold_Ry"),
    }


def _dependency(command: str) -> WorkbenchError:
    plugin = command.split(".")[0]
    return WorkbenchError(ErrorCode.PLUGIN_DEPENDENCY_MISSING, f"Enable {plugin} before exporting this table.")


def _page(context: PluginContext, command: str, params: dict) -> ResultEnvelope:
    try:
        page = context.call(command, **params)
    except WorkbenchError as exc:
        if exc.code in _UNAVAILABLE:
            raise _dependency(command) from None
        raise
    require(isinstance(page, ResultEnvelope) and page.command == command)
    if page.status in {Status.ERROR, Status.INVALID}:
        first = page.errors[0] if page.errors else None
        if first and first.code in _UNAVAILABLE:
            raise _dependency(command)
        if first:
            raise WorkbenchError(first.code, first.message, details=first.details)
        raise ValueError("Missing upstream data.")
    if page.status == Status.UNKNOWN or not page.data or not page.data.get("rows"):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "No usable rows for the requested table.",
                             details={"reason": "missing_source"})
    require(not page.errors and page.status in {Status.OK, Status.PARTIAL} and type(page.data) is dict)
    return page


def _limit():
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, "The table exceeds the supported row count.",
                          details={"reason": "record_limit"})


def _collect(context: PluginContext, dataset: str, workspace: str, directory: str, options: dict) -> Table:
    command, layout, _ = SPECS[dataset]
    name = "table." + dataset
    require(name in TABLE_COLUMNS)
    params = {**options, "workspace_id": workspace, "calculation_path": directory, "offset": 0, "limit": 256}
    if dataset in ("qe_cycles", "qe_iterations"):
        params["view"] = dataset.removeprefix("qe_")
    page = _page(context, command, params)
    header = {k: v for k, v in page.data.items() if k not in _PAGE_FIELDS}
    total, identity = header["total_rows"], header["dataset_id"]
    require(type(total) is int and total > 0 and header["layout_version"] == layout)
    require(type(identity) is str and re.fullmatch("[0-9a-f]{64}", identity) is not None)
    if total > MAX_ROWS:
        raise _limit()
    expected = total
    if dataset == "xdatcar":
        require(all(type(header[k]) is int and header[k] > 0 for k in (
            "atom_count", "blocks_per_frame", "selected_frame_count", "selected_site_count",
        )))
        require(header["atom_count"] <= 4096)
        expected = header["selected_frame_count"] * header["selected_site_count"]
        if expected > MAX_ROWS:
            raise _limit()
    sources = validate_source_records(header["source_files"], table=True)
    source_values = [item.model_dump() for item in sources]
    check_sources(dataset, options, source_values)
    folder = safe_relative_path(directory, allow_root=True)
    require(all(safe_relative_path(item.relative_path).parent == folder for item in sources))
    warnings = list(page.warnings)
    require(len(warnings) <= 128 and all(type(w) is str and 0 < len(w) <= 4000 for w in warnings))
    status = Status.PARTIAL if warnings or page.status == Status.PARTIAL else Status.OK
    evidence = {
        "dataset": dataset, "command": command, "layout_version": layout, "dataset_id": identity,
        "source_rows": total, "row_count": expected, "scientific_status": status.value,
        "selection": options, "facts": json.loads(canonical(_facts(dataset, header, options))),
    }
    # Check selection bounds and dimensions before expanding XDATCAR blocks.
    TableEvidence.model_validate({**evidence, "binding_sha256": "0" * 64})
    budget = min(MAX_BYTES, context.config.security.max_file_size_bytes)
    binding_digest = hashlib.sha256(canonical([evidence, source_values, warnings]))
    rows = []
    offset = used = 0
    signature = canonical([header, page.status.value, warnings])
    while True:
        data = page.data
        current = {k: v for k, v in data.items() if k not in _PAGE_FIELDS}
        if signature != canonical([current, page.status.value, page.warnings]):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The source changed between table pages.",
                                 details={"reason": "dataset_changed"})
        records = data["rows"]
        require(type(records) is list and 0 < len(records) <= 256)
        require(type(data["offset"]) is int and data["offset"] == offset)
        require(type(data["returned_rows"]) is int and data["returned_rows"] == len(records))
        end = offset + len(records)
        require(end <= total)
        if end == total:
            require(data["next_offset"] is None)
        else:
            require(type(data["next_offset"]) is int and data["next_offset"] == end)
        for index, record in enumerate(records, offset):
            require(type(record) is dict)
            if dataset == "xdatcar":
                projected = _positions(header, record, options, index)
            else:
                projected = (_project(dataset, record, header),)
            for raw in projected:
                if len(rows) >= expected:
                    raise ValueError("Too many table rows.")
                row = normalize(name, raw)
                encoded = canonical(row)
                used += len(encoded) + 1
                if used > budget:
                    raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The selected rows exceed the export buffer limit.")
                binding_digest.update(b"\n")
                binding_digest.update(encoded)
                rows.append(row)
        if end == total:
            break
        offset = end
        params.update(offset=offset, expected_id=identity)
        page = _page(context, command, params)
    require(len(rows) == expected)
    evidence["binding_sha256"] = binding_digest.hexdigest()
    return Table(name, rows, sources, evidence, warnings, status)


def collect_table(context: PluginContext, dataset: str, workspace: str, directory: str, options: dict) -> Table:
    try:
        check_selection(dataset, options)
    except (TypeError, ValueError, KeyError):
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID, "Missing or unrelated parameters for the selected scientific table.",
        ) from None
    try:
        return _collect(context, dataset, workspace, directory, options)
    except (KeyError, TypeError, ValueError, ArithmeticError, IndexError, RecursionError, AttributeError):
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID, "Malformed or incomplete public table pages.", details={"reason": "table_page_invalid"},
        ) from None
