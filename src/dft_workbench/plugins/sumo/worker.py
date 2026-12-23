"""Fixed private worker. Receives only locally guarded snapshots, never model code.

No Workbench imports: this file runs in a separate optional Sumo environment.
"""

from __future__ import annotations

import csv
import importlib
import importlib.metadata
import json
import logging
import math
import re
import sys
from pathlib import Path


def _silence_matplotlib_font_cache_warning() -> None:
    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)


class InvalidCalculation(Exception):
    pass


def write_json(path, data):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)


def render(request):
    _silence_matplotlib_font_cache_warning()
    # Fail fast if the optional Sumo backend is absent before Matplotlib scans system fonts.
    importlib.import_module("sumo.electronic_structure.dos")
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from pymatgen.electronic_structure.core import Spin
    from pymatgen.electronic_structure.dos import Dos
    from pymatgen.io.vasp.inputs import Kpoints
    from pymatgen.io.vasp.outputs import BSVasprun, Vasprun
    from sumo.electronic_structure.dos import get_pdos
    from sumo.plotting.bs_plotter import SBSPlotter
    from sumo.plotting.dos_plotter import SDOSPlotter

    p = request["parameters"]
    root, output = Path(request["input_root"]), Path(request["output_root"])
    kinds = p["plot_types"]
    emin, emax = p["energy_min_ev"], p["energy_max_ev"]
    warnings = []
    vrs = {}
    vasp_versions = {}
    electronic_inputs = _load_sibling("worker_electronic_inputs")
    for role in ("band", "dos", "scf"):
        source = root / role / "vasprun.xml"
        if not source.exists():
            continue
        last_steps, version, _ = electronic_inputs._vasp_xml_observations(source)
        if role == "band":
            vr = BSVasprun(source, parse_projected_eigen=False, parse_potcar_file=False)
            if not last_steps or last_steps >= int(vr.parameters.get("NELM", 60)):
                raise InvalidCalculation("Band electronic iteration limit reached or evidence missing.")
        else:
            vr = Vasprun(
                source, parse_dos=True, parse_eigen=role == "dos", parse_projected_eigen=False, parse_potcar_file=False
            )
            if not vr.converged_electronic:
                raise InvalidCalculation("Electronic convergence is required.")
        if role != "band" and vr.kpoints.style == Kpoints.supported_modes.Line_mode:
            raise InvalidCalculation("SCF and DOS inputs must use regular k-point grids.")
        if version is None:
            warnings.append("Could not verify the VASP version from every XML input.")
        elif version != "6.5.0":
            warnings.append("This VASP version is outside the original 6.5.0 five-plot data set.")
        vasp_versions[role] = version
        vrs[role] = vr
    if not vrs:
        raise InvalidCalculation("No XML inputs.")
    if len({version for version in vasp_versions.values() if version is not None}) > 1:
        raise InvalidCalculation("Input calculations report different VASP versions.")
    reference_vr = next(iter(vrs.values()))
    structure = reference_vr.final_structure
    # Comparing energy axes is permitted only for the same cell, geometry and Hamiltonian.
    settings = (
        "ENCUT",
        "GGA",
        "METAGGA",
        "LHFCALC",
        "HFSCREEN",
        "AEXX",
        "LDAU",
        "LDAUU",
        "LDAUJ",
        "NELECT",
        "ISPIN",
        "LSORBIT",
        "LNONCOLLINEAR",
    )
    for vr in vrs.values():
        other = vr.final_structure
        if (
            [str(s.specie) for s in structure] != [str(s.specie) for s in other]
            or not np.allclose(structure.lattice.matrix, other.lattice.matrix, atol=1e-4, rtol=0)
            or np.max(np.abs((structure.frac_coords - other.frac_coords + 0.5) % 1 - 0.5)) > 1e-4
            or any(reference_vr.parameters.get(k) != vr.parameters.get(k) for k in settings)
        ):
            raise InvalidCalculation("Input calculations do not share structure and Hamiltonian settings.")
    if p["energy_reference"] == "scf_fermi":
        scf = vrs["scf"]
        if scf.parameters.get("ICHARG", 2) >= 10:
            raise InvalidCalculation("The energy reference must come from a self-consistent calculation.")
        raw = (root / "scf" / "OUTCAR").read_text(encoding="utf-8", errors="replace")
        values = re.findall(r"E-fermi\s*:\s*([-+\d.Ee]+)", raw)
        if not values:
            raise InvalidCalculation("SCF Fermi energy missing.")
        outcar_zero = float(values[-1])
        if not math.isfinite(outcar_zero) or scf.efermi is None or abs(outcar_zero - float(scf.efermi)) > 1e-3:
            raise InvalidCalculation("SCF OUTCAR and XML Fermi energies disagree.")
        # XML retains more digits than OUTCAR's printed E-fermi; never round the common zero.
        zero = float(scf.efermi)
    else:
        zero = p["energy_zero_ev"]
        warnings.append("Energy zero is user-supplied; independent physical reference alignment is not established.")

    versions = {name: importlib.metadata.version(name) for name in ("sumo", "numpy", "matplotlib", "pymatgen")}
    if versions["sumo"] != "3.0.0":
        warnings.append("Sumo version differs from the validated 3.0.0 backend.")
    science = {
        "energy_reference": {
            "kind": p["energy_reference"],
            "value_eV": zero,
            "source": "scf/vasprun.xml efermi, crosschecked with scf/OUTCAR"
            if p["energy_reference"] == "scf_fermi"
            else "user",
            "formula": "plotted_energy_eV = XML_absolute_energy_eV - reference_eV",
            "source_type": "read" if p["energy_reference"] == "scf_fermi" else "user_supplied",
        },
        "units": {"energy": "eV", "dos": "states/eV/simulation_cell", "k_distance": "1/angstrom"},
        "dos_normalization": "spin-summed, per simulation cell; projections are not rescaled to total DOS",
        "atom_count": len(structure),
        "formula": structure.composition.reduced_formula,
        "vasp_versions": vasp_versions,
        "assumptions": [
            "Shared structure and Hamiltonian checks are necessary, not a full scientific audit.",
            "Band extrema describe the sampled path, not a full Brillouin-zone search.",
        ],
    }
    route_features = set()
    for vr in vrs.values():
        if vr.parameters.get("ISPIN", 1) != 1:
            route_features.add("spin")
        if vr.parameters.get("LSORBIT", False) or vr.parameters.get("LNONCOLLINEAR", False):
            route_features.add("soc")
        if vr.parameters.get("LHFCALC", False):
            route_features.add("hybrid")
    if route_features:
        return {
            "ok": True,
            "route_to_typed_operations": {
                "features": sorted(route_features),
                "energy_zero_ev": zero,
                "science": science,
            },
            "warnings": warnings,
            "versions": versions,
        }
    files, tables, plot_checks = [], [], []
    (output / "data").mkdir()
    (output / "figures").mkdir()

    def table(name, header, values):
        arr = np.asarray(values, dtype=float)
        if arr.ndim != 2 or arr.shape[0] == 0 or not np.all(np.isfinite(arr)):
            raise InvalidCalculation("Empty or nonfinite electronic data.")
        path = output / "data" / name
        with path.open("x", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(arr.tolist())
        loaded = np.loadtxt(path, delimiter=",", skiprows=1, ndmin=2)
        delta = float(np.max(np.abs(loaded - arr)))
        if delta > 1e-10:
            raise InvalidCalculation("CSV readback mismatch.")
        relative = path.relative_to(output).as_posix()
        files.append(relative)
        tables.append({"path": relative, "rows": arr.shape[0], "columns": header, "max_abs_readback_error": delta})

    bs = sp = None
    ticks, labels = [], []
    if "band" in vrs:
        kp = Kpoints.from_file(root / "band" / "KPOINTS")
        if kp.style != Kpoints.supported_modes.Line_mode or not kp.labels or any(not label for label in kp.labels):
            raise InvalidCalculation("Fully labeled line-mode KPOINTS is required.")
        bs = vrs["band"].get_band_structure(
            kpoints_filename=str(root / "band" / "KPOINTS"), line_mode=True, efermi=zero
        )
        if set(bs.bands) != {Spin.up}:
            raise InvalidCalculation("Unexpected spin channels.")
        for point, distance in zip(bs.kpoints, bs.distance, strict=True):
            if not point.label:
                continue
            label = point.label.replace("\\Gamma", "Γ").replace("GAMMA", "Γ").replace("Gamma", "Γ")
            if ticks and abs(distance - ticks[-1]) < 1e-8:
                if labels[-1] != label:
                    labels[-1] += "|" + label
            else:
                ticks.append(float(distance))
                labels.append(label)
        if len(ticks) < 2 or ticks[-1] <= ticks[0]:
            raise InvalidCalculation("Degenerate band path.")
        primitive = structure.get_primitive_structure()
        ratio = float(structure.volume / primitive.volume)
        science["cell_volume_ratio_to_primitive"] = ratio
        if ratio > 1.01:
            warnings.append(
                "Bands are folded in the supplied simulation cell; input labels do not establish primitive-cell extrema."
            )
        science["band_path"] = {"labels": labels, "distance": ticks, "source": "band KPOINTS"}
        science["band_gap_sampled_eV"] = float(bs.get_band_gap()["energy"])
        sp = SBSPlotter(bs)
        # Export exactly the Sumo branch coordinates and energies, including endpoints.
        bd = sp._reset_zero_energy(sp.bs_plot_data(zero_to_efermi=False), zero)
        rows = []
        for branch, (distance, energy) in enumerate(zip(bd["distances"], bd["energy"][str(Spin.up)], strict=True)):
            for idx, x in enumerate(distance):
                rows.append([branch, x, *np.asarray(energy)[:, idx]])
        table("bands.csv", ["branch", "k_distance_1_per_A"] + [f"band_{i + 1}_eV" for i in range(bs.nb_bands)], rows)

    dos = pdos = element_pdos = None
    if "dos" in vrs:
        dos = vrs["dos"].complete_dos
        if dos is None or set(dos.densities) != {Spin.up}:
            raise InvalidCalculation("Total DOS missing or unsupported spin channels.")
        if min(dos.energies) - zero > emin or max(dos.energies) - zero < emax:
            raise InvalidCalculation("Requested energy window is outside DOS data.")
        needs_pdos = bool(set(kinds) & {"element_pdos", "orbital_pdos", "band_dos"})
        if needs_pdos and not dos.pdos:
            raise InvalidCalculation("Projected DOS is required for the requested plots.")
        pdos = get_pdos(dos) if needs_pdos else {}
        element_pdos = {}
        density_columns = [np.asarray(dos.energies) - zero, dos.densities[Spin.up]]
        density_names = ["energy_eV", "total_states_per_eV_cell"]
        for element, orbitals in pdos.items():
            total = np.sum([item.densities[Spin.up] for item in orbitals.values()], axis=0)
            # Sumo uses orbital keys; 's' here is just a carrier, relabeled 'all' in the legend.
            element_pdos[element] = {"s": Dos(dos.efermi, dos.energies, {Spin.up: total})}
            density_columns.append(total)
            density_names.append(f"{element}_total_states_per_eV_cell")
            for orbital, item in orbitals.items():
                density_columns.append(item.densities[Spin.up])
                density_names.append(f"{element}_{orbital}_states_per_eV_cell")
        table("dos.csv", density_names, np.column_stack(density_columns))
        if pdos:
            warnings.append("Projected DOS covers projection spheres and need not sum to the total DOS.")

    colors = ["#7254B3", "#009E90", "#D55E00", "#0072B2", "#CC79A7", "#8B6C42"]
    if p["style"] == "monochrome":
        colors = ["#222222", "#666666", "#999999", "#444444"]
    style = {
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "axes.labelsize": 11,
        "xtick.labelsize": 9,
        "ytick.labelsize": 9,
        "legend.fontsize": 8,
        "axes.prop_cycle": matplotlib.cycler(color=colors),
        "pdf.fonttype": 42,
        "lines.linewidth": 1.0,
        "axes.linewidth": 0.8,
    }
    axis_label = r"$E - E_{\mathrm{ref}}$ (eV)"

    def band_axes(ax):
        ax.set_xticks(ticks, labels)
        ax.set_xlim(ticks[0], ticks[-1])
        ax.set_ylim(emin, emax)
        ax.axhline(0, color="0.45", ls="--", lw=0.7)
        if science.get("cell_volume_ratio_to_primitive", 1) > 1.01:
            ax.text(
                0,
                -0.18,
                "Folded simulation-cell bands; path labels follow input KPOINTS.",
                transform=ax.transAxes,
                fontsize=7,
                va="top",
            )

    def rename_legend(ax, aggregate):
        legend = ax.get_legend()
        if legend and aggregate:
            for text in legend.get_texts():
                text.set_text(re.sub(r"\(.*\)", "(all)", text.get_text()))

    def check_band_lines(ax):
        # Compare the actual artists with the same branch data exported to CSV.
        candidates = [line.get_xydata() for line in ax.lines]
        checks = 0
        for distance, energy in zip(bd["distances"], bd["energy"][str(Spin.up)], strict=True):
            for values in energy:
                expected = np.column_stack([distance, values])
                if not any(
                    a.shape == expected.shape and np.allclose(a, expected, atol=1e-9, rtol=0) for a in candidates
                ):
                    raise InvalidCalculation("Band artist differs from exported data.")
                checks += 1
        return checks

    def check_dos_lines(ax, projections, vertical=False):
        candidates = [line.get_xydata() for line in ax.lines]
        arrays = [dos.densities[Spin.up]]
        for orbitals in projections.values():
            arrays.extend(item.densities[Spin.up] for item in orbitals.values())
        energies = np.asarray(dos.energies) - zero
        checks = 0
        # Sumo masks +/- 0.05 eV around the window before constructing artists.
        for density in arrays:
            found = False
            for a in candidates:
                if len(a) < 3:
                    continue
                x, y = (a[:, 1], a[:, 0]) if vertical else (a[:, 0], a[:, 1])
                if np.all(np.diff(x) > 0) and np.allclose(y, np.interp(x, energies, density), atol=1e-7, rtol=0):
                    found = True
                    break
            if not found:
                raise InvalidCalculation("DOS artist differs from exported data.")
            checks += 1
        return checks

    for kind in kinds:
        kwargs = dict(
            zero_energy=zero,
            zero_line=True,
            ylabel=axis_label,
            style=style,
            dpi=600,
            ymin=emin,
            ymax=emax,
            width=10 if kind == "band_dos" else 7.4,
            height=4.8,
        )
        if kind in {"band", "band_dos"}:
            if kind == "band_dos":
                kwargs.update(
                    dos_plotter=SDOSPlotter(dos, element_pdos),
                    dos_options={"plot_total": True, "legend_cutoff": 0},
                    dos_label="DOS (states/eV/cell)",
                )
            fig = sp.get_plot(**kwargs).gcf()
            band_axes(fig.axes[0])
            count = check_band_lines(fig.axes[0])
            if kind == "band_dos":
                ax_dos = fig.axes[1]
                rename_legend(ax_dos, True)
                ax_dos.tick_params(axis="x", labelbottom=True)
                # Avoid overlapping the path endpoint with the DOS zero tick.
                ax_dos.xaxis.set_major_formatter(
                    matplotlib.ticker.FuncFormatter(lambda x, _: "" if x == 0 else f"{x:g}")
                )
                count += check_dos_lines(ax_dos, element_pdos, vertical=True)
        else:
            selected = {} if kind == "dos" else element_pdos if kind == "element_pdos" else pdos
            fig = (
                SDOSPlotter(dos, selected)
                .get_plot(
                    xmin=emin,
                    xmax=emax,
                    zero_energy=zero,
                    zero_to_efermi=False,
                    zero_line=True,
                    xlabel=axis_label,
                    ylabel="DOS (states/eV/cell)",
                    plot_total=True,
                    legend_on=bool(selected),
                    legend_cutoff=0,
                    num_columns=2,
                    width=7.4,
                    height=4.8,
                    dpi=600,
                    style=style,
                )
                .gcf()
            )
            ax = fig.axes[0]
            ax.tick_params(axis="y", labelleft=True)
            rename_legend(ax, kind == "element_pdos")
            if ax.get_legend():
                ax.get_legend().set_loc("upper left")
                ax.get_legend().set_bbox_to_anchor((1.01, 1))
            count = check_dos_lines(ax, selected)
        fig.suptitle(f"{science['formula']} — {kind.replace('_', ' ')}", fontsize=11)
        for fmt in p["formats"]:
            path = output / "figures" / f"{kind}.{fmt}"
            fig.savefig(path, dpi=600, bbox_inches="tight", pad_inches=0.12, format=fmt)
            if path.stat().st_size == 0:
                raise InvalidCalculation("Empty export.")
            if fmt == "png":
                from PIL import Image

                with Image.open(path) as image:
                    image.verify()
            files.append(path.relative_to(output).as_posix())
        plot_checks.append({"figure": kind, "artists_matched_to_data": count})
        plt.close(fig)
    write_json(
        output / "validation.json",
        {"numeric_readback": True, "visual_reviewed": False, "tables": tables, "artist_checks": plot_checks},
    )
    return {
        "ok": True,
        "files": files,
        "warnings": list(dict.fromkeys(warnings)),
        "versions": versions,
        "science": science,
    }


def _load_sibling(name: str):
    from importlib.machinery import ModuleSpec
    from importlib.util import module_from_spec, spec_from_file_location

    directory = Path(__file__).resolve().parent
    package_name = "dftw_sumo_worker"
    if package_name not in sys.modules:
        package = ModuleSpec(package_name, loader=None, is_package=True)
        package.submodule_search_locations = [str(directory)]
        sys.modules[package_name] = module_from_spec(package)
    module_name = f"{package_name}.{name}"
    cached = sys.modules.get(module_name)
    if cached is not None:
        return cached
    spec = spec_from_file_location(module_name, directory / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError("Fixed worker module is unavailable.")
    module = module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def _probe():
    try:
        diagnostics = _load_sibling("diagnostics")
        module = _load_sibling("operations_worker")
        payload = diagnostics.sanitize_probe_payload(module.probe())
        if type(payload) is not dict:
            raise TypeError("Probe result is not an object.")
        line = json.dumps(payload, allow_nan=False)
        status = 0
    except SystemExit:
        line = json.dumps(
            {"available": False, "reason_code": "backend_probe_failed", "operations": {}},
            separators=(",", ":"),
        )
        status = 1
    except Exception:
        line = json.dumps(
            {"available": False, "reason_code": "backend_probe_failed", "operations": {}},
            separators=(",", ":"),
        )
        status = 1
    print(line)
    return status


def main():
    _silence_matplotlib_font_cache_warning()
    if len(sys.argv) == 2 and sys.argv[1] == "--probe":
        return _probe()

    try:
        request_path = Path(sys.argv[1])
        request = json.loads(request_path.read_text(encoding="utf-8"))
        diagnostics = _load_sibling("diagnostics")
        operation_module = None
        try:
            if request.get("kind") == "sumo.operation":
                operation_module = _load_sibling("operations_worker")
                result = operation_module.run(request)
            else:
                result = render(request)
        except ImportError:
            result = {"ok": False, "error": "PLOT_BACKEND_UNAVAILABLE"}
        except InvalidCalculation:
            result = {"ok": False, "error": "CALCULATION_INVALID", "reason_code": "invalid_calculation"}
        except SystemExit:
            result = {"ok": False, "error": "CALCULATION_INVALID", "reason_code": "upstream_rejected_input"}
        except Exception as exc:
            if (
                operation_module is not None
                and type(exc) is operation_module.OperationFailure
                and diagnostics.is_operation_failure(exc.code, exc.reason_code)
            ):
                result = {"ok": False, "error": exc.code, "reason_code": exc.reason_code}
            else:
                result = {"ok": False, "error": "PLOT_BACKEND_FAILED", "reason_code": "upstream_operation_failed"}
        write_json(Path(request["output_root"]) / ".result.json", result)
        return 0 if result["ok"] else 1
    except Exception:
        # The parent turns a missing result into a fixed, audited failure. Keep
        # request and result I/O details out of this worker's visible streams.
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
