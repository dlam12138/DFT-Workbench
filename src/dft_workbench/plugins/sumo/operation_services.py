"""Guarded input lifecycle for the six public Sumo operations."""

from __future__ import annotations

import gzip
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope
from ...core.security import is_within, resolve_within, sha256_file
from .artifact_validation import validate_artifacts
from .diagnostics import safe_worker_failure, sanitize_probe_payload

_OPERATIONS = ("bandplot", "dosplot", "phonon_bandplot", "optplot", "bandstats", "kgen")
_MAX_INPUT_FILES = 32
_MAX_INPUT_FILE_BYTES = 100 * 1024 * 1024
_MAX_INPUT_TOTAL_BYTES = 500 * 1024 * 1024
_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
_MAX_RESULT_BYTES = 2 * 1024 * 1024
_MAX_OUTPUTS = 100
_MAX_OUTPUT_BYTES = 500 * 1024 * 1024
_SERVER_MANAGED = {"prefix", "directory", "plt"}
_ALIASES = {
    "phonon_bandplot": {"dos": "dos_mode + dos_file", "to_json": "export_json", "to_web": "export_web_json"},
    "kgen": {"make_folders": "fixed false; calculation-file copying is disabled"},
}
_STRUCTURED = {
    "bandplot": {"projection_selection", "elements", "lm_orbitals", "atoms", "colours", "spin", "style", "fonts"},
    "dosplot": {"elements", "lm_orbitals", "atoms", "colours", "spin", "style", "fonts"},
    "phonon_bandplot": {"dim", "primitive_axis", "kpt_list", "labels", "qmesh", "from_json", "style", "fonts"},
    "optplot": {"band_gaps", "codes", "modes", "labels", "colours", "style", "fonts", "ymin", "ymax"},
    "bandstats": set(),
    "kgen": {"kpt_list", "labels", "ibzkpt"},
}


def _raise(code, message, details=None):
    raise WorkbenchError(code, message, details=details)


def _as_paths(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _check_parameters(operation, params):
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


def _identity(path: Path):
    stat = path.stat()
    parent = path.parent.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, parent.st_dev, parent.st_ino)


def _decompressed_size(path: Path) -> int:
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


def _file_kind(path: Path):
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


def _validate_source(path: Path, *, operation: str, parameter: str, code: str, index: int = 0):
    kind = _file_kind(path)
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


def _questaal_extension(path: Path) -> str:
    name = path.name
    if name.casefold().endswith(".gz"):
        name = name[:-3]
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[1]


