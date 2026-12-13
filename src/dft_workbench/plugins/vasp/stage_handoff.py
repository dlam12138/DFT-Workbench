"""Read-only evidence checks for a VASP relaxation-to-static handoff."""

from __future__ import annotations

import hashlib
import math
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.security import safe_relative_path
from .convergence_evidence import evaluate_handoff_convergence
from .electronic import _BOOLEAN_TAGS, ElectronicService, _boolean_value
from .parser.electronic_common import MAX_NUMBER_BYTES, BoundedLineReader, invalid, iter_outcar_parameter_fields
from .parser.oszicar import _IONIC_RE

COMMAND = "vasp.check_stage_handoff"
ALLOWED_BASENAMES = ("CONTCAR", "POSCAR", "INCAR", "KPOINTS", "OUTCAR", "OSZICAR", "vasprun.xml")
_HASH_CHUNK_BYTES = 64 * 1024

STAGE_PARAMETERS = ("NSW", "IBRION", "ISIF")
COMMON_PARAMETERS = ("ENCUT", "KPOINTS", "ISMEAR", "SIGMA")
PHYSICAL_PARAMETERS = (
    "ISPIN", "LNONCOLLINEAR", "LSORBIT", "ICHARG", "GGA", "METAGGA", "LDAU", "LDAUU", "LDAUL"
)
ALL_PARAMETERS = STAGE_PARAMETERS + COMMON_PARAMETERS + tuple(
    name for name in PHYSICAL_PARAMETERS if name not in COMMON_PARAMETERS
)
_OUTCAR_PARAMETER_NAMES = frozenset(name for name in ALL_PARAMETERS if name != "KPOINTS")
_OUTCAR_ARRAY_NAMES = frozenset({"LDAUU", "LDAUL"})
_INTEGER_TOKEN_RE = re.compile(r"[-+]?\d+\Z", re.ASCII)
_FLOAT_TOKEN_RE = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?\Z", re.ASCII)


@dataclass
class CalculationEvidence:
    workspace_id: str
    calculation_path: str
    base: Path
    files: dict[str, Path | None]
    requested: dict[str, Any] = field(default_factory=dict)
    requested_source: dict[str, Any] | None = None
    kpoints: dict[str, Any] | None = None
    kpoints_source: dict[str, Any] | None = None
    outcar: dict[str, Any] = field(default_factory=dict)
    outcar_source: dict[str, Any] | None = None
    vasprun: dict[str, Any] = field(default_factory=dict)
    vasprun_source: dict[str, Any] | None = None
    oszicar_ionic_steps: int = 0
    oszicar_source: dict[str, Any] | None = None
    reported: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    reported_conflicts: set[str] = field(default_factory=set)
    request_report_conflicts: set[str] = field(default_factory=set)


def _file_signature(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _file_relative(calculation_path: str, basename: str) -> str:
    return basename if calculation_path == "." else f"{calculation_path}/{basename}"


def _safe_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect an allow-listed VASP file.") from None


def _guard_calculation(
    context: PluginContext, workspace_id: str, calculation_path: str
) -> tuple[Path, str, dict[str, Path | None]]:
    safe_relative_path(calculation_path, allow_root=True)
    base = context.workspaces.resolve(
        workspace_id,
        calculation_path,
        must_exist=True,
        must_be_dir=True,
        allow_root=True,
    )
    root = context.workspaces.get(workspace_id).root
    relative = base.relative_to(root).as_posix() if base != root else "."
    if len(relative) > 512:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Calculation path is too long.")

    files: dict[str, Path | None] = {}
    for basename in ALLOWED_BASENAMES:
        candidate = context.workspaces.resolve(
            workspace_id,
            _file_relative(relative, basename),
            must_exist=False,
            must_be_file=True,
        )
        info = _safe_stat(candidate)
        if info is None:
            files[basename] = None
            continue
        if not stat.S_ISREG(info.st_mode):
            raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "An allow-listed VASP path is not a regular file.")
        if info.st_size > context.config.security.max_file_size_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "An allow-listed VASP file exceeds the configured size limit.")
        files[basename] = candidate
    return base, relative, files


