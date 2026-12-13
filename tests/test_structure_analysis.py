from __future__ import annotations

import hashlib
import itertools
import json
import math
import random
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.context import PluginContext
from dft_workbench.core.models import ResultEnvelope
from dft_workbench.core.pagination import PAGE_BYTES, paged_result
from dft_workbench.plugins.structure_analysis.geometry import Cell

READ = "vasp.read_structure"
DISTANCE = "structure_analysis.distance"
NEIGHBORS = "structure_analysis.neighbors"
RELAXATION = "structure_analysis.relaxation"
CUBE = "1 0 0\n0 1 0\n0 0 1"
PAIR = "Si H\n1 1\nDirect\n0 0 0\n0.25 0 0"


@pytest.fixture
def system(config: Config, tmp_path: Path) -> tuple[Workbench, Path]:
    root = tmp_path / "slab"
    root.mkdir()
    config.set_enabled_plugins(["vasp", "structure_analysis"])
    bench = Workbench(config)
    bench.runtime.workspaces.add(name="test", workspace_id="test", path=root)
    return bench, root


def geometry(root: Path, body: str, *, name="POSCAR", scale="1", lattice=CUBE) -> Path:
    path = root / name
    path.write_bytes(f"private-title\n{scale}\n{lattice}\n{body}\n".encode())
    return path


def invoke(bench: Workbench, command: str, **kwargs) -> ResultEnvelope:
    return bench.call(command, workspace_id="test", **kwargs)


def result(bench: Workbench, command: str, *, status="ok", **kwargs) -> dict:
    reply = invoke(bench, command, **kwargs)
    assert reply.status == status, reply.to_jsonable()
    assert not reply.errors
    return reply.to_jsonable()["data"]


def test_one_file_only_with_exact_byte_provenance(system, monkeypatch):
    w, root = system
    geometry(root, PAIR)
    path = geometry(root, "Si H\n1 1\nSelective dynamics\nCartesian\n0 0 0 T F T\n.25 0 0 T T T", name="CONTCAR", scale="2")
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n") + b"\r\n0 0 0\r\n0 0 0\r\n")
    original = path.read_bytes()
    for name in ("POTCAR", "WAVECAR", "CHGCAR", "OUTCAR", "INCAR", "vasprun.xml"):
        (root / name).write_bytes(b"must-not-open")
    opened = []
    real_open = Path.open

    def checked_open(self, *args, **kwargs):
        if self.parent == root:
            opened.append(self.name)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked_open)
    page = result(w, READ, source="CONTCAR", limit=1)
    assert opened == ["CONTCAR"]
    assert page["source_files"] == [{
        "relative_path": "CONTCAR", "role": "CONTCAR",
        "size_bytes": len(original), "sha256": hashlib.sha256(original).hexdigest(),
    }]
    assert page["selective_dynamics"] is True and page["constraint_basis"] == "direct"
    assert page["rows"][0]["movable"] == [True, False, True]
    assert page["next_offset"] == 1 and page["total_rows"] == 2
    last = result(w, READ, source="CONTCAR", offset=1, expected_id=page["dataset_id"])
    assert last["next_offset"] is None and last["dataset_id"] == page["dataset_id"]
    assert last["rows"][0]["cartesian_A"] == [0.5, 0, 0]
    assert last["rows"][0]["fractional"] == [0.25, 0, 0]
    assert "private-title" not in json.dumps(last)
    assert path.read_bytes() == original


@pytest.mark.parametrize("body", [
    "H He\n1 1\nDirect\n0 0 0\n.25 0 0",
    "1 1\nDirect\n0 0 0 H\n.25 0 0 He",
    "1 1\nSelective dynamics\nDirect\n0 0 0 T T T H\n.25 0 0 T T T He",
])
def test_explicit_species_and_direct_flags(system, body):
    w, root = system
    geometry(root, body, scale="-8")
    data = result(w, READ)
    assert [site["element"] for site in data["rows"]] == ["H", "He"]
    assert data["rows"][0]["movable"] == ([True] * 3 if "Selective" in body else None)
    assert data["lattice_A"][0][0] == pytest.approx(2)
    assert data["rows"][1]["cartesian_A"][0] == pytest.approx(0.5)


