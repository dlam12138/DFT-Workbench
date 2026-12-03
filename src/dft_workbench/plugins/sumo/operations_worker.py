"""Fixed Sumo 3 operation adapters.

This module is loaded only by ``worker.py`` from its own package directory.  It
does not accept module names, CLI arguments, paths, styles, or kwargs supplied
by a caller; each operation has a fixed mapping to the installed public API.
"""

from __future__ import annotations

import gzip
import importlib.metadata
import importlib.util
import inspect
import json
import math
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

MAX_FILES = 100
MAX_OUTPUT_BYTES = 500 * 1024 * 1024
MAX_NUMERIC_ROWS = 2_000_000
MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_TREE_NODES = 500_000
MAX_TREE_DEPTH = 64
MAX_PLOT_POINTS = 250_000
MAX_PLOT_ARTISTS = 10_000

_DIAGNOSTICS_SPEC = importlib.util.spec_from_file_location(
    "dftw_sumo_diagnostics", Path(__file__).with_name("diagnostics.py")
)
if _DIAGNOSTICS_SPEC is None or _DIAGNOSTICS_SPEC.loader is None:
    raise ImportError("Fixed Sumo diagnostic allowlists are unavailable.")
_DIAGNOSTICS = importlib.util.module_from_spec(_DIAGNOSTICS_SPEC)
_DIAGNOSTICS_SPEC.loader.exec_module(_DIAGNOSTICS)


class OperationFailure(Exception):
    def __init__(self, code: str, reason_code: str):
        self.code = code
        self.reason_code = reason_code
        super().__init__(reason_code)


def _finite_tree(value, *, depth=0, budget=None):
    if budget is None:
        budget = [MAX_TREE_NODES]
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_TREE_DEPTH:
        raise OperationFailure("CALCULATION_INVALID", "input_structure_limit")
    if isinstance(value, bool) or value is None or isinstance(value, str):
        if isinstance(value, str) and len(value) > 1_000_000:
            raise OperationFailure("CALCULATION_INVALID", "input_string_limit")
        return
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise OperationFailure("CALCULATION_INVALID", "non_finite_value")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 256:
                raise OperationFailure("CALCULATION_INVALID", "input_key_invalid")
            _finite_tree(item, depth=depth + 1, budget=budget)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _finite_tree(item, depth=depth + 1, budget=budget)
        return
    # numpy arrays/scalars are allowed only after conversion by a fixed adapter.
    if hasattr(value, "tolist"):
        _finite_tree(value.tolist(), depth=depth + 1, budget=budget)
        return
    if hasattr(value, "item"):
        _finite_tree(value.item(), depth=depth + 1, budget=budget)
        return
    raise OperationFailure("CALCULATION_INVALID", "output_type_unsupported")


def _safe_yaml(path: Path) -> Path:
    import yaml
    from yaml.tokens import AliasToken, AnchorToken

    raw = path.read_bytes()
    if len(raw) > MAX_JSON_BYTES:
        raise OperationFailure("CALCULATION_INVALID", "yaml_size_limit")
    text = raw.decode("utf-8")
    nodes = 0
    for token in yaml.scan(text):
        nodes += 1
        if nodes > MAX_TREE_NODES:
            raise OperationFailure("CALCULATION_INVALID", "yaml_node_limit")
        if isinstance(token, (AliasToken, AnchorToken)):
            raise OperationFailure("CALCULATION_INVALID", "yaml_alias_denied")
    from yaml.events import MappingEndEvent, MappingStartEvent, SequenceEndEvent, SequenceStartEvent

    depth = 0
    for event in yaml.parse(text):
        if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
            depth += 1
            if depth > MAX_TREE_DEPTH:
                raise OperationFailure("CALCULATION_INVALID", "yaml_depth_limit")
        elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
            depth -= 1
    data = yaml.safe_load(text)
    _finite_tree(data)
    if not isinstance(data, dict):
        raise OperationFailure("CALCULATION_INVALID", "yaml_root_invalid")

    def deny_mson(value):
        if isinstance(value, dict):
            if any(key in value for key in ("@module", "@class", "@version")):
                raise OperationFailure("CALCULATION_INVALID", "yaml_object_tag_denied")
            for item in value.values():
                deny_mson(item)
        elif isinstance(value, list):
            for item in value:
                deny_mson(item)

    deny_mson(data)
    safe = path.with_name(path.stem + ".safe.yaml")
    safe.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return safe


_ALLOWED_MSON = {
    ("pymatgen.phonon.bandstructure", "PhononBandStructureSymmLine"),
    ("pymatgen.core.structure", "Structure"),
    ("pymatgen.core.lattice", "Lattice"),
    ("pymatgen.core.sites", "PeriodicSite"),
    ("pymatgen.core.sites", "Site"),
    ("pymatgen.core.composition", "Composition"),
    ("pymatgen.core.periodic_table", "Element"),
    ("pymatgen.core.periodic_table", "Species"),
}


def _safe_json(path: Path, *, mson=False) -> object:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise OperationFailure("CALCULATION_INVALID", "json_size_limit")
    data = json.loads(path.read_text(encoding="utf-8"))
    _finite_tree(data)

    def visit(value):
        if isinstance(value, dict):
            module, cls = value.get("@module"), value.get("@class")
            if module is not None or cls is not None:
                if not mson or (module, cls) not in _ALLOWED_MSON:
                    raise OperationFailure("CALCULATION_INVALID", "json_object_tag_denied")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(data)
    if not isinstance(data, dict):
        raise OperationFailure("CALCULATION_INVALID", "json_root_invalid")
    return data


