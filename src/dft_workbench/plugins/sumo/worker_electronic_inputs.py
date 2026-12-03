"""Resolve electronic structure inputs, energy references and compatibility."""

from __future__ import annotations

import gzip
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .worker_input_validation import OperationFailure, _finite_tree
from .worker_parameters import _colours, _paths, _projection_selection, _spin, _split_selectors, kwargs_input_path


def _input_structure(code, filename):
    if code == "vasp":
        from pymatgen.io.vasp.outputs import BSVasprun
        return BSVasprun(filename, parse_projected_eigen=False, parse_potcar_file=False).final_structure
    if code == "castep":
        from sumo.io.castep import CastepCell
        cell = Path(filename).with_suffix(".cell")
        if cell.is_file():
            return CastepCell.from_file(str(cell)).structure
    if code == "questaal":
        from sumo.io.questaal import QuestaalSite
        main = Path(filename)
        site = main.parent / ("site." + main.name.rsplit(".", 1)[-1])
        if site.is_file():
            return QuestaalSite.from_file(str(site)).structure
    return None


def _expanded_atoms(p, filename):
    parsed = _split_selectors(p.get("atoms"), kind="atoms")
    if parsed is None:
        return None
    structure = _input_structure(p.get("code", "vasp"), filename)
    if structure is None:
        raise OperationFailure("CALCULATION_INVALID", "atoms_structure_required")
    from pymatgen.core import get_el_sp
    result = {}
    for element, indices in parsed.items():
        count = sum(site.specie == get_el_sp(element) for site in structure)
        if count == 0 or any(index >= count for index in indices):
            raise OperationFailure("CALCULATION_INVALID", "atoms_selector_out_of_range")
        result[element] = tuple(range(count)) if not indices else indices
    return result


def _ionic_convergence(parameters):
    nsw = parameters.get("NSW")
    return "not_applicable" if type(nsw) in (int, float) and nsw == 0 else "unknown"


def _vasp_xml_observations(filename):
    """Read the top-level generator version and final electronic step count."""
    last_steps = 0
    version = None
    unresolved = False
    opener = gzip.open if str(filename).endswith(".gz") else open
    with opener(filename, "rb") as stream:
        events = ET.iterparse(stream, events=("start", "end"))
        _, root = next(events)
        depth = 1
        for event, node in events:
            if event == "start":
                depth += 1
                continue
            if depth == 2:
                if node.tag == "calculation":
                    last_steps = len(node.findall("scstep"))
                elif root.tag == "modeling" and node.tag == "generator":
                    for entry in node.findall("i[@name='version']"):
                        token = (entry.text or "").strip(" \t\r\n")
                        if len(entry) or len(token) > 64 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", token):
                            unresolved = True
                        elif version is None:
                            version = token
                        elif version != token:
                            unresolved = True
                node.clear()
            depth -= 1
    return last_steps, None if unresolved else version


def _vasp_record(filename, *, band=False, parse_projected=False):
    from pymatgen.io.vasp.outputs import BSVasprun, Vasprun
    if band:
        parsed = BSVasprun(filename, parse_projected_eigen=parse_projected, parse_potcar_file=False)
    else:
        parsed = Vasprun(filename, parse_dos=False, parse_eigen=False, parse_potcar_file=False)
    last_steps, version = _vasp_xml_observations(filename)
    limit = parsed.parameters.get("NELM")
    state = "unknown" if not last_steps or limit is None else "converged" if last_steps < int(limit) else "not_converged"
    if state == "not_converged":
        raise OperationFailure("CALCULATION_INVALID", "electronic_not_converged")
    record = {"structure": parsed.final_structure, "parameters": parsed.parameters,
              "potcar_symbols": parsed.potcar_symbols, "efermi": parsed.efermi,
              "vasp_version": version,
              "convergence": {"electronic": state, "last_electronic_steps": last_steps or None,
                              "ionic": _ionic_convergence(parsed.parameters)}}
    return parsed, record


