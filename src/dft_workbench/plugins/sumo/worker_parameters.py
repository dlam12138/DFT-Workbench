"""Translate typed selectors and parameters for fixed Sumo operations."""

from __future__ import annotations

import math
import re

from .worker_input_validation import OperationFailure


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


def _paths(inputs, name):
    value = inputs.get(name)
    if value is None:
        return None
    return value if isinstance(value, list) else [value]


def kwargs_input_path(inputs, name):
    return (_paths(inputs, name) or [None])[0]
