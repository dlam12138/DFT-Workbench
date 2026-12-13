"""Bounded pages of the four VASP spinor projection blocks in vasprun.xml."""

from __future__ import annotations

from typing import Any
from xml.sax.xmlreader import AttributesImpl

from .electronic_common import (
    MAX_BANDS,
    MAX_IONS,
    MAX_KPOINTS,
    MAX_RECORDS,
    MAX_VALUES_PER_CALL,
    finite_number,
    invalid,
    positive_integer,
)

_ARRAY_PATH = ["modeling", "calculation", "projected", "array"]
_DIMENSIONS = ("ion", "band", "kpoint", "spin")
_ORBITALS = ("s", "py", "pz", "px", "dxy", "dyz", "dz2", "dxz", "x2-y2")
_COMPONENTS = ("weight", "x", "y", "z")
_PARAMETERS = {"LSORBIT", "LNONCOLLINEAR", "LORBIT", "LHFCALC", "NBANDS", "SAXIS"}
_SHAPE_ERROR = "The vasprun.xml spinor projection dimensions or row layout are inconsistent."
_LAYOUT_ERROR = "Spinor projections require one standard noncollinear LORBIT=11 XML calculation with a reported SAXIS."


class SpinorProjectionPage:
    """Check the complete main projection array while retaining only the requested rows."""

    def __init__(self, offset: int, limit: int) -> None:
        self.offset = offset
        self.stop = offset + limit
        self.numeric_values = 0
        self._parameters: dict[str, str] = {}
        self._capture: str | None = None
        self._text = ""
        self._seen_calculation = False
        self._seen_kpoints = False
        self._in_kpoints = False
        self._in_array = False
        self._seen_array = False
        self._seen_root_set = False
        self._nions = 0
        self._nkpoints = 0
        self._nbands = 0
        self._saxis: list[float] = []
        self._dimension_count = 0
        self._orbital_count = 0
        self._set_sizes: tuple[int, ...] = ()
        self._child_counts: list[int] = []
        self._page_values: list[list[list[float]]] = [[] for _ in _COMPONENTS]

    def start(self, path: list[str], attrs: AttributesImpl) -> None:
        if self._capture is not None:
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        tag = path[-1]
        if self._in_array:
            self._start_array_child(tag, attrs)
        elif self._in_kpoints:
            if tag != "v" or attrs:
                raise invalid("shape_mismatch", _SHAPE_ERROR)
            self._capture = "kpoint"
        elif path == _ARRAY_PATH:
            self._start_array(attrs)
        elif path == ["modeling", "calculation"]:
            if self._seen_calculation:
                raise invalid("unsupported_layout", _LAYOUT_ERROR)
            self._seen_calculation = True
        elif path[:2] == ["modeling", "calculation"] and tag in {"eigenvalues_kpoints_opt", "projected_kpoints_opt"}:
            raise invalid("unsupported_layout", _LAYOUT_ERROR)
        elif path == ["modeling", "kpoints", "varray"] and attrs.get("name") == "kpointlist":
            if self._seen_kpoints:
                raise invalid("shape_mismatch", _SHAPE_ERROR)
            self._seen_kpoints = self._in_kpoints = True
        elif path == ["modeling", "atominfo", "atoms"]:
            if self._nions:
                raise invalid("shape_mismatch", _SHAPE_ERROR)
            self._capture = "atoms"
        elif path[:2] == ["modeling", "parameters"] and tag in {"i", "v"}:
            key = attrs.get("name")
            if key in _PARAMETERS and all(parent == "separator" for parent in path[2:-1]):
                if key in self._parameters or tag != ("v" if key == "SAXIS" else "i"):
                    raise invalid("unsupported_layout", _LAYOUT_ERROR)
                self._capture = key

    def characters(self, content: str) -> None:
        if self._capture is not None:
            if len(self._text) + len(content) > 4096:
                raise invalid("record_limit", "A selected vasprun.xml value exceeds its text budget.")
            self._text += content
        elif self._in_array and content.strip():
            raise invalid("shape_mismatch", _SHAPE_ERROR)

    def end(self, tag: str) -> None:
        if self._capture is not None:
            self._read_text(self._capture, self._text.strip())
            self._capture = None
            self._text = ""
        elif self._in_array:
            if tag == "set":
                count = self._child_counts.pop()
                if count != self._set_sizes[len(self._child_counts)]:
                    raise invalid("shape_mismatch", _SHAPE_ERROR)
            elif tag == "array":
                if not self._seen_root_set:
                    raise invalid("shape_mismatch", _SHAPE_ERROR)
                self._in_array = False
        elif self._in_kpoints and tag == "varray":
            self._in_kpoints = False

    def _start_array(self, attrs: AttributesImpl) -> None:
        params = self._parameters
        if (attrs or self._seen_array or params.get("LNONCOLLINEAR") != "T"
                or params.get("LSORBIT") not in {"T", "F"} or params.get("LHFCALC") != "F"
                or params.get("LORBIT") != "11" or "SAXIS" not in params):
            raise invalid("unsupported_layout", _LAYOUT_ERROR)
        self._saxis = self._numbers(params["SAXIS"], 3)
        if not any(self._saxis):
            raise invalid("unsupported_layout", _LAYOUT_ERROR)
        self._nbands = positive_integer(params.get("NBANDS", ""), MAX_BANDS)
        if not self._nkpoints or not self._nions:
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        if self.total_rows > MAX_RECORDS or self.total_rows * len(_ORBITALS) * len(_COMPONENTS) > MAX_VALUES_PER_CALL:
            raise invalid("record_limit", "The vasprun.xml spinor projection array exceeds its record budget.")
        self._set_sizes = (len(_COMPONENTS), self._nkpoints, self._nbands, self._nions)
        self._seen_array = self._in_array = True

    def _next_child(self) -> int:
        index = self._child_counts[-1] + 1
        if index > self._set_sizes[len(self._child_counts) - 1]:
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        self._child_counts[-1] = index
        return index

    def _start_array_child(self, tag: str, attrs: AttributesImpl) -> None:
        depth = len(self._child_counts)
        if tag == "set" and depth < 4:
            if depth == 0:
                if (attrs or self._seen_root_set or self._dimension_count != len(_DIMENSIONS)
                        or self._orbital_count != len(_ORBITALS)):
                    raise invalid("shape_mismatch", _SHAPE_ERROR)
                self._seen_root_set = True
            else:
                index = self._next_child()
                comment = (f"spin{index}", f"kpoint {index}", f"band {index}")[depth - 1]
                if len(attrs) != 1 or attrs.get("comment", "").strip() != comment:
                    raise invalid("shape_mismatch", _SHAPE_ERROR)
            self._child_counts.append(0)
        elif tag == "r" and depth == 4 and not attrs:
            self._next_child()
            self._capture = "row"
        elif not self._seen_root_set and tag == "dimension" and len(attrs) == 1:
            if self._dimension_count >= len(_DIMENSIONS) or attrs.get("dim") != str(self._dimension_count + 1):
                raise invalid("unsupported_layout", _LAYOUT_ERROR)
            self._capture = "dimension"
        elif not self._seen_root_set and tag == "field" and not attrs:
            self._capture = "field"
        else:
            raise invalid("shape_mismatch", _SHAPE_ERROR)

    def _numbers(self, text: str, width: int) -> list[float]:
        tokens = text.split()
        if len(tokens) != width:
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        self.numeric_values += width
        if self.numeric_values > MAX_VALUES_PER_CALL:
            raise invalid("record_limit", "The vasprun.xml spinor projection array exceeds its numeric-value budget.")
        return [finite_number(token) for token in tokens]

    def _read_text(self, kind: str, text: str) -> None:
        if kind == "row":
            values = self._numbers(text, len(_ORBITALS))
            component, kpoint, band, ion = self._child_counts
            if component == 1 and any(value < 0 for value in values):
                raise invalid("shape_mismatch", "A vasprun.xml spinor projection weight is negative.")
            index = ((kpoint - 1) * self._nbands + band - 1) * self._nions + ion - 1
            if self.offset <= index < self.stop:
                self._page_values[component - 1].append(values)
        elif kind == "kpoint":
            self._numbers(text, 3)
            self._nkpoints += 1
            if self._nkpoints > MAX_KPOINTS:
                raise invalid("record_limit", "The vasprun.xml k-point list exceeds its record budget.")
        elif kind == "atoms":
            self._nions = positive_integer(text, MAX_IONS)
        elif kind == "dimension":
            if text != _DIMENSIONS[self._dimension_count]:
                raise invalid("unsupported_layout", _LAYOUT_ERROR)
            self._dimension_count += 1
        elif kind == "field":
            if self._orbital_count >= len(_ORBITALS) or text != _ORBITALS[self._orbital_count]:
                raise invalid("unsupported_layout", _LAYOUT_ERROR)
            self._orbital_count += 1
        else:
            self._parameters[kind] = text

    @property
    def total_rows(self) -> int:
        return self._nkpoints * self._nbands * self._nions

    def result(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not self._seen_array:
            raise invalid("unsupported_layout", _LAYOUT_ERROR)
        rows = []
        for index, components in enumerate(zip(*self._page_values, strict=True), start=self.offset):
            state, ion = divmod(index, self._nions)
            kpoint, band = divmod(state, self._nbands)
            rows.append({
                "k_index": kpoint + 1, "band_index": band + 1, "site_index": ion + 1,
                "orbital_projections": {
                    orbital: list(values) for orbital, values in zip(_ORBITALS, zip(*components, strict=True), strict=True)
                },
            })
        return rows, {
            "component_order": list(_COMPONENTS),
            "projection_basis": "vasp_spinor",
            "saxis": self._saxis,
            "spin_orbit_coupling": self._parameters["LSORBIT"] == "T",
            "dimensions": {"kpoints": self._nkpoints, "bands": self._nbands, "sites": self._nions},
        }
