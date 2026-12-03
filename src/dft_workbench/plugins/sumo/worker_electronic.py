"""Run the fixed Sumo band, DOS and band statistics operations."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .worker_electronic_inputs import _prepare_electronic
from .worker_input_validation import OperationFailure, _finite_tree
from .worker_parameters import _colours, _paths, _projection_selection, _spin, _split_selectors
from .worker_plotting import _fonts, _plot_data, _plotting, _style


def _stage_questaal_cwd(filename: str) -> list[Path]:
    extension = Path(filename).name.rsplit(".", 1)[-1]
    parent = Path(filename).parent
    staged = []
    for name in (f"site.{extension}", f"tdos.{extension}"):
        source = parent / name
        if not source.is_file():
            continue
        target = Path.cwd() / name
        if target.exists():
            raise OperationFailure("CALCULATION_INVALID", "questaal_cwd_companion_collision")
        shutil.copyfile(source, target)
        staged.append(target)
    return staged


def _band_files_with_kpoints(filenames, kpoints):
    if len(kpoints) != len(filenames):
        raise OperationFailure("CALCULATION_INVALID", "kpoints_count_mismatch")
    # Sumo and pymatgen infer KPOINTS from the band XML parent. The service
    # stages each pair into one isolated per-file directory.
    return filenames


def _run_bandplot(p, inputs, output):
    operation = "bandplot"
    from sumo.cli.bandplot import bandplot

    filenames = _paths(inputs, "filenames")
    if not filenames:
        raise OperationFailure("CALCULATION_INVALID", "band_files_required")
    if p.get("code") == "questaal" and len(filenames) > 1:
        raise OperationFailure("CALCULATION_INVALID", "questaal_multiple_band_files_upstream_unsupported")
    if p.get("code", "vasp") != "vasp" and p.get("projection_selection"):
        raise OperationFailure("CALCULATION_INVALID", "projected_bands_vasp_only")
    context = _prepare_electronic(operation, p, inputs)
    plt = _plotting(p, axes=2 if _paths(inputs, "dos_file") else 1)
    selection = _projection_selection(p.get("projection_selection"))
    if selection and p.get("mode", "rgb") == "rgb" and len(selection) > 3:
        raise OperationFailure("CALCULATION_INVALID", "rgb_projection_limit")
    kwargs = {
        "filenames": filenames,
        "code": p.get("code", "vasp"),
        "prefix": "sumo",
        "directory": str(output),
        "vbm_cbm_marker": p.get("vbm_cbm_marker", False),
        "projection_selection": selection,
        "mode": p.get("mode", "rgb"),
        "normalise": None if p.get("normalise", "all") == "none" else p.get("normalise", "all"),
        "interpolate_factor": p.get("interpolate_factor", 4),
        "color1": p.get("color1", "#FF0000"),
        "color2": p.get("color2", "#0000FF"),
        "color3": p.get("color3", "#00FF00"),
        "colorspace": p.get("colorspace", "lab"),
        "circle_size": p.get("circle_size", 150),
        "dos_file": (_paths(inputs, "dos_file") or [None])[0],
        "cart_coords": p.get("cart_coords", False),
        "scissor": p.get("scissor"),
        "ylabel": p.get("ylabel", "Energy (eV)"),
        "dos_label": p.get("dos_label"),
        "zero_line": p.get("zero_line", False),
        "zero_energy": context["energy_reference"]["value_eV"],
        "elements": _split_selectors(p.get("elements"), kind="elements"),
        "lm_orbitals": _split_selectors(p.get("lm_orbitals"), kind="lm_orbitals"),
        "atoms": context["resolved_atoms"],
        "spin": p.get("spin"),
        "total_only": p.get("total_only", False),
        "plot_total": p.get("plot_total", True),
        "legend_cutoff": p.get("legend_cutoff", 3),
        "gaussian": p.get("gaussian"),
        "height": p.get("height"),
        "width": p.get("width"),
        "ymin": p.get("ymin", -6),
        "ymax": p.get("ymax", 6),
        "colours": _colours(p.get("colours"), nested=True),
        "yscale": p.get("yscale", 1),
        "style": _style(p.get("style")),
        "no_base_style": p.get("no_base_style", False),
        "image_format": p.get("image_format", "pdf"),
        "dpi": p.get("dpi", 400),
        "fonts": _fonts(p.get("fonts")),
        "title": p.get("title"),
        "plt": plt,
    }
    if "kpoints_files" in inputs:
        kwargs["filenames"] = _band_files_with_kpoints(filenames, inputs["kpoints_files"])
    safe_adapter = None
    if p.get("code") == "castep" and kwargs["dos_file"]:
        # The installed public bandplot uses the band file's .cell/.pdos
        # for DOS and drops atoms/total_only in this branch. Use the same
        # upstream plotters with the correctly paired guarded DOS reader.
        from sumo.plotting.bs_plotter import SBSPlotter
        from sumo.plotting.dos_plotter import SDOSPlotter
        if p.get("scissor"):
            raise OperationFailure("CALCULATION_INVALID", "castep_dos_scissor_upstream_unsupported")
        SBSPlotter(context["band_structure"]).get_plot(
            zero_to_efermi=True, zero_line=kwargs["zero_line"], zero_energy=kwargs["zero_energy"],
            ymin=kwargs["ymin"], ymax=kwargs["ymax"], height=kwargs["height"], width=kwargs["width"],
            vbm_cbm_marker=kwargs["vbm_cbm_marker"], ylabel=kwargs["ylabel"], plt=plt,
            dos_plotter=SDOSPlotter(context["dos"], context["pdos"]),
            dos_options={"plot_total": kwargs["plot_total"], "legend_cutoff": kwargs["legend_cutoff"], "colours": kwargs["colours"], "yscale": kwargs["yscale"]},
            dos_label=kwargs["dos_label"], fonts=kwargs["fonts"], style=kwargs["style"],
            no_base_style=kwargs["no_base_style"], spin=_spin(p.get("spin")), title=kwargs["title"])
        safe_adapter = "Sumo CASTEP read_dos + SBSPlotter/SDOSPlotter with DOS companions/selectors preserved"
    else:
        bandplot(**kwargs)
    _plot_data(plt, operation, p, output, context)
    units = {"energy": "eV", "distance": "1/angstrom"}
    return {"api": "sumo.cli.bandplot.bandplot", "units": units, "energy_zero": context["energy_reference"], "compatibility": context["compatibility"], "warnings": context["warnings"], "resolved_atoms": context["resolved_atoms"], "safe_adapter": safe_adapter}


def _run_dosplot(p, inputs, output):
    operation = "dosplot"
    from sumo.cli.dosplot import dosplot

    filename = (_paths(inputs, "filename") or [None])[0]
    if filename is None:
        raise OperationFailure("CALCULATION_INVALID", "dos_file_required")
    context = _prepare_electronic(operation, p, inputs)
    axes = len(context["pdos"]) + int(p.get("plot_total", True)) if p.get("subplot", False) else 1
    plt = _plotting(p, axes=axes)
    kwargs = {
        "filename": filename,
        "code": p.get("code", "vasp"),
        "prefix": "sumo",
        "directory": str(output),
        "elements": _split_selectors(p.get("elements"), kind="elements"),
        "lm_orbitals": _split_selectors(p.get("lm_orbitals"), kind="lm_orbitals"),
        "atoms": context["resolved_atoms"],
        "spin": p.get("spin"),
        "subplot": p.get("subplot", False),
        "shift": False if p.get("zero_energy") is not None else p.get("shift", True),
        "total_only": p.get("total_only", False),
        "plot_total": p.get("plot_total", True),
        "legend_on": p.get("legend_on", True),
        "legend_frame_on": p.get("legend_frame_on", False),
        "legend_cutoff": p.get("legend_cutoff", 3),
        "gaussian": p.get("gaussian"),
        "colours": _colours(p.get("colours"), nested=True),
        "height": p.get("height", 6),
        "width": p.get("width", 8),
        "xmin": p.get("xmin", -6),
        "xmax": p.get("xmax", 6),
        "num_columns": p.get("num_columns", 2),
        "xlabel": p.get("xlabel", "Energy (eV)"),
        "ylabel": p.get("ylabel", "DOS"),
        "yscale": p.get("yscale", 1),
        "zero_energy": p.get("zero_energy"),
        "zero_line": p.get("zero_line", False),
        "style": _style(p.get("style")),
        "no_base_style": p.get("no_base_style", False),
        "image_format": p.get("image_format", "pdf"),
        "dpi": p.get("dpi", 400),
        "fonts": _fonts(p.get("fonts")),
        "plt": plt,
    }
    staged_companions = _stage_questaal_cwd(filename) if p.get("code") == "questaal" else []
    try:
        dosplot(**kwargs)
        _plot_data(plt, operation, p, output, context)
    finally:
        for path in staged_companions:
            path.unlink(missing_ok=True)
    return {"api": "sumo.cli.dosplot.dosplot", "units": {"energy": "eV", "dos": "upstream/native; normalization unverified" if p.get("code") == "questaal" else "states/eV"}, "energy_zero": context["energy_reference"], "compatibility": context["compatibility"], "warnings": context["warnings"], "resolved_atoms": context["resolved_atoms"]}


def _run_bandstats(p, inputs, output):
    operation = "bandstats"
    from pymatgen.io.vasp.outputs import BSVasprun
    from sumo.cli.bandstats import bandstats

    filenames = _paths(inputs, "filenames") or []
    if not filenames:
        raise OperationFailure("CALCULATION_INVALID", "band_files_required")
    context = _prepare_electronic(operation, p, inputs)
    # Read the same staged inputs with POTCAR discovery disabled for the
    # machine-readable gap record; the public Sumo operation then fits mass.
    structures = [
        BSVasprun(filename, parse_projected_eigen=False, parse_potcar_file=False).get_band_structure(
            line_mode=True, efermi="smart"
        )
        for filename in filenames
    ]
    result = bandstats(
        filenames=filenames,
        num_sample_points=p.get("num_sample_points", 3),
        degeneracy_tol=p.get("degeneracy_tol", 0.0001),
        parabolic=p.get("parabolic", True),
    )
    masses = {}

    def kpoint_record(point):
        if point is None or not hasattr(point, "frac_coords"):
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "bandstats_kpoint_readback_failed")
        record = {
            "fractional_coordinates": point.frac_coords.tolist(),
            "cartesian_coordinates": point.cart_coords.tolist(),
            "label": point.label,
        }
        _finite_tree(record)
        return record

    for key in ("hole_data", "electron_data"):
        masses[key] = []
        for row in result.get(key, []):
            spin = row.get("spin")
            masses[key].append(
                {
                    "effective_mass_m0": float(row["effective_mass"]),
                    "energies_eV": row["energies"].tolist(),
                    "distances_1_per_angstrom": row["distances"].tolist(),
                    "band_id_zero_based": int(row["band_id"]),
                    "spin": spin.name if spin is not None else None,
                    "start_kpoint": kpoint_record(row.get("start_kpoint")),
                    "end_kpoint": kpoint_record(row.get("end_kpoint")),
                }
            )
    if len(structures) > 1:
        from pymatgen.electronic_structure.bandstructure import get_reconstructed_band_structure

        combined = get_reconstructed_band_structure(structures)
    else:
        combined = structures[0]
    gap = combined.get_band_gap()
    data = {"schema": "dftw.sumo.bandstats/1", "band_gap": gap, "effective_masses": masses, "upstream": "sumo.cli.bandstats.bandstats"}
    _finite_tree(data)
    with (output / "analysis.json").open("x", encoding="utf-8") as handle:
        json.dump(data, handle, allow_nan=False, indent=2)
    return {"api": "sumo.cli.bandstats.bandstats", "units": {"energy": "eV", "distance": "1/angstrom", "effective_mass": "m0"}, "energy_zero": context["energy_reference"], "compatibility": context["compatibility"], "warnings": context["warnings"]}