def _compatible_records(records, *, roles):
    import numpy as np

    settings = (
        "ENCUT", "GGA", "METAGGA", "LHFCALC", "HFSCREEN", "AEXX", "LDAU",
        "LDAUL", "LDAUU", "LDAUJ", "NELECT", "ISPIN", "LSORBIT",
        "LNONCOLLINEAR", "SAXIS",
    )
    unknown = set()

    def equal(left, right):
        if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
            return math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=1e-8)
        if isinstance(left, dict) and isinstance(right, dict):
            return set(left) == set(right) and all(equal(left[key], right[key]) for key in left)
        if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
            return len(left) == len(right) and all(equal(a, b) for a, b in zip(left, right, strict=True))
        return type(left) is type(right) and left == right

    for left_index in range(len(records)):
        for right_index in range(left_index + 1, len(records)):
            left_record, right_record = records[left_index], records[right_index]
            if "vasp_version" in left_record and "vasp_version" in right_record:
                left_version, right_version = left_record["vasp_version"], right_record["vasp_version"]
                if left_version is None or right_version is None:
                    unknown.add("vasp_version")
                elif left_version != right_version:
                    raise OperationFailure("CALCULATION_INVALID", "electronic_vasp_version_incompatible")
            left, right = left_record.get("structure"), right_record.get("structure")
            if left is None or right is None:
                unknown.add("structure")
            elif (
                [str(site.specie) for site in left] != [str(site.specie) for site in right]
                or not np.allclose(left.lattice.matrix, right.lattice.matrix, atol=1e-4, rtol=0)
                or np.max(np.abs((left.frac_coords - right.frac_coords + 0.5) % 1 - 0.5)) > 1e-4
            ):
                raise OperationFailure("CALCULATION_INVALID", "electronic_structure_incompatible")

            left_spins, right_spins = left_record.get("spins"), right_record.get("spins")
            if left_spins is None or right_spins is None:
                unknown.add("spins")
            elif left_spins != right_spins:
                raise OperationFailure("CALCULATION_INVALID", "electronic_spin_incompatible")

            left_parameters = left_record.get("parameters")
            right_parameters = right_record.get("parameters")
            left_parameters = left_parameters if isinstance(left_parameters, dict) else {}
            right_parameters = right_parameters if isinstance(right_parameters, dict) else {}
            for key in settings:
                a, b = left_parameters.get(key), right_parameters.get(key)
                if a is None or b is None:
                    unknown.add(key)
                elif not equal(a, b):
                    raise OperationFailure("CALCULATION_INVALID", "electronic_hamiltonian_incompatible")

            left_potcar, right_potcar = left_record.get("potcar_symbols"), right_record.get("potcar_symbols")
            if left_potcar and right_potcar and left_potcar != right_potcar:
                raise OperationFailure("CALCULATION_INVALID", "electronic_pseudopotential_incompatible")
            if not left_potcar or not right_potcar:
                unknown.add("pseudopotential_metadata")

    convergence = [
        {"role": role, **record.get("convergence", {"electronic": "unknown", "ionic": "unknown"})}
        for role, record in zip(roles, records, strict=True)
    ]
    if any(row["electronic"] == "unknown" for row in convergence):
        unknown.add("electronic_convergence")
    return {
        "status": "compatible_on_known_evidence" if len(records) > 1 else "single_input",
        "roles": roles,
        "unknown": sorted(unknown),
        "convergence": convergence,
        "tolerances": {"hamiltonian_absolute": 1e-8, "relative": 0, "lattice_angstrom": 1e-4, "fractional_coordinates": 1e-4},
        "hamiltonian_checked": [
            key for key in settings if all(record.get("parameters", {}).get(key) is not None for record in records)
        ],
    }