def _add_source(
    sources: list[dict[str, Any]], workspace_id: str, source: dict[str, Any] | None
) -> dict[str, Any] | None:
    if source is None:
        return None
    result = {**source, "workspace_id": workspace_id}
    identity = (result.get("workspace_id"), result.get("relative_path"), result.get("role"))
    if not any(
        (item.get("workspace_id"), item.get("relative_path"), item.get("role")) == identity for item in sources
    ):
        sources.append(result)
    return result


def _parse_outcar_parameter_value(name: str, raw_value: str | list[str]) -> Any:
    first = (raw_value[0] if isinstance(raw_value, list) else raw_value).rstrip(",;")
    if name in {"LDAUU", "LDAUL"}:
        if not isinstance(raw_value, list):
            return raw_value
        if len(raw_value) > 128:
            return " ".join(raw_value[:129])
        values: list[int | float] = []
        for token in raw_value:
            token = token.rstrip(",;")
            if len(token) > MAX_NUMBER_BYTES:
                return " ".join(raw_value[:129])
            try:
                if _INTEGER_TOKEN_RE.fullmatch(token):
                    values.append(int(token))
                elif _FLOAT_TOKEN_RE.fullmatch(token):
                    number = float(token)
                    if not math.isfinite(number):
                        return " ".join(raw_value[:129])
                    values.append(number)
                else:
                    return " ".join(raw_value[:129])
            except (OverflowError, ValueError):
                return " ".join(raw_value[:129])
        return values
    if name in _BOOLEAN_TAGS:
        boolean = _boolean_value(first)
        return first if boolean is None else boolean
    if _INTEGER_TOKEN_RE.fullmatch(first):
        if len(first) > MAX_NUMBER_BYTES:
            return first
        try:
            return int(first)
        except ValueError:
            return first
    if _FLOAT_TOKEN_RE.fullmatch(first):
        try:
            number = float(first)
        except (OverflowError, ValueError):
            return first
        return number if math.isfinite(number) else first
    return first


def _resolve_handoff_raw_fields(handoff_raw: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
    values: dict[str, Any] = {}
    conflicts: set[str] = set()
    distinct_map = handoff_raw.get("distinct", {})
    latest_map = handoff_raw.get("latest", {})
    for name in _OUTCAR_PARAMETER_NAMES:
        raw_list = distinct_map.get(name)
        if not raw_list:
            continue
        parsed_distinct = [_parse_outcar_parameter_value(name, item) for item in raw_list]
        first_val = parsed_distinct[0]
        if any(not _same_value(first_val, item, casefold=name in {"GGA", "METAGGA"}) for item in parsed_distinct[1:]):
            conflicts.add(name)
        values[name] = _parse_outcar_parameter_value(name, latest_map[name])
    return values, conflicts


def _read_outcar_report_parameters(
    context: PluginContext, reader: ElectronicService, calculation: CalculationEvidence
) -> tuple[dict[str, Any], set[str]]:
    path = calculation.files["OUTCAR"]
    if path is None:
        return {}, set()
    relative = _file_relative(calculation.calculation_path, "OUTCAR")
    key = f"{calculation.workspace_id}:{relative}"
    path = context.workspaces.resolve(
        calculation.workspace_id,
        relative,
        must_exist=True,
        must_be_file=True,
    )
    values: dict[str, Any] = {}
    conflicts: set[str] = set()
    with BoundedLineReader(path, reader.budget, key) as line_reader:
        while (row := line_reader.readline()) is not None:
            line = row[2]
            for name, raw_value in iter_outcar_parameter_fields(
                line, _OUTCAR_PARAMETER_NAMES, array_names=_OUTCAR_ARRAY_NAMES
            ):
                value = _parse_outcar_parameter_value(name, raw_value)
                if name in values and not _same_value(
                    values[name], value, casefold=name in {"GGA", "METAGGA"}
                ):
                    conflicts.add(name)
                values[name] = value
        source = line_reader.source_identity("OUTCAR", relative)
    if calculation.outcar_source is None or source["sha256"] != calculation.outcar_source.get("sha256"):
        raise invalid("source_changed", "OUTCAR changed while its handoff evidence was read.")
    return values, conflicts


def _hash_structure_file(
    context: PluginContext, workspace_id: str, calculation_path: str, basename: str
) -> dict[str, Any] | None:
    relative = _file_relative(calculation_path, basename)
    path = context.workspaces.resolve(
        workspace_id,
        relative,
        must_exist=False,
        must_be_file=True,
    )
    try:
        before_path = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect a VASP structure file.") from None
    if not stat.S_ISREG(before_path.st_mode):
        raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "A VASP structure path is not a regular file.")

    maximum = context.config.security.max_file_size_bytes
    if before_path.st_size > maximum:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "A VASP structure file exceeds the configured size limit.")

    digest = hashlib.sha256()
    normalized_digest = hashlib.sha256()
    byte_count = 0
    pending_cr = False
    has_crlf = False
    has_lf = False
    has_lone_cr = False
    try:
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if _file_signature(opened) != _file_signature(before_path):
                raise invalid("source_changed", "A VASP structure changed before hashing.")
            while chunk := handle.read(_HASH_CHUNK_BYTES):
                byte_count += len(chunk)
                if byte_count > maximum:
                    raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "A VASP structure file exceeds the configured size limit.")
                digest.update(chunk)
                normalized_input = (b"\r" if pending_cr else b"") + chunk
                pending_cr = normalized_input.endswith(b"\r")
                if pending_cr:
                    normalized_input = normalized_input[:-1]
                has_crlf = has_crlf or b"\r\n" in normalized_input
                has_lf = has_lf or b"\n" in normalized_input
                if b"\r" in normalized_input.replace(b"\r\n", b""):
                    has_lone_cr = True
                normalized_digest.update(normalized_input.replace(b"\r\n", b"\n"))
            if pending_cr:
                has_lone_cr = True
                normalized_digest.update(b"\r")
            after_handle = os.fstat(handle.fileno())
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read a VASP structure file.") from None

    try:
        after_path = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        raise invalid("source_changed", "A VASP structure changed while it was being hashed.") from None
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not verify a VASP structure file.") from None

    expected = _file_signature(opened)
    if (
        byte_count != opened.st_size
        or _file_signature(after_handle) != expected
        or _file_signature(after_path) != expected
    ):
        raise invalid("source_changed", "A VASP structure changed while it was being hashed.")

    return {
        "size_bytes": byte_count,
        "sha256": digest.hexdigest(),
        "normalized_sha256": normalized_digest.hexdigest(),
        "has_crlf": has_crlf,
        "has_lf": has_lf,
        "has_lone_cr": has_lone_cr,
    }