@pytest.mark.parametrize("body,reason", [
    ("1 1\nDirect\n0 0 0\n.25 0 0", "missing_species"),
    ("1\nDirect\n0 0 0 F F F", "missing_species"),
    ("2\nDirect\n0 0 0 O\n.25 0 0 H", "missing_species"),
    ("+999999999\n1\nDirect\n0 0 0", "missing_species"),
    ("Si\n1\nSelective dynamics\nDirect\n0 0 0 T F", "invalid_constraints"),
    ("Si\n1\nSelective dynamics\nDirect\n0 0 0 T F X", "invalid_constraints"),
    ("Si\n1\nDirect\n0 0 NaN", "shape_mismatch"),
    ("Si\n1\nDirect\n0 0 1e999", "non_finite"),
    ("Si\n2\nDirect\n0 0 0", "shape_mismatch"),
    ("Si\n1\nDirect\n0 0 0\n.25 0 0", "shape_mismatch"),
    ("Si H\n1\nDirect\n0 0 0", "shape_mismatch"),
    ("Si\n4097\nDirect\n0 0 0", "record_limit"),
    ("Si\n0\nDirect\n0 0 0", "record_limit"),
    ("Si\n1\nUnknown\n0 0 0", "unsupported_layout"),
])
def test_rejects_unsupported_geometry_without_source_disclosure(system, body, reason):
    w, root = system
    geometry(root, body)
    reply = invoke(w, READ)
    assert reply.status == "invalid" and reply.data is None
    assert reply.errors[0].code == "CALCULATION_INVALID"
    assert reply.errors[0].details["reason"] == reason
    assert "private-title" not in json.dumps(reply.to_jsonable())


def test_structure_guard_and_budgets(system):
    w, root = system
    assert invoke(w, READ).errors[0].details["reason"] == "source_missing"
    for args in ({"calculation_path": ".."}, {"calculation_path": str(root)}, {"source": "POTCAR"}):
        assert invoke(w, READ, **args).status == "invalid"
    path = root / "POSCAR"
    path.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    assert invoke(w, READ).errors[0].code == "FILE_TOO_LARGE"
    path.write_bytes(b"x" * 16385)
    assert invoke(w, READ).errors[0].details["reason"] == "record_limit"
    path.write_bytes(b"\xff")
    assert invoke(w, READ).status == "invalid"


def test_continuation_requires_same_source_and_selection(system):
    w, root = system
    path = geometry(root, PAIR)
    page = result(w, READ, limit=1)
    assert invoke(w, READ, offset=1).errors[0].code == "ARGUMENT_INVALID"
    args = {"offset": 1, "expected_id": page["dataset_id"]}
    assert invoke(w, READ, offset=3, expected_id=page["dataset_id"]).errors[0].code == "ARGUMENT_INVALID"
    assert result(w, READ, offset=2, expected_id=page["dataset_id"])["rows"] == []
    path.write_bytes(path.read_bytes().replace(b"0.25", b"0.26"))
    assert invoke(w, READ, **args).errors[0].details["reason"] == "dataset_changed"
    n = result(w, NEIGHBORS, site_index=1, cutoff_a=1.5, limit=1)
    assert n["coordination_number"] > n["returned_rows"] == 1
    mismatch = invoke(w, NEIGHBORS, site_index=1, cutoff_a=1.4, offset=1, expected_id=n["dataset_id"])
    assert mismatch.errors[0].details["reason"] == "dataset_changed"


def test_page_size_can_shrink_without_dropping_rows():
    rows = [{"id": i, "value": "雪" * 10000} for i in range(10)]
    params = {"offset": 0, "limit": 10}
    all_rows = []
    while True:
        page = paged_result("test.page", params, {"layout_version": "fixture-1"}, rows)
        assert len(json.dumps(page.to_jsonable(), ensure_ascii=False, separators=(",", ":")).encode()) <= PAGE_BYTES
        assert 0 < page.data["returned_rows"] < 10
        all_rows.extend(page.data["rows"])
        if page.data["next_offset"] is None:
            break
        params.update(offset=page.data["next_offset"], expected_id=page.data["dataset_id"])
    assert all_rows == rows