class SumoOperationService:
    def __init__(self, context):
        self.ctx = context

    def _backend(self):
        options = self.ctx.config.plugin_options("sumo")
        python = options.get("python_executable", sys.executable)
        timeout = options.get("timeout_seconds", 100)
        if not isinstance(python, str) or not Path(python).is_absolute() or not Path(python).is_file():
            _raise(ErrorCode.PLOT_BACKEND_UNAVAILABLE, "Configure an existing Sumo Python executable locally.")
        if type(timeout) is not int or not 1 <= timeout < self.ctx.config.mcp.request_timeout_seconds:
            _raise(ErrorCode.CONFIG_INVALID, "Sumo timeout must be positive and below the MCP request timeout.")
        return python, timeout

    def _resolve(self, workspace_id, relative, *, optional=False):
        path = self.ctx.workspaces.resolve(
            workspace_id,
            relative,
            must_exist=not optional,
            must_be_file=not optional,
        )
        if optional and not path.exists():
            return None
        if not path.is_file():
            _raise(ErrorCode.PATH_NOT_FILE, "A Sumo input path must identify a regular file.")
        return path

    def _relative(self, workspace_id, path):
        root = self.ctx.workspaces.get(workspace_id).root
        return path.relative_to(root).as_posix()

    def _candidate(self, workspace_id, parent, name):
        root = self.ctx.workspaces.get(workspace_id).root
        candidate = parent / name
        try:
            relative = candidate.relative_to(root).as_posix()
        except ValueError:
            return None
        return self._resolve(workspace_id, relative, optional=True)

    def _add_source(self, sources, workspace_id, relative, *, operation, parameter, code, index=0, group):
        path = self._resolve(workspace_id, relative)
        _validate_source(path, operation=operation, parameter=parameter, code=code, index=index)
        size = path.stat().st_size
        if size <= 0 or size > _MAX_INPUT_FILE_BYTES:
            _raise(ErrorCode.FILE_TOO_LARGE, "Sumo inputs must be non-empty and within the per-file size limit.")
        expanded = _decompressed_size(path)
        digest = sha256_file(path)
        item = {
            "role": parameter,
            "index": index,
            "relative_path": relative,
            "path": path,
            "basename": path.name,
            "sha256": digest,
            "size_bytes": size,
            "uncompressed_size_bytes": expanded,
            "identity": _identity(path),
            "group": group,
            "snapshot_name": path.name,
            "kind": _file_kind(path),
        }
        sources.append(item)
        if len(sources) > _MAX_INPUT_FILES:
            _raise(ErrorCode.FILE_TOO_LARGE, "A Sumo operation may use at most 32 input files.")
        if sum(source["size_bytes"] for source in sources) > _MAX_INPUT_TOTAL_BYTES:
            _raise(ErrorCode.FILE_TOO_LARGE, "Sumo inputs exceed the total size limit.")
        if sum(source["uncompressed_size_bytes"] for source in sources) > _MAX_INPUT_TOTAL_BYTES:
            _raise(ErrorCode.FILE_TOO_LARGE, "Expanded Sumo inputs exceed the total size limit.")
        return item

    def _main_sources(self, operation, p, workspace_id):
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
            self._add_source(
                mains, workspace_id, relative, operation=operation, parameter="filenames" if operation in {"bandplot", "bandstats", "optplot"} else "filename", code=code, index=index, group=group
            )
        return mains, codes

    def _make_sources(self, operation, p, workspace_id):
        mains, codes = self._main_sources(operation, p, workspace_id)
        if operation == "bandplot" and codes[0] == "questaal" and p.get("dos_file"):
            _raise(ErrorCode.ARGUMENT_INVALID, "Sumo 3.0.0 does not support a Questaal band-plus-DOS plot.")
        sources = []
        groups = {}
        completeness = []

        def add(relative, parameter, code, index, group, *, snapshot_name=None):
            item = self._add_source(
                sources, workspace_id, relative, operation=operation, parameter=parameter, code=code, index=index, group=group
            )
            if snapshot_name:
                item["snapshot_name"] = snapshot_name
            groups.setdefault(group, []).append(item)
            return item

        for index, source in enumerate(mains):
            code = codes[index] if operation == "optplot" else codes[0]
            main = add(
                source["relative_path"], source["role"], code, index, source["group"]
            )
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
                    candidate = self._resolve(workspace_id, explicit[index])
                    candidates.append((self._relative(workspace_id, candidate), "kpoints_files", "KPOINTS"))
                else:
                    candidate = self._candidate(workspace_id, folder, "KPOINTS")
                    if candidate is None:
                        candidate = self._candidate(workspace_id, folder, "KPOINTS.gz")
                    if candidate is not None:
                        candidates.append((self._relative(workspace_id, candidate), "kpoints_files", "KPOINTS"))
                    elif operation in {"bandplot", "bandstats"}:
                        _raise(ErrorCode.CALCULATION_INVALID, "A line-mode KPOINTS companion is required for this VASP band operation.")
            if code == "castep" and kind == "castep_bands":
                stem = source["path"].name[: -len(".bands")]
                cell = self._candidate(workspace_id, folder, f"{stem}.cell")
                pdos = self._candidate(workspace_id, folder, f"{stem}.pdos_bin")
                if cell is not None:
                    candidates.append((self._relative(workspace_id, cell), "companion_files", cell.name))
                if pdos is not None:
                    candidates.append((self._relative(workspace_id, pdos), "companion_files", pdos.name))
                else:
                    check["missing_optional"].append({"role": "CASTEP projected DOS", "expected": f"{stem}.pdos_bin"})
                if operation == "bandplot" and cell is None:
                    _raise(ErrorCode.CALCULATION_INVALID, "CASTEP band plots require the matching .cell file.")
                if operation == "dosplot" and (p.get("elements") or p.get("lm_orbitals") or p.get("atoms")) and pdos is None:
                    _raise(ErrorCode.CALCULATION_INVALID, "CASTEP PDOS selectors require the matching .pdos_bin file.")
            if code == "questaal" and operation in {"bandplot", "dosplot"}:
                extension = _questaal_extension(source["path"])
                required = [f"site.{extension}"]
                required.append(f"syml.{extension}" if operation == "bandplot" else f"tdos.{extension}")
                found = []
                for name in required:
                    candidate = self._candidate(workspace_id, folder, name)
                    if candidate is not None:
                        found.append((self._relative(workspace_id, candidate), "companion_files", name))
                if not any(name.startswith("site.") for _, _, name in found):
                    _raise(ErrorCode.CALCULATION_INVALID, "Questaal input requires the matching site.ext file.")
                for expected in required:
                    if not any(name == expected for _, _, name in found):
                        check["missing_optional"].append({"role": expected, "expected": expected})
                candidates.extend(found)
            if operation == "phonon_bandplot":
                if kind == "castep_phonon":
                    stem = source["path"].name[: -len(".phonon")]
                    candidate = self._candidate(workspace_id, folder, f"{stem}.cell")
                    if candidate is None:
                        _raise(ErrorCode.CALCULATION_INVALID, "CASTEP phonon input requires its matching .cell file.")
                    candidates.append((self._relative(workspace_id, candidate), "companion_files", candidate.name))
                elif kind in {"force_sets", "force_constants", "hdf5", "yaml"}:
                    poscar_paths = _as_paths(p.get("poscar"))
                    if poscar_paths:
                        candidates.append((poscar_paths[0], "poscar", "POSCAR"))
                    else:
                        candidate = self._candidate(workspace_id, folder, "POSCAR")
                        if candidate is None:
                            _raise(ErrorCode.CALCULATION_INVALID, "Phonon input requires an explicit or adjacent guarded POSCAR.")
                        candidates.append((self._relative(workspace_id, candidate), "poscar", "POSCAR"))
                    supercell = self._candidate(workspace_id, folder, "SPOSCAR")
                    if supercell is not None:
                        candidates.append((self._relative(workspace_id, supercell), "companion_files", "SPOSCAR"))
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
                target = None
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
                            candidate = self._candidate(workspace_id, folder, name)
                            if candidate is not None:
                                add(self._relative(workspace_id, candidate), "companion_files", code, index, group)
                    elif code == "questaal":
                        extension = _questaal_extension(item["path"])
                        site = self._candidate(workspace_id, folder, f"site.{extension}")
                        if site is None:
                            _raise(ErrorCode.CALCULATION_INVALID, "Questaal DOS panels require the matching site.ext file.")
                        for name in (f"site.{extension}", f"syml.{extension}", f"tdos.{extension}"):
                            candidate = self._candidate(workspace_id, folder, name)
                            if candidate is not None:
                                add(self._relative(workspace_id, candidate), "companion_files", code, index, group)

        # Explicit sidecars are attached only to a main file in the same source
        # directory. They cannot introduce a new search root or arbitrary file.
        companions = _as_paths(p.get("companion_files"))
        for index, relative in enumerate(companions):
            path = self._resolve(workspace_id, relative)
            parents = [source for source in mains if source["path"].parent == path.parent]
            if not parents:
                _raise(ErrorCode.ARGUMENT_INVALID, "A companion file must be beside its operation input.")
            source = parents[0]
            code = codes[0] if codes else "vasp"
            if code == "questaal":
                extension = _questaal_extension(source["path"])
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

    def _probe(self, python, timeout):
        worker = Path(__file__).with_name("worker.py")
        with tempfile.TemporaryDirectory(prefix="dftw-sumo-probe-") as temp:
            local = Path(temp)
            mpl = local / "mpl"
            mpl.mkdir()
            env = os.environ.copy()
            env.update({"MPLCONFIGDIR": str(mpl), "TMP": str(local), "TEMP": str(local), "TMPDIR": str(local)})
            env["MPLBACKEND"] = "Agg"
            try:
                completed = subprocess.run(
                    [python, "-I", str(worker), "--probe"],
                    cwd=local,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=min(timeout, 20),
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                return {"available": False, "reason_code": "backend_probe_failed", "operations": {}}
            if completed.returncode or len(completed.stdout) > _MAX_RESULT_BYTES:
                return {"available": False, "reason_code": "backend_probe_failed", "operations": {}}
            try:
                result = json.loads(completed.stdout.decode("utf-8"))
            except (UnicodeError, ValueError, RecursionError):
                return {"available": False, "reason_code": "backend_probe_invalid", "operations": {}}
            return sanitize_probe_payload(result)

    def capabilities(self, params):
        requested = params.get("operation")
        commands = [f"sumo.{item}" for item in _OPERATIONS]
        probe = {"available": False, "reason_code": "backend_not_configured", "operations": {}}
        try:
            python, timeout = self._backend()
            probe = sanitize_probe_payload(self._probe(python, timeout))
        except WorkbenchError:
            pass
        rows = []
        supported_codes = {
            "bandplot": ["vasp", "castep", "questaal"],
            "dosplot": ["vasp", "castep", "questaal"],
            "phonon_bandplot": ["vasp-phonopy", "castep"],
            "optplot": ["vasp", "questaal"],
            "bandstats": ["vasp"],
            "kgen": ["vasp", "castep", "questaal"],
        }
        requirements = {
            "bandplot": ["band XML/.bands/bnds.ext", "VASP line-mode KPOINTS or code-specific companions", "optional DOS input"],
            "dosplot": ["VASP XML, CASTEP .bands, or Questaal dos.ext", "optional code-specific projection files"],
            "phonon_bandplot": ["phonopy FORCE_SETS/FORCE_CONSTANTS/HDF5 or safe band.yaml; CASTEP .phonon", "POSCAR and optional BORN for force-derived VASP data"],
            "optplot": ["VASP vasprun.xml with dielectric data or Questaal opt.ext"],
            "bandstats": ["VASP line-mode XML and matching KPOINTS"],
            "kgen": ["VASP structure, CASTEP .cell, or Questaal site/init structure"],
        }
        feature_status = {
            "bandplot": {
                "spin": "upstream selector available; calculation-dependent behavior is unverified",
                "soc_and_hybrid": "input-dependent parsing; no local scientific acceptance",
                "stacked_spin_projection": "upstream source contains a spin-handling TODO",
                "questaal_band_plus_dos": "upstream unsupported; request is rejected with a stable error",
            },
            "dosplot": {
                "spin": "upstream selector available; calculation-dependent behavior is unverified",
                "soc_and_hybrid": "input-dependent parsing; no local scientific acceptance",
                "questaal_fermi_shift": "upstream does not implement Fermi shifting for Questaal",
            },
            "phonon_bandplot": {
                "phonopy_4_10": "fixed public-method adapter for computed DOS; tetrahedron defaults may differ from older phonopy",
                "yaml_and_json": "safe parser and fixed Pymatgen class construction; not a scientific acceptance",
                "born_nac": "input and structure compatibility require independent review",
            },
            "optplot": {
                "modes": "six upstream response modes; tensor and unit conventions remain input-dependent",
                "questaal": "upstream optical reader available; not locally scientifically accepted",
            },
            "bandstats": {
                "metallic_inputs": "upstream bandstats exits for metallic band structures",
                "temperature": "upstream branch is not implemented and is not exposed",
                "spin_soc_hybrid": "input-dependent effective-mass semantics; no local scientific acceptance",
            },
            "kgen": {
                "hybrid_ibzkpt": "guarded VASP IBZKPT input is supported; generated path still needs calculation review",
                "make_folders": "server-fixed false to prevent copying calculation files",
                "phonon_path": "upstream supports CASTEP only",
            },
        }
        for operation, command in zip(_OPERATIONS, commands, strict=True):
            if requested and operation != requested:
                continue
            tool = self.ctx.runtime.registry.get_tool_for_command(command)
            operation_probe = probe.get("operations", {}).get(operation, {})
            backend = operation_probe.get("available", False)
            upstream_parameters = operation_probe.get("python_parameters", [])
            coverage = {}
            for name in upstream_parameters:
                if operation == "bandstats" and name == "temperature":
                    coverage[name] = {"status": "upstream_unimplemented", "reason": "Sumo 3.0.0 does not implement this branch."}
                elif operation == "kgen" and name == "make_folders":
                    coverage[name] = {"status": "server_restricted", "mapping": "fixed false to prevent calculation-file copying."}
                elif name in _SERVER_MANAGED:
                    coverage[name] = {"status": "server_managed"}
                elif name in _ALIASES.get(operation, {}):
                    coverage[name] = {"status": "adapter_alias", "mapping": _ALIASES[operation][name]}
                elif name in _STRUCTURED.get(operation, set()):
                    coverage[name] = {"status": "structured_safe_mapping"}
                elif name in tool.declaration["parameters"]:
                    coverage[name] = {"status": "direct"}
                else:
                    coverage[name] = {"status": "unmapped"}
            rows.append(
                {
                    "operation": operation,
                    "tool_name": command,
                    "upstream_available": bool(operation_probe.get("available")),
                    "adapter_available": True,
                    "backend_available": bool(backend),
                    "upstream_python_parameters": upstream_parameters,
                    "parameter_coverage": coverage,
                    "schema_parameters": list(tool.declaration["parameters"]),
                    "required_parameters": list(tool.declaration.get("required", [])),
                    "supported_codes": supported_codes[operation],
                    "input_requirements": requirements[operation],
                    "feature_status": feature_status[operation],
                    "local_evidence": {"status": "unvalidated", "scope": "Capability discovery only; consult the versioned developer/tester evidence for executed combinations."},
                    "scientific_status": "not_assessed_by_capability_discovery",
                    "unsupported_upstream_parameters": (
                        {"temperature": "Sumo 3.0.0 documents this branch as not implemented; it is not exposed."}
                        if operation == "bandstats"
                        else {}
                    ),
                    "unverified_features": (
                        ["stacked spin projections contain an upstream TODO; inspect channel behavior on the selected input"]
                        if operation == "bandplot"
                        else []
                    ),
                }
            )
        selected_statuses = [probe.get("operations", {}).get(row["operation"], {}).get("available", False) for row in rows]
        all_available = bool(rows) and all(selected_statuses)
        any_available = any(selected_statuses)
        return ResultEnvelope(
            command="sumo.capabilities",
            status="ok" if all_available else "partial",
            data={
                "sumo_version": probe.get("sumo_version"),
                "backend_available": bool(any_available),
                "phonopy_compatibility": probe.get("phonopy_compatibility", {}),
                "operations": rows,
            },
            warnings=[] if all_available else ["One or more isolated Sumo operation APIs or dependencies are unavailable."],
        )

    def run(self, operation, params):
        if operation not in _OPERATIONS:
            _raise(ErrorCode.ARGUMENT_INVALID, "Unknown Sumo operation.")
        p = dict(params)
        workspace_id = p["workspace_id"]
        _check_parameters(operation, p)
        formats = p.get("image_formats")
        if formats is not None and len(formats) != len(set(formats)):
            _raise(ErrorCode.ARGUMENT_INVALID, "image_formats must be unique.")
        if operation == "bandstats" and p.get("temperature") is not None:
            _raise(ErrorCode.ARGUMENT_INVALID, "Sumo 3.0.0 does not implement the bandstats temperature option.")
        sources, groups, mapped, completeness = self._make_sources(operation, p, workspace_id)
        if not sources:
            _raise(ErrorCode.ARGUMENT_INVALID, "At least one explicit Sumo input file is required.")
        python, timeout = self._backend()
        if any(is_within(self.ctx.output_root, item["path"]) for item in sources) or any(
            is_within(item["path"].parent, self.ctx.output_root) for item in sources
        ):
            _raise(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Sumo output must be separate from every input calculation.")
        run_id = p.get("run_id") or datetime.now(UTC).strftime("%Y%m%dT%H%M%S-") + uuid.uuid4().hex[:8]
        base = f"sumo/{run_id}"
        self.ctx.output_root.mkdir(parents=True, exist_ok=True)
        run = resolve_within(self.ctx.output_root, base, must_exist=False)
        try:
            run.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            _raise(ErrorCode.OUTPUT_EXISTS, "This Sumo run already exists; choose a new run_id.")
        inputs_root = run / ".inputs"
        inputs_root.mkdir()
        staged = {}
        staged_source_hashes = {}
        expanded_copied = 0
        try:
            for item in sources:
                parent = inputs_root / item["group"]
                parent.mkdir(exist_ok=True)
                name = item["snapshot_name"]
                target = parent / name
                if _identity(item["path"]) != item["identity"] or sha256_file(item["path"]) != item["sha256"]:
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed before snapshotting.")
                if target in staged_source_hashes:
                    if staged_source_hashes[target] != item["sha256"]:
                        _raise(ErrorCode.CALCULATION_INVALID, "Two input files collide in the isolated snapshot.")
                    item["snapshot_sha256"] = sha256_file(target)
                    item["snapshot_path"] = str(target)
                    continue
                decompress = item["basename"].casefold().endswith(".gz") and (
                    name.casefold() == "kpoints"
                    or (item["kind"] == "questaal_dos" and not name.casefold().endswith(".gz"))
                )
                if decompress:
                    with gzip.open(item["path"], "rb") as src, target.open("xb") as dst:
                        copied = 0
                        while chunk := src.read(1024 * 1024):
                            copied += len(chunk)
                            expanded_copied += len(chunk)
                            if copied > _MAX_UNCOMPRESSED_BYTES or expanded_copied > _MAX_INPUT_TOTAL_BYTES:
                                _raise(ErrorCode.FILE_TOO_LARGE, "Expanded Sumo snapshots exceed the input budget.")
                            dst.write(chunk)
                        if copied != item["uncompressed_size_bytes"]:
                            _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Expanded Sumo input changed during copying.")
                else:
                    shutil.copyfile(item["path"], target)
                    # Count expanded bytes even for XMLs the backend opens as gzip.
                    expanded_copied += _decompressed_size(target)
                    if expanded_copied > _MAX_INPUT_TOTAL_BYTES:
                        _raise(ErrorCode.FILE_TOO_LARGE, "Expanded Sumo snapshots exceed the input budget.")
                item["snapshot_sha256"] = sha256_file(target)
                if not decompress and item["snapshot_sha256"] != item["sha256"]:
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input snapshot failed its SHA-256 comparison.")
                if _identity(item["path"]) != item["identity"] or sha256_file(item["path"]) != item["sha256"]:
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "An input file or its parent changed while snapshotting.")
                item["snapshot_path"] = str(target)
                staged[(item["group"], item["role"], item["relative_path"])] = target
                staged_source_hashes[target] = item["sha256"]
            path_inputs = {}
            for key, items in mapped.items():
                path_inputs[key] = [item["snapshot_path"] for item in items]
            if operation == "optplot":
                path_inputs["band_gap_indices"] = [item["index"] for item in mapped.get("band_gap_files", [])]
            # Ordered groups are preserved for parallel filename/code arrays.
            request = {
                "kind": "sumo.operation",
                "operation": operation,
                "parameters": p,
                "inputs": path_inputs,
                "output_root": str(run),
            }
            request_path = run / ".request.json"
            request_path.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            env = os.environ.copy()
            for name, folder in (("MPLCONFIGDIR", ".mpl"), ("TMP", ".tmp"), ("TEMP", ".tmp"), ("TMPDIR", ".tmp")):
                local = run / folder
                local.mkdir(exist_ok=True)
                env[name] = str(local)
            env["MPLBACKEND"] = "Agg"
            env["HDF5_PLUGIN_PATH"] = ""
            worker = Path(__file__).with_name("worker.py")
            try:
                completed = subprocess.run(
                    [python, "-I", str(worker), str(request_path)],
                    cwd=run,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                _raise(ErrorCode.PLOT_TIMEOUT, "Sumo exceeded its configured time limit; no success was recorded.")
            except OSError:
                _raise(ErrorCode.PLOT_BACKEND_UNAVAILABLE, "Could not start the configured Sumo Python worker.")
            result_path = run / ".result.json"
            if not result_path.is_file() or result_path.stat().st_size > _MAX_RESULT_BYTES:
                _raise(ErrorCode.PLOT_BACKEND_FAILED, "Sumo worker exited without a bounded result.")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if not result.get("ok") or completed.returncode:
                code, reason_code = safe_worker_failure(result.get("error"), result.get("reason_code"))
                details = {"reason_code": reason_code} if reason_code is not None else None
                _raise(code, "Sumo could not complete this operation. Input data, API compatibility and dependencies may need review.", details)
            current_sources = []
            for item in sources:
                current = self._resolve(workspace_id, item["relative_path"])
                if (
                    current != item["path"]
                    or _identity(current) != item["identity"]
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
            del path_inputs
            shutil.rmtree(inputs_root)
            for name in (".mpl", ".tmp"):
                shutil.rmtree(run / name, ignore_errors=True)
            (run / ".request.json").unlink(missing_ok=True)
            (run / ".result.json").unlink(missing_ok=True)
            output_files = []
            for name in result["files"]:
                path = resolve_within(
                    self.ctx.output_root,
                    f"{base}/{name}",
                    must_be_file=True,
                    max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
                )
                if not is_within(run, path) or path.is_symlink():
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo output escaped its isolated run.")
                output_files.append(
                    {"relative_path": f"{base}/{name}", "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}
                )
                if len(output_files) > _MAX_OUTPUTS or sum(item["size_bytes"] for item in output_files) > _MAX_OUTPUT_BYTES:
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo output exceeds its declared size limit.")
            if not any(item["relative_path"] == f"{base}/validation.json" for item in output_files):
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo did not produce a numerical validation record.")
            validation_path = f"{base}/validation.json"
            try:
                readback = validate_artifacts(operation, {Path(item["relative_path"]).relative_to(base).as_posix(): self.ctx.output_root / item["relative_path"] for item in output_files}, p)
            except (ValueError, KeyError, TypeError, OSError):
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo required artifacts or numerical readback did not verify.")
            warnings = list(result.get("warnings", []))
            warnings.extend(result.get("metadata", {}).get("warnings", []))
            capability_warnings = []
            if operation in {"bandplot", "dosplot"} and p.get("spin") is not None:
                capability_warnings.append("The requested spin channel follows Sumo's selector; spin/SOC semantics are not locally scientifically accepted.")
            if operation == "bandplot" and p.get("projection_selection") and p.get("mode", "rgb") == "stacked" and p.get("spin") is not None:
                capability_warnings.append("Sumo 3.0.0 documents incomplete spin handling for stacked projections.")
            if operation == "kgen" and p.get("ibzkpt"):
                capability_warnings.append("The guarded hybrid IBZKPT path was generated; its suitability for a hybrid calculation was not assessed.")
            if operation == "phonon_bandplot" and result["metadata"].get("phonopy_compatibility_adapter"):
                capability_warnings.append("Computed phonon DOS used the public Phonopy 4.10 adapter; numerical equivalence with older Phonopy releases is not established.")
            warnings.extend(capability_warnings)
            for check in completeness:
                for missing in check["missing_optional"]:
                    warnings.append(f"Optional input missing for {check['main_input']}: {missing['role']} ({missing['expected']}).")
            manifest = {
                "schema_version": "2.0",
                "kind": "sumo.operation",
                "operation": operation,
                "run_id": run_id,
                "created_at": datetime.now(UTC).isoformat(),
                "workspace_id": workspace_id,
                "status": "partial",
                "scientific_status": "not_assessed",
                "adapter": {"version": "0.1.0", "public_api": result["metadata"]["api"]},
                "backend_versions": result["versions"],
                "parameters": p,
                "resolved_parameters": result["metadata"],
                "source_files": current_sources,
                "input_completeness": completeness,
                "source_hashes_unchanged": True,
                "output_files": output_files,
                "validation_path": validation_path,
                "verified": True,
                "numeric_readback": True,
                "visual_reviewed": False if result.get("visual_reviewed") is False else None,
                "capability_status": {
                    "upstream_api": "available",
                    "scientific_status": "not_assessed",
                    "input_dependent_warnings": capability_warnings,
                },
                "warnings": warnings,
                "local_evidence": {"status": "unvalidated", "operation": operation, "codes": p.get("codes", [p.get("code", "vasp")]), "backend_versions": result["versions"], "scope": "This invocation passed artifact readback only; no external fixture or scientific acceptance is inferred."},
                "numeric_scope": readback["numeric_files"],
            }
            (run / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            checked = self.validate_manifest(f"{base}/manifest.json")
            if not checked.data["verified"]:
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo manifest readback did not verify.")
            return ResultEnvelope(
                command=f"sumo.{operation}",
                status="partial",
                warnings=manifest["warnings"],
                data={
                    "run_id": run_id,
                    "manifest_path": f"{base}/manifest.json",
                    "files": [item["relative_path"] for item in output_files],
                    "verified": True,
                    "numeric_readback": True,
                    "scientific_status": "not_assessed",
                    "visual_reviewed": manifest["visual_reviewed"],
                    "resolved_parameters": result["metadata"],
                    "capability_status": manifest["capability_status"],
                    "input_completeness": completeness,
                },
            )
        finally:
            # The only recursive cleanup target is this operation's newly-created snapshot.
            if inputs_root.exists():
                shutil.rmtree(inputs_root, ignore_errors=True)
            for name in (".mpl", ".tmp"):
                shutil.rmtree(run / name, ignore_errors=True)
            for name in (".request.json", ".result.json"):
                (run / name).unlink(missing_ok=True)

    def validate_manifest(self, manifest_path):
        try:
            path = resolve_within(
                self.ctx.output_root,
                manifest_path,
                must_be_file=True,
                max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
            )
            manifest = json.loads(path.read_text(encoding="utf-8"))
            files = manifest["output_files"]
            if (
                manifest["schema_version"] != "2.0"
                or manifest["kind"] != "sumo.operation"
                or manifest["operation"] not in _OPERATIONS
                or not isinstance(files, list)
                or not 1 <= len(files) <= _MAX_OUTPUTS
            ):
                raise ValueError
            names = [item["relative_path"] for item in files]
            if len(names) != len(set(names)) or manifest["validation_path"] not in names:
                raise ValueError
            checks = []
            for item in files:
                if type(item["size_bytes"]) is not int or item["size_bytes"] <= 0 or len(item["sha256"]) != 64:
                    raise ValueError
                output = resolve_within(
                    self.ctx.output_root,
                    item["relative_path"],
                    must_be_file=True,
                    max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
                )
                if not is_within(path.parent, output) or output.is_symlink():
                    raise ValueError
                valid = output.stat().st_size == item["size_bytes"] and sha256_file(output) == item["sha256"]
                checks.append({"relative_path": item["relative_path"], "verified": valid})
            if sum(item["size_bytes"] for item in files) > _MAX_OUTPUT_BYTES:
                raise ValueError
            guarded = {self.ctx.output_root.joinpath(item["relative_path"]).relative_to(path.parent).as_posix(): self.ctx.output_root / item["relative_path"] for item in files}
            validation_ok = False
            numeric = None
            if all(item["verified"] for item in checks):
                try:
                    numeric = validate_artifacts(manifest["operation"], guarded, manifest.get("parameters", {}))
                    validation_ok = True
                except (ValueError, KeyError, TypeError, OSError):
                    validation_ok = False
            verified = all(item["verified"] for item in checks) and validation_ok
        except (KeyError, TypeError, ValueError, OSError):
            _raise(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo operation manifest is malformed or references invalid files.")
        return ResultEnvelope(
            command="sumo.validate",
            status="ok" if verified else "partial",
            data={
                "verified": verified,
                "files": checks,
                "numeric_readback": validation_ok,
                "numeric_scope": numeric["numeric_files"] if numeric else [],
                "scientific_status": manifest.get("scientific_status", "unknown"),
                "visual_reviewed": manifest.get("visual_reviewed"),
            },
        )

    @staticmethod
    def _find_manifest_output(relative, files):
        return next((item for item in files if item.get("relative_path") == relative), None)