def _load_dos_readback(p, filename, *, combined=False):
    code = p.get("code", "vasp")
    elements = _split_selectors(p.get("elements"), kind="elements")
    orbitals = _split_selectors(p.get("lm_orbitals"), kind="lm_orbitals")
    atoms = _expanded_atoms(p, filename)
    common = {"elements": elements, "lm_orbitals": orbitals, "atoms": atoms,
              "gaussian": p.get("gaussian"), "total_only": p.get("total_only", False)}
    if code == "vasp":
        from pymatgen.io.vasp.outputs import Vasprun
        from sumo.electronic_structure.dos import load_dos
        vr = Vasprun(filename, parse_potcar_file=False)
        return (*load_dos(vr, **common, scissor=p.get("scissor") if combined else None), atoms)
    if code == "castep":
        from sumo.io.castep import read_dos
        base = Path(filename).with_suffix("")
        cell, pdos_file = base.with_suffix(".cell"), base.with_suffix(".pdos_bin")
        return (*read_dos(filename, pdos_file=str(pdos_file) if pdos_file.is_file() else None,
                         cell_file=str(cell) if cell.is_file() else None, emin=p.get("ymin", -6) if combined else p.get("xmin", -6),
                         emax=p.get("ymax", 6) if combined else p.get("xmax", 6), efermi_to_vbm=combined, **common), atoms)
    from sumo.io.questaal import read_dos
    main = Path(filename)
    ext = main.name.rsplit(".", 1)[-1]
    tdos, site = main.parent / f"tdos.{ext}", main.parent / f"site.{ext}"
    return (*read_dos(pdos_file=filename, tdos_file=str(tdos) if tdos.is_file() else None,
                     site_file=str(site) if site.is_file() else None, ry=True, **common), atoms)


