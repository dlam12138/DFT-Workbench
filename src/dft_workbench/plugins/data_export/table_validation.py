"""Independent invariants checkable from fixed table columns and their manifest."""

from __future__ import annotations

import math
from decimal import Decimal, localcontext

from .table_columns import require
from .table_contract import TableEvidence, binding, check_sources

_RY_EV = 13.605693122990
_FORCE_FACTOR = _RY_EV / 0.529177210544


def _close(a, b) -> None:
    if a is None or b is None:
        require(a is b)
    else:
        require(math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12))


def _vector(row, name, axes="xyz"):
    return tuple(row[f"{name}_{x}"] for x in axes)


def _determinant(lattice):
    a, b, c = lattice
    det = math.fsum(a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] - b[(i + 2) % 3] * c[(i + 1) % 3]) for i in range(3))
    require(math.isfinite(det) and det != 0)
    return det


def _volume(lattice):
    return abs(_determinant(lattice))


def trajectory_volume(lattice):
    """XDATCAR exposes scaled vectors of a right-handed cell."""
    volume = _determinant(lattice)
    require(volume > 0)
    return volume


def _sites(rows, options):
    for i, row in enumerate(rows, 1):
        require(row["site_index"] == i)
        if "image_a" in row:
            _image(row, options)


def _image(row, options):
    for axis in "abc":
        if axis not in options.get("periodic_axes", "abc"):
            require(row["image_" + axis] == 0)


def _structure(rows, facts):
    lattice = facts["lattice_A"]
    _volume(lattice)
    for row in rows:
        require((row["movable_abc"] is not None) == facts["selective_dynamics"])
        for x, axis in zip(_vector(row, "cartesian"), zip(*lattice, strict=True), strict=True):
            _close(x, math.sumprod(_vector(row, "fractional", "abc"), axis))


def _relaxation(rows, facts, options):
    initial, final = _volume(facts["initial_lattice_A"]), _volume(facts["lattice_A"])
    _close(initial, facts["initial_volume_A3"])
    _close(final, facts["final_volume_A3"])
    _close(final / initial - 1, facts["volume_change_fraction"])
    constraints = failed = changed = tied = 0
    distances = []
    for row in rows:
        length = row["displacement_norm_A"]
        _close(length, math.hypot(*_vector(row, "displacement")))
        distances.append(length)
        tied += row["nearest_image_count"] > 1
        changed += row["initial_movable_abc"] != row["final_movable_abc"]
        mask = row["initial_movable_abc"] or "TTT"
        violations = ""
        for axis, flag in zip("abc", mask, strict=True):
            delta = row["fixed_delta_" + axis]
            require((delta is None) == (flag == "T"))
            if delta is not None:
                constraints += 1
                if abs(delta) > options.get("constraint_tolerance", 1e-6):
                    violations += axis
                    failed += 1
        require(row["violated_axes"] == (violations or None))
    require((constraints, failed, changed, tied) == (
        facts["fixed_components"], facts["violated_components"], facts["changed_mask_sites"], facts["ambiguous_images"],
    ))
    _close(facts["max_displacement_A"], max(distances))
    require(facts["max_displacement_site"] == distances.index(max(distances)) + 1)
    _close(facts["rms_displacement_A"], math.sqrt(math.sumprod(distances, distances) / len(rows)))


def _frame(row, facts, expected, last):
    require(row["frame_index"] == expected)
    current = row["configuration_number"]
    require(current <= 999_999_999_999)
    if last is not None:
        require(current > last)
        if facts["configuration_interval"] is not None:
            require(current - last == facts["configuration_interval"] * facts.get("stride", 1))
    return current


