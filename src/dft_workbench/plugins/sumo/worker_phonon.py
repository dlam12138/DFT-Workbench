"""Run the fixed phonon operation and export frequency data."""

from __future__ import annotations

import importlib.metadata
import json
import math
from pathlib import Path

from .worker_input_validation import OperationFailure, _check_hdf5, _finite_tree, _safe_json, _safe_yaml
from .worker_parameters import _kpt_list, _labels, _matrix, _paths, _spg, kwargs_input_path
from .worker_plotting import _fonts, _plot_data, _plotting, _style


def _phonopy_dim(value, inputs, filename):
    dim = _matrix(value, integer=True)
    if dim is not None or filename is None or Path(filename).suffix.lower() in {".yaml", ".yml", ".phonon"}:
        return dim
    main_path = Path(filename)
    sposcar_path = main_path.parent / "SPOSCAR"
    poscar_values = _paths(inputs, "poscar") or []
    if not sposcar_path.is_file() or not poscar_values:
        raise OperationFailure("CALCULATION_INVALID", "phonopy_supercell_dimension_required")
    import numpy as np
    from pymatgen.io.vasp.inputs import Poscar

    unit = Poscar.from_file(poscar_values[0], check_for_potcar=False).structure
    supercell = Poscar.from_file(str(sposcar_path), check_for_potcar=False).structure
    matrix = supercell.lattice.matrix @ unit.lattice.inv_matrix
    rounded = np.rint(matrix)
    if not np.allclose(matrix, rounded, atol=1e-3, rtol=0):
        raise OperationFailure("CALCULATION_INVALID", "phonopy_supercell_matrix_not_integer")
    values = rounded.astype(int)
    if np.any(np.abs(values) > 20) or abs(float(np.linalg.det(values))) < 1 or abs(float(np.linalg.det(values))) > 1000:
        raise OperationFailure("CALCULATION_INVALID", "supercell_size_limit")
    return values.tolist()


def _phonon_unit_factor(source, target):
    from sumo.cli.phonon_bandplot import VaspToCm, VaspToEv, VaspToTHz
    factors = {"THz": VaspToTHz, "cm-1": VaspToCm, "eV": VaspToEv, "meV": 1000 * VaspToEv}
    if source not in factors or target not in factors:
        raise OperationFailure("CALCULATION_INVALID", "phonon_frequency_unit_unsupported")
    return float(factors[target] / factors[source])


def _normalize_phonon_inputs(main, overlays, units):
    import numpy as np
    conversions, normalized = [], []
    if main is not None and Path(main).suffix.lower() in {".yaml", ".yml"}:
        import yaml
        safe = _safe_yaml(Path(main))
        data = yaml.safe_load(safe.read_text(encoding="utf-8"))
        source = data.get("dftw_frequency_unit", "THz")
        factor = _phonon_unit_factor(source, units)
        for point in data.get("phonon", []):
            for band in point.get("band", []):
                band["frequency"] *= factor
        data["dftw_frequency_unit"] = units
        _finite_tree(data)
        safe.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        main = str(safe)
        conversions.append({"role": "yaml", "input_unit": source, "output_unit": units, "factor": factor, "unit_source": "declared" if source != "THz" else "Phonopy THz convention or explicit marker"})
    for index, overlay in enumerate(overlays):
        data = _safe_json(Path(overlay), mson=True)
        declared_unit = "dftw_frequency_unit" in data
        source = data.get("dftw_frequency_unit", "THz")
        factor = _phonon_unit_factor(source, units)
        values = np.asarray(data.get("bands"), dtype=float)
        if values.ndim != 2 or not values.size or not np.isfinite(values).all():
            raise OperationFailure("CALCULATION_INVALID", "phonon_overlay_bands_invalid")
        data["bands"] = (values * factor).tolist()
        data["dftw_frequency_unit"] = units
        _finite_tree(data)
        target = Path(overlay).with_name(Path(overlay).stem + ".units.json")
        target.write_text(json.dumps(data, allow_nan=False), encoding="utf-8")
        normalized.append(str(target))
        conversions.append({"role": "json", "index": index, "input_unit": source, "output_unit": units, "factor": factor, "unit_source": "declared" if declared_unit else "legacy Pymatgen/Phonopy THz convention"})
    return main, normalized, conversions


