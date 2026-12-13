"""Bind a published table to one supported public page layout and selection."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from .table_columns import MAX_ROWS, PERIODIC, PW_NAMES, STRUCTURES, TABLE_COLUMNS, number, require

# (public command, layout, optional selection keys). No arbitrary dispatch is exposed.
_FRAME_KEYS = {"start_frame", "end_frame", "site_indices"}
_QE_KEYS = {"source", "target_pressure_kbar"}
_BADER_KEYS = {"source", "length_unit", "density_kind"}
SPECS = {
    "structure": ("vasp.read_structure", "structure-1", {"source"}),
    "relaxation": ("structure_analysis.relaxation", "geometry-1", {"periodic_axes", "constraint_tolerance"}),
    "xdatcar": ("vasp.read_xdatcar", "xdatcar-1", _FRAME_KEYS | {"stride"}),
    "trajectory": ("structure_analysis.trajectory", "trajectory-1", _FRAME_KEYS | {"pair", "periodic_axes"}),
    "bader": ("vasp.read_bader", "bader-acf-1", set()),
    "bader_sites": ("structure_analysis.bader_sites", "bader-sites-1", _BADER_KEYS | {"periodic_axes"}),
    "vibrations": ("vasp.read_vibrations", "vibrations-1", {"assume_default_masses"}),
    "qe_cycles": ("qe.read_scf", "qe-scf-1", _QE_KEYS),
    "qe_iterations": ("qe.read_scf", "qe-scf-1", _QE_KEYS),
    "qe_forces": ("qe.read_forces", "qe-forces-1", _QE_KEYS | {"cycle_index"}),
}
_ROLES = {
    "relaxation": ["POSCAR", "CONTCAR"], "xdatcar": ["XDATCAR"], "trajectory": ["XDATCAR"],
    "bader": ["ACF.dat"], "vibrations": ["OUTCAR"],
}
TABLE_ROLES = frozenset({"POSCAR", "CONTCAR", "XDATCAR", "ACF.dat", "OUTCAR", "pwscf_stdout"})


def valid_source_name(role: str, name: str) -> bool:
    return name.casefold() in PW_NAMES if role == "pwscf_stdout" else name.casefold() == role.casefold()


def check_selection(dataset: str, selection: dict) -> None:
    require(dataset in SPECS and type(selection) is dict and set(selection) <= SPECS[dataset][2])
    require(all(v is not None for v in selection.values()))
    if dataset == "bader_sites":
        require(_BADER_KEYS <= selection.keys())
        require(selection["length_unit"] in ("bohr", "angstrom"))
        require(selection["density_kind"] in ("electron_density", "spin_density"))
    if "source" in selection:
        require(selection["source"] in (PW_NAMES if dataset.startswith("qe_") else STRUCTURES))
    require(selection.get("periodic_axes", "abc") in PERIODIC)
    require(type(selection.get("assume_default_masses", False)) is bool)
    for k in ("target_pressure_kbar", "constraint_tolerance"):
        if k in selection:
            require(number(selection[k]))
    require(0 <= selection.get("constraint_tolerance", 0) <= 0.1)
    require(abs(selection.get("target_pressure_kbar", 0)) <= 1_000_000)
    for key in ("start_frame", "end_frame", "stride", "cycle_index"):
        if key in selection:
            require(type(selection[key]) is int and 1 <= selection[key] <= (8192 if key == "cycle_index" else 16384))
    for key in ("site_indices", "pair"):
        if key in selection:
            values = selection[key]
            require(type(values) is list and 1 <= len(values) <= 128)
            require(all(type(i) is int and 1 <= i <= 4096 for i in values) and len(set(values)) == len(values))
            if key == "pair":
                require(len(values) == 2)


def source_roles(dataset: str, selection: dict) -> list[str]:
    if dataset.startswith("qe_"):
        return ["pwscf_stdout"]
    if dataset == "bader_sites":
        return ["ACF.dat", selection["source"]]
    if dataset == "structure":
        return [selection.get("source", "POSCAR")]
    return _ROLES[dataset]


def check_sources(dataset: str, selection: dict, sources: list[dict]) -> None:
    require([s["role"] for s in sources] == source_roles(dataset, selection))
    require(len({Path(s["relative_path"]).parent for s in sources}) == 1)
    require(all(s["size_bytes"] > 0 for s in sources))
    if dataset.startswith("qe_"):
        require(Path(sources[0]["relative_path"]).name.casefold() == selection.get("source", "pw.out"))


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def binding(metadata: dict, sources: list[dict], warnings: list[str], rows: list[dict]) -> str:
    """A reproducible consistency check. This digest is not a signature."""
    header = {k: v for k, v in metadata.items() if k != "binding_sha256"}
    digest = hashlib.sha256(canonical([header, sources, warnings]))
    for row in rows:
        digest.update(b"\n")
        digest.update(canonical(row))
    return digest.hexdigest()


def _keys(facts: dict, keys: str) -> None:
    require(set(facts) == set(keys.split()))


def _positive(value: Any, limit: int = 4096) -> bool:
    return type(value) is int and 1 <= value <= limit


def _matrix(value: Any) -> bool:
    return type(value) is list and len(value) == 3 and all(
        type(v) is list and len(v) == 3 and all(number(x) for x in v) for v in value
    )


def _numbers(facts: dict, keys: str, *, nullable: bool = False) -> None:
    for key in keys.split():
        require(number(facts[key]) or (nullable and facts[key] is None))


def _count(value, limit=MAX_ROWS):
    return type(value) is int and 0 <= value <= limit


def _flags(facts: dict, keys: str) -> None:
    require(all(type(facts[k]) is bool for k in keys.split()))


def _frame_facts(dataset: str, facts: dict, options: dict, count: int, source_rows: int) -> None:
    common = "atom_count frame_count start_frame last_frame selected_site_count variable_cell configuration_interval"
    if dataset == "xdatcar":
        _keys(facts, common + " stride blocks_per_frame first_configuration last_configuration")
    else:
        _keys(facts, common + " ambiguous_step_count ambiguous_pair_count mean_path_A final_unwrapped_msd_A2")
    require(_positive(facts["frame_count"], 16_384))
    require(_positive(facts["selected_site_count"]) and type(facts["variable_cell"]) is bool)
    require(facts["configuration_interval"] is None or _positive(facts["configuration_interval"], 10**12))
    require(facts["frame_count"] * facts["atom_count"] <= 512_000)
    if facts["frame_count"] == 1:
        require(facts["configuration_interval"] is None and not facts["variable_cell"])
    start, end = options.get("start_frame", 1), options.get("end_frame", facts["frame_count"])
    require(1 <= start <= end <= facts["frame_count"])
    stride = options.get("stride", 1)
    frames = range(start, end + 1, stride)
    require(_positive(facts["start_frame"], 16_384) and _positive(facts["last_frame"], 16_384))
    require(facts["start_frame"] == start and facts["last_frame"] == frames[-1])
    sites = options.get("site_indices", range(1, facts["atom_count"] + 1))
    require(len(sites) == facts["selected_site_count"] and max(sites) <= facts["atom_count"])
    if dataset == "xdatcar":
        first, final = facts["first_configuration"], facts["last_configuration"]
        require(_positive(first, 10**12 - 1) and _positive(final, 10**12 - 1))
        interval = facts["configuration_interval"]
        if interval is not None:
            require(final - first == (facts["frame_count"] - 1) * interval)
        elif facts["frame_count"] == 1:
            require(first == final)
        else:
            require(facts["frame_count"] >= 3 and final - first >= facts["frame_count"])
        blocks = (len(sites) + 127) // 128
        require(_positive(facts["stride"], 16_384) and facts["stride"] == stride)
        require(_positive(facts["blocks_per_frame"]) and facts["blocks_per_frame"] == blocks)
        require(len(frames) * blocks == source_rows and len(frames) * len(sites) == count)
    else:
        require(count == len(frames) and count * len(sites) <= 131_072)
        require(all(k in sites for k in options.get("pair", [])))
        require(_count(facts["ambiguous_step_count"], count - 1) and _count(facts["ambiguous_pair_count"], count))
        _numbers(facts, "mean_path_A final_unwrapped_msd_A2", nullable=True)


def _bader_facts(dataset: str, facts: dict) -> None:
    common = "atom_count charge_balance charge_residual vacuum_charge reported_total"
    allowed = ("within_rounding", "missing_vacuum", "mismatch", "insufficient_precision")
    require(facts.get("charge_balance") in allowed)
    if dataset == "bader":
        _keys(facts, common + " atomic_charge_sum atomic_volume_sum vacuum_volume charge_rounding_bound "
              "reported_total_rounding_bound vacuum_charge_rounding_bound vacuum_volume_rounding_bound "
              "volume_with_vacuum volume_rounding_bound")
        _numbers(facts, "reported_total atomic_charge_sum atomic_volume_sum reported_total_rounding_bound")
        _numbers(facts, "charge_residual vacuum_charge vacuum_volume charge_rounding_bound "
                 "vacuum_charge_rounding_bound vacuum_volume_rounding_bound volume_with_vacuum volume_rounding_bound",
                 nullable=True)
    else:
        _keys(facts, common + " maximum_position_error_A position_tolerance_A cell_volume_A3 volume_with_vacuum_A3 "
              "volume_residual_A3 volume_relative_tolerance density_source_verified")
        _numbers(facts, "charge_residual vacuum_charge reported_total maximum_position_error_A position_tolerance_A "
                 "cell_volume_A3 volume_with_vacuum_A3 volume_residual_A3 volume_relative_tolerance")
        require(facts["density_source_verified"] is False and facts["charge_balance"] == "within_rounding")
        require(facts["position_tolerance_A"] == 0.001 and facts["volume_relative_tolerance"] == 0.0001)
        require(facts["cell_volume_A3"] > 0 and facts["volume_with_vacuum_A3"] > 0)
        require(0 <= facts["maximum_position_error_A"] <= facts["position_tolerance_A"])
        require(abs(facts["charge_residual"]) <= 0.05)


def _version(value: Any) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}", value) is not None


def _vibration_facts(facts: dict, options: dict, count: int) -> None:
    _keys(facts, "atom_count vasp_version ibrion mode_scope completed imaginary_count zero_energy_count "
          "mass_source ions_per_type species_masses_u defaults_available diagnostics")
    require(facts["vasp_version"] is None or _version(facts["vasp_version"]))
    require(facts["ibrion"] is None or (type(facts["ibrion"]) is int and abs(facts["ibrion"]) < 10_000))
    require(facts["atom_count"] <= 1024 and count <= 3 * facts["atom_count"])
    require(facts["mode_scope"] == ("full_3N" if count == 3 * facts["atom_count"] else "reported_subspace"))
    require(_count(facts["imaginary_count"], count) and _count(facts["zero_energy_count"], count))
    _flags(facts, "completed defaults_available")
    source = facts["mass_source"]
    require(source in ("assumed_potential_defaults", "outcar_summary", "unavailable"))
    if source == "assumed_potential_defaults":
        require(options.get("assume_default_masses") is True and facts["defaults_available"])
    counts, masses = facts["ions_per_type"], facts["species_masses_u"]
    if counts is not None:
        require(type(counts) is list and all(_positive(n) for n in counts) and sum(counts) == facts["atom_count"])
    if source == "unavailable":
        require(masses is None)
    else:
        require(type(counts) is list and type(masses) is list and len(counts) == len(masses))
        require(all(number(v) and v > 0 for v in masses))
    _diagnostics(facts["diagnostics"])


def _diagnostics(value: Any) -> None:
    require(type(value) is list and len(value) <= 64)
    require(all(type(v) is str and re.fullmatch(r"[a-zA-Z0-9_]{1,64}", v) for v in value))
    require(value == sorted(set(value)))


def _qe_facts(dataset: str, facts: dict, options: dict, count: int) -> None:
    keys = "program_version cycle_count iteration_count electronic ionic completed diagnostics job_done bfgs_observed"
    if dataset == "qe_forces":
        keys += " cycle_index maximum_site_index maximum_eV_per_A rms_eV_per_A reported_total_Ry_per_bohr "
        keys += "reported_norm_matches_all_components component_blocks_ignored cycle_electronic"
    _keys(facts, keys)
    require(_version(facts["program_version"]) and _positive(facts["cycle_count"], 8192))
    require(_count(facts["iteration_count"], 65536))
    _flags(facts, "job_done bfgs_observed")
    for key in ("electronic", "ionic", "completed"):
        require(facts[key] in ("not_converged", "converged", "not_applicable", "unknown"))
    _diagnostics(facts["diagnostics"])
    diagnostics = set(facts["diagnostics"])
    require("no_cycle" not in diagnostics and facts["electronic"] != "not_applicable")
    require(facts["job_done"] == ("no_job_done" not in diagnostics))
    if "target_pressure_kbar" in options:
        require(facts["bfgs_observed"] and "pressure_target_missing" not in diagnostics)
    if diagnostics & {"execution_error", "walltime"}:
        require(facts["completed"] == "not_converged")
    elif facts["job_done"] and "unexpected_footer" not in diagnostics:
        require(facts["completed"] == "converged")
    else:
        require(facts["completed"] == "unknown")
    if facts["ionic"] == "converged":
        require(facts["bfgs_observed"] and facts["completed"] == facts["electronic"] == "converged")
        require(not diagnostics & {"pressure_target_missing", "pressure_outside_tolerance", "pressure_unconfirmed",
                                   "optimization_energy_conflict", "bfgs_conflict", "force_unconfirmed", "step_limit"})
    if dataset == "qe_forces":
        require(_positive(facts["cycle_index"], facts["cycle_count"]) and count <= 4096)
        require(facts["cycle_index"] == options.get("cycle_index", facts["cycle_count"]))
        require(facts["cycle_electronic"] == "converged")
        require(_positive(facts["maximum_site_index"], count) and _count(facts["component_blocks_ignored"], 6))
        _numbers(facts, "maximum_eV_per_A rms_eV_per_A reported_total_Ry_per_bohr")
        require(facts["reported_total_Ry_per_bohr"] >= 0)
        _flags(facts, "reported_norm_matches_all_components")
    else:
        require(count == facts["cycle_count" if dataset == "qe_cycles" else "iteration_count"])


class TableEvidence(BaseModel):
    """Strict metadata for one page selection. Facts are dataset-specific closed objects."""

    model_config = ConfigDict(extra="forbid", strict=True)
    dataset: StrictStr
    command: StrictStr
    layout_version: StrictStr
    dataset_id: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    source_rows: StrictInt = Field(ge=1, le=MAX_ROWS)
    row_count: StrictInt = Field(ge=1, le=MAX_ROWS)
    scientific_status: Literal["ok", "partial"]
    selection: dict[str, Any]
    facts: dict[str, Any]
    binding_sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _validate(self) -> TableEvidence:
        try:
            self.check()
        except (TypeError, KeyError, ValueError, OverflowError, IndexError, RecursionError):
            raise ValueError("Invalid scientific table evidence.") from None
        return self

    def check(self) -> None:
        d, f, opts = self.dataset, self.facts, self.selection
        check_selection(d, opts)
        require("table." + d in TABLE_COLUMNS and (self.command, self.layout_version) == SPECS[d][:2])
        require(d == "xdatcar" or self.row_count == self.source_rows)
        if d.startswith("qe_"):
            _qe_facts(d, f, opts, self.row_count)
            require(self.scientific_status == ("partial" if f["diagnostics"] else "ok"))
            return
        require(_positive(f["atom_count"]))
        if d in ("trajectory", "xdatcar"):
            _frame_facts(d, f, opts, self.row_count, self.source_rows)
            if d == "trajectory" or (f["frame_count"] > 1 and f["configuration_interval"] is None):
                require(self.scientific_status == "partial")
            return
        if d == "vibrations":
            _vibration_facts(f, opts, self.row_count)
            if (f["imaginary_count"] or f["zero_energy_count"] or not f["completed"] or f["diagnostics"]
                    or f["mass_source"] == "assumed_potential_defaults" or f["mode_scope"] != "full_3N"
                    or (opts.get("assume_default_masses") and f["mass_source"] == "unavailable")):
                require(self.scientific_status == "partial")
            return
        require(f["atom_count"] == self.row_count)
        if d in ("bader", "bader_sites"):
            _bader_facts(d, f)
            require(self.scientific_status == "partial")
        elif d == "structure":
            _keys(f, "atom_count lattice_A input_coordinates selective_dynamics constraint_basis parser_version")
            require(_matrix(f["lattice_A"]) and f["input_coordinates"] in ("cartesian", "direct"))
            require(type(f["selective_dynamics"]) is bool and f["constraint_basis"] == "direct")
            require(_version(f["parser_version"]))
        elif d == "relaxation":
            _keys(f, "atom_count lattice_A initial_lattice_A initial_volume_A3 final_volume_A3 volume_change_fraction "
                  "max_displacement_A max_displacement_site rms_displacement_A ambiguous_images fixed_components "
                  "violated_components changed_mask_sites")
            require(_matrix(f["lattice_A"]) and _matrix(f["initial_lattice_A"]))
            _numbers(f, "initial_volume_A3 final_volume_A3 volume_change_fraction max_displacement_A rms_displacement_A")
            require(f["initial_volume_A3"] > 0 and f["final_volume_A3"] > 0)
            require(_positive(f["max_displacement_site"], self.row_count))
            for key in ("ambiguous_images", "fixed_components", "violated_components", "changed_mask_sites"):
                require(_count(f[key], self.row_count * 3))
            if f["ambiguous_images"] or f["violated_components"] or f["changed_mask_sites"]:
                require(self.scientific_status == "partial")
