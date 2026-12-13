"""Optional endpoint audit. The file-order displacements and constraints stay authoritative."""

from __future__ import annotations

import math
from collections import defaultdict

from .geometry import geometry_error, subtract
from .source import Geometry

_MAX_GROUP = 128
_MAX_PAIRS = 32_768


def _assignment(costs: list[list[float]]) -> tuple[list[int], bool]:
    """Minimum-cost bijection and whether another assignment is within tolerance."""
    n = len(costs)
    if n == 1:
        return [0], False

    # Every finite binary float has a power-of-two denominator. Express the
    # rounded squared distances in common units so reduced costs stay exact.
    ratios = [[x.as_integer_ratio() for x in row] for row in costs]
    scale = max(d for row in ratios for _, d in row)
    matrix = [[p * (scale // d) for p, d in row] for row in ratios]

    # Shortest augmenting paths (Hungarian algorithm). Column zero is the
    # temporary root. All other indices here are one-based.
    u, v, owner = ([0] * (n + 1) for _ in range(3))
    for row in range(1, n + 1):
        owner[0] = row
        seen = [False] * (n + 1)
        slack = [math.inf] * (n + 1)
        parent = [0] * (n + 1)
        col = 0
        while owner[col]:
            seen[col] = True
            i = owner[col]
            delta, next_col = math.inf, 0
            for j in range(1, n + 1):
                if seen[j]:
                    continue
                reduced = matrix[i - 1][j - 1] - u[i] - v[j]
                if reduced < slack[j]:
                    slack[j], parent[j] = reduced, col
                if slack[j] < delta:
                    delta, next_col = slack[j], j
            for j in range(n + 1):
                if seen[j]:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    slack[j] -= delta
            col = next_col
        while col:
            previous = parent[col]
            owner[col] = owner[previous]
            col = previous

    chosen = [0] * n
    for j in range(1, n + 1):
        chosen[owner[j] - 1] = j - 1

    # An alternative permutation is a set of disjoint alternating cycles.
    # Each edge gives the nonnegative reduced cost of taking another row's
    # column. A cycle sum is exactly the increase in total squared distance.
    optimum = sum(matrix[i][j] for i, j in enumerate(chosen))
    tolerance = max(scale, optimum) // 10**12
    edges: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    in_degree = [0] * n
    for i in range(n):
        row_edges = edges[i]
        row_matrix = matrix[i]
        ui = u[i + 1]
        for k, j in enumerate(chosen):
            if i == k:
                continue
            weight = row_matrix[j] - ui - v[j + 1]
            if weight <= tolerance:
                row_edges.append((k, weight))
                in_degree[k] += 1

    # Prune vertices without both incoming and outgoing admissible edges; cycles
    # of nonnegative-weight edges <= tolerance cannot pass through them.
    active = [True] * n
    changed = True
    while changed:
        changed = False
        for i in range(n):
            if not active[i]:
                continue
            filtered = [(k, w) for k, w in edges[i] if active[k]]
            if len(filtered) != len(edges[i]):
                for k, _ in edges[i]:
                    if not active[k]:
                        in_degree[k] -= 1
                edges[i] = filtered
            if not edges[i] or in_degree[i] <= 0:
                active[i] = False
                for k, _ in edges[i]:
                    in_degree[k] -= 1
                edges[i] = []
                changed = True

    active_nodes = [i for i, keep in enumerate(active) if keep]
    m = len(active_nodes)
    if m < 2:
        return chosen, False
    idx_map = {node: pos for pos, node in enumerate(active_nodes)}
    over = tolerance + 1
    paths = [[over] * m for _ in range(m)]
    for pos, node in enumerate(active_nodes):
        row = paths[pos]
        for k, w in edges[node]:
            k_pos = idx_map[k]
            if w < row[k_pos]:
                row[k_pos] = w
    for k in range(m):
        for i in range(m):
            first = paths[i][k]
            if first > tolerance:
                continue
            for j, second in enumerate(paths[k]):
                if first + second < paths[i][j]:
                    if i == j:
                        return chosen, True
                    paths[i][j] = first + second
    return chosen, False


def check_site_order(initial: Geometry, final: Geometry, rows: list[dict]) -> dict:
    """Compare like elements in the final cell, without changing the original mapping."""
    groups: dict[str, list[int]] = defaultdict(list)
    for i, site in enumerate(initial.sites):
        groups[site.element].append(i)
    if (any(len(group) > _MAX_GROUP for group in groups.values())
            or sum(len(group) ** 2 for group in groups.values()) > _MAX_PAIRS):
        raise geometry_error(
            "site_match_limit",
            "Site comparison exceeds 128 sites per element or 32768 pairs. Retry without check_site_order.",
        )

    ambiguous = []
    reassigned = 0
    squares = []
    for element, group in groups.items():
        distances = [
            [
                rows[i]["displacement_norm_A"] if i == j else
                final.cell.closest(subtract(final.sites[j].position, initial.sites[i].position))[0].distance
                for j in group
            ]
            for i in group
        ]
        costs = [[d * d for d in row] for row in distances]
        chosen, tied = _assignment(costs)
        if tied:
            ambiguous.append(element)
        for a, b in enumerate(chosen):
            squares.append(costs[a][b])
            row = rows[group[a]]
            row["geometric_final_site"] = None if tied else final.sites[group[b]].index
            row["geometric_distance_A"] = None if tied else distances[a][b]
            if not tied and a != b:
                reassigned += 1

    return {
        "method": "like_element_minimum_squared_distance_v1",
        "outcome": "ambiguous" if ambiguous else "lower_rms" if reassigned else "file_order_minimum",
        "minimum_rms_displacement_A": math.sqrt(math.fsum(squares) / len(rows)),
        "reassigned_sites": None if ambiguous else reassigned,
        "ambiguous_elements": sorted(ambiguous),
    }