def _phonon_context(band, overlays, dos=None):
    import numpy as np
    from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine
    from pymatgen.phonon.plotter import PhononBSPlotter
    rows = []
    sources = [band]
    for overlay in overlays:
        data = _safe_json(Path(overlay), mson=True)
        data["lattice_rec"] = band.lattice_rec.as_dict()
        sources.append(PhononBandStructureSymmLine.from_dict(data))
    for dataset, source in enumerate(sources):
        data = PhononBSPlotter(source).bs_plot_data()
        for branch, (distances, values) in enumerate(zip(data["distances"], data["frequency"], strict=True)):
            for index, frequencies in enumerate(values):
                rows.append({"channel": {"observable": "phonon_band", "dataset": dataset, "branch": branch, "band": index},
                             "points": np.column_stack((distances, frequencies))})
    if dos is not None:
        rows.append({"channel": {"observable": "phonon_dos"}, "points": np.column_stack((dos[:, 1], dos[:, 0]))})
    return {"series": rows}


def _phonon_exports(band, p, output):
    from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine
    data = band.as_dict()
    data["dftw_frequency_unit"] = p.get("units", "THz")
    if p.get("export_json"):
        (output / "sumo_phonon.json").write_text(json.dumps(data, allow_nan=False), encoding="utf-8")
    if p.get("export_web_json"):
        # Phononwebsite serialization assumes its object is in THz and writes
        # cm^-1 eigenvalues. Normalize just the exported copy before calling it.
        web_band = PhononBandStructureSymmLine.from_dict(data)
        web_band.bands *= _phonon_unit_factor(p.get("units", "THz"), "THz")
        web = web_band.as_phononwebsite()
        web["dftw_frequency_unit"] = "cm-1"
        (output / "sumo_phonon_web.json").write_text(json.dumps(web, allow_nan=False), encoding="utf-8")


