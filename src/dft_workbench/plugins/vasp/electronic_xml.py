"""Streaming XML parser helpers for bounded VASP electronic readers."""

from __future__ import annotations

import hashlib
import os
import re
import xml.sax
from pathlib import Path
from typing import Any
from xml.sax.handler import ContentHandler, feature_external_ges, feature_external_pes, property_lexical_handler

from ...core.errors import WorkbenchError
from .convergence_evidence import IONIC_SETTING_NAMES
from .parser.doscar import _printed_resolution
from .parser.electronic_common import (
    MAX_VALUES_PER_CALL,
    CallBudget,
    file_stat_identity,
    finite_number,
    invalid,
)
from .parser.outcar import is_safe_version_token
from .parser.spinor_projections import SpinorProjectionPage

_NUMBER = re.compile(r"(?<![A-Za-z_])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?", re.ASCII)
_NUMERIC_SCALAR = re.compile(
    r"[-+]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?|nan|inf(?:inity)?)\Z",
    re.IGNORECASE | re.ASCII,
)
_INT_SCALAR_RE = re.compile(r"[-+]?\d+")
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
_XML_ELEMENT_LIMIT = 1_000_000
_XML_ARRAY_ROW_LIMIT = 2_000_000
_XML_ARRAY_ROW_PATHS = frozenset({
    ("modeling", "calculation", "eigenvalues", "array", "set", "set", "set", "r"),
    ("modeling", "calculation", "projected", "eigenvalues", "array", "set", "set", "set", "r"),
    ("modeling", "calculation", "projected", "array", "set", "set", "set", "set", "r"),
    ("modeling", "calculation", "dos", "total", "array", "set", "set", "r"),
    ("modeling", "calculation", "dos", "partial", "array", "set", "set", "set", "r"),
})
_XML_ARRAY_ROW_DEPTHS = frozenset({8, 9})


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


def _numeric_tokens(text: str) -> int:
    return len(_NUMBER.findall(text))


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
            if _INT_SCALAR_RE.fullmatch(field):
                out.append(int(field))
            elif _NUMERIC_SCALAR.fullmatch(field):
                out.append(finite_number(field))
            else:
                try:
                    out.append(finite_number(field))
                except WorkbenchError:
                    return text[:128]
        return out[:128]
    if _INT_SCALAR_RE.fullmatch(text):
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


class _LimitedXmlHandler(ContentHandler):
    def __init__(
        self,
        projections: SpinorProjectionPage | None = None,
        *,
        element_limit: int = _XML_ELEMENT_LIMIT,
        array_row_limit: int = _XML_ARRAY_ROW_LIMIT,
    ) -> None:
        super().__init__()
        self.projections = projections
        self._element_limit = element_limit
        self._array_row_limit = array_row_limit
        self.path: list[str] = []
        self.depth = 0
        self.elements = 0
        self.array_rows = 0
        self.active: tuple[str, str] | None = None
        self.content: list[str] = []
        self._content_len = 0
        self._parameters_depths: list[int] = []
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
        depth = self.depth + 1
        self.depth = depth
        if depth > 64:
            raise invalid("record_limit", "vasprun.xml exceeds its XML depth budget.")
        tag = name.rsplit("}", 1)[-1] if "}" in name else name
        path = self.path
        path.append(tag)
        # Charge standard array rows separately while visiting every node for XML and evidence checks.
        if tag == "r" and not attrs and depth in _XML_ARRAY_ROW_DEPTHS and tuple(path) in _XML_ARRAY_ROW_PATHS:
            self.array_rows += 1
            if self.array_rows > self._array_row_limit:
                raise invalid("record_limit", "vasprun.xml exceeds its electronic array row budget.")
        else:
            self.elements += 1
            if self.elements > self._element_limit:
                raise invalid("record_limit", "vasprun.xml exceeds its XML element budget.")
        if self.projections is not None:
            self.projections.start(path, attrs)
        if tag == "parameters":
            self._parameters_depths.append(depth)
        attr_name = str(attrs.get("name", ""))
        if self.active == ("version", "version"):
            self.version_unrecognized_count += 1
            self.active = None
            self.content = []
            self._content_len = 0
        if attr_name == "version" and depth == 3 and path == ["modeling", "generator", "i"]:
            self.active = ("version", "version")
            self.content = []
            self._content_len = 0
        elif tag == "i":
            if attr_name == "efermi":
                self.active = ("efermi", "efermi")
                self.content = []
                self._content_len = 0
            elif attr_name in _PARAMETER_TAGS and self._parameters_depths:
                self.active = ("parameter", attr_name.upper())
                self.content = []
                self._content_len = 0
            elif attr_name in {"converged_electronic", "converged_ionic"}:
                self.active = ("flag", attr_name)
                self.content = []
                self._content_len = 0

    def characters(self, content: str) -> None:
        if self.projections is not None:
            self.projections.characters(content)
        if self.active is not None:
            new_len = self._content_len + len(content)
            if new_len > 4096:
                raise invalid("record_limit", "A selected vasprun.xml value exceeds its text budget.")
            self._content_len = new_len
            self.content.append(content)

    def endElement(self, name: str) -> None:
        tag = name.rsplit("}", 1)[-1] if "}" in name else name
        if self.projections is not None:
            self.projections.end(tag)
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
                    if kind == "parameter" and (key in _READER_EVIDENCE_KEYS or key in IONIC_SETTING_NAMES):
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
            self._content_len = 0
        if self._parameters_depths and self._parameters_depths[-1] == self.depth:
            self._parameters_depths.pop()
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


def _parse_xml(
    path: Path,
    budget: CallBudget,
    key: str,
    relative_path: str,
    *,
    projections: SpinorProjectionPage | None = None,
    element_limit: int = _XML_ELEMENT_LIMIT,
    array_row_limit: int = _XML_ARRAY_ROW_LIMIT,
) -> tuple[dict[str, Any], dict[str, Any], list[int]]:
    signature = budget.register(key, path)
    parser = xml.sax.make_parser()
    handler = _LimitedXmlHandler(
        projections,
        element_limit=element_limit,
        array_row_limit=array_row_limit,
    )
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
                if b"<!" in chunk or b"<!" in rolling or (rolling.endswith(b"<") and chunk.startswith(b"!")):
                    check = (rolling + chunk).lower()
                    if b"<!doctype" in check or b"<!entity" in check:
                        raise invalid("unsupported_layout", "vasprun.xml DTD and entity declarations are not allowed.")
                rolling = chunk[-16:]
                parser.feed(chunk)
            parser.close()
            after = os_fstat_signature(handle)
    except (OSError, xml.sax.SAXException, UnicodeError):
        raise invalid("shape_mismatch", "vasprun.xml is malformed or unreadable.") from None
    finally:
        projection_values = projections.numeric_values if projections is not None else 0
        budget.add_values(handler.numeric_values + projection_values)
    current = file_stat_identity(path)
    if tuple(current) != signature or tuple(after) != signature or tuple(opened) != signature:
        raise invalid("source_changed", "vasprun.xml changed while it was being read.")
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