def test_minimum_image_outside_adjacent_cells(system):
    w, root = system
    geometry(root, PAIR.replace("0.25 0 0", "0 0.49 0"), lattice="1 0 0\n10 1 0\n0 0 1")
    page = result(w, DISTANCE, site_a=1, site_b=2)
    assert page["image"] == [-5, 0, 0]
    assert page["distance_A"] == pytest.approx(math.hypot(0.1, 0.49))
    assert page["nearest_image_count"] == 1
    direct = result(w, DISTANCE, site_a=1, site_b=2, periodic_axes="none")
    assert direct["distance_A"] == pytest.approx(math.hypot(4.9, 0.49))
    explicit = result(w, DISTANCE, site_a=1, site_b=2, image=[0, 0, 0])
    assert explicit["nearest_image_count"] is None and explicit["distance_A"] == direct["distance_A"]
    close = result(w, NEIGHBORS, site_index=1, cutoff_a=0.51)
    assert close["coordination_number"] == 1 and close["rows"][0]["image"] == [-5, 0, 0]


def test_random_skew_images_match_independent_exhaustive_search():
    rng = random.Random(20261212)
    for axes in ["a", "bc", "ab", "abc", "none"]:
        shifts = list(itertools.product(*(range(-6, 7) if axis in axes else (0,) for axis in "abc")))
        for _ in range(10):
            lattice = [[2, 0, 0], [rng.uniform(-1.5, 1.5), 2, 0], [rng.uniform(-1, 1), rng.uniform(-1, 1), 2]]
            delta = tuple(rng.uniform(-1.5, 1.5) for _ in range(3))
            check = {}
            for n in shifts:
                xyz = [sum((delta[j] + n[j]) * lattice[j][i] for j in range(3)) for i in range(3)]
                check[n] = math.dist(xyz, (0, 0, 0))
            cell = Cell(lattice, axes)
            nearest, count = cell.closest(delta)
            assert count == 1 and nearest.distance == pytest.approx(min(check.values()), abs=1e-12)
            assert nearest.shift == min(check, key=check.get)
            assert {i.shift for i in cell.within(delta, 2.75)} == {s for s, d in check.items() if d <= 2.75}


@pytest.mark.parametrize("axes,count", [("abc", 6), ("ab", 4), ("c", 2), ("none", 0)])
def test_coordination_counts_images_and_includes_the_cutoff(system, axes, count):
    w, root = system
    geometry(root, "H\n1\nDirect\n0 0 0")
    args = dict(site_index=1, periodic_axes=axes, cutoff_a=1, limit=2)
    page = result(w, NEIGHBORS, **args)
    assert page["coordination_number"] == count
    assert page["counts_by_element"] == ({"H": count} if count else {})
    assert page["nearest_distance_A"] == (1 if count else None)
    images = []
    while True:
        images.extend(row["image"] for row in page["rows"])
        assert all(row["distance_A"] == 1 and row["site_index"] == 1 for row in page["rows"])
        if page["next_offset"] is None:
            break
        page = result(w, NEIGHBORS, **args, offset=page["next_offset"], expected_id=page["dataset_id"])
    assert len(images) == count and images == sorted(images)
    assert [0, 0, 0] not in images


def test_coordinates_with_coincidences_and_multiple_minima(system):
    w, root = system
    geometry(root, PAIR.replace("0.25 0 0", "0.5 0.5 0.5"))
    page = result(w, DISTANCE, site_a=1, site_b=2)
    assert page["nearest_image_count"] == 8 and page["image"] == [-1, -1, -1]
    assert result(w, DISTANCE, site_a=1, site_b=1, image=[0, 1, 0])["distance_A"] == 1
    geometry(root, PAIR.replace("0.25", "1.0"))
    assert result(w, DISTANCE, site_a=1, site_b=2, status="partial")["distance_A"] == 0
    assert result(w, NEIGHBORS, site_index=1, cutoff_a=0.5, status="partial")["coordination_number"] == 1


