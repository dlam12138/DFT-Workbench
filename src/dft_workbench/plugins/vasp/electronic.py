"""Public VASP electronic readers and bounded calculation context."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import xml.sax
from pathlib import Path
from typing import Any
from xml.sax.handler import ContentHandler, feature_external_ges, feature_external_pes, property_lexical_handler

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ConvergenceStatus, ResultEnvelope
from ...core.security import safe_relative_path
from .comparison_policy import SUPPORTED_VASP_VERSIONS
from .parser.doscar import _printed_resolution, read_doscar_page, scan_doscar
from .parser.eigenval import read_eigenval_page, scan_eigenval
from .parser.electronic_common import (
    MAX_CACHE_BYTES,
    MAX_IONS,
    MAX_KPOINTS,
    MAX_RECORDS,
    MAX_VALUES_PER_CALL,
    BoundedLineReader,
    CallBudget,
    cache_size,
    ensure_cache_budget,
    file_stat_identity,
    finite_number,
    invalid,
    iter_outcar_parameter_fields,
    positive_integer,
    verify_cached_file,
)
from .parser.inputs import parse_incar_text, parse_kpoints_text, parse_structure_text
from .parser.outcar import _NUMBER_ELECTRON_RE, _version_markers, is_safe_version_token
from .parser.procar import read_procar_page, scan_procar

LAYOUT_VERSION = "vasp-electronic-native-v1"
PAGE_BYTES = 192 * 1024
_NUMBER = re.compile(r"(?<![A-Za-z_])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?", re.ASCII)
_OUTCAR_FERMI = re.compile(r"E-fermi\s*:\s*(\S+)", re.IGNORECASE)
_OUTCAR_ELECTRONIC_SUCCESS = re.compile(r"\bEDIFF\s+is\s+reached\b", re.IGNORECASE)
_OUTCAR_ELECTRONIC_FAILURE = re.compile(r"\baborting\s+loop\s+because\s+NELM\s+was\s+reached\b", re.IGNORECASE)
_OUTCAR_PARAMETER_NAMES = frozenset((
    "ISPIN", "LORBIT", "ICHARG", "ISMEAR", "NSW", "IBRION", "LSORBIT", "LNONCOLLINEAR", "LHFCALC",
    "GGA", "METAGGA", "LDAU", "LDAUTYPE", "NUPDOWN",
))
_NUMERIC_SCALAR = re.compile(r"[-+]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?|nan|inf(?:inity)?)\Z", re.IGNORECASE | re.ASCII)
_PARAMETER_TAGS = {
    "ISPIN", "LSORBIT", "LNONCOLLINEAR", "LORBIT", "LHFCALC", "ICHARG", "ISMEAR", "SIGMA", "NSW",
    "IBRION", "NELECT", "ENCUT", "GGA", "METAGGA", "LDAU", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "NUPDOWN",
    "LASPH", "PREC", "EDIFF", "EDIFFG", "MAGMOM", "LMAXMIX",
}
_BOOLEAN_TAGS = {"LSORBIT", "LNONCOLLINEAR", "LHFCALC", "LDAU", "LASPH"}
_INTEGER_TAGS = {"ISPIN", "LORBIT", "ICHARG", "ISMEAR", "NSW", "IBRION", "LDAUTYPE", "LMAXMIX"}
_READER_MODE_FLAGS = {"LSORBIT", "LNONCOLLINEAR", "LHFCALC"}
_READER_EVIDENCE_KEYS = _READER_MODE_FLAGS | {
    "ISPIN", "LORBIT", "GGA", "METAGGA", "LDAU", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "NUPDOWN",
}


def _boolean_value(value: Any) -> bool | None:
    if type(value) is bool:
        return value
    if type(value) is str:
        token = value.strip().lower().rstrip(",;")
        if token in {"t", ".true.", "true"}:
            return True
        if token in {"f", ".false.", "false"}:
            return False
    return None


def _parameter_comparable(name: str | None, value: Any) -> Any:
    if name in {"GGA", "METAGGA"} and isinstance(value, str):
        return value.casefold()
    if name not in _BOOLEAN_TAGS:
        return value
    boolean = _boolean_value(value)
    if boolean is not None:
        return ("logical", boolean)
    return ("invalid_logical", type(value), value)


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


def _parse_context_incar(text: str) -> dict[str, Any]:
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


def _numeric_tokens(text: str) -> int:
    return len(_NUMBER.findall(text))


class _LimitedXmlHandler(ContentHandler):
    def __init__(self) -> None:
        super().__init__()
        self.path: list[str] = []
        self.depth = 0
        self.elements = 0
        self.active: tuple[str, str] | None = None
        self.content: list[str] = []
        self.selected: dict[str, list[str]] = {}
        self.observation_counts: dict[str, int] = {}
        self.distinct_versions: set[str] = set()
        self.version_unrecognized_count = 0
        self.numeric_values = 0
        self.parameter_first: dict[str, Any] = {}
        self.parameter_conflicts: set[str] = set()
        self.unsupported_flags: set[str] = set()
        self.invalid_flags: set[str] = set()

    def startElement(self, name: str, attrs: Any) -> None:
        self.depth += 1
        self.elements += 1
        if self.depth > 64 or self.elements > 1_000_000:
            raise invalid("record_limit", "vasprun.xml exceeds its XML depth or element budget.")
        self.path.append(name.rsplit("}", 1)[-1])
        tag = self.path[-1]
        attr_name = str(attrs.get("name", ""))
        if self.active == ("version", "version"):
            self.version_unrecognized_count += 1
            self.active = None
            self.content = []
        if attr_name == "version" and self.path == ["modeling", "generator", "i"]:
            self.active = ("version", "version")
            self.content = []
        elif tag == "i" and attr_name == "efermi":
            self.active = ("efermi", "efermi")
            self.content = []
        elif tag == "i" and attr_name in _PARAMETER_TAGS and "parameters" in self.path[:-1]:
            self.active = ("parameter", attr_name.upper())
            self.content = []
        elif tag == "i" and attr_name in {"converged_electronic", "converged_ionic"}:
            self.active = ("flag", attr_name)
            self.content = []

    def characters(self, content: str) -> None:
        if self.active is not None:
            if sum(map(len, self.content)) + len(content) > 4096:
                raise invalid("record_limit", "A selected vasprun.xml value exceeds its text budget.")
            self.content.append(content)

    def endElement(self, name: str) -> None:
        tag = name.rsplit("}", 1)[-1]
        if self.active is not None and self.path and self.path[-1] == tag:
            kind, key = self.active
            value = "".join(self.content)
            if kind == "version":
                value = value.strip(" \t\r\n")
                if is_safe_version_token(value):
                    self.distinct_versions.add(value)
                    if len(self.distinct_versions) > 16:
                        raise invalid("record_limit", "vasprun.xml contains too many distinct version values.")
                else:
                    self.version_unrecognized_count += 1
            elif (value := value.strip()) or (kind == "parameter" and key in _READER_MODE_FLAGS):
                selected_key = kind + ":" + key
                if kind == "efermi":
                    finite_number(value)
                elif kind in {"parameter", "flag"}:
                    parsed_value = (
                        _parse_parameter_scalar(key, value)
                        if kind == "parameter"
                        else _parse_scalar(value)
                    )
                    if kind == "parameter" and key in _READER_EVIDENCE_KEYS:
                        if key in _READER_MODE_FLAGS:
                            state = _boolean_value(parsed_value)
                            if state is None:
                                self.invalid_flags.add(key)
                            elif state:
                                self.unsupported_flags.add(key)
                        comparable = _parameter_comparable(key, parsed_value)
                        if key in self.parameter_first and self.parameter_first[key] != comparable:
                            self.parameter_conflicts.add(key)
                        else:
                            self.parameter_first[key] = comparable
                values = self.selected.setdefault(selected_key, [])
                if len(values) < 2:
                    values.append(value)
                else:
                    values[-1] = value
                self.observation_counts[selected_key] = self.observation_counts.get(selected_key, 0) + 1
                self.numeric_values += _numeric_tokens(value)
                if self.numeric_values > MAX_VALUES_PER_CALL:
                    raise invalid("record_limit", "vasprun.xml exceeds the per-call numeric-value budget.")
            self.active = None
            self.content = []
        if self.path:
            self.path.pop()
        self.depth -= 1


class _RejectDtd:
    def startDTD(self, name: str, public_id: str | None, system_id: str | None) -> None:
        raise invalid("unsupported_layout", "vasprun.xml DTD and entity declarations are not allowed.")

    def endDTD(self) -> None:
        return None

    def comment(self, text: str) -> None:
        return None

    def startCDATA(self) -> None:
        return None

    def endCDATA(self) -> None:
        return None


def _parse_xml(path: Path, budget: CallBudget, key: str, relative_path: str) -> tuple[dict[str, Any], dict[str, Any], list[int]]:
    signature = budget.register(key, path)
    parser = xml.sax.make_parser()
    handler = _LimitedXmlHandler()
    parser.setContentHandler(handler)
    for feature in (feature_external_ges, feature_external_pes):
        try:
            parser.setFeature(feature, False)
        except (xml.sax.SAXNotRecognizedException, xml.sax.SAXNotSupportedException):
            pass
    try:
        parser.setProperty(property_lexical_handler, _RejectDtd())
    except (xml.sax.SAXNotRecognizedException, xml.sax.SAXNotSupportedException):
        raise invalid("unsupported_layout", "The XML parser cannot enforce the required DTD restriction.") from None
    digest = hashlib.sha256()
    size = 0
    rolling = b""
    try:
        with path.open("rb") as handle:
            opened = os_fstat_signature(handle)
            while chunk := handle.read(64 * 1024):
                size += len(chunk)
                if size > signature[0] or size > budget.max_file_bytes:
                    raise invalid("source_changed", "vasprun.xml grew during the read.")
                digest.update(chunk)
                check = (rolling + chunk).lower()
                if b"<!doctype" in check or b"<!entity" in check:
                    raise invalid("unsupported_layout", "vasprun.xml DTD and entity declarations are not allowed.")
                rolling = check[-16:]
                parser.feed(chunk)
            parser.close()
            after = os_fstat_signature(handle)
    except WorkbenchError:
        budget.add_values(handler.numeric_values)
        raise
    except (OSError, xml.sax.SAXException, UnicodeError):
        budget.add_values(handler.numeric_values)
        raise invalid("shape_mismatch", "vasprun.xml is malformed or unreadable.") from None
    current = file_stat_identity(path)
    if tuple(current) != signature or tuple(after) != signature or tuple(opened) != signature:
        raise invalid("source_changed", "vasprun.xml changed while it was being read.")
    budget.add_values(handler.numeric_values)
    selected = handler.selected
    fermi_values = selected.get("efermi:efermi", [])
    xml_versions = sorted(handler.distinct_versions)
    params: dict[str, Any] = {}
    for key_name in _PARAMETER_TAGS:
        values = selected.get("parameter:" + key_name, [])
        if values:
            params[key_name] = _parse_parameter_scalar(key_name, values[-1])
    flags = {}
    for key_name in ("converged_electronic", "converged_ionic"):
        values = selected.get("flag:" + key_name, [])
        if values:
            flags[key_name] = _parse_scalar(values[-1])
    efermi = [finite_number(item) for item in fermi_values[-1:]]
    xml_data = {
        "version": xml_versions[0] if len(xml_versions) == 1 else None,
        "versions": xml_versions,
        "version_unrecognized_count": handler.version_unrecognized_count,
        "parameters": params,
        "parameter_conflicts": sorted(handler.parameter_conflicts),
        "unsupported_flags": sorted(handler.unsupported_flags),
        "invalid_flags": sorted(handler.invalid_flags),
        "fermi_energy_eV": efermi[-1] if efermi else None,
        "fermi_resolution_eV": _printed_resolution(fermi_values[-1]) if fermi_values else None,
        "fermi_observation_count": handler.observation_counts.get("efermi:efermi", 0),
        "converged_electronic": flags.get("converged_electronic"),
        "converged_ionic": flags.get("converged_ionic"),
    }
    source = {"relative_path": relative_path, "role": "vasprun.xml", "size_bytes": size, "sha256": digest.hexdigest()}
    return xml_data, source, list(signature)


def os_fstat_signature(handle: Any) -> list[int]:

    stat = os.fstat(handle.fileno())
    return [
        stat.st_size,
        stat.st_mtime_ns,
        getattr(stat, "st_ino", 0),
        getattr(stat, "st_dev", 0),
    ]


def _parse_scalar(value: str) -> Any:
    text = value.strip()
    low = text.lower()
    if low in {"true", ".true."}:
        return True
    if low in {"false", ".false."}:
        return False
    fields = text.split()
    if len(fields) > 1:
        out: list[Any] = []
        for field in fields:
            if re.fullmatch(r"[-+]?\d+", field):
                out.append(int(field))
            elif _NUMERIC_SCALAR.fullmatch(field):
                out.append(finite_number(field))
            else:
                try:
                    out.append(finite_number(field))
                except WorkbenchError:
                    return text[:128]
        return out[:128]
    if re.fullmatch(r"[-+]?\d+", text):
        try:
            return int(text)
        except ValueError:
            pass
    if _NUMERIC_SCALAR.fullmatch(text):
        return finite_number(text)
    try:
        return finite_number(text)
    except WorkbenchError:
        return text[:128]


def _parse_parameter_scalar(name: str, value: str) -> Any:
    parsed = _parse_scalar(value)
    if name in _BOOLEAN_TAGS:
        boolean = _boolean_value(parsed)
        if boolean is not None:
            return boolean
    return parsed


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
    electronic_converged: bool | None = None
    reached_accuracy = False
    timing = False
    magnetization: float | None = None
    electron_count_magnetization: float | None = None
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
            fermi_match = _OUTCAR_FERMI.search(text)
            if fermi_match:
                fermi_token = fermi_match.group(1)
                fermi.append(finite_number(fermi_token))
                fermi_resolution_eV = _printed_resolution(fermi_token)
            events = [
                (match.start(), True)
                for match in _OUTCAR_ELECTRONIC_SUCCESS.finditer(text)
            ]
            events.extend(
                (match.start(), False)
                for match in _OUTCAR_ELECTRONIC_FAILURE.finditer(text)
            )
            for _, state in sorted(events):
                electronic_converged = state
            if "reached required accuracy" in text.lower():
                reached_accuracy = True
            if "general timing and accounting informations" in text.lower():
                timing = True
            nmatch = re.search(r"\bNIONS\s*=\s*(\d+)", text, re.IGNORECASE)
            if nmatch:
                nions = positive_integer(nmatch.group(1), MAX_IONS)
            for key_name, raw_value in iter_outcar_parameter_fields(text, _OUTCAR_PARAMETER_NAMES):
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
            mag_match = re.search(r"total magnetization\s*=\s*(\S+)", text, re.IGNORECASE)
            if mag_match:
                magnetization = finite_number(mag_match.group(1))
            number_match = _NUMBER_ELECTRON_RE.search(text)
            if number_match and not text[number_match.end():].strip():
                electron_count_magnetization = finite_number(number_match.group(2))
        source = reader.source_identity("OUTCAR", relative_path)
        stat = list(reader.before)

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
        "electronic_converged": electronic_converged,
        "ionic_reached_accuracy": reached_accuracy,
        "completed": timing,
        "magnetization_muB": magnetization if magnetization is not None else electron_count_magnetization,
        "nions": nions,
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
    selected_blocks: list[dict[str, Any]] = []
    total_rows = 0
    for block in base["blocks"]:
        selected_block = dict(block)
        selected_block["start_row"] = total_rows
        total_rows += 2  # One ion row and the unchanged block-total row.
        selected_block["end_row"] = total_rows
        selected_blocks.append(selected_block)
    if total_rows > MAX_RECORDS:
        raise invalid("record_limit", "PROCAR site view exceeds the normalized-record limit.")
    selected["blocks"] = selected_blocks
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
        entry = {"data": data, "source": source, "stat": stat}
        size = cache_size(entry)
        size += sum(cache_size(item) for item in self.file_cache.values())
        size += sum(cache_size(item) for item in self.reader_cache.values())
        if size > MAX_CACHE_BYTES:
            raise invalid("record_limit", "VASP context temporary state exceeds its budget.")
        self.file_cache[key] = entry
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
        entry = {"data": data, "source": source, "stat": stat}
        self._ensure_temporary_budget(entry)
        self.file_cache["xml:" + key] = entry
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
        entry = {"data": data, "source": source, "stat": stat}
        self._ensure_temporary_budget(entry)
        self.file_cache["outcar:" + key] = entry
        return data, source, stat

    def _ensure_temporary_budget(self, extra: Any) -> None:
        total = cache_size(extra)
        total += sum(cache_size(item) for item in self.file_cache.values())
        total += sum(cache_size(item) for item in self.reader_cache.values())
        if total > MAX_CACHE_BYTES:
            raise invalid("record_limit", "VASP owner temporary state exceeds its budget.")

    def _incar(self, workspace_id: str, base: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        result = self._text(workspace_id, base, "INCAR")
        if result is None:
            return {}, {}
        data, source, _ = result
        return data, source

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
            current_total = sum(cache_size(item) for item in self.reader_cache.values())
            current_total += sum(cache_size(item) for item in self.file_cache.values())
            if current_total + cache_size(base_index) > MAX_CACHE_BYTES:
                raise invalid("record_limit", "Sparse electronic indexes exceed their temporary budget.")
            self.reader_cache[cache_key] = base_index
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
    def _validate_page(offset: int, limit: int, expected_id: str | None) -> None:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 256:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Electronic page bounds are invalid.")
        if expected_id is not None and re.fullmatch(r"[0-9a-f]{64}", expected_id) is None:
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

        def envelope_for(candidate: list[dict[str, Any]]) -> ResultEnvelope:
            data = {
                "dataset_id": dataset_id,
                "total_rows": total_rows,
                "offset": offset,
                "returned_rows": len(candidate),
                "next_offset": offset + len(candidate) if offset + len(candidate) < total_rows else None,
                "rows": candidate,
                "source_files": source_files,
                "units": units,
                "layout_version": LAYOUT_VERSION,
            }
            if extra_data:
                data.update(extra_data)
            return ResultEnvelope.success(command, data)

        candidate = rows
        while candidate:
            envelope = envelope_for(candidate)
            size = len(json.dumps(envelope.to_jsonable(), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
            if size <= PAGE_BYTES:
                return envelope
            candidate = candidate[:-1]
        if offset < total_rows:
            raise invalid("record_limit", "One electronic data row exceeds the response budget.")
        envelope = envelope_for([])
        size = len(json.dumps(envelope.to_jsonable(), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
        if size > PAGE_BYTES:
            raise invalid("record_limit", "Electronic page metadata exceeds the response budget.")
        return envelope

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
        self._validate_page(offset, limit, expected_id)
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

    def read_context(self, params: dict[str, Any]) -> ResultEnvelope:
        command = "vasp.read_electronic_context"
        view = params.get("view", "summary")
        if view not in {"summary", "sites", "kpath"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Electronic context view is invalid.")
        offset, limit, expected_id = params.get("offset", 0), params.get("limit", 64), params.get("expected_id")
        self._validate_page(offset, limit, expected_id)
        workspace_id = params["workspace_id"]
        base, relative = self._base(workspace_id, params.get("calculation_path", "."))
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
                return ResultEnvelope.success(command, payload)
            if expected_id is not None and expected_id != payload["dataset_id"]:
                raise invalid("source_changed")
            return self._page(command, dataset_id=payload["dataset_id"], total_rows=payload["total_rows"], offset=offset,
                limit=limit, rows=payload["rows"][offset:offset + limit], source_files=payload["source_files"], units=payload["units"],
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
            rows = [
                {"site_index": index, "element": species, "fractional_coordinates": coordinates}
                for index, (species, coordinates) in enumerate(zip(structure["species"], structure["fractional_coordinates"], strict=True), start=1)
            ]
            dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": view})
            payload = {"dataset_id": dataset_id, "total_rows": len(rows), "rows": rows, "source_files": sources, "units": {"fractional_coordinates": "fractional"}, "layout_version": LAYOUT_VERSION}
            self.file_cache["context:" + cache_key] = {"payload": payload, "stats": stats}
            if expected_id is not None and expected_id != dataset_id:
                raise invalid("source_changed")
            return self._page(command, dataset_id=dataset_id, total_rows=len(rows), offset=offset, limit=limit, rows=rows[offset:offset + limit], source_files=sources, units=payload["units"])
        if view == "kpath":
            kpoints = parsed.get("_kpoints")
            if not kpoints:
                raise invalid("missing_source", "KPOINTS is required for the kpath view.")
            rows = kpoints.get("endpoints", [])
            dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": view})
            payload = {"dataset_id": dataset_id, "total_rows": len(rows), "rows": rows, "source_files": sources,
                       "units": {"coordinates": kpoints.get("coord_type") or "reciprocal"}, "layout_version": LAYOUT_VERSION,
                       "coordinate_system": kpoints.get("coord_type"), "points_per_segment": kpoints.get("num_kpts")}
            self.file_cache["context:" + cache_key] = {"payload": payload, "stats": stats}
            if expected_id is not None and expected_id != dataset_id:
                raise invalid("source_changed")
            return self._page(command, dataset_id=dataset_id, total_rows=len(rows), offset=offset, limit=limit,
                rows=rows[offset:offset + limit], source_files=sources, units=payload["units"],
                extra_data={"coordinate_system": payload["coordinate_system"], "points_per_segment": payload["points_per_segment"]})

        incar = parsed.get("_incar", {})
        xml = parsed.get("vasprun.xml", {})
        outcar = parsed.get("OUTCAR", {})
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
        effective = {**incar, **actual_parameters}
        nions = outcar.get("nions") or (structure.get("atom_count") if structure else None)
        outcar_electronic = outcar.get("electronic_converged")
        xml_electronic = xml.get("converged_electronic")
        electronic_conflict = (
            type(outcar_electronic) is bool
            and type(xml_electronic) is bool
            and outcar_electronic != xml_electronic
        )
        electronic = _convergence_flag(outcar_electronic, xml_electronic)
        nsw = effective.get("NSW")
        ibrion = effective.get("IBRION")
        if nsw == 0 or ibrion == -1:
            ionic = ConvergenceStatus.NOT_APPLICABLE
        elif outcar.get("ionic_reached_accuracy"):
            ionic = ConvergenceStatus.CONVERGED
        else:
            ionic = _convergence_flag(None, xml.get("converged_ionic"))
        completed = ConvergenceStatus.CONVERGED if outcar.get("completed") else ConvergenceStatus.UNKNOWN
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
                "evidence_conflicts": ["electronic"] if electronic_conflict else [],
            },
            "execution_parameter_conflicts": sorted(execution_parameter_conflicts),
            "total_magnetization_muB_per_cell": outcar.get("magnetization_muB"),
            "kpoints": parsed.get("_kpoints", {}).get("style") if parsed.get("_kpoints") else None,
            "source_files": sources,
            "units": {"energy": "eV", "lattice": "angstrom", "coordinates": "fractional", "magnetization": "muB/cell"},
            "layout_version": LAYOUT_VERSION,
        }
        dataset_id = self._dataset_id(workspace_id, base, relative, sources, {"view": "summary"})
        summary["dataset_id"] = dataset_id
        self.file_cache["context:" + cache_key] = {"payload": summary, "stats": stats}
        ensure_cache_budget(summary)
        if expected_id is not None and expected_id != dataset_id:
            raise invalid("source_changed")
        if offset:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Summary views do not accept page offsets.")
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


def _convergence_flag(outcar: Any, xml: Any) -> ConvergenceStatus:
    if type(outcar) is bool and type(xml) is bool:
        if outcar != xml:
            return ConvergenceStatus.UNKNOWN
        return ConvergenceStatus.CONVERGED if outcar else ConvergenceStatus.NOT_CONVERGED
    if type(outcar) is bool:
        return ConvergenceStatus.CONVERGED if outcar else ConvergenceStatus.NOT_CONVERGED
    if type(xml) is bool:
        return ConvergenceStatus.CONVERGED if xml else ConvergenceStatus.NOT_CONVERGED
    return ConvergenceStatus.UNKNOWN


def _preflight_poscar(text: str) -> None:
    lines = text.splitlines()
    if len(lines) < 8:
        raise invalid("shape_mismatch", "POSCAR is truncated.")
    candidate = lines[5].split()
    if all(re.fullmatch(r"\d+", token) for token in candidate):
        counts = candidate
    else:
        counts = lines[6].split()
    if not counts or len(counts) > MAX_IONS:
        raise invalid("record_limit")
    values = [positive_integer(token, MAX_IONS) for token in counts]
    if sum(values) > MAX_IONS:
        raise invalid("record_limit")


def _page_args(params: dict[str, Any]) -> tuple[int, int, str | None]:
    return params.get("offset", 0), params.get("limit", 64), params.get("expected_id")


def read_electronic_context(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_context(params)


def read_doscar(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_doscar(params)


def read_eigenval(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_eigenval(params)


def read_procar(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicService(context).read_procar(params)


__all__ = ["ElectronicService", "read_doscar", "read_eigenval", "read_procar", "read_electronic_context"]