def _xdatcar(rows, facts, options):
    sites = options.get("site_indices", range(1, facts["atom_count"] + 1))
    previous = last_lattice = None
    varied = False
    elements = {}
    for start in range(0, len(rows), len(sites)):
        expected = facts["start_frame"] + start // len(sites) * facts["stride"]
        previous = _frame(rows[start], facts, expected, previous)
        first, final = facts["first_configuration"], facts["last_configuration"]
        require(first + expected - 1 <= previous <= final - (facts["frame_count"] - expected))
        if expected == 1 or facts["configuration_interval"]:
            require(previous == first + (expected - 1) * (facts["configuration_interval"] or 1))
        if expected == facts["frame_count"]:
            require(previous == final)
        lattice = tuple(_vector(rows[start], "lattice_" + axis) for axis in "abc")
        trajectory_volume(lattice)
        if last_lattice and last_lattice != lattice:
            require(facts["variable_cell"])
            varied = True
        last_lattice = lattice
        for i, row in zip(sites, rows[start:start + len(sites)], strict=True):
            require(row["site_index"] == i and row["frame_index"] == expected and row["configuration_number"] == previous)
            require(elements.setdefault(i, row["element"]) == row["element"])
            require(lattice == tuple(_vector(row, "lattice_" + axis) for axis in "abc"))
    if len(rows) == facts["frame_count"] * len(sites):
        require(varied == facts["variable_cell"])


def _trajectory(rows, facts, options):
    selected = set(options.get("site_indices", range(1, facts["atom_count"] + 1)))
    tied_steps = tied_pairs = 0
    previous = None
    path = 0.0
    stopped = False
    for i, row in enumerate(rows):
        previous = _frame(row, facts, facts["start_frame"] + i, previous)
        for key in ("rms_A", "mean_A", "maximum_A", "maximum_site", "ambiguous_sites"):
            require((row[key] is None) == (i == 0))
        if i:
            require(row["mean_A"] <= row["rms_A"] + 1e-12 and row["rms_A"] <= row["maximum_A"] + 1e-12)
            require(row["maximum_site"] in selected and row["ambiguous_sites"] <= len(selected))
            path += row["mean_A"]
            if row["ambiguous_sites"]:
                stopped = True
                tied_steps += 1
            if row["volume_A3"] != rows[i - 1]["volume_A3"]:
                require(facts["variable_cell"])
                stopped = True
        else:
            _close(row["unwrapped_msd_A2"], 0.0)
        _close(row["mean_path_A"], path)
        if stopped or row["unwrapped_msd_A2"] is None:
            require(row["unwrapped_msd_A2"] is None and (stopped or facts["variable_cell"]))
            stopped = True
        count = row["nearest_image_count"]
        require((count is not None) == ("pair" in options) == (row["pair_distance_A"] is not None))
        require(all((k is not None) == (count == 1) for k in _vector(row, "image", "abc")))
        if count == 1:
            _image(row, options)
        if count and count > 1:
            tied_pairs += 1
    if facts["variable_cell"]:
        require(stopped)
    require(tied_steps == facts["ambiguous_step_count"] and tied_pairs == facts["ambiguous_pair_count"])
    _close(facts["mean_path_A"], path if len(rows) > 1 else None)
    _close(facts["final_unwrapped_msd_A2"], rows[-1]["unwrapped_msd_A2"] if len(rows) > 1 else None)