@pytest.mark.parametrize("command,params", [
    (DISTANCE, {"site_a": 0, "site_b": 2}),
    (DISTANCE, {"site_a": 1, "site_b": 3}),
    (DISTANCE, {"site_a": 1, "site_b": 1}),
    (DISTANCE, {"site_a": 1, "site_b": 2, "image": [0, 0, 1], "periodic_axes": "ab"}),
    (DISTANCE, {"site_a": 1, "site_b": 2, "image": [1, True, 0]}),
    (NEIGHBORS, {"site_index": 1, "cutoff_a": 0}),
    (NEIGHBORS, {"site_index": 1, "cutoff_a": float("inf")}),
    (NEIGHBORS, {"site_index": 1, "cutoff_a": 1, "periodic_axes": "ba"}),
    (RELAXATION, {"constraint_tolerance": 0.1000001}),
])
def test_selection_errors_are_invalid(system, command, params):
    w, root = system
    geometry(root, PAIR)
    reply = invoke(w, command, **params)
    assert reply.status == "invalid" and reply.errors[0].code == "ARGUMENT_INVALID"


def test_resource_limits_are_enforced_before_large_image_expansion(system):
    w, root = system
    geometry(root, PAIR, scale="0.0001")
    assert invoke(w, NEIGHBORS, site_index=1, cutoff_a=50).errors[0].details["reason"] == "image_limit"
    geometry(root, PAIR)
    assert invoke(w, NEIGHBORS, site_index=1, cutoff_a=16).errors[0].details["reason"] == "neighbor_limit"
    geometry(root, PAIR, lattice="1 0 0\n1 1e-12 0\n0 0 1")
    assert invoke(w, DISTANCE, site_a=1, site_b=2).errors[0].details["reason"] == "singular_cell"


def test_relaxation_preserves_fractional_constraints_in_cartesian_mode(system):
    w, root = system
    # b=(1,2,0) points partly along Cartesian x. Motion along b must not
    # trigger a constraint on the first direct component.
    lattice = "2 0 0\n1 2 0\n0 0 2"
    initial = "Si H\n1 1\nSelective dynamics\nCartesian\n0 0 0 F T F\n1.98 0 0 T T T"
    final = initial.replace("0 0 0 F", "0.1 0.2 0 F").replace("1.98", "0.02")
    geometry(root, initial, lattice=lattice)
    geometry(root, final, lattice=lattice, name="CONTCAR")
    page = result(w, RELAXATION, limit=1)
    assert page["constraints"]["outcome"] == "satisfied"
    assert page["constraints"]["fixed_components"] == 2
    assert page["rows"][0]["fixed_delta_fractional"] == {"a": 0, "c": 0}
    assert page["rows"][0]["displacement_A"] == pytest.approx([0.1, 0.2, 0.0])
    assert page["max_displacement_A"] == pytest.approx(math.sqrt(0.05))
    assert page["rms_displacement_A"] == pytest.approx(math.sqrt((0.05 + 0.04**2) / 2))
    last = result(w, RELAXATION, offset=1, expected_id=page["dataset_id"])
    assert last["rows"][0]["displacement_norm_A"] == pytest.approx(0.04)
    assert last["rows"][0]["image"] == [1, 0, 0]
    geometry(root, final.replace("0.1 0.2", "0.11 0.2"), lattice=lattice, name="CONTCAR")
    changed = result(w, RELAXATION, status="partial")
    assert changed["constraints"]["outcome"] == "violated"
    assert changed["constraints"]["violated_components"] == 1
    assert changed["rows"][0]["violated_axes"] == ["a"]
    assert result(w, RELAXATION, constraint_tolerance=0.006)["constraints"]["outcome"] == "satisfied"
    assert invoke(w, RELAXATION, offset=1, expected_id=page["dataset_id"]).status == "invalid"