def _check_hdf5(path: Path) -> None:
    import h5py

    total = 0
    links = 0
    visited = set()
    with h5py.File(path, "r") as h5:
        def inspect(group, depth=0):
            nonlocal total, links
            address = h5py.h5o.get_info(group.id).addr
            if depth > MAX_TREE_DEPTH or address in visited:
                raise OperationFailure("CALCULATION_INVALID", "hdf5_recursive_group_denied")
            visited.add(address)
            for key in group.keys():
                links += 1
                if links > 100_000:
                    raise OperationFailure("CALCULATION_INVALID", "hdf5_object_limit")
                link = group.get(key, getlink=True)
                if isinstance(link, (h5py.ExternalLink, h5py.SoftLink)):
                    raise OperationFailure("CALCULATION_INVALID", "hdf5_indirect_link_denied")
                item = group[key]
                if isinstance(item, h5py.Group):
                    inspect(item, depth + 1)
                elif isinstance(item, h5py.Dataset):
                    if item.is_virtual or item.external is not None:
                        raise OperationFailure("CALCULATION_INVALID", "hdf5_external_storage_denied")
                    total += int(item.size) * int(item.dtype.itemsize)
                    if total > MAX_OUTPUT_BYTES:
                        raise OperationFailure("CALCULATION_INVALID", "hdf5_data_limit")

        inspect(h5)


def _split_selectors(values, *, kind):
    if values is None:
        return None
    if not isinstance(values, list) or len(values) > 32:
        raise OperationFailure("CALCULATION_INVALID", f"{kind}_selector_limit")
    result = {}
    for entry in values:
        if not isinstance(entry, str) or not entry or len(entry) > 160:
            raise OperationFailure("CALCULATION_INVALID", f"{kind}_selector_invalid")
        if ":" in entry:
            element, selection = entry.split(":", 1)
        elif "." in entry:
            element, selection = entry.split(".", 1)
        else:
            element, selection = entry, "*"
        if re.fullmatch(r"[A-Z][a-z]?(?:[0-9]+)?", element) is None or element in result:
            raise OperationFailure("CALCULATION_INVALID", f"{kind}_selector_invalid")
        if selection == "*":
            result[element] = ()
            continue
        tokens = re.split(r"[,.]", selection)
        if not tokens or any(not part for part in tokens) or len(tokens) != len(set(tokens)):
            raise OperationFailure("CALCULATION_INVALID", f"{kind}_selector_invalid")
        if kind == "atoms":
            if any(re.fullmatch(r"[0-9]{1,6}", part) is None for part in tokens):
                raise OperationFailure("CALCULATION_INVALID", "atoms_selector_invalid")
            result[element] = tuple(int(part) for part in tokens)
        else:
            orbitals = {"s", "p", "d", "f", "px", "py", "pz", "dxy", "dyz", "dz2", "dxz", "dx2-y2"}
            if any(part not in orbitals for part in tokens):
                raise OperationFailure("CALCULATION_INVALID", f"{kind}_selector_invalid")
            result[element] = tuple(tokens)
    return result


def _projection_selection(values):
    if values is None:
        return None
    if not isinstance(values, list) or len(values) > 32:
        raise OperationFailure("CALCULATION_INVALID", "projection_selector_limit")
    result = []
    for value in values:
        if not isinstance(value, str) or len(value) > 160:
            raise OperationFailure("CALCULATION_INVALID", "projection_selector_invalid")
        parsed = _split_selectors([value], kind="projection")
        element, orbitals = next(iter(parsed.items()))
        result.append(element if not orbitals else (element, orbitals[0] if len(orbitals) == 1 else orbitals))
    if len(result) > 3:
        # Sumo RGB mode permits three; stacked has no such limit.
        return result
    return result


def _colours(values, *, nested=False):
    if values is None:
        return None
    if not isinstance(values, list) or len(values) > 64:
        raise OperationFailure("CALCULATION_INVALID", "colour_limit")
    if not nested:
        for value in values:
            if not isinstance(value, str) or re.fullmatch(r"#[0-9A-Fa-f]{6}", value) is None:
                raise OperationFailure("CALCULATION_INVALID", "colour_invalid")
        return list(values)
    result = {}
    for value in values:
        match = re.fullmatch(r"([A-Z][a-z]?(?:[0-9]+)?)[.:]([A-Za-z0-9-]+)=(#[0-9A-Fa-f]{6})", value)
        if match is None:
            raise OperationFailure("CALCULATION_INVALID", "colour_selector_invalid")
        element, orbital, colour = match.groups()
        if orbital in result.get(element, {}):
            raise OperationFailure("CALCULATION_INVALID", "colour_selector_duplicate")
        result.setdefault(element, {})[orbital] = colour
    return result