def _bader(rows, facts):
    # Original decimal precision is retained in the exported rounding bounds.
    def total(key):
        return sum(Decimal(str(row[key])) for row in rows)

    def value(key):
        require(facts[key] is not None)
        return Decimal(str(facts[key]))

    with localcontext() as ctx:
        ctx.prec = 40
        charge, volume = total("charge"), total("atomic_volume")
        # Each ACF field has between zero and twelve decimal places.
        half_units = {float(Decimal(5).scaleb(-digits - 1)) for digits in range(13)}
        for row in rows:
            for name in ("coordinate_rounding_bound", "charge_rounding_bound", "volume_rounding_bound"):
                require(row[name] in half_units)
        require(facts["reported_total_rounding_bound"] in half_units)
        _close(float(charge), facts["atomic_charge_sum"])
        _close(float(volume), facts["atomic_volume_sum"])
        if facts["vacuum_charge"] is None:
            require(facts["charge_balance"] == "missing_vacuum")
            for key in ("vacuum_volume", "charge_residual", "charge_rounding_bound", "volume_rounding_bound",
                        "volume_with_vacuum", "vacuum_charge_rounding_bound", "vacuum_volume_rounding_bound"):
                require(facts[key] is None)
            return
        require(facts["vacuum_charge_rounding_bound"] in half_units and facts["vacuum_volume_rounding_bound"] in half_units)
        require(value("vacuum_volume") >= 0)
        residual = charge + value("vacuum_charge") - value("reported_total")
        bound = total("charge_rounding_bound") + value("vacuum_charge_rounding_bound") + value("reported_total_rounding_bound")
        _close(float(residual), facts["charge_residual"])
        _close(float(bound), facts["charge_rounding_bound"])
        _close(float(volume + value("vacuum_volume")), facts["volume_with_vacuum"])
        _close(float(total("volume_rounding_bound") + value("vacuum_volume_rounding_bound")), facts["volume_rounding_bound"])
        expected = "mismatch" if abs(residual) > bound else (
            "insufficient_precision" if bound > Decimal("0.05") else "within_rounding"
        )
        require(facts["charge_balance"] == expected)


def _assigned(rows, facts, options):
    _close(max(r["position_error_A"] for r in rows), facts["maximum_position_error_A"])
    require(facts["maximum_position_error_A"] <= facts["position_tolerance_A"])
    _close(facts["volume_with_vacuum_A3"] - facts["cell_volume_A3"], facts["volume_residual_A3"])
    require(abs(facts["volume_residual_A3"]) <= facts["cell_volume_A3"] * facts["volume_relative_tolerance"])
    volume = math.fsum(r["atomic_volume_A3"] for r in rows)
    require(volume <= facts["volume_with_vacuum_A3"] * (1 + 1e-12))
    require(all(row["atomic_volume_A3"] > 0 for row in rows))
    if options["density_kind"] == "electron_density":
        require(facts["reported_total"] > 0 and facts["vacuum_charge"] >= 0)
        require(all(row["integral"] >= 0 for row in rows))
    with localcontext() as ctx:
        ctx.prec = 40
        residual = sum(Decimal(str(r["integral"])) for r in rows)
        residual += Decimal(str(facts["vacuum_charge"])) - Decimal(str(facts["reported_total"]))
        _close(float(residual), facts["charge_residual"])


def _vibrations(rows, facts):
    require(sum(row["kind"] == "imaginary" for row in rows) == facts["imaginary_count"])
    require(sum(row["energy_meV"] == 0 for row in rows) == facts["zero_energy_count"])
    for i, row in enumerate(rows, 1):
        require(row["mode_index"] == i)
        for key, conversion in (
            ("angular_frequency_rad_per_ps", 2 * math.pi),
            ("wavenumber_cm_inverse", 1e10 / 299792458),
            ("energy_meV", 6.62607015e-34 * 1e15 / 1.602176634e-19),
        ):
            require(math.isclose(row[key], row["frequency_THz"] * conversion,
                                 rel_tol=1e-5, abs_tol=(conversion + 1) * 1e-6))
        translation, rigid = row["translation_fraction"], row["rigid_motion_fraction"]
        if facts["mass_source"] == "unavailable":
            require(translation is rigid is None)
        else:
            require(translation is not None and rigid is not None and translation <= rigid + 1e-12)


