"""Reject repeated static geometries without inferring a physical atom trajectory."""

from __future__ import annotations

import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from itertools import product

from .comparison_policy import FRACTIONAL_TOLERANCE

# A bin is wider than the accepted difference. Include adjacent bins across
# each unit-cell seam and check actual fractional residuals before matching.
_BINS = int(0.5 / FRACTIONAL_TOLERANCE)


class _Limit(Exception):
    pass


@dataclass
class MatchBudget:
    """One shared limit for indexing, translated site probes and matching edges."""

    remaining: int = 250_000

    def spend(self, count: int = 1) -> None:
        self.remaining -= count
        if self.remaining < 0:
            raise _Limit


def _complete(edges: list[list[int]], budget: MatchBudget) -> bool:
    """Find a bijection by augmenting paths. Greedy nearest picks can reuse a site."""
    owner: dict[int, int] = {}
    for start in range(len(edges)):
        queue = deque([start])
        via: dict[int, tuple[int, int]] = {}
        while queue:
            left = queue.popleft()
            for right in edges[left]:
                budget.spend()
                if right not in owner:
                    owner[right] = left
                    while left != start:
                        left, right = via[left]
                        owner[right] = left
                    break
                matched = owner[right]
                if matched not in via:
                    via[matched] = (left, right)
                    queue.append(matched)
            else:
                continue
            break
        else:
            return False
    return True


def _matches(a: dict, b: dict, budget: MatchBudget) -> bool:
    elements, sites = a["species"], a["fractional_coordinates"]
    other_elements, other = b["species"], b["fractional_coordinates"]
    budget.spend(len(sites) + len(other))
    counts = Counter(elements)
    if counts != Counter(other_elements):
        return False
    # Every equivalence must match this atom to one of the same element.
    # Choose the rarest species to minimize the number of possible translations.
    anchor = min(counts, key=lambda symbol: (counts[symbol], symbol))
    origin = sites[elements.index(anchor)]
    index = defaultdict(list)
    for j, (element, row) in enumerate(zip(other_elements, other, strict=True)):
        key = tuple(math.floor((v % 1) * _BINS) % _BINS for v in row)
        index[element, key].append(j)
    for symbol, point in zip(other_elements, other, strict=True):
        if symbol != anchor:
            continue
        shift = [v - u for u, v in zip(origin, point, strict=True)]
        edges = []
        for element, row in zip(elements, sites, strict=True):
            budget.spend()
            translated = [(x + s) % 1 for x, s in zip(row, shift, strict=True)]
            bins = [math.floor(v * _BINS) for v in translated]
            axes = [((i - 1) % _BINS, i % _BINS, (i + 1) % _BINS) for i in bins]
            candidates = []
            for key in product(*axes):
                for j in index.get((element, key), ()):
                    budget.spend()
                    if all(abs((x - y + 0.5) % 1 - 0.5) <= FRACTIONAL_TOLERANCE
                           for x, y in zip(translated, other[j], strict=True)):
                        candidates.append(j)
            if not candidates:
                break
            edges.append(candidates)
        else:
            if _complete(edges, budget):
                return True
    return False


def same_static_geometry(a: dict, b: dict, budget: MatchBudget) -> bool | None:
    """Compare validated same-cell structures. An unfinished search cannot authorize a difference."""
    try:
        # Check both anchor choices so that rounding near the tolerance cannot
        # make the decision depend on the written direction of the reaction.
        return _matches(a, b, budget) or _matches(b, a, budget)
    except _Limit:
        return None