def _kpt_list(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 16_000:
        raise OperationFailure("CALCULATION_INVALID", "kpoint_path_invalid")
    segments = []
    point_count = 0
    for segment in value.split("|"):
        points = []
        for point in segment.split(","):
            components = point.split()
            if len(components) != 3 or point_count >= 500:
                raise OperationFailure("CALCULATION_INVALID", "kpoint_path_invalid")
            try:
                coords = [float(component) for component in components]
            except ValueError:
                raise OperationFailure("CALCULATION_INVALID", "kpoint_path_invalid") from None
            if any(not math.isfinite(item) or abs(item) > 10 for item in coords):
                raise OperationFailure("CALCULATION_INVALID", "kpoint_path_invalid")
            points.append(coords)
            point_count += 1
        if len(points) < 2:
            raise OperationFailure("CALCULATION_INVALID", "kpoint_path_invalid")
        segments.append(points)
    return segments


def _labels(value, kpt_list):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 4000:
        raise OperationFailure("CALCULATION_INVALID", "kpoint_labels_invalid")
    segments = [[item.strip() for item in segment.split(",")] for segment in value.split("|")]
    if any(not item or len(item) > 80 for segment in segments for item in segment):
        raise OperationFailure("CALCULATION_INVALID", "kpoint_labels_invalid")
    if kpt_list is not None and [len(items) for items in segments] != [len(items) for items in kpt_list]:
        raise OperationFailure("CALCULATION_INVALID", "kpoint_labels_mismatch")
    return segments


def _kgen_readback(code: str, filename: str, output: Path) -> list[dict]:
    generated = []
    if code == "vasp":
        from pymatgen.io.vasp.inputs import Kpoints

        candidates = [item for item in output.rglob("KPOINTS*") if item.is_file()]
        for item in candidates:
            parsed = Kpoints.from_file(str(item))
            if not parsed.kpts or any(not math.isfinite(float(x)) for row in parsed.kpts for x in row):
                raise OperationFailure("PLOT_VERIFICATION_FAILED", "kgen_readback_failed")
            generated.append({"file": item.relative_to(output).as_posix(), "point_count": len(parsed.kpts)})
    elif code == "castep":
        from sumo.io.castep import CastepCell

        candidates = [item for item in output.glob("*.cell") if item.is_file()]
        for item in candidates:
            parsed = CastepCell.from_file(str(item))
            key = "phonon_fine_kpoint_list" if "phonon_fine_kpoint_list" in parsed.blocks else "spectral_kpoint_list"
            block = parsed.blocks.get(key)
            if block is None or not block.values:
                raise OperationFailure("PLOT_VERIFICATION_FAILED", "castep_kgen_readback_failed")
            count = 0
            for row in block.values:
                try:
                    values = [float(value) for value in row[:3]]
                except (TypeError, ValueError):
                    raise OperationFailure("PLOT_VERIFICATION_FAILED", "castep_kgen_readback_failed") from None
                if len(values) != 3 or any(not math.isfinite(value) for value in values):
                    raise OperationFailure("PLOT_VERIFICATION_FAILED", "castep_kgen_readback_failed")
                count += 1
            generated.append({"file": item.relative_to(output).as_posix(), "point_count": count})
    elif code == "questaal":
        extension = Path(filename).name.rsplit(".", 1)[-1]
        expected = output / f"syml.{extension}"
        if expected.is_file():
            text = expected.read_text(encoding="utf-8", errors="strict")
            count = 0
            for line in text.splitlines():
                cells = line.split()
                if not cells:
                    continue
                if len(cells) >= 7 and cells[0].lstrip("+-").isdigit():
                    try:
                        numeric = [float(value) for value in cells[1:7]]
                        samples = int(cells[0])
                    except ValueError:
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed") from None
                    if samples < 0 or any(not math.isfinite(value) for value in numeric):
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed")
                    count += samples
                else:
                    try:
                        numeric = [float(value) for value in cells]
                    except ValueError:
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed") from None
                    if len(numeric) != 3 or any(not math.isfinite(value) for value in numeric):
                        raise OperationFailure("PLOT_VERIFICATION_FAILED", "questaal_kgen_readback_failed")
                    count += 1
            if count:
                generated.append({"file": expected.relative_to(output).as_posix(), "point_count": count})
    return generated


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


def _matrix(value, *, integer=False):
    if value is None:
        return None
    if len(value) == 3:
        if integer:
            if any(type(item) is not int or item < 1 or item > 20 for item in value):
                raise OperationFailure("CALCULATION_INVALID", "matrix_value_invalid")
            if math.prod(value) > 1000:
                raise OperationFailure("CALCULATION_INVALID", "supercell_size_limit")
            return [int(item) for item in value]
        raise OperationFailure("CALCULATION_INVALID", "matrix_shape_invalid")
    if len(value) != 9:
        raise OperationFailure("CALCULATION_INVALID", "matrix_shape_invalid")
    rows = [list(value[index : index + 3]) for index in (0, 3, 6)]
    if integer and any(type(item) is not int or abs(item) > 20 for row in rows for item in row):
        raise OperationFailure("CALCULATION_INVALID", "matrix_value_invalid")
    if not integer and any(not math.isfinite(float(item)) or abs(float(item)) > 10 for row in rows for item in row):
        raise OperationFailure("CALCULATION_INVALID", "matrix_value_invalid")
    determinant = float(__import__("numpy").linalg.det(__import__("numpy").array(rows, dtype=float)))
    if abs(determinant) < 1e-8 or (integer and abs(determinant) > 1000):
        raise OperationFailure("CALCULATION_INVALID", "matrix_singular")
    return rows


def _spin(value):
    if value is None:
        return None
    from pymatgen.electronic_structure.core import Spin

    return Spin.up if value in {"up", "1"} else Spin.down


def _spg(value):
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    return value


def _style(value):
    if value is None:
        return None
    allowed = {"classic", "default", "ggplot", "dark_background", "bmh", "fast", "seaborn-v0_8-whitegrid"}
    if not isinstance(value, list) or any(item not in allowed for item in value):
        raise OperationFailure("CALCULATION_INVALID", "style_not_allowed")
    return list(value)


def _fonts(value):
    if value is None:
        return None
    allowed = {"DejaVu Sans", "Liberation Sans", "Arial", "serif", "sans-serif", "monospace"}
    if not isinstance(value, list) or any(item not in allowed for item in value):
        raise OperationFailure("CALCULATION_INVALID", "font_not_allowed")
    return list(value)


def _layout(p):
    width, height, dpi = float(p.get("width", 8)), float(p.get("height", 6)), int(p.get("dpi", 400))
    pixels = math.ceil(width * dpi) * math.ceil(height * dpi)
    if width <= 0 or height <= 0 or width > 12 or height > 12 or dpi < 72 or dpi > 600 or pixels > 25_000_000:
        raise OperationFailure("CALCULATION_INVALID", "plot_pixel_limit")


def _plotting(p: dict, *, axes=1):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    width = float(p.get("width", 8))
    height = float(p.get("height", 6))
    plt.subplots(
        nrows=axes,
        ncols=1,
        figsize=(width, height),
        dpi=p.get("dpi", 400),
        squeeze=False,
    )
    return plt


def _dos_subplot_count(p: dict, inputs: dict, filename: str) -> int:
    code = p.get("code", "vasp")
    elements = _split_selectors(p.get("elements"), kind="elements")
    orbitals = _split_selectors(p.get("lm_orbitals"), kind="lm_orbitals")
    atoms = _split_selectors(p.get("atoms"), kind="atoms")
    if code == "vasp":
        from sumo.electronic_structure.dos import load_dos

        _, pdos = load_dos(
            filename,
            elements=elements,
            lm_orbitals=orbitals,
            atoms=atoms,
            gaussian=p.get("gaussian"),
            total_only=p.get("total_only", False),
        )
    elif code == "castep":
        from sumo.io.castep import read_dos

        base = Path(filename).with_suffix("")
        cell = base.with_suffix(".cell")
        pdos_path = base.with_suffix(".pdos_bin")
        _, pdos = read_dos(
            filename,
            pdos_file=str(pdos_path) if pdos_path.is_file() else None,
            cell_file=str(cell) if cell.is_file() else None,
            gaussian=p.get("gaussian"),
            emin=p.get("xmin", -6),
            emax=p.get("xmax", 6),
            lm_orbitals=orbitals,
            elements=elements,
            atoms=atoms,
            total_only=p.get("total_only", False),
        )
    elif code == "questaal":
        from sumo.io.questaal import read_dos

        main = Path(filename)
        extension = main.name.rsplit(".", 1)[-1]
        parent = main.parent
        tdos = parent / f"tdos.{extension}"
        site = parent / f"site.{extension}"
        _, pdos = read_dos(
            pdos_file=filename,
            tdos_file=str(tdos) if tdos.is_file() else None,
            site_file=str(site) if site.is_file() else None,
            ry=True,
            total_only=p.get("total_only", False),
            gaussian=p.get("gaussian"),
            elements=elements,
            lm_orbitals=orbitals,
            atoms=atoms,
        )
    else:
        raise OperationFailure("CALCULATION_INVALID", "dos_code_unsupported")
    count = len(pdos) + int(p.get("plot_total", True))
    if count < 1 or count > 33:
        raise OperationFailure("CALCULATION_INVALID", "dos_subplot_count_invalid")
    return count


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
        conversions.append({"role": "json", "index": index, "input_unit": source, "output_unit": units, "factor": factor, "unit_source": "declared" if "dftw_frequency_unit" in _safe_json(Path(overlay), mson=True) else "legacy Pymatgen/Phonopy THz convention"})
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


def _artifact_validation_module():
    module_path = Path(__file__).with_name("artifact_validation.py")
    spec = importlib.util.spec_from_file_location("dftw_sumo_artifact_validation", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plot_data(plt, operation: str, p: dict, output: Path, context=None) -> None:
    """Serialize scientific artists only; decorations cannot satisfy readback."""
    import numpy as np
    from matplotlib.collections import LineCollection, PathCollection
    from matplotlib.colors import to_rgba

    figure = plt.gcf()
    if not figure.axes:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "plot_has_no_axes")
    figure.canvas.draw()
    artists, axes = [], []
    point_count, matched = 0, 0
    max_error = 0.0
    context = context or {}
    reference_series = context.get("series", [])
    panel_roles = {}
    if reference_series:
        panel_for = _artifact_validation_module().source_panel
        for row in [*reference_series, *(context.get("render_series") or [])]:
            row["panel"] = panel_for(operation, p, row["channel"])
            panel_roles[row["panel"]["axis"]] = row["panel"]["role"]
    band_lookup = {}
    if p.get("projection_selection"):
        for row in reference_series:
            if row["channel"]["observable"] != "band":
                continue
            ref = row["points"]
            if len(ref) > 2:
                distances = np.linspace(ref[0, 0], ref[-1, 0], len(ref) * p.get("interpolate_factor", 4))
                coords = np.column_stack((distances, np.interp(distances, ref[:, 0], ref[:, 1])))
            else:
                coords = ref
            for x, y in coords:
                band_lookup.setdefault((round(float(x), 7), round(float(y), 7)), row["channel"])

    def channel_for(points, axis_index, attributes):
        nonlocal matched, max_error
        if reference_series:
            if band_lookup and axis_index == 0 and all((round(float(x), 7), round(float(y), 7)) in band_lookup for x, y in points):
                matched += len(points)
                channels = [band_lookup[(round(float(x), 7), round(float(y), 7))] for x, y in points]
                source_spins = {row["channel"]["spin"] for row in reference_series if row["channel"]["observable"] == "band"}
                return {"observable": "projected_band", "spin": next(iter(source_spins)) if len(source_spins) == 1 else "multiple_or_degenerate", "source_bands": sorted({row["band"] for row in channels})}
            for row in reference_series:
                if row["panel"]["axis"] != axis_index:
                    continue
                ref = row["points"]
                if len(ref) < 2:
                    continue
                if len(points) == len(ref) and np.allclose(points, ref, atol=1e-7, rtol=0):
                    matched += len(points)
                    max_error = max(max_error, float(np.max(np.abs(points - ref))))
                    return {**row["channel"], "observable": "projected_band"} if p.get("projection_selection") and row["channel"]["observable"] == "band" else row["channel"]
                if row["channel"]["observable"] != "band" or not p.get("projection_selection"):
                    continue
                if np.all(np.diff(ref[:, 0]) >= 0) and min(points[:, 0]) >= min(ref[:, 0]) - 1e-8 and max(points[:, 0]) <= max(ref[:, 0]) + 1e-8:
                    expected = np.interp(points[:, 0], ref[:, 0], ref[:, 1])
                    if np.allclose(points[:, 1], expected, atol=1e-7, rtol=0):
                        matched += len(points)
                        max_error = max(max_error, float(np.max(np.abs(points[:, 1] - expected))))
                        return {**row["channel"], "observable": "projected_band"}
            return None
        if operation == "optplot":
            return {"observable": "optical_response", "mode": p.get("modes", ["absorption"])[axis_index]}
        return {"observable": "phonon_dos" if p.get("dos_mode", "none") != "none" and axis_index == len(figure.axes) - 1 else "phonon_band"}

    def add(axis_index, artist_index, kind, label, values, attributes):
        nonlocal point_count
        array = np.ma.asarray(values)
        if array.ndim != 2 or array.shape[1] < 2 or len(array) < 2:
            return
        points = np.asarray(array[:, :2].filled(np.nan), dtype=float)
        if not np.isfinite(points).all():
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "non_finite_scientific_artist")
        channel = channel_for(points, axis_index, attributes)
        if channel is None:
            # Data-coordinate vertical guides and off-plot projection legend
            # proxies are decorations. A real unrecognized curve fails closed.
            if np.ptp(points[:, 0]) == 0 or np.max(points[:, 0]) < -1000:
                return
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "scientific_artist_source_mismatch")
        if not reference_series and np.ptp(points[:, 0]) == 0:
            return
        point_count += len(points)
        if point_count > MAX_PLOT_POINTS or len(artists) >= MAX_PLOT_ARTISTS:
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "plot_point_or_artist_limit")
        artists.append({"axis": axis_index, "artist": artist_index, "kind": kind, "label": str(label)[:160],
                        "points": points.tolist(), "scientific": True, "transform": "data", "channel": channel,
                        "attributes": attributes})

    for axis_index, axis in enumerate(figure.axes):
        if operation in {"bandplot", "dosplot"}:
            units = {"energy": "eV", "distance": "1/angstrom"} if operation == "bandplot" else {"energy": "eV", "density": "upstream/native; normalization unverified" if p.get("code") == "questaal" else "states/eV/cell"}
        elif operation == "optplot":
            units = {"photon_axis": p.get("units", "eV"), "response": p.get("modes", ["absorption"])[axis_index]}
        else:
            units = {"frequency": p.get("units", "THz"), "distance": "reciprocal_lattice"}
        axes.append({"xlim": list(axis.get_xlim()), "ylim": list(axis.get_ylim()), "xlabel": axis.get_xlabel(), "ylabel": axis.get_ylabel(), "units": units})
        if axis_index in panel_roles:
            axes[-1]["role"] = panel_roles[axis_index]
        for index, line in enumerate(axis.lines):
            if line.get_transform() != axis.transData:
                continue
            add(axis_index, index, "line", line.get_label(), np.column_stack((line.get_xdata(orig=False), line.get_ydata(orig=False))),
                {"rgba": [list(to_rgba(line.get_color(), line.get_alpha()))], "linestyle": str(line.get_linestyle()), "linewidth": float(line.get_linewidth())})
        for index, collection in enumerate(axis.collections):
            attributes = {"rgba": collection.get_facecolors().tolist(), "edge_rgba": collection.get_edgecolors().tolist()}
            if isinstance(collection, LineCollection) and collection.get_transform() == axis.transData:
                attributes["rgba"] = collection.get_colors().tolist()
                attributes["linestyle"] = "dashed" if collection.get_linestyles()[0][1] is not None else "solid"
                segments = collection.get_segments()
                for segment_index, segment in enumerate(segments):
                    attrs = {**attributes, "rgba": [attributes["rgba"][segment_index % len(attributes["rgba"])]] if attributes["rgba"] else [], "edge_rgba": [attributes["edge_rgba"][segment_index % len(attributes["edge_rgba"])]] if attributes["edge_rgba"] else [], "segment_index": segment_index}
                    add(axis_index, index, "segments", collection.get_label(), segment, attrs)
            elif isinstance(collection, PathCollection) and collection.get_offset_transform() == axis.transData:
                attributes["sizes"] = collection.get_sizes().tolist()
                add(axis_index, index, "points", collection.get_label(), collection.get_offsets(), attributes)
        # Filled areas duplicate scientific lines and are intentionally excluded.
    if not artists:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "plot_numeric_artists_missing")
    data = {"schema": "dftw.sumo.plot-data/2", "operation": operation, "axes_count": len(figure.axes),
            "axes": axes, "point_count": point_count, "artists": artists,
            "energy_reference": context.get("energy_reference"),
            "source_coordinate_check": {"status": "verified", "matched_points": matched, "max_abs_error": max_error} if reference_series else {"status": "unknown", "reason": "Only scientific renderer coordinates and attributes were read back for this family."},
            "projection_weight_check": {"status": "not_assessed", "scope": "Rendered RGBA/sizes retained; orbital-weight normalization and physics require independent review."} if p.get("projection_selection") else None}
    with (output / "plot_data.json").open("x", encoding="utf-8") as handle:
        json.dump(data, handle, allow_nan=False, separators=(",", ":"))
    if reference_series:
        canonical = {"schema": "dftw.sumo.source-series/1", "operation": operation,
                     "energy_reference": context.get("energy_reference"),
                     "interpolate_factor": p.get("interpolate_factor", 4) if p.get("projection_selection") else None,
                     "series": [{**row, "points": row["points"].tolist()} for row in reference_series],
                     "render_series": [{**row, "points": row["points"].tolist()} for row in context["render_series"]] if context.get("render_series") is not None else None,
                     "coverage_policy": "bidirectional-panel-v3", "frequency_unit": p.get("units", "THz") if operation == "phonon_bandplot" else None}
        with (output / "source_data.json").open("x", encoding="utf-8") as handle:
            json.dump(canonical, handle, allow_nan=False, separators=(",", ":"))
    for image_format in p.get("image_formats") or p.get("_server_image_formats") or [p.get("image_format", "pdf")]:
        if image_format not in {"png", "pdf", "svg", "jpg"}:
            raise OperationFailure("CALCULATION_INVALID", "image_format_not_allowed")
        figure.savefig(output / f"sumo_{operation}.{image_format}", format=image_format, dpi=p.get("dpi", 400), bbox_inches="tight")
    plt.close(figure)