def _qe_forces(rows, facts):
    norms = []
    for row in rows:
        require(row["cycle_index"] == facts["cycle_index"] and row["type_index"] <= 4096)
        source = _vector(row, "force_Ry_per_bohr")
        for raw, converted in zip(source, _vector(row, "force_eV_per_A"), strict=True):
            _close(converted, raw * _FORCE_FACTOR)
        norm = math.hypot(*source)
        norms.append(norm)
        _close(row["norm_eV_per_A"], norm * _FORCE_FACTOR)
    _close(facts["maximum_eV_per_A"], max(norms) * _FORCE_FACTOR)
    require(facts["maximum_site_index"] == norms.index(max(norms)) + 1)
    _close(facts["rms_eV_per_A"], math.sqrt(math.sumprod(norms, norms) / len(norms)) * _FORCE_FACTOR)
    full = math.hypot(*(v for r in rows for v in _vector(r, "force_Ry_per_bohr")))
    matches = abs(full - facts["reported_total_Ry_per_bohr"]) <= 5e-7 + math.sqrt(3 * len(rows)) * 5e-9
    require(matches == facts["reported_norm_matches_all_components"])


def _qe_history(rows, facts, dataset):
    cycles = dataset == "qe_cycles"
    key = "reported_total_energy" if cycles else "energy"
    last = None
    steps = 0
    for i, row in enumerate(rows, 1):
        energy = row[key + "_Ry"]
        _close(row[key + "_eV"], None if energy is None else energy * _RY_EV)
        require((row["estimated_accuracy_Ry"] is None) == (row["accuracy_operator"] is None))
        if cycles:
            require(row["cycle_index"] == i)
            steps += row["iteration_count"]
            require(row["iteration_count"] or (energy is None and row["electronic"] == "unknown"))
            p = row["pressure_kbar"]
            _close(row["pressure_GPa"], None if p is None else p * 0.1)
            maximum, rms = row["maximum_eV_per_A"], row["rms_eV_per_A"]
            require((maximum is None) == (rms is None))
            if maximum is not None:
                require(rms <= maximum + 1e-12)
            if row["electronic"] != "converged" or energy is None:
                require(p is None and maximum is None)
            if row["lowest_unoccupied_eV"] is not None:
                require(row["highest_occupied_eV"] is not None)
            require(row["highest_occupied_eV"] is None or row["fermi_energy_eV"] is None)
        else:
            require(not row["marked_total"] or energy is not None)
            require(row["cycle_index"] <= facts["cycle_count"])
            if last and last["cycle_index"] == row["cycle_index"]:
                require(not last["marked_total"] and row["iteration_index"] == last["iteration_index"] + 1)
            else:
                require(row["iteration_index"] == 1 and (not last or row["cycle_index"] > last["cycle_index"]))
            vec = _vector(row, "magnetization")
            require(all(v is None for v in vec) or (
                all(v is not None for v in vec) and row["total_magnetization_muB"] is None
            ))
            last = row
    if cycles:
        require(steps == facts["iteration_count"] and rows[-1]["electronic"] == facts["electronic"])


def validate_table(
    name: str, rows: list[dict], evidence: TableEvidence | dict, sources: list[dict], warnings: list[str],
) -> None:
    """Check relationships without touching source files or replaying a scientific calculation."""
    table = evidence if isinstance(evidence, TableEvidence) else TableEvidence.model_validate(evidence)
    facts, options, dataset = table.facts, table.selection, table.dataset
    require(name == "table." + dataset and len(rows) == table.row_count)
    check_sources(dataset, options, sources)
    require(table.binding_sha256 == binding(table.model_dump(mode="json"), sources, warnings, rows))
    if dataset in {"structure", "relaxation", "bader", "bader_sites", "qe_forces"}:
        _sites(rows, options)
    if dataset == "structure":
        _structure(rows, facts)
    elif dataset == "relaxation":
        _relaxation(rows, facts, options)
    elif dataset == "xdatcar":
        _xdatcar(rows, facts, options)
    elif dataset == "trajectory":
        _trajectory(rows, facts, options)
    elif dataset == "bader":
        _bader(rows, facts)
    elif dataset == "bader_sites":
        _assigned(rows, facts, options)
    elif dataset == "vibrations":
        _vibrations(rows, facts)
    elif dataset == "qe_forces":
        _qe_forces(rows, facts)
    else:
        _qe_history(rows, facts, dataset)