def test_cell_change_order_mask_and_minimum_image_ambiguity(system):
    w, root = system
    geometry(root, PAIR)
    geometry(root, PAIR, scale="2", name="CONTCAR")
    data = result(w, RELAXATION)
    assert data["max_displacement_A"] == 0 and data["volume_change_fraction"] == 7
    assert data["constraints"]["outcome"] == "not_applicable"
    geometry(root, PAIR.replace("Si H", "H Si"), name="CONTCAR")
    assert invoke(w, RELAXATION).errors[0].details["reason"] == "site_order_mismatch"
    geometry(root, "Si H\n1 1\nSelective dynamics\nDirect\n0 0 0 F F F\n0.25 0 0 T T T")
    geometry(root, PAIR.replace("0 0 0", "1 0 0").replace("0.25", "0.75"), name="CONTCAR")
    data = result(w, RELAXATION, status="partial")
    assert data["constraints"]["changed_mask_sites"] == 2
    assert data["constraints"]["outcome"] == "satisfied"
    assert data["ambiguous_images"] == 1
    isolated = result(w, RELAXATION, periodic_axes="none", status="partial")
    assert isolated["constraints"]["outcome"] == "violated"


def test_large_structure_pages_and_refusal_to_merge_inconsistent_pages(system, monkeypatch):
    w, root = system
    geometry(root, "O\n257\nDirect\n" + "\n".join(f"{i / 257} 0 0" for i in range(257)))
    assert result(w, DISTANCE, site_a=1, site_b=257)["distance_A"] == pytest.approx(1 / 257)
    original = PluginContext.call

    def changed(self, command, **args):
        page = original(self, command, **args)
        if args.get("offset") == 256:
            page.data["source_files"][0]["sha256"] = "0" * 64
        return page

    monkeypatch.setattr(PluginContext, "call", changed)
    reply = invoke(w, DISTANCE, site_a=1, site_b=257)
    assert reply.status == "invalid" and reply.errors[0].details["reason"] == "structure_page_invalid"

def test_assignment_and_ties_match_exhaustive_permutations():
    from dft_workbench.plugins.structure_analysis.site_order import _assignment

    rng = random.Random(9023)
    for n in range(1, 7):
        for trial in range(18):
            costs = [[float(rng.randrange(5)) if trial % 2 else rng.random() for _ in range(n)] for _ in range(n)]
            selected, tied = _assignment(costs)
            values = sorted(math.fsum(costs[i][j] for i, j in enumerate(p)) for p in itertools.permutations(range(n)))
            assert sorted(selected) == list(range(n))
            assert math.fsum(costs[i][j] for i, j in enumerate(selected)) == values[0]
            assert tied == (n > 1 and values[1] - values[0] <= max(1, values[0]) * 1e-12)


@pytest.mark.parametrize(("matrix", "tied"), [
    ([[0., 0.], [5e-13, 0.]], True),
    ([[0., 0.], [2e-12, 0.]], False),
    ([[1e6, 1e6], [1e6 + 1e-6, 1e6]], True),
    ([[0., 0., 5.], [5., 0., 0.], [0., 5., 0.]], True),
    ([[0., 0., 5.], [5., 0., 0.], [1., 5., 0.]], False),
])
def test_assignment_detects_near_ties_and_three_cycles(matrix, tied):
    from dft_workbench.plugins.structure_analysis.site_order import _assignment

    assert _assignment(matrix)[1] is tied


def test_optional_site_check_preserves_original_constraints_and_pages(system):
    w, root = system
    geometry(root, "Si H\n2 1\nSelective dynamics\nDirect\n.1 0 0 F T T\n.3 0 0 T T T\n.7 0 0 T T T")
    geometry(root, "Si H\n2 1\nSelective dynamics\nDirect\n.3 0 0 F T T\n.1 0 0 T T T\n.7 0 0 T T T", name="CONTCAR")
    ordered = result(w, RELAXATION, status="partial")
    assert ordered == result(w, RELAXATION, status="partial", check_site_order=False)
    assert "site_order_check" not in ordered
    page = result(w, RELAXATION, check_site_order=True, limit=1, status="partial")
    assert page["mapping"] == "file_order"
    assert page["site_order_check"]["outcome"] == "lower_rms"
    assert page["site_order_check"]["reassigned_sites"] == 2
    assert page["site_order_check"]["minimum_rms_displacement_A"] == 0
    assert page["constraints"] == ordered["constraints"]
    assert page["constraints"]["outcome"] == "violated"
    assert page["rms_displacement_A"] == ordered["rms_displacement_A"] > 0
    assert page["rows"][0]["violated_axes"] == ["a"]
    assert page["dataset_id"] != ordered["dataset_id"]
    params = {"offset": page["next_offset"], "expected_id": page["dataset_id"]}
    assert invoke(w, RELAXATION, **params).errors[0].details["reason"] == "dataset_changed"
    tail = result(w, RELAXATION, check_site_order=True, status="partial", **params)
    assert tail["site_order_check"] == page["site_order_check"]
    rows = page["rows"] + tail["rows"]
    assert [r["geometric_final_site"] for r in rows] == [2, 1, 3]
    assert all(r["geometric_distance_A"] == 0 for r in rows)