def _prepare_electronic(operation, p, inputs):
    import numpy as np
    from pymatgen.electronic_structure.bandstructure import get_reconstructed_band_structure
    from pymatgen.electronic_structure.core import Spin
    from sumo.plotting.bs_plotter import SBSPlotter
    from sumo.plotting.dos_plotter import SDOSPlotter

    code = p.get("code", "vasp")
    filenames = _paths(inputs, "filenames") if operation != "dosplot" else []
    records, roles, bands, series = [], [], [], []
    for index, filename in enumerate(filenames or []):
        if code == "vasp":
            parsed, record = _vasp_record(filename, band=True, parse_projected=bool(p.get("projection_selection")))
            bs = parsed.get_band_structure(line_mode=True, efermi="smart")
        elif code == "castep":
            from sumo.io.castep import band_structure
            bs = band_structure(filename, cell_file=str(Path(filename).with_suffix(".cell")))
            record = {"structure": _input_structure(code, filename), "efermi": bs.efermi}
        else:
            from sumo.io.questaal import QuestaalSite, band_structure, labels_from_syml
            main = Path(filename)
            ext = main.name.rsplit(".", 1)[-1]
            site = QuestaalSite.from_file(str(main.parent / f"site.{ext}"))
            syml = main.parent / f"syml.{ext}"
            bs = band_structure(filename, site.structure.lattice, alat=site.alat,
                                labels=labels_from_syml(str(syml)) if syml.is_file() else {},
                                coords_are_cartesian=p.get("cart_coords", False))
            record = {"structure": site.structure, "efermi": bs.efermi}
        record["spins"] = sorted(str(spin) for spin in bs.bands)
        records.append(record)
        roles.append(f"band-{index + 1}")
        bands.append(bs)
    if len(bands) > 1:
        if any(bs.nb_bands != bands[0].nb_bands for bs in bands):
            raise OperationFailure("CALCULATION_INVALID", "electronic_band_count_incompatible")
        fermis = [record.get("efermi") for record in records]
        if all(value is not None for value in fermis) and max(fermis) - min(fermis) > 0.05:
            raise OperationFailure("CALCULATION_INVALID", "split_band_reference_incompatible")
    dos_file = kwargs_input_path(inputs, "filename" if operation == "dosplot" else "dos_file")
    dos = pdos = atoms = None
    if dos_file is not None and operation != "bandstats":
        if code == "vasp":
            _, record = _vasp_record(dos_file)
        else:
            record = {"structure": _input_structure(code, dos_file)}
        # Reject known structural/Hamiltonian mismatch before expensive DOS
        # extraction, even when the mismatching file has incomplete DOS data.
        if records:
            _compatible_records([*records, record], roles=[*roles, "dos"])
        dos, pdos, atoms = _load_dos_readback(p, dos_file, combined=operation == "bandplot")
        record["spins"] = sorted(str(spin) for spin in dos.densities)
        records.append(record)
        roles.append("dos")
    compatibility = _compatible_records(records, roles=roles)
    if bands:
        bs = get_reconstructed_band_structure(bands)
        if p.get("scissor"):
            bs = bs.apply_scissor(p["scissor"])
        plotter = SBSPlotter(bs)
        data = plotter.bs_plot_data(zero_to_efermi=True)
        default = float(data["zero_energy"])
        zero = default if p.get("zero_energy") is None else float(p["zero_energy"])
        if zero != default:
            data = plotter._reset_zero_energy(data, zero)
        spin_request = _spin(p.get("spin"))
        for spin, branches in data["energy"].items():
            if spin_request is not None and spin != str(spin_request):
                continue
            for branch, (distances, energies) in enumerate(zip(data["distances"], branches, strict=True)):
                for band_index, energy in enumerate(energies):
                    series.append({"channel": {"observable": "band", "spin": "up" if spin == str(Spin.up) else "down", "branch": branch, "band": band_index},
                                   "points": np.column_stack((distances, energy)), "render": {"kind": "line", "linestyle": "--" if spin == str(Spin.down) and spin_request is None and bs.is_spin_polarized else "-"}})
        reference = {"mode": "explicit" if p.get("zero_energy") is not None else "fermi" if bs.is_metal() else "vbm", "value_eV": zero,
                     "shifted": True, "source": "user" if p.get("zero_energy") is not None else "reconstructed_band_structure", "formula": "plotted_energy_eV = input_absolute_energy_eV - value_eV"}
    else:
        zero = float(p["zero_energy"]) if p.get("zero_energy") is not None else float(dos.efermi) if p.get("shift", True) else 0.0
        reference = {"mode": "explicit" if p.get("zero_energy") is not None else "dos_fermi" if p.get("shift", True) else "absolute", "value_eV": zero,
                     "shifted": zero != 0, "source": "user" if p.get("zero_energy") is not None else "parsed_DOS_after_upstream_reference_adjustment" if p.get("shift", True) else "no_shift", "formula": "plotted_energy_eV = input_energy_eV - value_eV"}
    if dos is not None:
        d = SDOSPlotter(dos, pdos).dos_plot_data(
            xmin=p.get("ymin", -6) if bands else p.get("xmin", -6), xmax=p.get("ymax", 6) if bands else p.get("xmax", 6),
            colours=_colours(p.get("colours"), nested=True), plot_total=p.get("plot_total", True),
            legend_cutoff=p.get("legend_cutoff", 3), subplot=p.get("subplot", False),
            zero_to_efermi=False, zero_energy=zero, spin=_spin(p.get("spin")), yscale=p.get("yscale", 1))
        mask, energies = d["mask"], d["energies"][d["mask"]]
        for axis, lines in enumerate(d["lines"]):
            for line in lines:
                available = list(line["dens"])
                selected = [_spin(p["spin"])] if p.get("spin") is not None else available
                for spin in selected:
                    if spin not in available:
                        raise OperationFailure("CALCULATION_INVALID", "spin_channel_missing")
                    density = line["dens"][spin][mask]
                    if len(selected) > 1 and spin == Spin.down:
                        density = -density
                    points = np.column_stack((density, energies) if bands else (energies, density))
                    series.append({"channel": {"observable": "dos", "spin": "up" if spin == Spin.up else "down", "selection": line["label"], "subplot": axis}, "points": points})
    for row in series:
        _finite_tree(row["points"])
    warnings = []
    if compatibility["unknown"]:
        warnings.append("Electronic compatibility has unknown evidence: " + ", ".join(compatibility["unknown"]) + ".")
    if code == "questaal" and dos is not None:
        warnings.append("Questaal DOS uses the upstream energy grid; VASP-style reference adjustment is not implemented by Sumo. The reader converts energy Ry to eV while retaining native density values; the density Jacobian and normalization are not independently established.")
    return {"energy_reference": reference, "compatibility": compatibility, "warnings": warnings, "series": series, "band_structure": bs if bands else None,
            "resolved_atoms": atoms, "dos": dos, "pdos": pdos, "render_series": _projected_render_series(plotter.bs, data, p, series) if bands and p.get("projection_selection") else None}