def _paths(inputs, name):
    value = inputs.get(name)
    if value is None:
        return None
    return value if isinstance(value, list) else [value]


def _call(operation, p, inputs, output):
    """Dispatch fixed public APIs and the documented safe equivalents."""
    if operation == "bandplot":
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

    if operation == "dosplot":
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

    if operation == "phonon_bandplot":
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

    if operation == "optplot":
        from sumo.cli.optplot import optplot
        plt = _plotting(p, axes=len(p.get("modes", ["absorption"])))

        filenames = _paths(inputs, "filenames") or []
        if not filenames:
            raise OperationFailure("CALCULATION_INVALID", "optical_files_required")
        gaps = p.get("band_gap_values") if p.get("band_gap_values") is not None else p.get("band_gaps")
        if gaps == ["auto"]:
            gaps = []
        elif gaps:
            from pymatgen.io.vasp.outputs import Vasprun
            codes = p.get("codes", ["vasp"])
            if len(codes) == 1:
                codes = codes * len(filenames)
            staged_gaps = dict(zip(inputs.get("band_gap_indices", []), inputs.get("band_gap_files", []), strict=True))
            resolved = []
            for index, gap in enumerate(gaps):
                if gap is None:
                    resolved.append(None)
                elif gap == "auto":
                    resolved.append(Vasprun(filenames[index], parse_potcar_file=False).get_band_structure().get_band_gap()["energy"] if codes[index] == "vasp" else None)
                elif index in staged_gaps:
                    resolved.append(Vasprun(staged_gaps[index], parse_potcar_file=False).get_band_structure().get_band_gap()["energy"])
                else:
                    resolved.append(float(gap))
            gaps = resolved
            if any(item is not None and (not math.isfinite(item) or abs(item) > 100) for item in gaps):
                raise OperationFailure("CALCULATION_INVALID", "band_gaps_invalid")
        kwargs = {
            "modes": p.get("modes", ["absorption"]),
            "filenames": filenames,
            "codes": p.get("codes", ["vasp"]),
            "prefix": "sumo",
            "directory": str(output),
            "gaussian": p.get("gaussian"),
            "band_gaps": gaps,
            "labels": p.get("labels"),
            "average": p.get("average", True),
            "height": p.get("height", 6),
            "width": p.get("width", 6),
            "xmin": p.get("xmin", 0),
            "xmax": p.get("xmax"),
            "ymin": [None if item in (None, "auto") else float(item) for item in p["ymin_series"]] if p.get("ymin_series") is not None else p.get("ymin", 0),
            "ymax": [None if item in (None, "auto") else float(item) for item in p["ymax_series"]] if p.get("ymax_series") is not None else p.get("ymax", 100000),
            "colours": _colours(p.get("colours")),
            "style": _style(p.get("style")),
            "no_base_style": p.get("no_base_style", False),
            "image_format": p.get("image_format", "pdf"),
            "dpi": p.get("dpi", 400),
            "fonts": _fonts(p.get("fonts")),
            "units": p.get("units", "eV"),
            "plt": plt,
        }
        if len(kwargs["codes"]) not in {1, len(filenames)}:
            raise OperationFailure("CALCULATION_INVALID", "optical_code_count_mismatch")
        optplot(**kwargs)
        _plot_data(plt, operation, p, output)
        return {"api": "sumo.cli.optplot.optplot", "units": {"x": p.get("units", "eV"), "y": "mode_specific_upstream_units"}, "energy_zero": None, "band_gaps_eV": gaps, "ymin": kwargs["ymin"], "ymax": kwargs["ymax"]}

    if operation == "bandstats":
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

    if operation == "kgen":
        from sumo.cli.kgen import kgen

        filename = (_paths(inputs, "filename") or [None])[0]
        if filename is None:
            raise OperationFailure("CALCULATION_INVALID", "structure_file_required")
        code = p.get("code", "vasp")
        if p.get("phonon", False) and code != "castep":
            raise OperationFailure("CALCULATION_INVALID", "phonon_kgen_code_unsupported")
        path = _kpt_list(p.get("kpt_list"))
        labels = _labels(p.get("labels"), path)
        ibzkpt = (_paths(inputs, "ibzkpt") or [None])[0]
        if ibzkpt is not None and code != "vasp":
            raise OperationFailure("CALCULATION_INVALID", "hybrid_ibzkpt_vasp_only")
        split = p.get("kpts_per_split")
        # A large explicit chunk size means one output file and avoids Sumo's
        # interactive input() branch when hybrid data is supplied.
        if ibzkpt is not None and split is None:
            split = 100_000
        if code == "questaal":
            _questaal_kgen(filename, p, output, path, labels)
        else:
            kgen(
                filename=filename,
                code=code,
                directory=str(output),
                make_folders=False,
                symprec=p.get("symprec", 0.01),
                kpts_per_split=split,
                ibzkpt=ibzkpt,
                spg=_spg(p.get("spg")),
                density=p.get("density", 60),
                phonon=p.get("phonon", False),
                mode=p.get("mode", "bradcrack"),
                cart_coords=p.get("cart_coords", False),
                kpt_list=path,
                labels=labels,
            )
        generated = _kgen_readback(code, filename, output)
        if not generated:
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "kgen_output_missing")
        data = {"schema": "dftw.sumo.kgen/1", "code": code, "generated_kpoints": generated, "coordinate_mode": "cartesian" if p.get("cart_coords") and code != "castep" else "reciprocal", "calculation_started": False}
        with (output / "analysis.json").open("x", encoding="utf-8") as handle:
            json.dump(data, handle, allow_nan=False, indent=2)
        return {"api": "sumo.cli.kgen.kgen", "units": {"coordinates": data["coordinate_mode"]}, "energy_zero": None, "safe_adapter": "QuestaalInit(preprocessor=False) + Sumo get_path_data/write_kpoint_files" if code == "questaal" else None}

    raise OperationFailure("CALCULATION_INVALID", "operation_unknown")