def test_site_assignment_is_global_and_element_specific(system):
    w, root = system
    geometry(root, "H O\n2 1\nDirect\n.4 0 0\n.6 0 0\n.51 0 0")
    geometry(root, "H O\n2 1\nDirect\n.51 0 0\n0 0 0\n.4 0 0", name="CONTCAR", scale="2")
    data = result(w, RELAXATION, periodic_axes="none", check_site_order=True, status="partial")
    rows = data["rows"]
    # Both H atoms individually prefer the first final H. The O cannot be used for H.
    assert [r["geometric_final_site"] for r in rows] == [2, 1, 3]
    assert [r["geometric_distance_A"] for r in rows] == pytest.approx([.8, .18, .22])
    assert data["site_order_check"]["minimum_rms_displacement_A"] == pytest.approx(
        math.sqrt((.8 ** 2 + .18 ** 2 + .22 ** 2) / 3)
    )


def test_ambiguous_group_withholds_only_affected_matches(system):
    w, root = system
    geometry(root, "Si H\n2 1\nDirect\n.25 0 0\n.75 0 0\n.4 0 0")
    geometry(root, "Si H\n2 1\nDirect\n0 0 0\n.5 0 0\n.4 0 0", name="CONTCAR")
    data = result(w, RELAXATION, check_site_order=True, status="partial")
    check = data["site_order_check"]
    assert check["outcome"] == "ambiguous" and check["ambiguous_elements"] == ["Si"]
    assert check["reassigned_sites"] is None and data["ambiguous_images"] == 0
    assert [r["geometric_final_site"] for r in data["rows"]] == [None, None, 3]
    assert [r["geometric_distance_A"] for r in data["rows"]] == [None, None, 0]
    isolated = result(w, RELAXATION, check_site_order=True, periodic_axes="none")
    assert isolated["site_order_check"]["outcome"] == "file_order_minimum"
    assert isolated["site_order_check"]["reassigned_sites"] == 0


@pytest.mark.parametrize(("names", "numbers"), [("H", "129"), ("H Si O", "120 120 100")])
def test_site_order_resource_limits_do_not_change_standard_mode(system, names, numbers):
    w, root = system
    n = sum(map(int, numbers.split()))
    body = f"{names}\n{numbers}\nDirect\n" + "\n".join(f"{i/n} 0 0" for i in range(n))
    geometry(root, body)
    geometry(root, body, name="CONTCAR")
    assert result(w, RELAXATION, limit=1)["total_rows"] == n
    assert invoke(w, RELAXATION, check_site_order=True).errors[0].details["reason"] == "site_match_limit"


def test_site_check_cannot_bypass_source_order_or_image_limits(system, monkeypatch):
    from dft_workbench.plugins.structure_analysis import geometry as module

    w, root = system
    geometry(root, PAIR)
    geometry(root, PAIR.replace("Si H", "H Si"), name="CONTCAR")
    assert invoke(w, RELAXATION, check_site_order=True).errors[0].details["reason"] == "site_order_mismatch"
    for name in ("POSCAR", "CONTCAR"):
        geometry(root, "H\n2\nDirect\n0 0 0\n.2 0 0", name=name)
    assert invoke(w, RELAXATION, check_site_order="true").errors[0].code == "ARGUMENT_INVALID"
    monkeypatch.setattr(module, "_MAX_CANDIDATES", 2)
    assert result(w, RELAXATION)["ambiguous_images"] == 0
    assert invoke(w, RELAXATION, check_site_order=True).errors[0].details["reason"] == "image_limit"
