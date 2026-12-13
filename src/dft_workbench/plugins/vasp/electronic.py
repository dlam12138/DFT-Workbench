"""Public VASP electronic readers and bounded calculation context."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ConvergenceStatus, ResultEnvelope, Status
from ...core.pagination import clone_jsonable, pack_bounded_count
from ...core.security import safe_relative_path
from .comparison_policy import SUPPORTED_VASP_VERSIONS
from .convergence_evidence import (
    allow_companion_convergence,
    convergence_from_flags,
    ionic_convergence_from_evidence,
)
from .electronic_xml import (
    _BOOLEAN_TAGS,
    _INTEGER_TAGS,
    _NUMERIC_SCALAR,
    _PARAMETER_TAGS,
    _READER_EVIDENCE_KEYS,
    _READER_MODE_FLAGS,
    _XML_ARRAY_ROW_LIMIT,
    _XML_ELEMENT_LIMIT,
    _boolean_value,
    _numeric_tokens,
    _parameter_comparable,
    _parse_parameter_scalar,
)
from .electronic_xml import (
    _parse_xml as _parse_xml_impl,
)
from .parser.doscar import _printed_resolution, read_doscar_page, scan_doscar
from .parser.eigenval import read_eigenval_page, scan_eigenval
from .parser.electronic_common import (
    MAX_CACHE_BYTES,
    MAX_IONS,
    MAX_KPOINTS,
    MAX_RECORDS,
    BoundedLineReader,
    CallBudget,
    cache_size,
    ensure_cache_budget,
    finite_number,
    invalid,
    iter_outcar_parameter_fields,
    positive_integer,
    verify_cached_file,
)
from .parser.inputs import MissingSpeciesError, parse_incar_text, parse_kpoints_text, parse_structure_text
from .parser.outcar import (
    OutcarConvergence,
    OutcarIonicSettings,
    OutcarMagnetization,
    _version_markers,
)
from .parser.procar import read_procar_page, scan_procar
from .parser.site_magnetization import read_site_magnetization
from .parser.spinor_projections import SpinorProjectionPage

LAYOUT_VERSION = "vasp-electronic-native-v1"
PAGE_BYTES = 192 * 1024
_OUTCAR_FERMI = re.compile(r"E-fermi\s*:\s*(\S+)", re.IGNORECASE)
_OUTCAR_NIONS_RE = re.compile(r"\bNIONS\s*=\s*(\d+)", re.IGNORECASE)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_DIGITS_RE = re.compile(r"\d+")
_INT_TOKEN_RE = re.compile(r"[-+]?\d+")
_WORD_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_+-]*")
_COMPLEX_INCAR_RE = re.compile(r'["\'\\*]')
_TRUE_TOKENS = frozenset({"t", ".t.", "true", ".true."})
_FALSE_TOKENS = frozenset({"f", ".f.", "false", ".false."})
_OUTCAR_PARAMETER_NAMES = frozenset((
    "ISPIN", "LORBIT", "ICHARG", "ISMEAR", "LSORBIT", "LNONCOLLINEAR", "LHFCALC",
    "GGA", "METAGGA", "LDAU", "LDAUTYPE", "NUPDOWN",
))
_HANDOFF_OUTCAR_EXTRA_NAMES = frozenset(("NSW", "IBRION", "ISIF", "ENCUT", "SIGMA", "LDAUU", "LDAUL"))
_HANDOFF_OUTCAR_ALL_NAMES = _OUTCAR_PARAMETER_NAMES | _HANDOFF_OUTCAR_EXTRA_NAMES
_HANDOFF_OUTCAR_ARRAY_NAMES = frozenset(("LDAUU", "LDAUL"))


def _safe_value(value: Any) -> Any:
    if type(value) is bool or value is None or type(value) is int or type(value) is str:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise invalid("non_finite")
        return value
    if isinstance(value, (list, tuple)):
        return [_safe_value(item) for item in value[:128]]
    if isinstance(value, dict):
        return {str(key): _safe_value(item) for key, item in list(value.items())[:128]}
    return str(value)[:128]


def _try_fast_context_incar(text: str) -> dict[str, Any] | None:
    """Fast native parser for plain INCAR syntax; returns None on complex syntax."""
    values: dict[str, Any] = {}
    for line in text.splitlines():
        clean = line.split("!", 1)[0].split("#", 1)[0]
        if _COMPLEX_INCAR_RE.search(clean) is not None:
            return None
        for item in clean.split(";"):
            key, separator, raw = item.partition("=")
            key = key.strip().upper()
            if not separator or key not in _PARAMETER_TAGS:
                continue
            token = raw.strip()
            if not token or key in values:
                return None
            parts = token.split()
            if key in _BOOLEAN_TAGS:
                if len(parts) != 1:
                    return None
                low = parts[0].lower()
                if low in _TRUE_TOKENS:
                    values[key] = True
                elif low in _FALSE_TOKENS:
                    values[key] = False
                else:
                    return None
            elif key in _INTEGER_TAGS:
                if len(parts) != 1 or _INT_TOKEN_RE.fullmatch(parts[0]) is None:
                    return None
                values[key] = int(parts[0])
            elif len(parts) == 1:
                part = parts[0]
                if _INT_TOKEN_RE.fullmatch(part) is not None:
                    values[key] = int(part)
                elif _NUMERIC_SCALAR.fullmatch(part) is not None:
                    values[key] = finite_number(part)
                elif _WORD_TOKEN_RE.fullmatch(part) is not None:
                    values[key] = part
                else:
                    return None
            else:
                parsed_list: list[int | float] = []
                for part in parts[:128]:
                    if _INT_TOKEN_RE.fullmatch(part) is not None:
                        parsed_list.append(int(part))
                    elif _NUMERIC_SCALAR.fullmatch(part) is not None:
                        parsed_list.append(finite_number(part))
                    else:
                        return None
                values[key] = parsed_list
    return values


def _parse_context_incar(text: str) -> dict[str, Any]:
    parsed = _try_fast_context_incar(text)
    if parsed is None:
        try:
            parsed = parse_incar_text(text)
        except ImportError:
            parsed = _parse_minimal_incar(text)
        except WorkbenchError as exc:
            if exc.code != ErrorCode.PLUGIN_DEPENDENCY_MISSING:
                raise
            parsed = _parse_minimal_incar(text)
    if not isinstance(parsed, dict):
        raise invalid("shape_mismatch", "INCAR parameters could not be decoded.")
    return {str(key).upper(): _safe_value(value) for key, value in parsed.items() if str(key).upper() in _PARAMETER_TAGS}


def _parse_minimal_incar(text: str) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for line in text.splitlines():
        clean = line.split("!", 1)[0].split("#", 1)[0]
        for item in clean.split(";"):
            key, separator, raw = item.partition("=")
            key = key.strip().upper()
            if not separator or key not in _PARAMETER_TAGS:
                continue
            token = raw.strip()
            if not token:
                continue
            parts = token.split()
            if key in _BOOLEAN_TAGS:
                values[key] = parts[0].lower() in {"t", ".true.", "true"}
            elif key in _INTEGER_TAGS:
                try:
                    values[key] = int(parts[0])
                except ValueError:
                    values[key] = token
            else:
                try:
                    values[key] = finite_number(parts[0]) if len(parts) == 1 else [finite_number(part) for part in parts[:128]]
                except WorkbenchError:
                    if any(_NUMERIC_SCALAR.fullmatch(part) for part in parts):
                        raise
                    values[key] = token[:128]
    return values


def _parse_xml(
    path: Path, budget: CallBudget, key: str, relative_path: str, *, projections: SpinorProjectionPage | None = None,
) -> tuple[dict[str, Any], dict[str, Any], list[int]]:
    return _parse_xml_impl(
        path,
        budget,
        key,
        relative_path,
        projections=projections,
        element_limit=_XML_ELEMENT_LIMIT,
        array_row_limit=_XML_ARRAY_ROW_LIMIT,
    )


def _parse_outcar(path: Path, budget: CallBudget, key: str, relative_path: str) -> tuple[dict[str, Any], dict[str, Any], list[int]]:
    versions: set[str] = set()
    unrecognized = 0
    marker_count = 0
    fermi: list[float] = []
    fermi_resolution_eV: float | None = None
    parameter_values: dict[str, Any] = {}
    parameter_first: dict[str, Any] = {}
    parameter_conflicts: set[str] = set()
    unsupported_flags: set[str] = set()
    invalid_flags: set[str] = set()
    handoff_distinct: dict[str, list[Any]] = {}
    handoff_latest: dict[str, Any] = {}
    convergence = OutcarConvergence()
    ionic_settings = OutcarIonicSettings()
    magnetization = OutcarMagnetization()
    nions: int | None = None
    with BoundedLineReader(path, budget, key, count_cr_lines=True) as reader:
        while (row := reader.readline()) is not None:
            text = row[2]
            reader.count_numbers(_numeric_tokens(text))
            version_bytes = row[1]
            if row[0] == 0 and version_bytes.startswith(b"\xef\xbb\xbf"):
                version_bytes = version_bytes[3:]
            line_versions, line_markers, line_unrecognized = _version_markers(version_bytes)
            versions.update(line_versions)
            marker_count += line_markers
            unrecognized += line_unrecognized
            if line_markers:
                convergence = OutcarConvergence()
                ionic_settings = OutcarIonicSettings()
            convergence.observe(text)
            ionic_settings.observe(text)
            if "e-fermi" in text.lower():
                fermi_match = _OUTCAR_FERMI.search(text)
                if fermi_match:
                    fermi_token = fermi_match.group(1)
                    fermi.append(finite_number(fermi_token))
                    fermi_resolution_eV = _printed_resolution(fermi_token)
            if "NIONS" in text:
                nmatch = _OUTCAR_NIONS_RE.search(text)
                if nmatch:
                    nions = positive_integer(nmatch.group(1), MAX_IONS)
            if "=" in text:
                for key_name, raw_value in iter_outcar_parameter_fields(
                    text, _HANDOFF_OUTCAR_ALL_NAMES, array_names=_HANDOFF_OUTCAR_ARRAY_NAMES
                ):
                    if key_name in _HANDOFF_OUTCAR_ALL_NAMES and key_name not in {"LORBIT", "LDAUTYPE", "NUPDOWN", "LHFCALC"}:
                        distinct = handoff_distinct.setdefault(key_name, [])
                        if len(distinct) < 32 and raw_value not in distinct:
                            distinct.append(raw_value)
                        handoff_latest[key_name] = raw_value
                    if key_name in _OUTCAR_PARAMETER_NAMES:
                        parsed_value = _parse_parameter_scalar(
                            key_name, raw_value if isinstance(raw_value, str) else " ".join(raw_value)
                        )
                        if key_name in _READER_EVIDENCE_KEYS:
                            if key_name in _READER_MODE_FLAGS:
                                state = _boolean_value(parsed_value)
                                if state is None:
                                    invalid_flags.add(key_name)
                                elif state:
                                    unsupported_flags.add(key_name)
                            comparable = _parameter_comparable(key_name, parsed_value)
                            if key_name in parameter_first and parameter_first[key_name] != comparable:
                                parameter_conflicts.add(key_name)
                            else:
                                parameter_first[key_name] = comparable
                            parameter_values[key_name] = parsed_value
                        elif key_name not in parameter_values:
                            parameter_values[key_name] = parsed_value
            if "magnetization" in text.lower() or "iteration" in text.lower() or "vasp." in text.lower() or "=" in text:
                for physical_line in text.split("\r"):
                    magnetization.observe(physical_line)
        source = reader.source_identity("OUTCAR", relative_path)
        stat = list(reader.before)

    parameter_values.update(ionic_settings.parameters)
    parameter_conflicts.update(ionic_settings.conflicts)
    return {
        "versions": sorted(versions),
        "version_marker_count": marker_count,
        "version_unrecognized_count": unrecognized,
        "fermi_energy_eV": fermi[-1] if fermi else None,
        "fermi_resolution_eV": fermi_resolution_eV,
        "fermi_observation_count": len(fermi),
        "parameters": parameter_values,
        "parameter_conflicts": sorted(parameter_conflicts),
        "unsupported_flags": sorted(unsupported_flags),
        "invalid_flags": sorted(invalid_flags),
        "electronic_converged": convergence.electronic,
        "ionic_reached_accuracy": convergence.ionic_accuracy,
        "completed": convergence.timing,
        "unfinished_iteration": convergence.unfinished_iteration,
        "magnetization": magnetization.result(),
        "nions": nions,
        "_handoff_raw": {"distinct": handoff_distinct, "latest": handoff_latest},
    }, source, stat


def _source_file(context: PluginContext, workspace_id: str, base: Path, name: str) -> tuple[Path, str] | None:
    # Reuse the existing VASP per-file guard with this reader's fixed allowlist.
    # This path never walks the calculation directory or invokes inspect().
    from .services import VaspService

    root = context.workspaces.get(workspace_id).root
    path = VaspService(context)._calculation_file(workspace_id, root, base, name)
    if path is None:
        return None
    relative = path.relative_to(root).as_posix()
    return path, relative


def _select_doscar_index(base: dict[str, Any], selector: dict[str, Any]) -> dict[str, Any]:
    selected = dict(base)
    view = selector.get("view")
    if view == "site":
        if not base["summary"]["projection_available"]:
            raise invalid("unsupported_layout", "DOSCAR contains no site-projected blocks.")
        site_index = selector.get("site_index")
        if type(site_index) is not int or not 1 <= site_index <= base["summary"]["ions"]:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index is outside the DOSCAR ion range.")
        site = base["site_indexes"].get(str(site_index))
        if site is None:
            raise invalid("shape_mismatch", "DOSCAR site projection index is incomplete.")
        if site["total_rows"] > MAX_RECORDS:
            raise invalid("record_limit", "DOSCAR site view exceeds the normalized-record limit.")
        selected["view"] = "site"
        selected["site_index"] = site_index
        selected["blocks"] = site["blocks"]
        selected["total_rows"] = site["total_rows"]
    else:
        selected["view"] = "total"
        selected["site_index"] = None
    return selected


def _select_procar_index(base: dict[str, Any], selector: dict[str, Any]) -> dict[str, Any]:
    selected = dict(base)
    site_index = selector.get("view_site_index")
    if site_index is None:
        if base["total_rows"] > MAX_RECORDS:
            raise invalid("record_limit", "PROCAR weights view exceeds the normalized-record limit.")
        return selected
    if type(site_index) is not int or not 1 <= site_index <= base["summary"]["nions"]:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index is outside the PROCAR ion range.")
    total_rows = len(base["blocks"]) * 2
    if total_rows > MAX_RECORDS:
        raise invalid("record_limit", "PROCAR site view exceeds the normalized-record limit.")
    selected["blocks"] = base["blocks"]
    selected["total_rows"] = total_rows
    summary = dict(base["summary"])
    summary["site_index"] = site_index
    selected["summary"] = summary
    return selected


class ElectronicService:
    """VASP-only reader service using exact allowlists and bounded output pages."""

    def __init__(self, context: PluginContext) -> None:
        self.context = context
        storage = context.temporary_storage
        budget = storage.get("_electronic_call_budget")
        if budget is None:
            budget = CallBudget(context.config.security.max_file_size_bytes)
            storage["_electronic_call_budget"] = budget
        self.budget: CallBudget = budget
        self.storage = storage
        self.reader_cache = storage.setdefault("_electronic_reader_indexes", {})
        self.file_cache = storage.setdefault("_electronic_parsed_context", {})
        self._cache_sizes: dict[tuple[str, str], int] = storage.setdefault("_electronic_cache_sizes", {})

    def _base(self, workspace_id: str, calculation_path: str) -> tuple[Path, str]:
        safe_relative_path(calculation_path, allow_root=True)
        base = self.context.workspaces.resolve(
            workspace_id, calculation_path, must_exist=True, must_be_dir=True, allow_root=True
        )
        root = self.context.workspaces.get(workspace_id).root
        relative = base.relative_to(root).as_posix() if base != root else "."
        if len(relative) > 512:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Calculation path is too long.")
        return base, relative

    def _text(self, workspace_id: str, base: Path, name: str) -> tuple[Any, dict[str, Any], list[int]] | None:
        resolved = _source_file(self.context, workspace_id, base, name)
        if resolved is None:
            return None
        path, relative = resolved
        key = f"{workspace_id}:{relative}"
        cached = self.file_cache.get(key)
        if cached is not None:
            verify_cached_file(path, {"stat": cached["stat"]})
            return cached["data"], cached["source"], cached["stat"]
        pieces: list[str] = []
        with BoundedLineReader(path, self.budget, key) as reader:
            while (row := reader.readline()) is not None:
                pieces.append(row[2] + "\n")
                reader.count_numbers(_numeric_tokens(row[2]))
                if reader.byte_count > 16 * 1024 * 1024:
                    raise invalid("record_limit", "A VASP context input exceeds its text allocation budget.")
            text = "".join(pieces)
            source = reader.source_identity(name, relative)
            stat = list(reader.before)
        if name == "INCAR":
            data: Any = _parse_context_incar(text)
        elif name == "POSCAR":
            _preflight_poscar(text)
            try:
                data = parse_structure_text(text, source_name="POSCAR").model_dump(mode="json")
            except MissingSpeciesError as exc:
                data = {"atom_count": exc.atom_count, "lattice": exc.lattice}
            except WorkbenchError:
                raise
            except ImportError:
                raise WorkbenchError(ErrorCode.PLUGIN_DEPENDENCY_MISSING, "pymatgen is required to parse POSCAR context.") from None
            except Exception:
                raise invalid("shape_mismatch", "POSCAR structure could not be parsed.") from None
            if data.get("atom_count", 0) > MAX_IONS:
                raise invalid("record_limit")
        elif name == "KPOINTS":
            try:
                data = parse_kpoints_text(text)
            except WorkbenchError:
                raise
            except Exception:
                raise invalid("shape_mismatch", "KPOINTS could not be parsed.") from None
            count = data.get("num_kpts")
            if type(count) is int and count > MAX_KPOINTS:
                raise invalid("record_limit")
            if len(data.get("endpoints", [])) > 256:
                raise invalid("record_limit")
        else:
            raise ValueError("Unexpected context input name")
        self._store_cache("file", self.file_cache, key, {"data": data, "source": source, "stat": stat})
        return data, source, stat

    def _xml(self, workspace_id: str, base: Path) -> tuple[dict[str, Any], dict[str, Any], list[int]] | None:
        resolved = _source_file(self.context, workspace_id, base, "vasprun.xml")
        if resolved is None:
            return None
        path, relative = resolved
        key = f"{workspace_id}:{relative}"
        cached = self.file_cache.get("xml:" + key)
        if cached is not None:
            verify_cached_file(path, {"stat": cached["stat"]})
            return cached["data"], cached["source"], cached["stat"]
        data, source, stat = _parse_xml(path, self.budget, key, relative)
        self._store_cache("file", self.file_cache, "xml:" + key, {"data": data, "source": source, "stat": stat})
        return data, source, stat

    def _outcar(self, workspace_id: str, base: Path) -> tuple[dict[str, Any], dict[str, Any], list[int]] | None:
        resolved = _source_file(self.context, workspace_id, base, "OUTCAR")
        if resolved is None:
            return None
        path, relative = resolved
        key = f"{workspace_id}:{relative}"
        cached = self.file_cache.get("outcar:" + key)
        if cached is not None:
            verify_cached_file(path, {"stat": cached["stat"]})
            return cached["data"], cached["source"], cached["stat"]
        data, source, stat = _parse_outcar(path, self.budget, key, relative)
        self._store_cache("file", self.file_cache, "outcar:" + key, {"data": data, "source": source, "stat": stat})
        return data, source, stat

    def _store_cache(self, bucket_name: str, target: dict[str, Any], key: str, entry: Any) -> None:
        size = cache_size(entry)
        existing_total = sum(self._cache_sizes.values()) - self._cache_sizes.get((bucket_name, key), 0)
        if existing_total + size > MAX_CACHE_BYTES:
            raise invalid("record_limit", "VASP owner temporary state exceeds its budget.")
        self._cache_sizes[(bucket_name, key)] = size
        target[key] = entry

    def _reader_evidence(
        self, workspace_id: str, base: Path
    ) -> tuple[int | None, int | None, int | None, list[dict[str, Any]], list[str]]:
        """Collect allow-listed request and execution parameters for native readers."""
        request_parameters: dict[str, Any] = {}
        execution_parameter_sets: list[dict[str, Any]] = []
        execution_sources: list[dict[str, Any]] = []
        source_files: list[dict[str, Any]] = []

        incar_result = self._text(workspace_id, base, "INCAR")
        if incar_result is not None:
            parameters, source, _ = incar_result
            request_parameters = parameters
            source_files.append(source)

        outcar_result = self._outcar(workspace_id, base)
        if outcar_result is not None:
            data, source, _ = outcar_result
            execution_parameter_sets.append(data.get("parameters", {}))
            execution_sources.append(source)
            source_files.append(source)
            if set(data.get("parameter_conflicts", ())) & _READER_EVIDENCE_KEYS:
                raise invalid("unsupported_layout", "OUTCAR contains conflicting electronic execution parameters.")
            if data.get("unsupported_flags") or data.get("invalid_flags"):
                raise invalid("unsupported_layout", "OUTCAR reports an unsupported or unresolved electronic mode.")

        xml_result = self._xml(workspace_id, base)
        if xml_result is not None:
            data, source, _ = xml_result
            execution_parameter_sets.append(data.get("parameters", {}))
            execution_sources.append(source)
            source_files.append(source)
            if set(data.get("parameter_conflicts", ())) & _READER_EVIDENCE_KEYS:
                raise invalid("unsupported_layout", "vasprun.xml contains conflicting electronic execution parameters.")
            if data.get("unsupported_flags") or data.get("invalid_flags"):
                raise invalid("unsupported_layout", "vasprun.xml reports an unsupported or unresolved electronic mode.")

        parameter_sets = [request_parameters, *execution_parameter_sets]
        if _unsupported_electronic_flags(*parameter_sets):
            raise invalid("unsupported_layout", "Execution or INCAR evidence indicates an unsupported electronic mode.")

        resolved: dict[str, int | None] = {}
        for name in ("ISPIN", "LORBIT"):
            values = [parameters[name] for parameters in parameter_sets if name in parameters]
            if any(type(value) is not int for value in values):
                raise invalid("unsupported_layout", f"Electronic parameter {name} is unresolved.")
            if len(set(values)) > 1:
                raise invalid("unsupported_layout", f"Electronic parameter {name} conflicts across request and execution evidence.")
            value = values[0] if values else None
            if name == "ISPIN" and value is not None and value not in {1, 2}:
                raise invalid("unsupported_layout", "Only collinear ISPIN=1 or ISPIN=2 is supported.")
            resolved[name] = value

        execution_ispin = next(
            (parameters["ISPIN"] for parameters in execution_parameter_sets if "ISPIN" in parameters),
            None,
        )
        execution_ispin_sources = [
            source["role"]
            for parameters, source in zip(execution_parameter_sets, execution_sources, strict=True)
            if "ISPIN" in parameters
        ]
        return (
            request_parameters.get("ISPIN"),
            execution_ispin,
            resolved["LORBIT"],
            source_files,
            execution_ispin_sources,
        )

    @staticmethod
    def _spin_evidence_payload(
        request_ispin: int | None,
        execution_ispin: int | None,
        execution_ispin_sources: list[str],
        file_ispin: int | None,
        file_evidence: str,
    ) -> dict[str, Any]:
        return {
            "incar_requested_ispin": request_ispin,
            "execution_ispin": execution_ispin,
            "execution_ispin_sources": execution_ispin_sources,
            "file_ispin_observed": file_ispin,
            "file_evidence": file_evidence,
        }

    @staticmethod
    def _require_execution_ispin(ispin: int | None) -> None:
        if ispin not in {1, 2}:
            raise invalid("unsupported_layout", "Numeric electronic views require execution ISPIN evidence in OUTCAR or vasprun.xml.")

    def _dataset_id(
        self,
        workspace_id: str,
        base: Path,
        relative: str,
        sources: list[dict[str, Any]],
        identity: dict[str, Any],
    ) -> str:
        root = self.context.workspaces.get(workspace_id).root
        identity_body = {
            "workspace_id": workspace_id,
            "workspace_root": str(root.resolve()),
            "calculation_path": relative,
            "sources": sorted(sources, key=lambda item: (item["role"], item["relative_path"])),
            "layout_version": LAYOUT_VERSION,
            "identity": identity,
        }
        return hashlib.sha256(json.dumps(identity_body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()

    def _dataset_index(
        self,
        *,
        workspace_id: str,
        base: Path,
        relative: str,
        file_name: str,
        view_key: str,
        selector: dict[str, Any],
        scan: Any,
        page_reader: Any,
        offset: int,
        limit: int,
        expected_id: str | None,
        source_files: list[dict[str, Any]],
        cache_selector: dict[str, Any] | None = None,
        scan_selector: dict[str, Any] | None = None,
        index_transform: Any | None = None,
        scan_offset: int | None = None,
        scan_limit: int | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
        resolved = _source_file(self.context, workspace_id, base, file_name)
        if resolved is None:
            raise invalid("missing_source", f"Required {file_name} input is missing.")
        path, relative_path = resolved
        cache_identity = selector if cache_selector is None else cache_selector
        cache_key = "|".join((workspace_id, relative, file_name, view_key, json.dumps(cache_identity, sort_keys=True)))
        cached = self.reader_cache.get(cache_key)
        result: dict[str, Any] | None = None
        if cached is not None:
            verify_cached_file(path, {"stat": cached["stat"]})
            base_index = cached
        else:
            result = scan(
                path,
                budget=self.budget,
                cache_key=f"{workspace_id}:{relative_path}",
                relative_path=relative_path,
                offset=offset if scan_offset is None else scan_offset,
                limit=limit if scan_limit is None else scan_limit,
                **(selector if scan_selector is None else scan_selector),
            )
            base_index = result["index"]
        index = index_transform(base_index, selector) if index_transform is not None else base_index
        all_sources = list(source_files)
        for source in base_index["source_files"]:
            if source not in all_sources:
                all_sources.append(source)
        dataset_id = self._dataset_id(workspace_id, base, relative, all_sources, {"view": view_key, **selector})
        index["dataset_id"] = dataset_id
        index["source_files"] = all_sources
        if cached is None:
            ensure_cache_budget(base_index)
            self._store_cache("reader", self.reader_cache, cache_key, base_index)
        if expected_id is not None and expected_id != dataset_id:
            raise invalid("source_changed", "The electronic dataset changed between pages.")
        if offset > 0 and expected_id is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Continuation pages require expected_id.")
        if result is not None and index_transform is None:
            rows = result["rows"]
        else:
            rows = page_reader(index, offset=offset, limit=limit)
        return index, rows, dataset_id

    @staticmethod
    def _validate_page(offset: int, limit: int, expected_id: str | None, *, max_limit: int = 256) -> None:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= max_limit:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Electronic page bounds are invalid.")
        if expected_id is not None and _SHA256_RE.fullmatch(expected_id) is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "expected_id must be a 64-character lowercase SHA-256.")
        if offset > 0 and expected_id is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Continuation pages require expected_id.")

    def _page(
        self,
        command: str,
        *,
        dataset_id: str,
        total_rows: int,
        offset: int,
        limit: int,
        rows: list[dict[str, Any]],
        source_files: list[dict[str, Any]],
        units: dict[str, str],
        extra_data: dict[str, Any] | None = None,
    ) -> ResultEnvelope:
        if offset > total_rows:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Page offset is beyond the available rows.")

        envelopes: dict[int, ResultEnvelope] = {}

        def build(count: int) -> ResultEnvelope:
            cached = envelopes.get(count)
            if cached is not None:
                return cached
            selected = rows[:count]
            data = {
                "dataset_id": dataset_id,
                "total_rows": total_rows,
                "offset": offset,
                "returned_rows": len(selected),
                "next_offset": offset + len(selected) if offset + len(selected) < total_rows else None,
                "rows": selected,
                "source_files": source_files,
                "units": units,
                "layout_version": LAYOUT_VERSION,
            }
            if extra_data:
                data.update(extra_data)
            envelope = ResultEnvelope.success(command, data)
            envelopes[count] = envelope
            return envelope

        def measure(count: int) -> int:
            return len(
                json.dumps(build(count).to_jsonable(), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            )

        if not rows:
            envelope = build(0)
            if measure(0) > PAGE_BYTES:
                raise invalid("record_limit", "Electronic page metadata exceeds the response budget.")
            return envelope

        fitted = pack_bounded_count(measure, len(rows), PAGE_BYTES)
        if fitted == 0:
            raise invalid("record_limit", "One electronic data row exceeds the response budget.")
        return build(fitted)

    def read_doscar(self, params: dict[str, Any]) -> ResultEnvelope:
        command = "vasp.read_doscar"
        view = params.get("view", "summary")
        site_index = params.get("site_index")
        if view not in {"summary", "total", "site"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "DOSCAR view is invalid.")
        if (view == "site") != (site_index is not None):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index is required only for the site view.")
        if view == "site" and (type(site_index) is not int or site_index < 1):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index must be a positive one-based integer.")
        offset, limit, expected_id = params.get("offset", 0), params.get("limit", 64), params.get("expected_id")
        self._validate_page(offset, limit, expected_id, max_limit=1024)
        workspace_id = params["workspace_id"]
        base, relative = self._base(workspace_id, params.get("calculation_path", "."))
        request_ispin, ispin, lorbit, evidence_sources, execution_ispin_sources = self._reader_evidence(
            workspace_id, base
        )
        if view == "summary":
            if offset:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Summary views do not accept page offsets.")
            index, _, dataset_id = self._dataset_index(
                workspace_id=workspace_id,
                base=base,
                relative=relative,
                file_name="DOSCAR",
                view_key="doscar",
                selector={"view": "summary", "ispin": ispin, "lorbit": lorbit},
                scan=scan_doscar,
                page_reader=read_doscar_page,
                offset=0,
                limit=0,
                expected_id=expected_id,
                source_files=evidence_sources,
                cache_selector={"ispin": ispin, "lorbit": lorbit},
                scan_selector={
                    "view": "total",
                    "site_index": None,
                    "ispin": ispin,
                    "lorbit": lorbit,
                    "allow_missing_ispin": True,
                },
                index_transform=lambda cached_index, _selector: dict(cached_index),
                scan_offset=0,
                scan_limit=0,
            )
            return ResultEnvelope.success(command, {
                **index["summary"], "dataset_id": dataset_id, "source_files": index["source_files"],
                "spin_evidence": self._spin_evidence_payload(
                    request_ispin,
                    ispin,
                    execution_ispin_sources,
                    index["summary"].get("ispin"),
                    "DOSCAR channel layout",
                ),
                "units": {"energy": "eV", "dos": "states/eV", "integrated_dos": "states"},
                "layout_version": LAYOUT_VERSION,
            })

        self._require_execution_ispin(ispin)
        index, rows, dataset_id = self._dataset_index(
            workspace_id=workspace_id,
            base=base,
            relative=relative,
            file_name="DOSCAR",
            view_key="doscar",
            selector={"view": view, "site_index": site_index, "ispin": ispin, "lorbit": lorbit},
            scan=scan_doscar,
            page_reader=read_doscar_page,
            offset=offset,
            limit=limit,
            expected_id=expected_id,
            source_files=evidence_sources,
            cache_selector={"ispin": ispin, "lorbit": lorbit},
            scan_selector={"view": "total", "site_index": None, "ispin": ispin, "lorbit": lorbit},
            index_transform=_select_doscar_index,
            scan_offset=0,
            scan_limit=0,
        )
        if view == "site" and site_index > index["summary"]["ions"]:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index exceeds the DOSCAR ion count.")
        if offset > index["total_rows"]:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Page offset is beyond the available rows.")
        units = {"energy_raw_eV": "eV"}
        if view == "site":
            units["pdos_states_per_eV"] = "states/eV"
        else:
            units.update({"dos_states_per_eV": "states/eV", "integrated_states": "states"})
        return self._page(command, dataset_id=dataset_id, total_rows=index["total_rows"], offset=offset, limit=limit,
                          rows=rows, source_files=index["source_files"], units=units)

    def read_eigenval(self, params: dict[str, Any]) -> ResultEnvelope:
        command = "vasp.read_eigenval"
        view = params.get("view", "summary")
        if view not in {"summary", "states"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "EIGENVAL view is invalid.")
        offset, limit, expected_id = params.get("offset", 0), params.get("limit", 64), params.get("expected_id")
        self._validate_page(offset, limit, expected_id)
        workspace_id = params["workspace_id"]
        base, relative = self._base(workspace_id, params.get("calculation_path", "."))
        request_ispin, ispin, _lorbit, evidence_sources, execution_ispin_sources = self._reader_evidence(
            workspace_id, base
        )
        if view == "summary":
            if offset:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Summary views do not accept page offsets.")
            result = self._dataset_index(workspace_id=workspace_id, base=base, relative=relative, file_name="EIGENVAL",
                view_key="states", selector={"ispin": ispin}, scan=scan_eigenval, page_reader=read_eigenval_page,
                offset=0, limit=1, expected_id=None, source_files=evidence_sources)
            index = result[0]
            summary_id = self._dataset_id(workspace_id, base, relative, index["source_files"], {"view": "summary", "file": "EIGENVAL"})
            if expected_id is not None and expected_id != summary_id:
                raise invalid("source_changed")
            return ResultEnvelope.success(command, {
                **index["summary"],
                "dataset_id": summary_id,
                "total_rows": index["total_rows"],
                "source_files": index["source_files"],
                "spin_evidence": self._spin_evidence_payload(
                    request_ispin,
                    ispin,
                    execution_ispin_sources,
                    index["summary"].get("header_ispin"),
                    "EIGENVAL first-line field 4",
                ),
                "units": {"energy": "eV", "occupation": "raw VASP occupation"},
                "layout_version": LAYOUT_VERSION,
            })
        self._require_execution_ispin(ispin)
        index, rows, dataset_id = self._dataset_index(workspace_id=workspace_id, base=base, relative=relative, file_name="EIGENVAL",
            view_key=view, selector={"ispin": ispin}, scan=scan_eigenval, page_reader=read_eigenval_page, offset=offset,
            limit=limit, expected_id=expected_id, source_files=evidence_sources)
        return self._page(command, dataset_id=dataset_id, total_rows=index["total_rows"], offset=offset, limit=limit, rows=rows,
            source_files=index["source_files"], units={"kx_fractional": "reciprocal lattice", "ky_fractional": "reciprocal lattice",
            "kz_fractional": "reciprocal lattice", "k_weight": "dimensionless", "energy_eV": "eV", "occupation_raw": "raw VASP occupation"})

    def read_procar(self, params: dict[str, Any]) -> ResultEnvelope:
        command = "vasp.read_procar"
        view = params.get("view", "summary")
        site_index = params.get("site_index")
        if view not in {"summary", "weights"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "PROCAR view is invalid.")
        if view == "summary" and site_index is not None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index is valid only for the weights view.")
        if site_index is not None and (type(site_index) is not int or site_index < 1):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index must be a positive one-based integer.")
        offset, limit, expected_id = params.get("offset", 0), params.get("limit", 64), params.get("expected_id")
        self._validate_page(offset, limit, expected_id)
        workspace_id = params["workspace_id"]
        base, relative = self._base(workspace_id, params.get("calculation_path", "."))
        request_ispin, ispin, _lorbit, evidence_sources, execution_ispin_sources = self._reader_evidence(
            workspace_id, base
        )
        if view == "summary":
            if offset:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Summary views do not accept page offsets.")
            index, _, _dataset_id = self._dataset_index(workspace_id=workspace_id, base=base, relative=relative,
                file_name="PROCAR", view_key="procar", selector={"ispin": ispin, "view_site_index": None},
                scan=scan_procar, page_reader=read_procar_page, offset=0, limit=0, expected_id=None,
                source_files=evidence_sources, cache_selector={"ispin": ispin},
                scan_selector={
                    "ispin": ispin,
                    "view_site_index": None,
                    "index_only": True,
                    "allow_missing_ispin": True,
                },
                index_transform=lambda cached_index, _selector: dict(cached_index), scan_offset=0, scan_limit=0,
            )
            summary_id = self._dataset_id(workspace_id, base, relative, index["source_files"], {"view": "summary", "file": "PROCAR"})
            if expected_id is not None and expected_id != summary_id:
                raise invalid("source_changed")
            return ResultEnvelope.success(command, {
                **index["summary"],
                "dataset_id": summary_id,
                "total_rows": index["total_rows"],
                "source_files": index["source_files"],
                "spin_evidence": self._spin_evidence_payload(
                    request_ispin,
                    ispin,
                    execution_ispin_sources,
                    index["summary"].get("ispin"),
                    "PROCAR spin-block layout",
                ),
                "units": {"weights": "dimensionless"},
                "layout_version": LAYOUT_VERSION,
            })
        self._require_execution_ispin(ispin)
        selector = {"ispin": ispin, "view_site_index": site_index}
        index, rows, dataset_id = self._dataset_index(workspace_id=workspace_id, base=base, relative=relative,
            file_name="PROCAR", view_key="procar", selector=selector, scan=scan_procar, page_reader=read_procar_page,
            offset=offset, limit=limit, expected_id=expected_id, source_files=evidence_sources,
            cache_selector={"ispin": ispin}, scan_selector={"ispin": ispin, "view_site_index": None, "index_only": True},
            index_transform=_select_procar_index, scan_offset=0, scan_limit=0)
        if site_index is not None and site_index > index["summary"]["nions"]:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index exceeds the PROCAR ion count.")
        return self._page(command, dataset_id=dataset_id, total_rows=index["total_rows"], offset=offset, limit=limit,
            rows=rows, source_files=index["source_files"], units={"k_weight": "dimensionless", "energy_eV": "eV",
            "occupation_raw": "raw VASP occupation", "orbital_weights": "dimensionless", "reported_total": "dimensionless"})

    def _site_magnetization_page(
        self, workspace_id: str, base: Path, relative: str, offset: int, limit: int, expected_id: str | None,
    ) -> ResultEnvelope:
        resolved = _source_file(self.context, workspace_id, base, "OUTCAR")
        if resolved is None:
            raise invalid("missing_source", "OUTCAR is required for the site_magnetization view.")
        path, source_path = resolved
        cache_key = f"site_mag:{workspace_id}:{relative}"
        cached = self.reader_cache.get(cache_key)
        if cached is not None:
            verify_cached_file(path, {"stat": cached["stat"]})
            vectors = cached["vectors"]
            angles = cached["angles"]
            sources = cached["sources"]
            dataset_id = cached["dataset_id"]
        else:
            with BoundedLineReader(path, self.budget, f"{workspace_id}:{source_path}", count_cr_lines=True) as reader:
                vectors, angles = read_site_magnetization(reader)
                sources = [reader.source_identity("OUTCAR", source_path)]
                stat = list(reader.before)
            dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": "site_magnetization"})
            self._store_cache(
                "reader",
                self.reader_cache,
                cache_key,
                {
                    "vectors": vectors,
                    "angles": angles,
                    "sources": sources,
                    "dataset_id": dataset_id,
                    "stat": stat,
                },
            )
        if expected_id is not None and expected_id != dataset_id:
            raise invalid("source_changed")
        rows = [
            {"site_index": index + 1, "magnetization_vector_muB": vector}
            for index, vector in enumerate(vectors[offset:offset + limit], start=offset)
        ]
        return self._page(
            "vasp.read_electronic_context", dataset_id=dataset_id, total_rows=len(vectors),
            offset=offset, limit=limit, rows=rows, source_files=clone_jsonable(sources),
            units={"magnetization_vector_muB": "muB/site"},
            extra_data={"magnetization_vector_basis": "vasp_spinor", "spin_axis_euler_angles_rad": list(angles) if isinstance(angles, list) else angles},
        )

    def _spinor_projection_page(
        self, workspace_id: str, base: Path, relative: str, offset: int, limit: int, expected_id: str | None,
    ) -> ResultEnvelope:
        resolved = _source_file(self.context, workspace_id, base, "vasprun.xml")
        if resolved is None:
            raise invalid("missing_source", "vasprun.xml is required for the spinor_projections view.")
        path, source_path = resolved
        cache_key = f"spinor:{workspace_id}:{relative}"
        cached = self.reader_cache.get(cache_key)
        if (
            cached is not None
            and cached["offset"] <= offset
            and offset + limit <= cached["offset"] + cached["limit"]
        ):
            verify_cached_file(path, {"stat": cached["stat"]})
            dataset_id = cached["dataset_id"]
            if expected_id is not None and expected_id != dataset_id:
                raise invalid("source_changed")
            rel_start = offset - cached["offset"]
            rows = clone_jsonable(cached["rows"][rel_start:rel_start + limit])
            return self._page(
                "vasp.read_electronic_context", dataset_id=dataset_id, total_rows=cached["total_rows"],
                offset=offset, limit=limit, rows=rows, source_files=clone_jsonable(cached["sources"]),
                units={"orbital_projections": "dimensionless"}, extra_data=clone_jsonable(cached["metadata"]),
            )
        projections = SpinorProjectionPage(offset, limit)
        _, source, stat = _parse_xml(path, self.budget, f"{workspace_id}:{source_path}", source_path, projections=projections)
        sources = [source]
        dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": "spinor_projections"})
        rows, metadata = projections.result()
        self._store_cache(
            "reader",
            self.reader_cache,
            cache_key,
            {
                "offset": offset,
                "limit": limit,
                "total_rows": projections.total_rows,
                "rows": rows,
                "metadata": metadata,
                "sources": sources,
                "dataset_id": dataset_id,
                "stat": stat,
            },
        )
        if expected_id is not None and expected_id != dataset_id:
            raise invalid("source_changed")
        return self._page(
            "vasp.read_electronic_context", dataset_id=dataset_id, total_rows=projections.total_rows,
            offset=offset, limit=limit, rows=clone_jsonable(rows), source_files=clone_jsonable(sources),
            units={"orbital_projections": "dimensionless"}, extra_data=clone_jsonable(metadata),
        )

    def read_context(self, params: dict[str, Any]) -> ResultEnvelope:
        command = "vasp.read_electronic_context"
        view = params.get("view", "summary")
        if view not in {"summary", "sites", "kpath", "site_magnetization", "spinor_projections"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Electronic context view is invalid.")
        offset, limit, expected_id = params.get("offset", 0), params.get("limit", 64), params.get("expected_id")
        self._validate_page(offset, limit, expected_id)
        workspace_id = params["workspace_id"]
        base, relative = self._base(workspace_id, params.get("calculation_path", "."))
        if view == "site_magnetization":
            return self._site_magnetization_page(workspace_id, base, relative, offset, limit, expected_id)
        if view == "spinor_projections":
            return self._spinor_projection_page(workspace_id, base, relative, offset, limit, expected_id)
        cache_key = "|".join((workspace_id, relative, view))
        cached = self.file_cache.get("context:" + cache_key)
        if cached is not None:
            for name, signature in cached["stats"].items():
                resolved = _source_file(self.context, workspace_id, base, name)
                if resolved is None:
                    raise invalid("source_changed")
                verify_cached_file(resolved[0], {"stat": signature})
            payload = cached["payload"]
            if view == "summary":
                if offset:
                    raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Summary views do not accept page offsets.")
                if expected_id is not None and expected_id != payload["dataset_id"]:
                    raise invalid("source_changed")
                return _summary_result(command, clone_jsonable(payload))
            if expected_id is not None and expected_id != payload["dataset_id"]:
                raise invalid("source_changed")
            return self._page(command, dataset_id=payload["dataset_id"], total_rows=payload["total_rows"], offset=offset,
                limit=limit, rows=clone_jsonable(payload["rows"][offset:offset + limit]), source_files=clone_jsonable(payload["source_files"]), units=clone_jsonable(payload["units"]),
                extra_data={"coordinate_system": payload["coordinate_system"], "points_per_segment": payload["points_per_segment"]}
                if view == "kpath" else None)

        used_names = {"sites": ("POSCAR",), "kpath": ("KPOINTS",), "summary": ("POSCAR", "INCAR", "KPOINTS", "OUTCAR", "vasprun.xml")}[view]
        sources: list[dict[str, Any]] = []
        stats: dict[str, list[int]] = {}
        parsed: dict[str, Any] = {}
        for name in used_names:
            if name == "vasprun.xml":
                value = self._xml(workspace_id, base)
                if value is None:
                    continue
                parsed[name], source, stats[name] = value
            elif name == "OUTCAR":
                value = self._outcar(workspace_id, base)
                if value is None:
                    continue
                parsed[name], source, stats[name] = value
            else:
                value = self._text(workspace_id, base, name)
                if value is None:
                    continue
                parsed[name], source, stats[name] = value
            sources.append(source)

        if not sources:
            raise invalid("missing_source", "No declared VASP electronic-context source files were found.")
        if "POSCAR" in parsed:
            parsed["_structure"] = parsed["POSCAR"]
        if "INCAR" in parsed:
            parsed["_incar"] = parsed["INCAR"]
        if "KPOINTS" in parsed:
            parsed["_kpoints"] = parsed["KPOINTS"]

        if view == "sites":
            structure = parsed.get("_structure")
            if not structure:
                raise invalid("missing_source", "POSCAR is required for the sites view.")
            if not structure.get("species"):
                raise invalid("unsupported_layout", "POSCAR does not provide reliable site element labels.")
            rows = [
                {"site_index": index, "element": species, "fractional_coordinates": coordinates}
                for index, (species, coordinates) in enumerate(zip(structure["species"], structure["fractional_coordinates"], strict=True), start=1)
            ]
            dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": view})
            payload = {"dataset_id": dataset_id, "total_rows": len(rows), "rows": rows, "source_files": sources, "units": {"fractional_coordinates": "fractional"}, "layout_version": LAYOUT_VERSION}
            self._store_cache("file", self.file_cache, "context:" + cache_key, {"payload": payload, "stats": stats})
            if expected_id is not None and expected_id != dataset_id:
                raise invalid("source_changed")
            return self._page(command, dataset_id=dataset_id, total_rows=len(rows), offset=offset, limit=limit, rows=clone_jsonable(rows[offset:offset + limit]), source_files=clone_jsonable(sources), units=dict(payload["units"]))
        if view == "kpath":
            kpoints = parsed.get("_kpoints")
            if not kpoints:
                raise invalid("missing_source", "KPOINTS is required for the kpath view.")
            rows = kpoints.get("endpoints", [])
            dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": view})
            payload = {"dataset_id": dataset_id, "total_rows": len(rows), "rows": rows, "source_files": sources,
                       "units": {"coordinates": kpoints.get("coord_type") or "reciprocal"}, "layout_version": LAYOUT_VERSION,
                       "coordinate_system": kpoints.get("coord_type"), "points_per_segment": kpoints.get("num_kpts")}
            self._store_cache("file", self.file_cache, "context:" + cache_key, {"payload": payload, "stats": stats})
            if expected_id is not None and expected_id != dataset_id:
                raise invalid("source_changed")
            return self._page(command, dataset_id=dataset_id, total_rows=len(rows), offset=offset, limit=limit,
                rows=clone_jsonable(rows[offset:offset + limit]), source_files=clone_jsonable(sources), units=dict(payload["units"]),
                extra_data={"coordinate_system": payload["coordinate_system"], "points_per_segment": payload["points_per_segment"]})

        incar = parsed.get("_incar", {})
        xml = parsed.get("vasprun.xml", {})
        outcar = parsed.get("OUTCAR", {})
        magnetization = outcar.get("magnetization") or {}
        structure = parsed.get("_structure")
        versions = sorted(set(outcar.get("versions", [])) | set(xml.get("versions", [])))
        if len(versions) > 1:
            version_status = "conflicting"
        elif outcar.get("version_unrecognized_count", 0) or xml.get("version_unrecognized_count", 0):
            version_status = "unresolved"
        elif not versions:
            version_status = "missing"
        elif versions[0] in SUPPORTED_VASP_VERSIONS:
            version_status = "observed_supported"
        else:
            version_status = "unsupported"
        parameter_keys = sorted(set(incar) | set(xml.get("parameters", {})) | set(outcar.get("parameters", {})))
        parameter_evidence = {
            name: {
                "incar_request": incar.get(name),
                "xml_reported": xml.get("parameters", {}).get(name),
                "outcar_reported": outcar.get("parameters", {}).get(name),
                "source_agreement": _agreement(
                    [value for value in (incar.get(name), xml.get("parameters", {}).get(name), outcar.get("parameters", {}).get(name)) if value is not None],
                    name,
                ),
            }
            for name in parameter_keys
        }
        actual_parameters = {**outcar.get("parameters", {}), **xml.get("parameters", {})}
        nions = outcar.get("nions") or (structure.get("atom_count") if structure else None)
        timing = outcar.get("completed") is True
        allow_fallback = allow_companion_convergence(outcar, timing)
        electronic, electronic_conflict = convergence_from_flags(
            outcar.get("electronic_converged"), xml.get("converged_electronic"), allow_xml_fallback=allow_fallback,
        )
        conflicts = ["electronic"] if electronic_conflict else []
        ionic, ionic_conflict, _ = ionic_convergence_from_evidence(
            incar, outcar, xml, outcar_reached_accuracy=outcar.get("ionic_reached_accuracy"),
            allow_fallback=allow_fallback,
        )
        if ionic_conflict:
            conflicts.append("ionic")
        completed = ConvergenceStatus.CONVERGED if timing else ConvergenceStatus.UNKNOWN
        fermi_observations = []
        if outcar.get("fermi_energy_eV") is not None:
            fermi_observations.append({
                "source": "OUTCAR", "energy_eV": outcar["fermi_energy_eV"],
                "resolution_eV": outcar.get("fermi_resolution_eV"),
                "observation_count": outcar["fermi_observation_count"],
            })
        if xml.get("fermi_energy_eV") is not None:
            fermi_observations.append({
                "source": "vasprun.xml", "energy_eV": xml["fermi_energy_eV"],
                "resolution_eV": xml.get("fermi_resolution_eV"),
                "observation_count": xml["fermi_observation_count"],
            })
        execution_parameter_conflicts = (
            set(outcar.get("parameter_conflicts", [])) | set(xml.get("parameter_conflicts", []))
        )
        for name in parameter_keys:
            xml_value = xml.get("parameters", {}).get(name)
            outcar_value = outcar.get("parameters", {}).get(name)
            if (xml_value is not None and outcar_value is not None
                    and _agreement([xml_value, outcar_value], name) == "conflict"):
                execution_parameter_conflicts.add(name)
        summary = {
            "workspace_id": workspace_id,
            "calculation_path": relative,
            "version_evidence": {
                "status": version_status,
                "reported_versions": versions,
                "outcar_marker_count": outcar.get("version_marker_count", 0),
                "outcar_unrecognized_count": outcar.get("version_unrecognized_count", 0),
                "xml_unrecognized_count": xml.get("version_unrecognized_count", 0),
            },
            "nions": nions,
            "parameters": {"requested": incar, "reported": actual_parameters, "evidence": parameter_evidence},
            "lattice": structure.get("lattice") if structure else None,
            "formula": structure.get("formula") if structure else None,
            "electronic_fermi_observations": fermi_observations,
            "convergence": {
                "electronic": electronic.value,
                "ionic": ionic.value,
                "completed": completed.value,
                "evidence_conflicts": conflicts,
            },
            "execution_parameter_conflicts": sorted(execution_parameter_conflicts),
            "total_magnetization_muB_per_cell": magnetization.get("total_magnetization_muB"),
            "total_magnetization_vector_muB_per_cell": magnetization.get("total_magnetization_vector_muB"),
            "magnetization_vector_basis": magnetization.get("magnetization_vector_basis"),
            "kpoints": parsed.get("_kpoints", {}).get("style") if parsed.get("_kpoints") else None,
            "source_files": sources,
            "units": {"energy": "eV", "lattice": "angstrom", "coordinates": "fractional", "magnetization": "muB/cell"},
            "layout_version": LAYOUT_VERSION,
        }
        dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": "summary"})
        summary["dataset_id"] = dataset_id
        self._store_cache("file", self.file_cache, "context:" + cache_key, {"payload": summary, "stats": stats})
        if expected_id is not None and expected_id != dataset_id:
            raise invalid("source_changed")
        if offset:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Summary views do not accept page offsets.")
        return _summary_result(command, clone_jsonable(summary))


def _summary_result(command: str, summary: dict[str, Any]) -> ResultEnvelope:
    if summary["formula"] is None and any(source["role"] == "POSCAR" for source in summary["source_files"]):
        return ResultEnvelope(
            command=command, status=Status.PARTIAL, data=summary,
            warnings=["POSCAR has no reliable element labels. The chemical formula is unavailable."],
        )
    return ResultEnvelope.success(command, summary)


def _agreement(values: list[Any], parameter: str | None = None) -> str:
    if not values:
        return "unknown"
    if parameter in _BOOLEAN_TAGS:
        logical_values = [_boolean_value(value) for value in values]
        valid_values = [value for value in logical_values if value is not None]
        if len(set(valid_values)) > 1:
            return "conflict"
        if len(valid_values) != len(values):
            return "unknown"
        if len(values) == 1:
            return "single_source"
        return "agree"
    comparable = [_parameter_comparable(parameter, value) for value in values]
    first = comparable[0]
    if all(value == first for value in comparable[1:]):
        return "agree" if len(values) > 1 else "single_source"
    numeric = all(type(value) in {int, float} for value in values)
    if numeric and max(float(value) for value in values) - min(float(value) for value in values) <= 1e-8:
        return "agree"
    return "conflict"


def _unsupported_electronic_flags(*parameter_sets: dict[str, Any]) -> bool:
    for parameters in parameter_sets:
        for key in _READER_MODE_FLAGS:
            if key in parameters and _boolean_value(parameters[key]) is not False:
                return True
        ispin = parameters.get("ISPIN")
        if ispin is not None and (type(ispin) is not int or ispin not in {1, 2}):
            return True
    return False

def _preflight_poscar(text: str) -> None:
    lines = text.splitlines()
    if len(lines) < 8:
        raise invalid("shape_mismatch", "POSCAR is truncated.")
    candidate = lines[5].split()
    if all(_DIGITS_RE.fullmatch(token) for token in candidate):
        counts = candidate
    else:
        counts = lines[6].split()
    if not counts or len(counts) > MAX_IONS:
        raise invalid("record_limit")
    values = [positive_integer(token, MAX_IONS) for token in counts]
    if sum(values) > MAX_IONS:
        raise invalid("record_limit")


def read_electronic_context(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_context(params)


def read_doscar(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_doscar(params)


def read_eigenval(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_eigenval(params)


def read_procar(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_procar(params)


__all__ = ["ElectronicService", "read_doscar", "read_eigenval", "read_procar", "read_electronic_context"]