def _band_files_with_kpoints(filenames, kpoints):
    if len(kpoints) != len(filenames):
        raise OperationFailure("CALCULATION_INVALID", "kpoints_count_mismatch")
    # Sumo and pymatgen infer KPOINTS from the band XML parent. The service
    # stages each pair into one isolated per-file directory.
    return filenames


def kwargs_input_path(inputs, name):
    return (_paths(inputs, name) or [None])[0]


def _questaal_kgen(filename, p, output, path, labels):
    """Use Sumo's path/writer with preprocessing explicitly disabled.

    The public kgen default auto-executes rdfile on PATH for init files and
    misclassifies absolute site filenames. This fixed equivalent avoids both.
    """
    import numpy as np
    from sumo.io.questaal import QuestaalInit, QuestaalSite, write_kpoint_files
    from sumo.symmetry.kpoints import get_path_data

    main = Path(filename)
    if main.name.startswith("site."):
        site = QuestaalSite.from_file(filename)
        structure, alat = site.structure, site.alat
    elif main.name.startswith("init."):
        text = main.read_text(encoding="utf-8")
        if re.search(r"(?im)^\s*[%&]|\b(?:include|rdfile)\b|\$", text):
            raise OperationFailure("CALCULATION_INVALID", "questaal_preprocessing_unsupported")
        try:
            structure = QuestaalInit.from_file(filename, preprocessor=False).structure
        except (ValueError, KeyError, IndexError):
            raise OperationFailure("CALCULATION_INVALID", "questaal_preprocessing_or_structure_unsupported") from None
        alat = None
    else:
        raise OperationFailure("CALCULATION_INVALID", "questaal_structure_filename_invalid")
    if p.get("kpts_per_split") is not None:
        raise OperationFailure("CALCULATION_INVALID", "questaal_split_upstream_unsupported")
    kpath, kpoints, resolved_labels = get_path_data(
        structure, mode=p.get("mode", "bradcrack"), symprec=p.get("symprec", 0.01),
        kpt_list=path, labels=labels, spg=_spg(p.get("spg")), line_density=p.get("density", 60),
        cart_coords=p.get("cart_coords", False))
    if not path and not np.allclose(structure.lattice.matrix, kpath.prim.lattice.matrix):
        QuestaalInit.from_structure(kpath.prim).to_file(str(output / (main.name + "_prim")))
    if p.get("cart_coords", False):
        kpoints = [kpoint / (2 * np.pi) for kpoint in kpoints]
        if alat is not None:
            kpoints = [kpoint * alat * 0.5291772 for kpoint in kpoints]
    write_kpoint_files(filename, kpoints, resolved_labels, make_folders=False,
                      directory=str(output), cart_coords=p.get("cart_coords", False))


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


