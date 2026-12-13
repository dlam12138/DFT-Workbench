"""Band-edge evidence and Sumo fits for a verified independent VASP path."""

import math


def _band_partition(rows, reference, *, require_occupations):
    import numpy as np

    if rows.ndim != 3 or not rows.shape[0] or rows.shape[2] not in {1, 2} or not np.all(np.isfinite(rows)):
        return None
    energies = rows[..., 0]
    occupied = energies < reference
    counts = occupied.sum(axis=1)
    count = int(counts[0])
    # Match the precision used by pymatgen's is_metal test.
    if (
        not 0 < count < energies.shape[1]
        or not np.all(occupied == (np.arange(energies.shape[1]) < count))
        or np.any(np.abs(energies - reference) <= 1e-4)
    ):
        return None
    if rows.shape[2] == 2:
        occupations = rows[..., 1]
        if (
            np.any((occupations < -1e-6) | (occupations > 1 + 1e-6))
            or np.any(np.abs(occupations - .5) <= 1e-6)
            or not np.array_equal(occupations > .5, occupied)
        ):
            return None
    elif require_occupations:
        return None
    return count


def _independent_path_reference(parsed):
    """Bind the separate XML Fermi observation to the executed band filling."""
    import numpy as np

    params = parsed.parameters
    ispin, nelect = params.get("ISPIN"), params.get("NELECT")
    grid_fermi, path_fermi = parsed.efermi, parsed.kpoints_opt_props.efermi
    if (
        params.get("LSORBIT") is not False or params.get("LNONCOLLINEAR") is not False
        or type(ispin) is not int or ispin not in {1, 2}
        or any(type(value) not in {int, float} or not math.isfinite(value) for value in (nelect, grid_fermi, path_fermi))
    ):
        return None
    primary = parsed.eigenvalues
    path = parsed.kpoints_opt_props.eigenvalues
    weights = np.asarray(parsed.actual_kpoints_weights, dtype=float)
    expected_spins = {"up"} if ispin == 1 else {"up", "down"}
    if (
        not primary or not path or set(primary) != set(path) or {spin.name for spin in primary} != expected_spins
        or weights.ndim != 1 or not np.all(np.isfinite(weights)) or not np.all(weights > 0)
    ):
        return None
    occupied = {}
    for spin, grid_rows in primary.items():
        path_rows = path[spin]
        grid_count = _band_partition(grid_rows, grid_fermi, require_occupations=True)
        path_count = _band_partition(path_rows, path_fermi, require_occupations=False)
        if grid_count is None or grid_count != path_count or len(grid_rows) != len(weights):
            return None
        occupied[spin.name] = grid_count
    if not math.isclose(sum(occupied.values()) * (2 if ispin == 1 else 1), nelect, abs_tol=1e-6, rel_tol=0):
        return None
    return {
        "source": "vasprun.xml:kpoints_opt_dos_fermi",
        "value_eV": float(path_fermi),
        "primary_fermi_eV": float(grid_fermi),
        "occupied_bands_per_spin": occupied,
    }


def _fit_independent_path(bs, *, num_sample_points, degeneracy_tol, parabolic):
    """Use Sumo's per-edge fitting functions with the validated Fermi partition."""
    import numpy as np
    from sumo.electronic_structure.effective_mass import fit_effective_mass, get_fitting_data

    result = {}
    for family, edge in (("hole_data", bs.get_vbm()["energy"]), ("electron_data", bs.get_cbm()["energy"])):
        hole = family == "hole_data"
        # The degeneracy tolerance applies to bands at each sampled extremum.
        edge_points = {
            int(point)
            for energies in bs.bands.values()
            for point in np.flatnonzero(np.any(energies == edge, axis=0))
        }
        # The validated path uses the same label for repeated endpoints.
        edge_labels = {bs.kpoints[point].label for point in edge_points} - {None}
        edge_points.update(index for index, point in enumerate(bs.kpoints) if point.label in edge_labels)
        kpoints = sorted(edge_points)
        fits = []
        for spin, energies in bs.bands.items():
            candidates = energies[:, kpoints]
            on_side = (candidates < bs.efermi) == hole
            bands, indices = np.nonzero(on_side & (np.abs(candidates - edge) <= degeneracy_tol))
            for band, index in zip(bands, indices, strict=True):
                rows = get_fitting_data(bs, spin, int(band), kpoints[index], num_sample_points=num_sample_points)
                for row in rows:
                    row["effective_mass"] = fit_effective_mass(row["distances"], row["energies"], parabolic=parabolic)
                fits.extend(rows)
        result[family] = fits
    return result