def _same_value(left: Any, right: Any, *, casefold: bool = False) -> bool:
    if casefold and isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    if type(left) in {int, float} and type(right) in {int, float}:
        return abs(float(left) - float(right)) <= 1e-8
    if isinstance(left, (list, tuple)) and isinstance(right, (list, tuple)):
        return len(left) == len(right) and all(_same_value(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same_value(left[key], right[key]) for key in left)
    return type(left) is type(right) and left == right


def _load_calculation(
    context: PluginContext,
    reader: ElectronicService,
    workspace_id: str,
    calculation_path: str,
    *,
    include_oszicar: bool,
    sources: list[dict[str, Any]],
) -> CalculationEvidence:
    base, relative, files = _guard_calculation(context, workspace_id, calculation_path)
    calculation = CalculationEvidence(workspace_id, relative, base, files)

    if files["INCAR"] is not None:
        result = reader._text(workspace_id, base, "INCAR")
        if result is None:
            raise invalid("source_changed", "An allow-listed INCAR disappeared during inspection.")
        parsed, source, _ = result
        calculation.requested = parsed
        calculation.requested_source = _add_source(sources, workspace_id, source)

    if files["KPOINTS"] is not None:
        result = reader._text(workspace_id, base, "KPOINTS")
        if result is None:
            raise invalid("source_changed", "An allow-listed KPOINTS file disappeared during inspection.")
        parsed, source, _ = result
        calculation.kpoints = {
            "scheme": parsed.get("style"),
            "style": parsed.get("style"),
            "mesh": parsed.get("kpts"),
            "shift": parsed.get("kpts_shift"),
            "coordinate_type": parsed.get("coord_type"),
        }
        calculation.kpoints_source = _add_source(sources, workspace_id, source)

    if files["OUTCAR"] is not None:
        result = reader._outcar(workspace_id, base)
        if result is None:
            raise invalid("source_changed", "An allow-listed OUTCAR disappeared during inspection.")
        calculation.outcar, source, _ = result
        calculation.outcar_source = _add_source(sources, workspace_id, source)
        calculation.reported_conflicts.update(calculation.outcar.get("parameter_conflicts", []))
        for name, value in (calculation.outcar.get("parameters") or {}).items():
            if name in ALL_PARAMETERS:
                calculation.reported.setdefault(name, []).append({"file": "OUTCAR", "value": value})
        handoff_raw = calculation.outcar.get("_handoff_raw")
        if handoff_raw is not None:
            full_outcar_values, outcar_conflicts = _resolve_handoff_raw_fields(handoff_raw)
        else:
            full_outcar_values, outcar_conflicts = _read_outcar_report_parameters(context, reader, calculation)
        calculation.reported_conflicts.update(outcar_conflicts)
        for name, value in full_outcar_values.items():
            calculation.reported[name] = [
                item for item in calculation.reported.get(name, []) if item["file"] != "OUTCAR"
            ]
            calculation.reported[name].insert(0, {"file": "OUTCAR", "value": value})

    if files["vasprun.xml"] is not None:
        result = reader._xml(workspace_id, base)
        if result is None:
            raise invalid("source_changed", "An allow-listed vasprun.xml disappeared during inspection.")
        calculation.vasprun, source, _ = result
        calculation.vasprun_source = _add_source(sources, workspace_id, source)
        calculation.reported_conflicts.update(calculation.vasprun.get("parameter_conflicts", []))
        for name, value in (calculation.vasprun.get("parameters") or {}).items():
            if name in ALL_PARAMETERS:
                calculation.reported.setdefault(name, []).append({"file": "vasprun.xml", "value": value})

    for name, observations in calculation.reported.items():
        if any(not _same_value(observations[0]["value"], item["value"], casefold=name in {"GGA", "METAGGA"}) for item in observations[1:]):
            calculation.reported_conflicts.add(name)
        if name in calculation.requested and not _same_value(
            calculation.requested[name], observations[0]["value"], casefold=name in {"GGA", "METAGGA"}
        ):
            calculation.request_report_conflicts.add(name)

    if include_oszicar and files["OSZICAR"] is not None:
        path = files["OSZICAR"]
        assert path is not None
        relative_file = _file_relative(relative, "OSZICAR")
        key = f"{workspace_id}:{relative_file}"
        with BoundedLineReader(path, reader.budget, key) as line_reader:
            while (row := line_reader.readline()) is not None:
                if _IONIC_RE.match(row[2]):
                    calculation.oszicar_ionic_steps += 1
            source = line_reader.source_identity("OSZICAR", relative_file)
        calculation.oszicar_source = _add_source(sources, workspace_id, source)

    return calculation


def _selected_value(calculation: CalculationEvidence, name: str) -> tuple[Any, str, bool]:
    observations = calculation.reported.get(name, [])
    if observations:
        value = observations[0]["value"]
        return value, "execution_reported", name in calculation.reported_conflicts or name in calculation.request_report_conflicts
    if name in calculation.requested:
        return calculation.requested[name], "incar_requested", name in calculation.request_report_conflicts
    if name == "KPOINTS" and calculation.kpoints is not None:
        return calculation.kpoints, "kpoints_file", False
    return None, "missing", name in calculation.reported_conflicts


def _static_state(calculation: CalculationEvidence) -> bool | None:
    nsw, _, _ = _selected_value(calculation, "NSW")
    ibrion, _, _ = _selected_value(calculation, "IBRION")
    if type(nsw) is int and nsw == 0 or type(ibrion) is int and ibrion == -1:
        return True
    if type(nsw) is int and nsw > 0 and type(ibrion) is int and ibrion != -1:
        return False
    return None


def _relaxation_state(calculation: CalculationEvidence) -> bool | None:
    nsw, _, _ = _selected_value(calculation, "NSW")
    ibrion, _, _ = _selected_value(calculation, "IBRION")
    if type(nsw) is int and nsw == 0 or type(ibrion) is int and ibrion == -1:
        return False
    if type(nsw) is int and nsw > 0 and type(ibrion) is int and ibrion in {1, 2, 3}:
        return True
    if type(nsw) is int and nsw > 0 and type(ibrion) is int and ibrion in {0, 5, 6, 7, 8}:
        return False
    return None


def _valid_physical_value(name: str, value: Any) -> bool:
    if name == "ISPIN":
        return type(value) is int and value in {1, 2}
    if name == "ICHARG":
        return type(value) is int and value in {0, 1, 2}
    if name in {"LSORBIT", "LNONCOLLINEAR", "LDAU"}:
        return type(value) is bool
    if name in {"GGA", "METAGGA"}:
        return type(value) is str and bool(value.strip())
    if name in {"LDAUU", "LDAUL"}:
        return isinstance(value, list) and all(type(item) in {int, float} for item in value)
    return True


def _parameter_checks(
    source: CalculationEvidence,
    target: CalculationEvidence,
    source_relaxation: bool | None,
    target_static: bool | None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    checks: dict[str, Any] = {}
    differences: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    warnings: list[str] = []

    for name in ALL_PARAMETERS:
        if name == "KPOINTS":
            continue
        source_value, source_evidence, source_conflict = _selected_value(source, name)
        target_value, target_evidence, target_conflict = _selected_value(target, name)
        category = (
            "stage_role" if name in STAGE_PARAMETERS
            else "common_adjustment" if name in COMMON_PARAMETERS
            else "physical_model"
        )
        status = "unknown"
        if source_conflict:
            status = "conflict"
            conflicts.append({"type": "parameter_source_conflict", "side": "source", "parameter": name})
        if target_conflict:
            status = "conflict"
            conflicts.append({"type": "parameter_source_conflict", "side": "target", "parameter": name})

        source_known = source_evidence != "missing"
        target_known = target_evidence != "missing"
        if status != "conflict" and source_known and target_known:
            equal = _same_value(source_value, target_value, casefold=name in {"GGA", "METAGGA"})
            if name in PHYSICAL_PARAMETERS:
                invalid_source = not _valid_physical_value(name, source_value)
                invalid_target = not _valid_physical_value(name, target_value)
                if invalid_source or invalid_target:
                    status = "conflict"
                    for side, invalid_value in (("source", invalid_source), ("target", invalid_target)):
                        if invalid_value:
                            conflicts.append({"type": "invalid_physical_parameter", "side": side, "parameter": name})
                elif not equal:
                    status = "conflict"
                    conflicts.append({"type": "physical_model_conflict", "parameter": name})
                else:
                    status = "match"
            elif name in STAGE_PARAMETERS and not equal:
                status = "expected_stage_change" if source_relaxation is True and target_static is True else "difference"
            elif equal:
                status = "match"
            else:
                status = "difference"
                differences.append({
                    "parameter": name,
                    "source_value": source_value,
                    "source_evidence": source_evidence,
                    "target_value": target_value,
                    "target_evidence": target_evidence,
                })
        elif status != "conflict" and name in {"LDAUU", "LDAUL"}:
            source_ldau, _, _ = _selected_value(source, "LDAU")
            target_ldau, _, _ = _selected_value(target, "LDAU")
            if source_ldau is False and target_ldau is False:
                status = "match"

        checks[name] = {
            "category": category,
            "source_value": source_value,
            "source_evidence": source_evidence,
            "target_value": target_value,
            "target_evidence": target_evidence,
            "status": status,
        }

        if name in source.request_report_conflicts:
            warnings.append(f"source_parameter_request_report_conflict:source:{name}")
        if name in target.request_report_conflicts:
            warnings.append(f"source_parameter_request_report_conflict:target:{name}")
        if name in source.reported_conflicts:
            warnings.append(f"execution_report_conflict:source:{name}")
        if name in target.reported_conflicts:
            warnings.append(f"execution_report_conflict:target:{name}")

    source_kpoints, source_kpoints_evidence, source_kpoints_conflict = _selected_value(source, "KPOINTS")
    target_kpoints, target_kpoints_evidence, target_kpoints_conflict = _selected_value(target, "KPOINTS")
    kpoints_status = "unknown"
    if source_kpoints_conflict or target_kpoints_conflict:
        kpoints_status = "conflict"
        conflicts.append({"type": "kpoints_source_conflict"})
    elif source_kpoints_evidence != "missing" and target_kpoints_evidence != "missing":
        if _same_value(source_kpoints, target_kpoints):
            kpoints_status = "match"
        else:
            kpoints_status = "difference"
            differences.append({
                "parameter": "KPOINTS",
                "source_value": source_kpoints,
                "source_evidence": source_kpoints_evidence,
                "target_value": target_kpoints,
                "target_evidence": target_kpoints_evidence,
            })
    checks["KPOINTS"] = {
        "category": "common_adjustment",
        "source_value": source_kpoints,
        "source_evidence": source_kpoints_evidence,
        "target_value": target_kpoints,
        "target_evidence": target_kpoints_evidence,
        "status": kpoints_status,
    }

    if source_relaxation is False:
        conflicts.append({"type": "source_stage_not_relaxation"})
        for name in ("NSW", "IBRION"):
            checks[name]["status"] = "conflict"
    if target_static is False:
        conflicts.append({"type": "target_stage_not_static"})
        for name in ("NSW", "IBRION"):
            checks[name]["status"] = "conflict"

    if any(item["status"] == "difference" for item in checks.values()):
        warnings.append("parameter_differences_require_review")
    if any(
        item["source_evidence"] == "incar_requested" or item["target_evidence"] == "incar_requested"
        for item in checks.values()
    ):
        warnings.append("requested_parameter_evidence_only")
    if any(item["status"] == "unknown" for item in checks.values()):
        warnings.append("some_parameter_evidence_is_unknown")
    return checks, differences, conflicts, warnings


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _parameter_evidence_files(calculation: CalculationEvidence, name: str) -> list[str]:
    observations = calculation.reported.get(name, [])
    if observations:
        return list(dict.fromkeys(item["file"] for item in observations))
    return ["INCAR"] if name in calculation.requested else []


def check_stage_handoff(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    handoff_type = params.get("handoff_type", "relax_to_static")
    if handoff_type != "relax_to_static":
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unsupported VASP handoff type.")

    source_workspace_id = params["source_workspace_id"]
    target_workspace_id = params["target_workspace_id"]
    source_path_arg = params["source_calculation_path"]
    target_path_arg = params["target_calculation_path"]

    source_files: list[dict[str, Any]] = []
    reader = ElectronicService(context)
    source_calc = _load_calculation(
        context, reader, source_workspace_id, source_path_arg, include_oszicar=True, sources=source_files
    )
    target_calc = _load_calculation(
        context, reader, target_workspace_id, target_path_arg, include_oszicar=False, sources=source_files
    )

    source_structure = _hash_structure_file(
        context, source_workspace_id, source_calc.calculation_path, "CONTCAR"
    )
    target_structure = _hash_structure_file(
        context, target_workspace_id, target_calc.calculation_path, "POSCAR"
    )
    if source_structure is not None:
        _add_source(source_files, source_workspace_id, {
            "relative_path": _file_relative(source_calc.calculation_path, "CONTCAR"),
            "role": "CONTCAR",
            "size_bytes": source_structure["size_bytes"],
            "sha256": source_structure["sha256"],
        })
    if target_structure is not None:
        _add_source(source_files, target_workspace_id, {
            "relative_path": _file_relative(target_calc.calculation_path, "POSCAR"),
            "role": "POSCAR",
            "size_bytes": target_structure["size_bytes"],
            "sha256": target_structure["sha256"],
        })

    warnings: list[str] = []
    conflicts: list[dict[str, Any]] = []
    missing: list[str] = []
    if source_structure is None:
        missing.append("source:CONTCAR")
        warnings.append("missing_source_contcar")
    if target_structure is None:
        missing.append("target:POSCAR")
        warnings.append("missing_target_poscar")

    byte_equal: bool | None = None
    line_ending_difference = False
    if source_structure is not None and target_structure is not None:
        byte_equal = source_structure["sha256"] == target_structure["sha256"]
        if not byte_equal:
            line_ending_difference = (
                source_structure["normalized_sha256"] == target_structure["normalized_sha256"]
                and not source_structure["has_lone_cr"]
                and not target_structure["has_lone_cr"]
                and (source_structure["has_crlf"] or target_structure["has_crlf"])
                and (source_structure["has_lf"] or target_structure["has_lf"])
            )
            conflicts.append({"type": "structure_bytes_differ"})
            if line_ending_difference:
                warnings.append("line_ending_difference_detected")
    structure_handoff = {
        "source_file": "CONTCAR",
        "target_file": "POSCAR",
        "source_size_bytes": source_structure["size_bytes"] if source_structure else None,
        "target_size_bytes": target_structure["size_bytes"] if target_structure else None,
        "source_sha256": source_structure["sha256"] if source_structure else None,
        "target_sha256": target_structure["sha256"] if target_structure else None,
        "byte_equal": byte_equal,
        "missing": missing,
        "geometric_equivalence": "unverified",
    }

    source_parameters = {
        name: _selected_value(source_calc, name)[0] for name in ALL_PARAMETERS if name != "KPOINTS"
    }
    convergence = evaluate_handoff_convergence(
        source_parameters,
        source_calc.outcar,
        source_calc.vasprun,
        source_calc.oszicar_ionic_steps,
        {
            name: _parameter_evidence_files(source_calc, name)
            for name in ("NSW", "IBRION")
        },
    )
    convergence_unknown = False
    for axis in ("electronic", "ionic", "job_completed"):
        axis_status = convergence[axis]["status"]
        if axis_status == "not_converged":
            conflicts.append({"type": "source_not_converged", "axis": axis})
        elif axis_status == "unknown":
            convergence_unknown = True
            warnings.append(f"source_{axis}_status_unknown")

    source_relaxation = _relaxation_state(source_calc)
    target_static = _static_state(target_calc)
    parameter_checks, differences, parameter_conflicts, parameter_warnings = _parameter_checks(
        source_calc, target_calc, source_relaxation, target_static
    )
    conflicts.extend(parameter_conflicts)
    warnings.extend(parameter_warnings)
    if source_relaxation is None:
        warnings.append("source_stage_role_unknown")
    if target_static is None:
        warnings.append("target_stage_role_unknown")

    required_parameters = {
        "NSW", "IBRION", "ENCUT", "KPOINTS", "ISMEAR", "SIGMA", "ISPIN", "LNONCOLLINEAR", "LSORBIT", "ICHARG", "LDAU"
    }
    for name in required_parameters:
        if parameter_checks[name]["status"] == "unknown":
            warnings.append(f"critical_parameter_unknown:{name}")
    xc_known = any(
        parameter_checks[name]["status"] in {"match", "difference", "conflict"}
        for name in ("GGA", "METAGGA")
    )
    if not xc_known:
        warnings.append("critical_parameter_unknown:XC")
    for name in ("GGA", "METAGGA"):
        check = parameter_checks[name]
        if (check["source_evidence"] == "missing") != (check["target_evidence"] == "missing"):
            warnings.append(f"critical_parameter_unknown:{name}")
    source_ldau, _, _ = _selected_value(source_calc, "LDAU")
    target_ldau, _, _ = _selected_value(target_calc, "LDAU")
    if source_ldau is True or target_ldau is True:
        for name in ("LDAUU", "LDAUL"):
            if parameter_checks[name]["status"] == "unknown":
                warnings.append(f"critical_parameter_unknown:{name}")

    critical_unknown = (
        bool(missing)
        or convergence_unknown
        or source_relaxation is None
        or target_static is None
        or any(warning.startswith("critical_parameter_unknown:") for warning in warnings)
    )
    verdict = "mismatch" if conflicts else "unknown" if critical_unknown else "match"
    if verdict == "unknown":
        envelope_status = Status.UNKNOWN
    elif verdict == "mismatch" or warnings or differences:
        envelope_status = Status.PARTIAL
    else:
        envelope_status = Status.OK

    data = {
        "handoff_type": handoff_type,
        "source_calculation": {
            "workspace_id": source_workspace_id,
            "calculation_path": source_calc.calculation_path,
        },
        "target_calculation": {
            "workspace_id": target_workspace_id,
            "calculation_path": target_calc.calculation_path,
        },
        "structure_handoff": structure_handoff,
        "source_convergence": convergence,
        "source_stage_role": "relaxation" if source_relaxation is True else "not_relaxation" if source_relaxation is False else "unknown",
        "target_stage_role": "static" if target_static is True else "non_static" if target_static is False else "unknown",
        "parameter_checks": parameter_checks,
        "differences": differences,
        "conflicts": conflicts,
        "verdict": verdict,
        "source_files": source_files,
    }
    return ResultEnvelope(
        command=COMMAND,
        status=envelope_status,
        data=data,
        warnings=_unique(warnings),
        provenance={
            "operation": COMMAND,
            "handoff_type": handoff_type,
            "source_files": source_files,
        },
    )


__all__ = ["check_stage_handoff"]