def _readback(operation: str, output: Path, parameters=None) -> dict:
    module = _artifact_validation_module()
    files = {}
    for path in output.rglob("*"):
        if path.is_symlink():
            raise OperationFailure("PLOT_VERIFICATION_FAILED", "output_symlink_denied")
        if path in _visible_outputs(output):
            files[path.relative_to(output).as_posix()] = path
    if len(files) > MAX_FILES or sum(path.stat().st_size for path in files.values()) > MAX_OUTPUT_BYTES:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "output_budget_exceeded")
    try:
        return module.validate_artifacts(operation, files, parameters, require_validation=False)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        reason = "artifact_readback_failed"
        if type(exc) is ValueError and exc.args and _DIAGNOSTICS.is_artifact_readback_reason(exc.args[0]):
            reason = exc.args[0]
        raise OperationFailure("PLOT_VERIFICATION_FAILED", reason) from None


def run(request: dict) -> dict:
    operation = request.get("operation")
    if operation not in {"bandplot", "dosplot", "phonon_bandplot", "optplot", "bandstats", "kgen"}:
        raise OperationFailure("CALCULATION_INVALID", "operation_unknown")
    p = request.get("parameters", {})
    inputs = request.get("inputs", {})
    output = Path(request["output_root"]).resolve()
    if not output.is_dir() or output != Path.cwd().resolve():
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "output_root_invalid")
    _finite_tree(p)
    _layout(p) if operation in {"bandplot", "dosplot", "phonon_bandplot", "optplot"} else None
    for value in p.values():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(float(value)):
            raise OperationFailure("CALCULATION_INVALID", "non_finite_value")
    metadata = _call(operation, p, inputs, output)
    files = _readback(operation, output, p)
    validation = {
        "schema": "dftw.sumo.validation/2",
        **files,
        "operation": operation,
        "numeric_readback": True,
        "scientific_status": "not_assessed",
        "verified": True,
    }
    with (output / "validation.json").open("x", encoding="utf-8") as handle:
        json.dump(validation, handle, allow_nan=False, indent=2)
    return {
        "ok": True,
        "operation": operation,
        "files": [item.relative_to(output).as_posix() for item in _visible_outputs(output)],
        "warnings": ["Numerical readback and file integrity do not establish scientific correctness."],
        "versions": _versions(),
        "metadata": metadata,
        "numeric_readback": files,
        "scientific_status": "not_assessed",
        "visual_reviewed": False if operation in {"bandplot", "dosplot", "phonon_bandplot", "optplot"} else None,
    }