def _phonopy_410_combined_plot(phonon_bandplot, kwargs, p, inputs, output, overlays):
    """Bridge Sumo 3.0's removed phonopy Total DOS methods using phonopy 4.10.

    The upstream band loader and band plotter remain in use.  Only the public
    mesh and total DOS calls are adapted; no installed module or class is
    patched, and the resulting frequency/density arrays come from Phonopy.
    """
    import matplotlib.pyplot as plt
    import numpy as np
    from pymatgen.io.vasp.inputs import Poscar
    from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine
    from sumo.cli.phonon_bandplot import VaspToCm, VaspToEv, VaspToTHz, save_data_files
    from sumo.phonon.phonopy import load_phonopy
    from sumo.plotting.phonon_bs_plotter import SPhononBSPlotter

    temporary = output / ".tmp" / "phonon-band-readback.json"
    temporary.parent.mkdir(exist_ok=True)
    export = kwargs.get("to_json")
    kwargs["to_json"] = str(temporary)
    kwargs["dos"] = None
    kwargs["plt"] = plt
    phonon_bandplot(**kwargs)
    band_data = json.loads(temporary.read_text(encoding="utf-8"))
    _finite_tree(band_data)
    band = PhononBandStructureSymmLine.from_dict(band_data)

    main = kwargs_input_path(inputs, "filename")
    poscar = kwargs_input_path(inputs, "poscar")
    if main is None or poscar is None:
        raise OperationFailure("CALCULATION_INVALID", "phonon_force_input_missing")
    structure = Poscar.from_file(poscar, check_for_potcar=False).structure
    dim = kwargs.get("dim")
    if np.asarray(dim).ndim == 1 and len(dim) == 3:
        dim = np.diag(dim).tolist()
    phonon = load_phonopy(
        main,
        structure,
        dim,
        symprec=p.get("symprec", 0.01),
        primitive_matrix=("auto" if p.get("primitive_auto", False) else _matrix(p.get("primitive_axis"))),
        born=kwargs_input_path(inputs, "born"),
        factor={"THz": VaspToTHz, "cm-1": VaspToCm, "eV": VaspToEv, "meV": 1000 * VaspToEv}[p.get("units", "THz")],
    )
    if hasattr(phonon, "run_mesh"):
        phonon.run_mesh(mesh=p["qmesh"], is_gamma_center=False,
                        is_mesh_symmetry=False, with_eigenvectors=True)
    else:
        phonon.set_mesh(p["qmesh"], is_gamma_center=False,
                       is_mesh_symmetry=False, is_eigenvectors=True)
    if hasattr(phonon, "run_total_dos"):
        phonon.run_total_dos()
        frequencies = np.asarray(phonon.total_dos.frequency_points, dtype=float)
        densities = np.asarray(phonon.total_dos.dos, dtype=float)
    else:
        phonon.set_total_DOS()
        source_frequency, source_density = phonon.get_total_DOS()
        frequencies = np.asarray(source_frequency, dtype=float)
        densities = np.asarray(source_density, dtype=float)
    if frequencies.ndim != 1 or densities.ndim != 1 or len(frequencies) != len(densities):
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "phonon_dos_shape_invalid")
    dos_data = np.column_stack((frequencies, densities))
    _finite_tree(dos_data)

    plot = SPhononBSPlotter(band)
    fig = plot.get_plot(
        units=p.get("units", "THz"),
        ymin=p.get("ymin"),
        ymax=p.get("ymax"),
        height=p.get("height", 6),
        width=p.get("width", 6),
        fonts=_fonts(p.get("fonts")),
        dos=dos_data,
        style=_style(p.get("style")),
        no_base_style=p.get("no_base_style", False),
        from_json=overlays or None,
        legend=p.get("legend"),
    )
    band_table = Path(save_data_files(band, prefix="sumo", directory=str(output)))
    unit = p.get("units", "THz")
    # Upstream's saver hardcodes THz in its header even when the band object
    # was calculated in another requested unit. Correct only that label.
    band_table.write_text(band_table.read_text(encoding="utf-8").replace("frequency[THz]", f"frequency[{unit}]", 1), encoding="utf-8")
    np.savetxt(output / "sumo_phonon_dos.dat", dos_data, header=f"frequency_{unit} dos_states_per_{unit}", comments="# ")
    if export:
        # The user's explicit request is fulfilled with the same upstream band object.
        band_path = Path(export)
        band_path.write_text(band.to_json(), encoding="utf-8")
    temporary.unlink(missing_ok=True)
    return band, fig, dos_data