def _projected_render_series(bs, data, p, source_series):
    """Canonical visible paths/marker areas from source projections.

    Reuse Sumo's projection extraction/normalization and scipy's same linear
    interpolation. These are source-derived display coordinates, not a second
    rendering or an assertion about physical projection completeness.
    """
    import numpy as np
    from scipy.interpolate import interp1d
    from sumo.electronic_structure.bandstructure import get_projections_by_branches

    selection = _projection_selection(p["projection_selection"])
    normalise = None if p.get("normalise", "all") == "none" else p.get("normalise", "all")
    projections = get_projections_by_branches(bs, selection, normalise=normalise)
    rows = [row for row in source_series if row["channel"]["observable"] == "dos"]
    chosen = _spin(p.get("spin"))
    for spin in sorted(bs.bands, key=lambda value: -value.value):
        if chosen is not None and spin != chosen:
            continue
        for branch, distances in enumerate(data["distances"]):
            bands = np.asarray(data["energy"][str(spin)][branch])
            mask = np.any(bands > p.get("ymin", -6) - .05, axis=1) & np.any(bands < p.get("ymax", 6) + .05, axis=1)
            visible = np.flatnonzero(mask)
            for hidden in np.flatnonzero(~mask):
                rows.append({"channel": {"observable": "projected_band", "spin": spin.name, "branch": branch, "band": int(hidden)},
                             "points": np.column_stack((distances, bands[hidden])),
                             "render": {"kind": "segments", "applicability": "outside_view"}})
            if not len(visible):
                continue
            values = bands[mask]
            weights = np.asarray([projections[branch][index][spin][mask] for index in range(len(selection))])
            if len(distances) > 2:
                x = np.linspace(distances[0], distances[-1], len(distances) * p.get("interpolate_factor", 4))
                values = interp1d(distances, values, axis=1)(x)
                weights = interp1d(distances, weights, axis=2)(x)
            else:
                x = np.asarray(distances)
            weights[weights < 0] = 0
            channel = {"observable": "projected_band", "spin": spin.name, "branch": branch}
            if p.get("mode", "rgb") == "rgb":
                for index, band in enumerate(visible):
                    rows.append({"channel": {**channel, "band": int(band)}, "points": np.column_stack((x, values[index])),
                                 "render": {"kind": "segments", "linestyle": "-" if spin.name == "up" else "--"}})
            else:
                weights[weights < .001] = 0  # installed SBSPlotter's public default
                points = np.column_stack((np.tile(x, len(values)), values.flatten()))
                for index, weight in enumerate(weights):
                    sizes = (p.get("circle_size", 150) * weight.flatten() ** 2).tolist()
                    rows.append({"channel": {**channel, "projection": index, "selection": p["projection_selection"][index]},
                                 "points": points, "render": {"kind": "points", "sizes": sizes,
                                 "applicability": "required" if any(value > 0 for value in sizes) else "zero_weight"}})
    return rows