def _visible_outputs(output: Path):
    return [
        item
        for item in output.rglob("*")
        if item.is_file()
        and not item.is_symlink()
        and item.name not in {".request.json", ".result.json"}
        and not any(part in {".inputs", ".mpl", ".tmp"} for part in item.relative_to(output).parts)
    ]


def _versions():
    versions = {}
    for name in ("sumo", "pymatgen", "phonopy", "numpy", "matplotlib"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = "missing"
    return versions


def probe() -> dict:
    result = {"sumo_version": None, "operations": {}, "phonopy_compatibility": {}}
    try:
        result["sumo_version"] = importlib.metadata.version("sumo")
    except importlib.metadata.PackageNotFoundError:
        return {"available": False, "reason_code": "sumo_distribution_missing", **result}
    module_names = {
        "bandplot": "sumo.cli.bandplot",
        "dosplot": "sumo.cli.dosplot",
        "phonon_bandplot": "sumo.cli.phonon_bandplot",
        "optplot": "sumo.cli.optplot",
        "bandstats": "sumo.cli.bandstats",
        "kgen": "sumo.cli.kgen",
    }
    for operation, module_name in module_names.items():
        try:
            module = __import__(module_name, fromlist=[operation])
            fn_name = "phonon_bandplot" if operation == "phonon_bandplot" else operation
            function = getattr(module, fn_name)
            result["operations"][operation] = {
                "available": callable(function),
                "python_parameters": list(inspect.signature(function).parameters),
            }
        except Exception:
            result["operations"][operation] = {"available": False, "reason_code": "api_import_failed"}
    try:
        from phonopy import Phonopy

        result["phonopy_compatibility"] = {
            "version": importlib.metadata.version("phonopy"),
            "set_mesh": hasattr(Phonopy, "set_mesh"),
            "set_total_DOS": hasattr(Phonopy, "set_total_DOS"),
            "run_mesh": hasattr(Phonopy, "run_mesh"),
            "run_total_dos": hasattr(Phonopy, "run_total_dos"),
            "get_total_DOS": hasattr(Phonopy, "get_total_DOS"),
            "compatibility_adapter": (
                "phonopy-4.10.0-public-run_total_dos"
                if importlib.metadata.version("phonopy") == "4.10.0" and hasattr(Phonopy, "run_total_dos")
                else None
            ),
            "note": "The fixed 4.10 adapter uses public Phonopy methods and does not patch installed modules.",
        }
    except Exception:
        result["phonopy_compatibility"] = {"available": False}
    result["available"] = any(item.get("available") for item in result["operations"].values())
    result["complete"] = all(item.get("available") for item in result["operations"].values())
    return result
