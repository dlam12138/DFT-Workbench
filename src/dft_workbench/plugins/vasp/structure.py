"""Read one explicit POSCAR or CONTCAR, with checked selective-dynamics flags."""

from __future__ import annotations

import math
import re
import warnings
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Structure
from ...core.pagination import paged_result
from .elements import _ELEMENT_RE, _ELEMENT_SYMBOLS
from .parser.electronic_common import MAX_IONS, BoundedLineReader, CallBudget, invalid, verify_cached_file
from .parser.inputs import MissingSpeciesError, parse_structure_text, pymatgen_version
from .services import VaspService

COMMAND = "vasp.read_structure"
_MAX_BYTES = 2 * 1024 * 1024
_MAX_LINES = 16_384
_NUMBER = re.compile(r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?")
_DIGITS_RE = re.compile(r"[0-9]+")
_SPECIES_LABEL_RE = re.compile(r"[A-Z][a-z]?(?:[_/][^\s]{1,96})?")
_COUNT_RE = re.compile(r"[0-9]{1,9}")


def _fields(line: str) -> list[str]:
    return line.partition("#")[0].partition("!")[0].split()


def _numbers(fields: list[str], size: int) -> list[float]:
    if len(fields) != size or any(len(token) > 64 or not _NUMBER.fullmatch(token) for token in fields):
        raise invalid("shape_mismatch", "Expected a complete numeric structure record.")
    values = [float(token) for token in fields]
    if not all(math.isfinite(value) for value in values):
        raise invalid("non_finite", "Structure records must be finite.")
    return values


def _geometry(lines: list[str], name: str) -> tuple[Structure, list[list[bool]] | None, str]:
    """Check declared sizes before expansion. Preserve explicit all-T flags.

    The structure parser owns the scale, coordinate transform and element inference.
    Feed it only the validated geometry prefix. Velocities are outside this view.
    """
    if len(lines) < 8:
        raise invalid("shape_mismatch", "Truncated structure header.")
    scale = _fields(lines[1])
    if len(scale) != 1 or not _numbers(scale, 1)[0]:
        raise invalid("unsupported_layout", "A single nonzero lattice scale is required.")
    for line in lines[2:5]:
        _numbers(_fields(line), 3)
    first = _fields(lines[5])
    named = not all(_DIGITS_RE.fullmatch(field) for field in first)
    if named and any(_SPECIES_LABEL_RE.fullmatch(label) is None for label in first):
        raise invalid("missing_species", "Structure requires valid species labels.")
    counts = _fields(lines[6]) if named else first
    if not counts or (named and len(counts) != len(first)):
        raise invalid("shape_mismatch", "Species and site counts disagree.")
    if any(_COUNT_RE.fullmatch(token) is None for token in counts):
        raise invalid("shape_mismatch", "Invalid structure site count.")
    sizes = [int(token) for token in counts]
    total = sum(sizes)
    if min(sizes) < 1 or total > MAX_IONS:
        raise invalid("record_limit", "Structure must contain 1 to 4096 explicitly counted sites.")
    mode = 7 if named else 6
    selective = lines[mode].strip().lower().startswith("s")
    mode += int(selective)
    end = mode + 1 + total
    if end > len(lines):
        raise invalid("shape_mismatch", "Structure is missing declared positions.")
    kind = lines[mode].strip()[:1].lower()
    if kind not in {"c", "k", "d"}:
        raise invalid("unsupported_layout", "Use Direct or Cartesian coordinates.")
    if end < len(lines) and lines[end].strip() and not lines[end].strip().lower().startswith("lattice velocities"):
        raise invalid("shape_mismatch", "Unexpected record after the declared positions.")

    flags: list[list[bool]] | None = [] if selective else None
    # Exclude source comments and unvalidated trailing fields from parser input.
    normalized = ["structure", *(" ".join(_fields(line)) for line in lines[1:mode + 1])]
    for line in lines[mode + 1:end]:
        fields = _fields(line)
        _numbers(fields[:3], 3)
        if flags is not None:
            if len(fields) < 6 or any(value not in ("T", "F") for value in fields[3:6]):
                raise invalid("invalid_constraints", "Selective dynamics requires three T or F flags on every site.")
            flags.append([value == "T" for value in fields[3:6]])
        used = 6 if selective else 3
        if not named and (len(fields) != used + 1 or _ELEMENT_RE.fullmatch(fields[used]) is None):
            raise invalid("missing_species", "Supply a species line or an element label after each position.")
        normalized.append(" ".join(fields[:used + int(not named)]))

    try:
        with warnings.catch_warnings():
            # Pymatgen can include source tokens in diagnostics. Validate explicitly below.
            warnings.simplefilter("ignore")
            structure = parse_structure_text("\n".join(normalized) + "\n", source_name=name)
        if structure.atom_count != total or not all(
            _ELEMENT_RE.fullmatch(s) is not None and s in _ELEMENT_SYMBOLS for s in structure.species
        ):
            raise invalid("missing_species", "The structure contains unrecognized element labels.")
        if not named:
            offset = 0
            for count in sizes:
                if len(set(structure.species[offset:offset + count])) != 1:
                    raise invalid("missing_species", "Site labels disagree within a declared species group.")
                offset += count
    except MissingSpeciesError:
        raise invalid("missing_species", "The structure has no reliable element labels.") from None
    except ImportError:
        raise WorkbenchError(ErrorCode.PLUGIN_DEPENDENCY_MISSING, "Reading structures requires pymatgen.") from None
    except WorkbenchError:
        raise
    except Exception:
        raise invalid("shape_mismatch", "Could not parse the structure geometry.") from None
    for matrix in (structure.lattice, structure.fractional_coordinates, structure.cartesian_coordinates):
        if not matrix or any(not math.isfinite(value) for row in matrix for value in row):
            raise invalid("non_finite", "The parsed structure geometry is not finite.")
    return structure, flags, "direct" if kind == "d" else "cartesian"


def read_structure(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    workspace, name = params["workspace_id"], params["source"]
    base = context.workspaces.resolve(
        workspace, params["calculation_path"], must_exist=True, must_be_dir=True, allow_root=True,
    )
    root = context.workspaces.get(workspace).root
    path = VaspService(context)._calculation_file(workspace, root, base, name, report_metadata_errors=True)
    if path is None:
        raise invalid("source_missing", "The requested structure file is missing.")
    relative = path.relative_to(root).as_posix()
    cache = context.temporary_storage
    key = f"structure:{name}"
    cached = cache.get(key)
    if cached and cached["selection"] == (workspace, relative):
        verify_cached_file(path, cached)
        return paged_result(COMMAND, params, cached["metadata"], cached["rows"])
    budget = CallBudget(min(_MAX_BYTES, context.config.security.max_file_size_bytes))
    lines: list[str] = []
    try:
        with BoundedLineReader(path, budget, relative) as reader:
            while (row := reader.readline()) is not None:
                if reader.line_count > _MAX_LINES:
                    raise invalid("record_limit", "Structure file exceeds the line limit.")
                lines.append(row[2])
            source = reader.source_identity(name, relative)
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read the structure file.") from None

    structure, flags, kind = _geometry(lines, name)
    metadata = {
        "layout_version": "structure-1",
        "source_files": [source],
        "parser_version": pymatgen_version(),
        "formula": structure.formula,
        "atom_count": structure.atom_count,
        "lattice_A": structure.lattice,
        "input_coordinates": kind,
        "selective_dynamics": flags is not None,
        "constraint_basis": "direct",
        "units": {"lattice_A": "angstrom", "fractional": "dimensionless", "cartesian_A": "angstrom"},
    }
    rows = [
        {
            "site_index": i + 1,
            "element": element,
            "fractional": structure.fractional_coordinates[i],
            "cartesian_A": structure.cartesian_coordinates[i],
            "movable": flags[i] if flags is not None else None,
        }
        for i, element in enumerate(structure.species)
    ]
    cache[key] = {"selection": (workspace, relative), "stat": reader.before, "metadata": metadata, "rows": rows}
    return paged_result(COMMAND, params, metadata, rows)
