"""Rigid-motion projections of mass-weighted normal modes in the printed cell."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _orthogonalize(candidate: list[float], basis: list[list[float]]) -> list[float]:
    for direction in basis:
        dot = math.sumprod(candidate, direction)
        candidate = [x - dot * y for x, y in zip(candidate, direction, strict=True)]
    return candidate


@dataclass
class RigidMotions:
    """Orthonormal translation and rotation vectors, built once per frequency table."""

    basis: list[list[float]]
    summary: dict[str, Any]
    coverage: list[list[float]]

    @classmethod
    def from_sites(cls, positions: list[list[float]], masses: list[float]) -> RigidMotions:
        weights = [math.sqrt(m) for m in masses]
        total = math.fsum(masses)
        center = [math.sumprod(masses, axis) / total for axis in zip(*positions, strict=True)]
        translations = [
            [w / math.sqrt(total) if i == j else 0.0 for w in weights for i in range(3)]
            for j in range(3)
        ]
        rotations = [[], [], []]
        for point, w in zip(positions, weights, strict=True):
            x, y, z = (w * (v - c) for v, c in zip(point, center, strict=True))
            rotations[0].extend([0.0, -z, y])
            rotations[1].extend([z, 0.0, -x])
            rotations[2].extend([-y, x, 0.0])
        tensor = [[math.sumprod(a, b) for b in rotations] for a in rotations]
        trace = math.fsum(tensor[i][i] for i in range(3))
        basis = list(translations)
        lengths_sq = []
        # Pivoted Gram-Schmidt. A collinear molecule has two independent rotations.
        # The Gram determinant for three independent rotations is the product of
        # the squared residual lengths, independent of the Cartesian orientation.
        while len(lengths_sq) < 3:
            options = [_orthogonalize(v, basis) for v in rotations]
            residual = max(options, key=lambda x: math.sumprod(x, x))
            norm_sq = math.sumprod(residual, residual)
            if norm_sq <= max(1e-14, trace * 1e-12):
                break
            basis.append([v / math.sqrt(norm_sq) for v in residual])
            lengths_sq.append(norm_sq)
        rank = len(lengths_sq)
        return cls(basis, {
            "mass_u": total,
            "inertia_tensor_u_A2": tensor,
            "rotation_rank": rank,
            "linear_moment_u_A2": trace / 2 if rank == 2 else None,
            "moment_product_u3_A6": math.prod(lengths_sq) if rank == 3 else None,
        }, [[0.0] * len(basis) for _ in basis])

    def coverage_error(self, *, translations_only: bool) -> float:
        """Frobenius distance between projected completeness and the identity."""
        rank = 3 if translations_only else len(self.basis)
        return math.sqrt(math.fsum(
            (self.coverage[i][j] - int(i == j)) ** 2 for i in range(rank) for j in range(rank)
        ))

    def project(self, vector: list[float]) -> tuple[float, float]:
        norm_sq = math.sumprod(vector, vector)
        norm = math.sqrt(norm_sq)
        components = [math.sumprod(vector, axis) / norm for axis in self.basis]
        for i, x in enumerate(components):
            for j, y in enumerate(components):
                self.coverage[i][j] += x * y
        weights = [component**2 for component in components]
        return min(1.0, math.fsum(weights[:3])), min(1.0, math.fsum(weights))
