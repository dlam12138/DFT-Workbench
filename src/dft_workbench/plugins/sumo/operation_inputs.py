"""Parameter validation, guarded input resolution, and snapshot staging for Sumo operations."""

from __future__ import annotations

import gzip
import hashlib
import math
import zlib
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from ...core.security import sha256_file

_OPERATIONS = ("bandplot", "dosplot", "phonon_bandplot", "optplot", "bandstats", "kgen")
_MAX_INPUT_FILES = 32
_MAX_INPUT_FILE_BYTES = 100 * 1024 * 1024
_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024


def _raise(code, message, details=None):
    raise WorkbenchError(code, message, details=details)


def _as_paths(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def check_operation_parameters(operation, params):
    """Validate bounded scalar/array parameter trees and operation-specific limits."""
    def check_tree(value):
        if isinstance(value, bool) or value is None or isinstance(value, str):
            return
        if isinstance(value, (int, float)):
            if not math.isfinite(float(value)):
                _raise(ErrorCode.ARGUMENT_INVALID, "Numeric Sumo parameters must be finite.")
            return
        if isinstance(value, dict):
            for item in value.values():
                check_tree(item)
            return
        if isinstance(value, list):
            for item in value:
                check_tree(item)
            return
        _raise(ErrorCode.ARGUMENT_INVALID, "Sumo parameters must use the declared scalar and flat-array types.")

    check_tree(params)
    for low, high in (("ymin", "ymax"), ("xmin", "xmax")):
        if low in params and high in params and params[low] is not None and params[high] is not None:
            if not isinstance(params[low], list) and not isinstance(params[high], list) and params[low] >= params[high]:
                _raise(ErrorCode.ARGUMENT_INVALID, f"{low} must be less than {high}.")
    for name in ("symprec",):
        if name in params and params[name] <= 0:
            _raise(ErrorCode.ARGUMENT_INVALID, f"{name} must be positive.")
    for name in ("gaussian", "yscale", "circle_size"):
        if name in params and params[name] is not None and params[name] <= 0:
            _raise(ErrorCode.ARGUMENT_INVALID, f"{name} must be positive when provided.")
    if operation == "phonon_bandplot":
        if params.get("dim") is not None and len(params["dim"]) not in {3, 9}:
            _raise(ErrorCode.ARGUMENT_INVALID, "dim must contain three diagonal values or nine matrix values.")
        if params.get("primitive_auto") and params.get("primitive_axis") is not None:
            _raise(ErrorCode.ARGUMENT_INVALID, "primitive_auto and primitive_axis cannot be used together.")
        if params.get("dos_mode") == "compute" and not params.get("qmesh"):
            _raise(ErrorCode.ARGUMENT_INVALID, "Computed phonon DOS requires a qmesh.")
        if params.get("dos_mode") == "file" and not params.get("dos_file"):
            _raise(ErrorCode.ARGUMENT_INVALID, "dos_mode='file' requires dos_file.")
    if operation == "optplot":
        modes = params.get("modes", [])
        if len(modes) != len(set(modes)):
            _raise(ErrorCode.ARGUMENT_INVALID, "Optical modes must be unique.")
        files = params.get("filenames", [])
        codes = params.get("codes", ["vasp"])
        if len(codes) not in {1, len(files)}:
            _raise(ErrorCode.ARGUMENT_INVALID, "codes must have one item or match filenames.")
        labels = params.get("labels")
        if labels is not None and len(labels) != len(files):
            _raise(ErrorCode.ARGUMENT_INVALID, "labels must match the number of optical inputs.")
        for name in ("ymin", "ymax"):
            limits = params.get(name + "_series")
            if limits is not None and len(limits) != len(modes or ["absorption"]):
                _raise(ErrorCode.ARGUMENT_INVALID, f"{name}_series must have one value per optical mode.")
            if limits is not None:
                for item in limits:
                    if item is not None and item != "auto":
                        try:
                            number = float(item)
                        except (ValueError, TypeError):
                            _raise(ErrorCode.ARGUMENT_INVALID, f"{name}_series must contain finite numbers, null or auto.")
                        if not math.isfinite(number) or abs(number) > 1_000_000:
                            _raise(ErrorCode.ARGUMENT_INVALID, f"{name}_series is outside its finite bounds.")
        lows, highs = params.get("ymin_series"), params.get("ymax_series")
        if lows is not None and highs is not None:
            for low, high in zip(lows, highs, strict=True):
                if low not in (None, "auto") and high not in (None, "auto") and float(low) >= float(high):
                    _raise(ErrorCode.ARGUMENT_INVALID, "Each optical lower limit must be below its upper limit.")
        if params.get("band_gaps") is not None and params.get("band_gap_values") is not None:
            _raise(ErrorCode.ARGUMENT_INVALID, "Use band_gaps or band_gap_values, not both.")
        gaps = params.get("band_gap_values") if params.get("band_gap_values") is not None else params.get("band_gaps")
        if gaps not in (None, [], ["auto"]):
            if len(gaps) != len(files):
                _raise(ErrorCode.ARGUMENT_INVALID, "band_gaps must match the number of optical inputs.")
            for item in gaps:
                if item in (None, "auto"):
                    continue
                try:
                    value = float(item)
                except (TypeError, ValueError):
                    if not isinstance(item, str) or not item or len(item) > 512:
                        _raise(ErrorCode.ARGUMENT_INVALID, "band_gaps must contain eV values, null/auto or guarded XML paths.")
                else:
                    if not math.isfinite(value) or abs(value) > 100:
                        _raise(ErrorCode.ARGUMENT_INVALID, "band_gaps must contain bounded finite eV values.")


class _HashingReader:
    def __init__(self, stream, hasher) -> None:
        self._stream = stream
        self._hasher = hasher

    def read(self, size: int = -1) -> bytes:
        chunk = self._stream.read(size)
        if chunk:
            self._hasher.update(chunk)
        return chunk


def file_identity(path: Path):
    """Return an OS file-and-parent identity tuple to detect race mutations."""
    stat = path.stat()
    parent = path.parent.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, parent.st_dev, parent.st_ino)


