"""Read the latest OUTCAR group of projected site spin moments."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ....core.errors import WorkbenchError
from .electronic_common import MAX_IONS, BoundedLineReader, finite_number, invalid, positive_integer
from .outcar import _ITERATION_SECTION_RE, _SPINOR_MODE_RE, _VERSION_HEADER_RE

_NIONS = re.compile(r"\bNIONS[ \t]*=[ \t]*(\S*)", re.IGNORECASE)
_EULER = re.compile(r"Euler angles[ \t]+ALPHA[ \t]*=[ \t]*(\S+)[ \t]+BETA[ \t]*=[ \t]*(\S+)")
_RULE = re.compile(r"-{3,}")
_AXES = {f"magnetization ({axis})": index for index, axis in enumerate("xyz")}
_SHAPE_ERROR = "The latest OUTCAR site magnetization tables are incomplete or inconsistent."


@dataclass
class _AxisTable:
    nions: int
    columns: tuple[str, ...] = ()
    moments: list[float] = field(default_factory=list)
    opened: bool = False
    footer_rule: bool = False
    footer: bool = False

    @property
    def complete(self) -> bool:
        # VASP may omit the aggregate row when there is a single ion.
        return self.footer or self.nions == len(self.moments) == 1

    def consume(self, line: str, reader: BoundedLineReader) -> bool:
        """Validate a table line and return whether it belongs to the table."""
        if self.footer:
            return False
        fields = line.split()
        if not self.columns:
            columns = fields[3:]
            if (
                fields[:3] != ["#", "of", "ion"] or not 2 <= len(columns) <= 17
                or columns[-1] != "tot" or len(set(columns)) != len(columns)
            ):
                raise invalid("shape_mismatch", _SHAPE_ERROR)
            self.columns = tuple(columns)
        elif not self.opened:
            if _RULE.fullmatch(line) is None:
                raise invalid("shape_mismatch", _SHAPE_ERROR)
            self.opened = True
        elif len(self.moments) < self.nions:
            if fields[0] != str(len(self.moments) + 1):
                raise invalid("shape_mismatch", _SHAPE_ERROR)
            self.moments.append(self._values(fields[1:], reader)[-1])
        elif not self.footer_rule and _RULE.fullmatch(line):
            self.footer_rule = True
        elif fields[0] == "tot" and self.footer_rule:
            self._values(fields[1:], reader)
            self.footer = True
        elif self.nions == 1 and fields[0] != "tot" and not fields[0].lstrip("+-").isdigit():
            return False
        else:
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        return True

    def _values(self, fields: list[str], reader: BoundedLineReader) -> list[float]:
        if len(fields) != len(self.columns):
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        reader.count_numbers(len(fields))
        return [finite_number(field) for field in fields]


@dataclass
class _SiteGroup:
    tables: list[_AxisTable] = field(default_factory=list)
    error_reason: str | None = None
    closed: bool = False

    def start_axis(self, index: int, nions: int | None) -> None:
        if self.error_reason is not None:
            return
        if (
            nions is None or index != len(self.tables) or self.closed
            or self.tables and not self.tables[-1].complete
        ):
            self.error_reason = "shape_mismatch"
        else:
            self.tables.append(_AxisTable(nions))

    def consume(self, line: str, reader: BoundedLineReader) -> None:
        if not line or not self.tables or self.error_reason is not None or self.closed:
            return
        try:
            table = self.tables[-1]
            self.closed = not table.consume(line, reader)
            if len(self.tables) > 1 and table.columns and table.columns != self.tables[0].columns:
                self.error_reason = "shape_mismatch"
        except WorkbenchError as error:
            reason = error.details["reason"]
            if reason == "record_limit":
                raise
            self.error_reason = reason

    def vectors(self, spinor: bool) -> list[list[float]]:
        if self.error_reason is not None:
            raise invalid(self.error_reason, _SHAPE_ERROR)
        if not self.tables or (len(self.tables) == 1 and self.tables[0].complete and not spinor):
            raise invalid("unsupported_layout", "The latest OUTCAR iteration has no three-axis site magnetization.")
        if len(self.tables) != 3 or not self.tables[-1].complete:
            raise invalid("shape_mismatch", _SHAPE_ERROR)
        return [list(values) for values in zip(*(table.moments for table in self.tables), strict=True)]


def _scan_site_magnetization(reader: BoundedLineReader) -> tuple[_SiteGroup, bool, dict[str, float] | None]:
    nions = None
    spinor = False
    angles = None
    group_angles = None
    group = _SiteGroup()
    while (row := reader.readline()) is not None:
        for raw_line in row[2].split("\r"):
            line = raw_line.strip()
            if _VERSION_HEADER_RE.match(line):
                nions, spinor, angles = None, False, None
                group = _SiteGroup()
            elif _ITERATION_SECTION_RE.match(line) or line == "total charge":
                group = _SiteGroup()
            elif (axis := _AXES.get(line)) is not None:
                if axis == 0:
                    group = _SiteGroup()
                    group_angles = angles
                group.start_axis(axis, nions)
            elif match := _NIONS.search(line):
                count = positive_integer(match[1], MAX_IONS)
                if nions is not None and nions != count:
                    raise invalid("shape_mismatch", "OUTCAR reports conflicting ion counts within one run.")
                nions = count
                group.consume(line, reader)
            elif match := _EULER.fullmatch(line):
                reader.count_numbers(2)
                angles = {"alpha": finite_number(match[1]), "beta": finite_number(match[2])}
                group.consume(line, reader)
            else:
                spinor |= _SPINOR_MODE_RE.match(line) is not None
                group.consume(line, reader)
    return group, spinor, group_angles


def read_site_magnetization(reader: BoundedLineReader) -> tuple[list[list[float]], dict[str, float] | None]:
    group, spinor, group_angles = _scan_site_magnetization(reader)
    return group.vectors(spinor), group_angles


def read_collinear_site_magnetization(reader: BoundedLineReader) -> tuple[str, list[float] | None]:
    group, spinor, _ = _scan_site_magnetization(reader)
    if group.error_reason is not None:
        return "corrupted", None
    if spinor or not group.tables:
        return "absent", None
    if len(group.tables) == 1 and group.tables[0].complete:
        return "ok", list(group.tables[0].moments)
    return "corrupted", None
