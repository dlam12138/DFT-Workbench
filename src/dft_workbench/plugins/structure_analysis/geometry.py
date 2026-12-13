"""Bounded lattice image searches for arbitrary (including skew) cells."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from ...core.errors import ErrorCode, WorkbenchError

type Vector = tuple[float, float, float]
type Shift = tuple[int, int, int]
ZERO: Shift = (0, 0, 0)
_MAX_CANDIDATES = 1_000_000


def geometry_error(reason: str, message: str) -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, message, details={"reason": reason})


def vector(values: Sequence[float]) -> Vector:
    if (
        not isinstance(values, (list, tuple))
        or len(values) != 3
        or any(type(v) not in (int, float) or not -1e6 <= v <= 1e6 for v in values)
    ):
        raise geometry_error("invalid_geometry", "Coordinates and lattice entries must be finite and within bounds.")
    return values[0], values[1], values[2]


def subtract(end: Vector, start: Vector) -> Vector:
    return end[0] - start[0], end[1] - start[1], end[2] - start[2]


def _cross(a: Vector, b: Vector) -> Vector:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


@dataclass(frozen=True)
class Image:
    shift: Shift
    fractional: Vector
    cartesian: Vector
    distance: float


class ImageBudget:
    """Keep one search allowance even when each frame has a different lattice."""

    def __init__(self) -> None:
        self.remaining = _MAX_CANDIDATES


class Cell:
    """Lattice rows in angstrom. The visit budget is shared by all sites in a call."""

    def __init__(self, lattice: Sequence[Sequence[float]], periodic_axes: str, *, budget: ImageBudget | None = None) -> None:
        if not isinstance(lattice, list) or len(lattice) != 3:
            raise geometry_error("invalid_geometry", "Expected three lattice vectors.")
        self.lattice = tuple(vector(row) for row in lattice)
        a, b, c = self.lattice
        normals = (_cross(b, c), _cross(c, a), _cross(a, b))
        determinant = math.sumprod(a, normals[0])
        self.volume = abs(determinant)
        lengths = [math.hypot(*row) for row in self.lattice]
        if min(lengths) < 1e-6 or self.volume <= 1e-9 * math.prod(lengths):
            raise geometry_error("singular_cell", "Lattice is singular or too poorly conditioned.")
        self.dual_norms = tuple(math.hypot(*row) / self.volume for row in normals)
        self._dual = tuple(tuple(v / determinant for v in row) for row in normals)
        self.periodic = tuple(axis in periodic_axes for axis in "abc")
        self._budget = budget if budget is not None else ImageBudget()

    def fractional(self, cartesian: Vector) -> Vector:
        return vector([math.sumprod(cartesian, row) for row in self._dual])

    def image(self, delta: Vector, shift: Shift) -> Image:
        x, y, z = (v + n for v, n in zip(delta, shift, strict=True))
        a, b, c = self.lattice
        cartesian = (
            x * a[0] + y * b[0] + z * c[0],
            x * a[1] + y * b[1] + z * c[1],
            x * a[2] + y * b[2] + z * c[2],
        )
        return Image(shift, (x, y, z), cartesian, math.hypot(*cartesian))

    def within(self, delta: Vector, radius: float) -> Iterator[Image]:
        # For any Cartesian vector r with |r| <= radius, its direct component
        # |r . dual_i| <= radius * |dual_i|. This includes translations beyond
        # [-1, 1]^3 when the basis is skew or the cutoff exceeds a cell width.
        bounds = []
        count = 1
        for component, norm, periodic in zip(delta, self.dual_norms, self.periodic, strict=True):
            lo = hi = 0
            if periodic:
                width = radius * norm
                pad = 1e-10 * max(1.0, width, abs(component))
                lo = math.ceil(-component - width - pad)
                hi = math.floor(-component + width + pad)
            if hi < lo:
                return
            count *= hi - lo + 1
            if count > self._budget.remaining:
                raise geometry_error("image_limit", "Image search is too large. Reduce the cutoff or check the cell.")
            bounds.append(range(lo, hi + 1))
        self._budget.remaining -= count
        a, b, c = self.lattice
        ax, ay, az = a
        bx, by, bz = b
        cx, cy, cz = c
        dx0, dy0, dz0 = delta
        cutoff_sq = radius * radius * (1.0 + 1e-12)
        for sx in bounds[0]:
            x = dx0 + sx
            xbx = x * ax
            xby = x * ay
            xbz = x * az
            for sy in bounds[1]:
                y = dy0 + sy
                xyx = xbx + y * bx
                xyy = xby + y * by
                xyz = xbz + y * bz
                for sz in bounds[2]:
                    z = dz0 + sz
                    rx = xyx + z * cx
                    ry = xyy + z * cy
                    rz = xyz + z * cz
                    if rx * rx + ry * ry + rz * rz > cutoff_sq:
                        continue
                    dist = math.hypot(rx, ry, rz)
                    if dist <= radius:
                        yield Image((sx, sy, sz), (x, y, z), (rx, ry, rz), dist)

    def closest(self, delta: Vector) -> tuple[Image, int]:
        # Translation by rounded direct components only supplies an upper
        # bound. It need not minimize the Cartesian norm in a skew cell.
        seed = tuple(-round(v) if p else 0 for v, p in zip(delta, self.periodic, strict=True))
        best = self.image(delta, seed)
        ties = 0
        for candidate in self.within(delta, best.distance + 1e-12):
            if candidate.distance < best.distance - 1e-12:
                best, ties = candidate, 1
            elif abs(candidate.distance - best.distance) <= 1e-12:
                ties += 1
                if (candidate.distance, candidate.shift) < (best.distance, best.shift):
                    best = candidate
        if not ties:
            raise geometry_error("invalid_geometry", "Could not establish a nearest image.")
        return best, ties