def decompressed_size(path: Path) -> int:
    """Measure regular or gzipped input size within the decompression budget."""
    if path.suffix.casefold() != ".gz":
        return path.stat().st_size
    size = 0
    try:
        with gzip.open(path, "rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > _MAX_UNCOMPRESSED_BYTES:
                    _raise(ErrorCode.FILE_TOO_LARGE, "Compressed input expands beyond the Sumo input limit.")
    except (OSError, EOFError):
        _raise(ErrorCode.CALCULATION_INVALID, "Compressed Sumo input is unreadable.")
    return size


def source_metrics(path: Path, size: int) -> tuple[int, str]:
    """Return expanded byte count and compressed-or-raw SHA-256 digest."""
    if path.suffix.casefold() != ".gz":
        return size, sha256_file(path)
    expanded = 0
    digest = hashlib.sha256()
    try:
        with path.open("rb") as raw_stream:
            reader = _HashingReader(raw_stream, digest)
            with gzip.GzipFile(fileobj=reader, mode="rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    expanded += len(chunk)
                    if expanded > _MAX_UNCOMPRESSED_BYTES:
                        _raise(ErrorCode.FILE_TOO_LARGE, "Compressed input expands beyond the Sumo input limit.")
            while reader.read(65536):
                pass
    except (OSError, EOFError, zlib.error):
        _raise(ErrorCode.CALCULATION_INVALID, "Compressed Sumo input is unreadable.")
    return expanded, digest.hexdigest()


def classify_file_kind(path: Path) -> str:
    """Classify an allowed Sumo/code input filename while blocking forbidden VASP secrets."""
    name = path.name.casefold()
    if name.startswith(("potcar", "wavecar", "chg", "locpot")):
        _raise(ErrorCode.ARGUMENT_INVALID, "This file type is not available to Sumo plotting.")
    if name.endswith(".xml.gz"):
        return "xml_gz"
    suffix = path.suffix.casefold()
    if suffix == ".xml":
        return "xml"
    if suffix == ".bands":
        return "castep_bands"
    if name.startswith("bnds."):
        return "questaal_bands"
    if name.startswith("dos."):
        return "questaal_dos"
    if name.startswith("opt.") or name == "eps_bse.out":
        return "questaal_optics"
    if name in {"force_sets", "force_constants"}:
        return name
    if suffix in {".h5", ".hdf5"}:
        return "hdf5"
    if suffix in {".yaml", ".yml"}:
        return "yaml"
    if suffix == ".phonon":
        return "castep_phonon"
    if name in {"poscar", "contcar", "sposcar"} or suffix in {".vasp", ".poscar"}:
        return "structure"
    if name in {"kpoints", "kpoints.gz"}:
        return "kpoints"
    if name in {"kpoints_opt", "kpoints_opt.gz"}:
        return "kpoints_opt"
    if name == "ibzkpt":
        return "ibzkpt"
    if name == "born":
        return "born"
    if name.startswith(("site.", "syml.", "tdos.", "init.")):
        return "questaal_companion"
    if suffix == ".cell":
        return "castep_cell"
    if suffix == ".pdos_bin":
        return "castep_pdos"
    if suffix == ".json":
        return "json"
    if suffix == ".dat":
        return "data"
    return "other"


def validate_source_role(path: Path, *, operation: str, parameter: str, code: str, index: int = 0) -> str:
    """Verify file classification matches the declared operation parameter role and code."""
    kind = classify_file_kind(path)
    valid = False
    if parameter in {"filenames", "filename"}:
        if operation in {"bandplot", "bandstats"}:
            valid = (code == "vasp" and kind in {"xml", "xml_gz"}) or (
                operation == "bandplot" and code == "castep" and kind == "castep_bands"
            ) or (operation == "bandplot" and code == "questaal" and kind == "questaal_bands")
        elif operation == "dosplot":
            valid = (code == "vasp" and kind in {"xml", "xml_gz"}) or (
                code == "castep" and kind == "castep_bands"
            ) or (code == "questaal" and kind == "questaal_dos")
        elif operation == "optplot":
            valid = (code == "vasp" and kind in {"xml", "xml_gz"}) or (
                code == "questaal" and kind == "questaal_optics"
            )
        elif operation == "phonon_bandplot":
            valid = kind in {"force_sets", "force_constants", "hdf5", "yaml", "castep_phonon"}
        elif operation == "kgen":
            valid = (code == "vasp" and kind == "structure") or (code == "castep" and kind == "castep_cell") or (code == "questaal" and path.name.casefold().startswith(("site.", "init.")))
    elif parameter == "poscar":
        valid = kind == "structure"
    elif parameter == "kpoints_files":
        valid = kind == "kpoints"
    elif parameter == "kpoints_opt":
        valid = kind == "kpoints_opt"
    elif parameter == "ibzkpt":
        valid = kind == "ibzkpt"
    elif parameter == "born":
        valid = kind == "born"
    elif parameter == "dos_file":
        valid = (operation == "phonon_bandplot" and kind == "data") or (
            operation == "bandplot" and ((code == "vasp" and kind in {"xml", "xml_gz"}) or (code == "castep" and kind == "castep_bands") or (code == "questaal" and kind == "questaal_dos"))
        )
    elif parameter == "band_gap_files":
        valid = kind in {"xml", "xml_gz"}
    elif parameter == "from_json":
        valid = kind == "json"
    elif parameter == "companion_files":
        valid = kind in {"castep_cell", "castep_pdos", "questaal_companion", "kpoints", "structure"}
    if not valid:
        _raise(
            ErrorCode.ARGUMENT_INVALID,
            "Input file extension or role does not match this Sumo operation.",
            {"parameter": parameter, "index": index},
        )
    return kind


def questaal_extension(path: Path) -> str:
    """Extract the Questaal extension suffix, stripping an optional .gz wrapper."""
    name = path.name
    if name.casefold().endswith(".gz"):
        name = name[:-3]
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[1]


def _add_source(
    sources,
    workspace_id,
    relative,
    *,
    resolve_fn,
    operation,
    parameter,
    code,
    index=0,
    group,
    max_total_bytes,
):
    path = resolve_fn(workspace_id, relative)
    validate_source_role(path, operation=operation, parameter=parameter, code=code, index=index)
    size = path.stat().st_size
    if size <= 0 or size > _MAX_INPUT_FILE_BYTES:
        _raise(ErrorCode.FILE_TOO_LARGE, "Sumo inputs must be non-empty and within the per-file size limit.")
    expanded, digest = source_metrics(path, size)
    item = {
        "role": parameter,
        "index": index,
        "relative_path": relative,
        "path": path,
        "basename": path.name,
        "sha256": digest,
        "size_bytes": size,
        "uncompressed_size_bytes": expanded,
        "identity": file_identity(path),
        "group": group,
        "snapshot_name": path.name,
        "kind": classify_file_kind(path),
    }
    sources.append(item)
    if len(sources) > _MAX_INPUT_FILES:
        _raise(ErrorCode.FILE_TOO_LARGE, "A Sumo operation may use at most 32 input files.")
    if sum(source["size_bytes"] for source in sources) > max_total_bytes:
        _raise(ErrorCode.FILE_TOO_LARGE, "Sumo inputs exceed the total size limit.")
    if sum(source["uncompressed_size_bytes"] for source in sources) > max_total_bytes:
        _raise(ErrorCode.FILE_TOO_LARGE, "Expanded Sumo inputs exceed the total size limit.")
    return item


def _main_sources(operation, p, workspace_id, *, resolve_fn, max_total_bytes):
    code_value = p.get("codes", ["vasp"]) if operation == "optplot" else p.get("code", "vasp")
    if isinstance(code_value, str):
        code_value = [code_value]
    if operation == "optplot":
        codes = list(code_value)
        paths = _as_paths(p.get("filenames"))
        if len(codes) == 1:
            codes *= len(paths)
        if len(codes) != len(paths):
            _raise(ErrorCode.ARGUMENT_INVALID, "Optical code selection must match the supplied file list.")
    else:
        codes = [code_value[0] if code_value else "vasp"]
        paths = _as_paths(p.get("filenames" if operation in {"bandplot", "bandstats", "optplot"} else "filename"))
    mains = []
    for index, relative in enumerate(paths):
        group = f"input-{index + 1:03d}"
        code = codes[index] if index < len(codes) else codes[0]
        _add_source(
            mains,
            workspace_id,
            relative,
            resolve_fn=resolve_fn,
            operation=operation,
            parameter="filenames" if operation in {"bandplot", "bandstats", "optplot"} else "filename",
            code=code,
            index=index,
            group=group,
            max_total_bytes=max_total_bytes,
        )
    return mains, codes


def collect_operation_sources(
    operation,
    p,
    workspace_id,
    *,
    resolve_fn,
    relative_fn,
    candidate_fn,
    max_total_bytes,
):
    """Collect, classify, budget, and hash main, companion, and auxiliary Sumo inputs."""
    mains, codes = _main_sources(operation, p, workspace_id, resolve_fn=resolve_fn, max_total_bytes=max_total_bytes)
    if operation == "bandplot" and codes[0] == "questaal" and p.get("dos_file"):
        _raise(ErrorCode.ARGUMENT_INVALID, "Sumo 3.0.0 does not support a Questaal band-plus-DOS plot.")
    sources = []
    groups = {}
    completeness = []

    def add(relative, parameter, code, index, group, *, snapshot_name=None):
        item = _add_source(
            sources,
            workspace_id,
            relative,
            resolve_fn=resolve_fn,
            operation=operation,
            parameter=parameter,
            code=code,
            index=index,
            group=group,
            max_total_bytes=max_total_bytes,
        )
        if snapshot_name:
            item["snapshot_name"] = snapshot_name
        groups.setdefault(group, []).append(item)
        return item

    for index, source in enumerate(mains):
        code = codes[index] if operation == "optplot" else codes[0]
        main = dict(source)
        sources.append(main)
        groups.setdefault(source["group"], []).append(main)
        if operation == "phonon_bandplot" and main["kind"] in {"force_sets", "force_constants", "hdf5"}:
            main["snapshot_name"] = "force_constants.hdf5" if main["kind"] == "hdf5" else main["kind"].upper()
        if operation == "dosplot" and code == "questaal" and main["kind"] == "questaal_dos":
            if main["basename"].casefold().endswith(".gz"):
                main["snapshot_name"] = main["basename"][:-3]
        main["main"] = True
        folder = source["path"].parent
        kind = source["kind"]
        candidates = []
        check = {"group": source["group"], "main_input": source["relative_path"], "missing_optional": []}
        completeness.append(check)
        if operation in {"bandplot", "bandstats"} and code == "vasp":
            explicit = _as_paths(p.get("kpoints_files"))
            if explicit:
                if len(explicit) != len(mains):
                    _raise(ErrorCode.ARGUMENT_INVALID, "Each VASP band file needs one matching KPOINTS file.")
                candidate = resolve_fn(workspace_id, explicit[index])
                candidates.append((relative_fn(workspace_id, candidate), "kpoints_files", "KPOINTS"))
            else:
                candidate = candidate_fn(workspace_id, folder, "KPOINTS")
                if candidate is None:
                    candidate = candidate_fn(workspace_id, folder, "KPOINTS.gz")
                if candidate is not None:
                    candidates.append((relative_fn(workspace_id, candidate), "kpoints_files", "KPOINTS"))
                elif operation in {"bandplot", "bandstats"}:
                    _raise(ErrorCode.CALCULATION_INVALID, "A matching KPOINTS companion is required for this VASP band operation.")
            opt = candidate_fn(workspace_id, folder, "KPOINTS_OPT")
            if opt is None:
                opt = candidate_fn(workspace_id, folder, "KPOINTS_OPT.gz")
            if opt is not None:
                candidates.append((relative_fn(workspace_id, opt), "kpoints_opt", "KPOINTS_OPT"))
        if code == "castep" and kind == "castep_bands":
            stem = source["path"].name[: -len(".bands")]
            cell = candidate_fn(workspace_id, folder, f"{stem}.cell")
            pdos = candidate_fn(workspace_id, folder, f"{stem}.pdos_bin")
            if cell is not None:
                candidates.append((relative_fn(workspace_id, cell), "companion_files", cell.name))
            if pdos is not None:
                candidates.append((relative_fn(workspace_id, pdos), "companion_files", pdos.name))
            else:
                check["missing_optional"].append({"role": "CASTEP projected DOS", "expected": f"{stem}.pdos_bin"})
            if operation == "bandplot" and cell is None:
                _raise(ErrorCode.CALCULATION_INVALID, "CASTEP band plots require the matching .cell file.")
            if operation == "dosplot" and (p.get("elements") or p.get("lm_orbitals") or p.get("atoms")) and pdos is None:
                _raise(ErrorCode.CALCULATION_INVALID, "CASTEP PDOS selectors require the matching .pdos_bin file.")
        if code == "questaal" and operation in {"bandplot", "dosplot"}:
            extension = questaal_extension(source["path"])
            required = [f"site.{extension}"]
            required.append(f"syml.{extension}" if operation == "bandplot" else f"tdos.{extension}")
            found = []
            for name in required:
                candidate = candidate_fn(workspace_id, folder, name)
                if candidate is not None:
                    found.append((relative_fn(workspace_id, candidate), "companion_files", name))
            if not any(name.startswith("site.") for _, _, name in found):
                _raise(ErrorCode.CALCULATION_INVALID, "Questaal input requires the matching site.ext file.")
            for expected in required:
                if not any(name == expected for _, _, name in found):
                    check["missing_optional"].append({"role": expected, "expected": expected})
            candidates.extend(found)
        if operation == "phonon_bandplot":
            if kind == "castep_phonon":
                stem = source["path"].name[: -len(".phonon")]
                candidate = candidate_fn(workspace_id, folder, f"{stem}.cell")
                if candidate is None:
                    _raise(ErrorCode.CALCULATION_INVALID, "CASTEP phonon input requires its matching .cell file.")
                candidates.append((relative_fn(workspace_id, candidate), "companion_files", candidate.name))
            elif kind in {"force_sets", "force_constants", "hdf5", "yaml"}:
                poscar_paths = _as_paths(p.get("poscar"))
                if poscar_paths:
                    candidates.append((poscar_paths[0], "poscar", "POSCAR"))
                else:
                    candidate = candidate_fn(workspace_id, folder, "POSCAR")
                    if candidate is None:
                        _raise(ErrorCode.CALCULATION_INVALID, "Phonon input requires an explicit or adjacent guarded POSCAR.")
                    candidates.append((relative_fn(workspace_id, candidate), "poscar", "POSCAR"))
                supercell = candidate_fn(workspace_id, folder, "SPOSCAR")
                if supercell is not None:
                    candidates.append((relative_fn(workspace_id, supercell), "companion_files", "SPOSCAR"))
                elif kind in {"force_sets", "force_constants", "hdf5"} and not p.get("dim"):
                    _raise(ErrorCode.CALCULATION_INVALID, "Phonopy input needs dim or an adjacent guarded SPOSCAR.")
                elif kind in {"force_sets", "force_constants", "hdf5"}:
                    check["missing_optional"].append({"role": "SPOSCAR", "expected": "SPOSCAR"})
        for relative, parameter, target in candidates:
            item = add(relative, parameter, code, index, source["group"], snapshot_name=target)
            if parameter == "kpoints_files":
                item["mapped_parameter"] = "kpoints_files"

    # Non-main role paths are still resolved, classified and hashed one by one.
    roles = {
        "dos_file": p.get("dos_file"),
        "poscar": p.get("poscar"),
        "born": p.get("born"),
        "ibzkpt": p.get("ibzkpt"),
        "from_json": p.get("from_json"),
    }
    if operation == "optplot":
        gaps = p.get("band_gaps") or []
        gap_paths = []
        for index, gap in enumerate(gaps):
            if gap in (None, "auto"):
                continue
            try:
                float(gap)
            except (ValueError, TypeError):
                gap_paths.append((index, gap))
        for index, relative in gap_paths:
            item = add(relative, "band_gap_files", "vasp", index, f"gap-{index + 1:03d}")
            item["mapped_parameter"] = "band_gap_files"
    for parameter, raw in roles.items():
        values = _as_paths(raw)
        for index, relative in enumerate(values):
            if any(item["relative_path"] == relative and item["role"] == parameter for item in sources):
                continue
            if parameter == "poscar" and mains and operation == "phonon_bandplot" and any(
                item["role"] == "poscar" for item in sources
            ):
                _raise(ErrorCode.ARGUMENT_INVALID, "Use either an explicit or an adjacent phonon POSCAR, not both.")
            code = codes[min(index, len(codes) - 1)] if codes else "vasp"
            group = f"input-{min(index, max(0, len(mains) - 1)) + 1:03d}" if mains else f"extra-{index + 1:03d}"
            if parameter in {"dos_file", "from_json"}:
                # Separate calculations commonly share vasprun.xml (and
                # overlays share export names). Role-specific snapshots
                # must not collide with a band file or another overlay.
                group = f"{parameter}-{index + 1:03d}"
            if parameter == "kpoints_files":
                continue
            item = add(relative, parameter, code, index, group)
            if parameter == "poscar":
                item["snapshot_name"] = "POSCAR"
            if parameter == "dos_file" and code == "questaal" and item["kind"] == "questaal_dos":
                if item["basename"].casefold().endswith(".gz"):
                    item["snapshot_name"] = item["basename"][:-3]
            if parameter == "dos_file" and operation == "bandplot":
                item["main"] = True
            if parameter == "from_json":
                item["mapped_parameter"] = "from_json"
            if parameter == "dos_file" and operation == "bandplot":
                kind = item["kind"]
                folder = item["path"].parent
                if code == "castep" and kind == "castep_bands":
                    stem = item["path"].name[: -len(".bands")]
                    for name in (f"{stem}.cell", f"{stem}.pdos_bin"):
                        candidate = candidate_fn(workspace_id, folder, name)
                        if candidate is not None:
                            add(relative_fn(workspace_id, candidate), "companion_files", code, index, group)
                elif code == "questaal":
                    extension = questaal_extension(item["path"])
                    site = candidate_fn(workspace_id, folder, f"site.{extension}")
                    if site is None:
                        _raise(ErrorCode.CALCULATION_INVALID, "Questaal DOS panels require the matching site.ext file.")
                    for name in (f"site.{extension}", f"syml.{extension}", f"tdos.{extension}"):
                        candidate = candidate_fn(workspace_id, folder, name)
                        if candidate is not None:
                            add(relative_fn(workspace_id, candidate), "companion_files", code, index, group)

    # Explicit sidecars are attached only to a main file in the same source
    # directory. They cannot introduce a new search root or arbitrary file.
    companions = _as_paths(p.get("companion_files"))
    for index, relative in enumerate(companions):
        path = resolve_fn(workspace_id, relative)
        parents = [source for source in mains if source["path"].parent == path.parent]
        if not parents:
            _raise(ErrorCode.ARGUMENT_INVALID, "A companion file must be beside its operation input.")
        source = parents[0]
        code = codes[0] if codes else "vasp"
        if code == "questaal":
            extension = questaal_extension(source["path"])
            allowed = {f"site.{extension}", f"syml.{extension}", f"tdos.{extension}"}
            if path.name not in allowed:
                _raise(ErrorCode.ARGUMENT_INVALID, "A Questaal companion must match the input file extension.")
        add(relative, "companion_files", code, index, source["group"])

    # The six families use only these explicitly collected path-valued fields.
    mapped = {}
    for source in sources:
        role = source["role"]
        if role in {"filenames", "filename", "dos_file", "poscar", "born", "ibzkpt", "from_json", "band_gap_files"}:
            mapped.setdefault(role, []).append(source)
        elif source.get("mapped_parameter") == "kpoints_files":
            mapped.setdefault("kpoints_files", []).append(source)
    for key in mapped:
        mapped[key].sort(key=lambda item: (item["group"], item["index"]))
    return sources, groups, mapped, completeness


def stage_operation_snapshots(sources, inputs_root: Path, *, max_total_bytes: int) -> None:
    """Copy or stream-decompress verified source files into the isolated run snapshot."""
    staged_source_hashes = {}
    expanded_copied = 0
    for item in sources:
        parent = inputs_root / item["group"]
        parent.mkdir(exist_ok=True)
        name = item["snapshot_name"]
        target = parent / name
        if file_identity(item["path"]) != item["identity"]:
            _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed before snapshotting.")
        if target in staged_source_hashes:
            existing_hash, target_sha = staged_source_hashes[target]
            if existing_hash != item["sha256"]:
                _raise(ErrorCode.CALCULATION_INVALID, "Two input files collide in the isolated snapshot.")
            item["snapshot_sha256"] = target_sha
            item["snapshot_path"] = str(target)
            continue
        decompress = item["basename"].casefold().endswith(".gz") and (
            name.casefold() in {"kpoints", "kpoints_opt"}
            or (item["kind"] == "questaal_dos" and not name.casefold().endswith(".gz"))
        )
        if decompress:
            src_hash = hashlib.sha256()
            dst_hash = hashlib.sha256()
            try:
                with item["path"].open("rb") as raw_src, target.open("xb") as dst:
                    reader = _HashingReader(raw_src, src_hash)
                    with gzip.GzipFile(fileobj=reader, mode="rb") as src:
                        copied = 0
                        while chunk := src.read(1024 * 1024):
                            copied += len(chunk)
                            expanded_copied += len(chunk)
                            if copied > _MAX_UNCOMPRESSED_BYTES or expanded_copied > max_total_bytes:
                                _raise(ErrorCode.FILE_TOO_LARGE, "Expanded Sumo snapshots exceed the input budget.")
                            dst_hash.update(chunk)
                            dst.write(chunk)
                    while reader.read(65536):
                        pass
            except (OSError, EOFError, zlib.error):
                _raise(ErrorCode.CALCULATION_INVALID, "Compressed Sumo input is unreadable.")
            if src_hash.hexdigest() != item["sha256"]:
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed before snapshotting.")
            if copied != item["uncompressed_size_bytes"]:
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Expanded Sumo input changed during copying.")
            item["snapshot_sha256"] = dst_hash.hexdigest()
        else:
            copy_hash = hashlib.sha256()
            with item["path"].open("rb") as src, target.open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    copy_hash.update(chunk)
                    dst.write(chunk)
            digest = copy_hash.hexdigest()
            if digest != item["sha256"]:
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed before snapshotting.")
            expanded_copied += item["uncompressed_size_bytes"]
            if expanded_copied > max_total_bytes:
                _raise(ErrorCode.FILE_TOO_LARGE, "Expanded Sumo snapshots exceed the input budget.")
            item["snapshot_sha256"] = digest
        if file_identity(item["path"]) != item["identity"]:
            _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed while snapshotting.")
        item["snapshot_path"] = str(target)
        staged_source_hashes[target] = (item["sha256"], item["snapshot_sha256"])


def verify_sources_unchanged(sources, workspace_id, *, resolve_fn) -> list[dict]:
    """Re-verify original input files after worker execution and build manifest records."""
    current_sources = []
    for item in sources:
        current = resolve_fn(workspace_id, item["relative_path"])
        if (
            current != item["path"]
            or file_identity(current) != item["identity"]
            or sha256_file(current) != item["sha256"]
        ):
            _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed while Sumo was running.")
        current_sources.append(
            {
                "relative_path": item["relative_path"],
                "role": item["role"],
                "group": item["group"],
                "size_bytes": item["size_bytes"],
                "uncompressed_size_bytes": item["uncompressed_size_bytes"],
                "sha256": item["sha256"],
                "snapshot_sha256": item.get("snapshot_sha256"),
            }
        )
    return current_sources