def _run_phonon_bandplot(p, inputs, output):
    operation = "phonon_bandplot"
    from sumo.cli.phonon_bandplot import phonon_bandplot
    plt = _plotting(p, axes=2 if p.get("dos_mode", "none") in {"compute", "file"} else 1)

    main = (_paths(inputs, "filename") or [None])[0]
    overlays = _paths(inputs, "from_json") or []
    if main is None and not overlays:
        raise OperationFailure("CALCULATION_INVALID", "phonon_input_required")
    main, overlays, conversions = _normalize_phonon_inputs(main, overlays, p.get("units", "THz"))
    if p.get("primitive_auto", False) and p.get("primitive_axis") is not None:
        raise OperationFailure("CALCULATION_INVALID", "primitive_axis_conflict")
    primitive = "auto" if p.get("primitive_auto", False) else _matrix(p.get("primitive_axis"))
    path = _kpt_list(p.get("kpt_list"))
    labels = _labels(p.get("labels"), path)
    dos_mode = p.get("dos_mode", "none")
    dos_path = (_paths(inputs, "dos_file") or [None])[0]
    if dos_mode == "file" and dos_path is None:
        raise OperationFailure("CALCULATION_INVALID", "phonon_dos_file_required")
    if dos_mode == "file" and (
        main is None or Path(main).name.casefold() not in {"force_sets", "force_constants", "force_constants.hdf5"}
    ):
        raise OperationFailure("CALCULATION_INVALID", "phonon_file_dos_requires_force_data")
    dos = True if dos_mode == "compute" else dos_path if dos_mode == "file" else None
    if dos_mode == "compute" and not p.get("qmesh"):
        raise OperationFailure("CALCULATION_INVALID", "phonon_qmesh_required")
    dim = _phonopy_dim(p.get("dim"), inputs, main)
    phonopy_adapter = None
    if dos_mode == "compute":
        from phonopy import Phonopy

        qmesh = p["qmesh"]
        if math.prod(qmesh) > 100_000:
            raise OperationFailure("CALCULATION_INVALID", "phonon_mesh_limit")
        if main is None or Path(main).name.casefold() not in {"force_sets", "force_constants", "force_constants.hdf5"}:
            raise OperationFailure("CALCULATION_INVALID", "phonon_dos_requires_force_data")
        if not kwargs_input_path(inputs, "poscar"):
            raise OperationFailure("CALCULATION_INVALID", "phonon_poscar_required_for_dos")
        version = importlib.metadata.version("phonopy")
        if version == "4.10.0" and hasattr(Phonopy, "run_mesh") and hasattr(Phonopy, "run_total_dos"):
            phonopy_adapter = "phonopy-4.10.0-public-run_total_dos"
        elif hasattr(Phonopy, "set_total_DOS") and hasattr(Phonopy, "get_total_DOS"):
            phonopy_adapter = "sumo-upstream-total_dos"
        else:
            raise OperationFailure("PLOT_BACKEND_UNAVAILABLE", "phonopy_total_dos_api_incompatible")
    hdf5_path = Path(main) if main else None
    if hdf5_path and hdf5_path.suffix.lower() in {".h5", ".hdf5"}:
        _check_hdf5(hdf5_path)
    kwargs = {
        "filename": main,
        "poscar": (_paths(inputs, "poscar") or [None])[0],
        "prefix": "sumo",
        "directory": str(output),
        "dim": dim,
        "born": (_paths(inputs, "born") or [None])[0],
        "qmesh": p.get("qmesh"),
        "spg": _spg(p.get("spg")),
        "primitive_axis": primitive,
        "line_density": p.get("line_density", 60),
        "units": p.get("units", "THz"),
        "symprec": p.get("symprec", 0.01),
        "mode": p.get("mode", "bradcrack"),
        "kpt_list": path,
        "eigenvectors": True if p.get("export_web_json") and p.get("eigenvectors") is None else p.get("eigenvectors"),
        "labels": labels,
        "height": p.get("height", 6),
        "width": p.get("width", 6),
        "style": _style(p.get("style")),
        "no_base_style": p.get("no_base_style", False),
        "ymin": p.get("ymin"),
        "ymax": p.get("ymax"),
        "image_format": p.get("image_format", "pdf"),
        "dpi": p.get("dpi", 400),
        "fonts": _fonts(p.get("fonts")),
        "dos": dos,
        "to_json": str(output / ".tmp" / "phonon-source.json"),
        "from_json": overlays or None,
        "to_web": None,
        "legend": p.get("legend"),
        "plt": plt,
    }
    if p.get("export_web_json") and p.get("eigenvectors") is False:
        raise OperationFailure("CALCULATION_INVALID", "phonon_web_requires_eigenvectors")
    if dos_mode == "compute":
        band, plt, dos_data = _phonopy_410_combined_plot(phonon_bandplot, kwargs, p, inputs, output, overlays)
    else:
        from pymatgen.phonon.bandstructure import PhononBandStructureSymmLine
        phonon_bandplot(**kwargs)
        band = PhononBandStructureSymmLine.from_dict(_safe_json(Path(kwargs["to_json"]), mson=True))
        if dos_mode == "file":
            import numpy as np
            dos_data = np.loadtxt(dos_path)
        else:
            dos_data = None
    remaining_overlays = overlays if main is not None else overlays[1:]
    context = _phonon_context(band, remaining_overlays, dos_data)
    _phonon_exports(band, p, output)
    _plot_data(plt, operation, p, output, context)
    plt.close("all")
    return {
        "api": "sumo.cli.phonon_bandplot.phonon_bandplot",
        "units": {"frequency": p.get("units", "THz"), "distance": "reciprocal_lattice"},
        "energy_zero": None,
        "phonopy_compatibility_adapter": phonopy_adapter,
        "frequency_unit_conversions": conversions,
        "force_castep_conversion": "upstream units argument; no wrapper rescaling" if not conversions else None,
        "json_export_unit": p.get("units", "THz") if p.get("export_json") else None,
        "web_export_unit": "cm-1" if p.get("export_web_json") else None,
    }
