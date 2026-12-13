from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest
from trajectory_fixtures import CUBE, MIDDLE, START, TITLE, xdatcar

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.context import PluginContext
from dft_workbench.core.pagination import PAGE_BYTES
from dft_workbench.plugins.structure_analysis import geometry, trajectory_source
from dft_workbench.plugins.vasp import trajectory

READ = "vasp.read_xdatcar"
TRACK = "structure_analysis.trajectory"


@pytest.fixture
def system(config: Config, tmp_path: Path):
    config.set_enabled_plugins(["vasp", "structure_analysis"])
    wb = Workbench(config)
    root = tmp_path / "md"
    root.mkdir()
    path = root / "XDATCAR"
    path.write_text(xdatcar(), encoding="utf-8")
    wb.runtime.workspaces.add(name="md", workspace_id="md", path=root)
    return wb, path


def call(wb, name=READ, *, status=None, **kw):
    reply = wb.call(name, workspace_id="md", **kw)
    assert not reply.errors, reply.errors
    assert reply.status == (status or ("ok" if name == READ else "partial"))
    body = json.dumps(reply.to_jsonable(), allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    assert len(body.encode()) <= PAGE_BYTES and TITLE not in body
    return reply.to_jsonable()["data"]


def reject(wb, name=READ, code="CALCULATION_INVALID", **kw):
    reply = wb.call(name, workspace_id="md", **kw)
    assert reply.errors and reply.errors[0].code == code, reply.to_jsonable()
    assert TITLE not in json.dumps(reply.to_jsonable())
    return reply.errors[0].details.get("reason")


def test_saved_frame_order_is_distinct_from_configuration_number(system):
    wb, path = system
    path.write_text(xdatcar(numbers=[50, 100, 150], repeated=True, labels=["H", "He"]))
    original = path.read_bytes()
    result = call(wb, start_frame=1, end_frame=3, stride=2, site_indices=[2, 1], limit=1)
    assert result["source_files"] == [{
        "relative_path": "XDATCAR", "role": "XDATCAR", "size_bytes": len(original),
        "sha256": hashlib.sha256(original).hexdigest(),
    }]
    assert result["frame_count"] == 3 and result["selected_frame_count"] == 2
    assert result["configuration_interval"] == 50 and result["repeated_headers"] == 2
    assert not result["variable_cell"] and result["next_offset"] == 1
    row = result["rows"][0]
    assert row["frame_index"] == 1 and row["configuration_number"] == 50
    assert row["site_indices"] == [2, 1] and row["elements"] == ["He", "H"]
    assert row["fractional"] == [[0.5, 0, 0], [0.9, 0, 0]]
    more = call(wb, stride=2, end_frame=3, site_indices=[2, 1], offset=1, expected_id=result["dataset_id"])
    assert more["next_offset"] is None and more["rows"][0]["configuration_number"] == 150
    assert more["rows"][0]["frame_index"] == 3
    assert path.read_bytes() == original
    reason = reject(wb, offset=1, expected_id=result["dataset_id"], stride=2, end_frame=3, site_indices=[1, 2])
    assert reason == "dataset_changed"


def test_per_frame_minimum_image_and_unwrapped_motion(system):
    wb, _ = system
    profile = call(wb, TRACK, pair=[1, 2])
    assert profile["source_dataset_id"] == call(wb)["dataset_id"]
    assert profile["pair_elements"] == ["H", "He"]
    assert profile["elapsed_time_fs"] is None
    a, b, c = profile["rows"]
    assert a["step"] is None and a["mean_path_A"] == a["unwrapped_msd_A2"] == 0
    assert a["pair"]["distance_A"] == pytest.approx(4)
    assert b["pair"]["nearest_image_count"] == 2 and b["pair"]["image"] is None
    assert b["step"]["rms_A"] == pytest.approx(math.sqrt(2.5))
    assert b["step"]["maximum_site"] == 1 and b["step"]["maximum_A"] == pytest.approx(2)
    assert b["step"]["ambiguous_sites"] == 0 and b["unwrapped_msd_A2"] == pytest.approx(2.5)
    assert c["step"]["rms_A"] == pytest.approx(math.sqrt(4.5))
    assert c["pair"]["distance_A"] == pytest.approx(2)
    assert profile["ambiguous_pair_count"] == 1 and profile["ambiguous_step_count"] == 0
    assert profile["mean_path_A"] == pytest.approx(3)
    assert profile["final_unwrapped_msd_A2"] == pytest.approx(13)
    nonperiodic = call(wb, TRACK, periodic_axes="bc", site_indices=[1])
    assert nonperiodic["rows"][1]["step"]["maximum_A"] == pytest.approx(8)
    assert nonperiodic["mean_path_A"] == pytest.approx(11)
    assert nonperiodic["final_unwrapped_msd_A2"] == pytest.approx(25)
    tail = call(wb, TRACK, start_frame=2, end_frame=3, site_indices=[2, 1], pair=[1, 2])
    assert tail["rows"][0]["step"] is None and tail["mean_path_A"] == pytest.approx(1.5)
    assert tail["final_unwrapped_msd_A2"] == pytest.approx(4.5)
    single = call(wb, TRACK, start_frame=2, end_frame=2)
    assert single["final_unwrapped_msd_A2"] is single["mean_path_A"] is None


def test_tie_in_step_stops_net_but_not_scalar_distance(system):
    wb, path = system
    path.write_text(xdatcar([[(0, 0, 0)], [(0.5, 0, 0)], [(0.6, 0, 0)]], group="C\n1"))
    result = call(wb, TRACK)
    assert result["ambiguous_step_count"] == 1
    assert result["rows"][1]["step"]["ambiguous_sites"] == 1
    assert result["mean_path_A"] == pytest.approx(6)
    assert [r["unwrapped_msd_A2"] for r in result["rows"]] == [0, None, None]


def test_cell_change_removes_homogeneous_strain(system):
    wb, path = system
    stretched = "2 0 0\n0 1 0\n0 0 1"
    path.write_text(xdatcar([START, START, MIDDLE], lattices=[CUBE, stretched, stretched]))
    result = call(wb, TRACK, pair=[1, 2])
    assert result["variable_cell"]
    assert [r["volume_A3"] for r in result["rows"]] == [1000, 2000, 2000]
    assert result["rows"][1]["step"]["rms_A"] == 0
    assert result["rows"][1]["pair"]["distance_A"] == pytest.approx(8)
    assert result["rows"][2]["step"]["maximum_A"] == pytest.approx(4)
    assert result["final_unwrapped_msd_A2"] is None
    fixed = call(wb, TRACK, start_frame=2)
    assert not fixed["variable_cell"] and fixed["final_unwrapped_msd_A2"] == pytest.approx(10)


def test_skew_lattice_nearest_image(system):
    wb, path = system
    frame = [(0, 0, 0), (0.49, 0.49, 0)]
    path.write_text(xdatcar([frame], scale="1", lattice="1 0 0\n0.9 0.1 0\n0 0 1"))
    pair = call(wb, TRACK, pair=[1, 2])["rows"][0]["pair"]
    assert pair["distance_A"] == pytest.approx(math.hypot(0.031, 0.051))
    assert pair["image"] == [0, -1, 0]


def test_negative_volume_fixed_width_and_nonuniform_sampling(system):
    wb, path = system
    source = xdatcar(numbers=[4, 5, 9], scale="-125").replace(
        "0.90000000  0.00000000  0.00000000", "-0.90000000-0.01000000-0.10000000"
    )
    path.write_text(source)
    data = call(wb, status="partial")
    assert data["configuration_interval"] is None and data["rows"][0]["volume_A3"] == pytest.approx(125)
    assert data["rows"][0]["fractional"][0] == [-0.9, -0.01, -0.1]
    assert call(wb, TRACK)["configuration_interval"] is None


@pytest.mark.parametrize(("source", "reason"), [
    ("", "trajectory_missing"),
    (xdatcar(numbers=[1, 2, 2]), "trajectory_sequence"),
    (xdatcar(numbers=[10, 12, 1]), "trajectory_sequence"),
    (xdatcar().replace("Direct", "Cartesian"), "trajectory_marker"),
    (xdatcar().replace("Direct configuration=      2", ""), "trajectory_marker"),
    (xdatcar().replace("Direct configuration=      2", "Direct configuration=      ?"), "trajectory_marker"),
    (xdatcar(scale="0"), "trajectory_scale"),
    (xdatcar(lattice="1 0 0\n2 0 0\n0 0 1"), "trajectory_lattice"),
    (xdatcar(lattice="0 1 0\n1 0 0\n0 0 1"), "trajectory_lattice"),
    (xdatcar(group="H He\n1"), "trajectory_species"),
    (xdatcar(group="H Xx\n1 1"), "trajectory_species"),
    (xdatcar(group="H H\n2048 2049"), "trajectory_species"),
    (xdatcar(labels=["He", "H"]), "trajectory_labels"),
    (xdatcar(repeated=True).replace("H He", "He H", 1), "trajectory_order"),
    (xdatcar().replace("0.90000000", "nan"), "shape_mismatch"),
    (xdatcar().replace("0.90000000", "1e400"), "non_finite"),
    (xdatcar().replace("0.90000000", "1e7"), "trajectory_range"),
    (xdatcar().replace("0.90000000  0.00000000", "0.900.000"), "shape_mismatch"),
    (xdatcar().replace("0.90000000", "0.0 0.1"), "shape_mismatch"),
    (xdatcar() + TITLE + "\n", "trajectory_truncated"),
    (xdatcar() + "\n0.1 0.2 0.3", "trajectory_marker"),
    ("\n".join(xdatcar().splitlines()[:-1]), "trajectory_truncated"),
    ("a" * 16_385 + "\n" + xdatcar(), "record_limit"),
])
def test_reject_truncation_corruption_and_restarts_even_outside_page(system, source, reason):
    wb, path = system
    path.write_text(source, encoding="utf-8")
    for command in (READ, TRACK):
        assert reject(wb, command, end_frame=1, limit=1) == reason


@pytest.mark.parametrize(("command", "params"), [
    (READ, {"site_indices": []}),
    (READ, {"site_indices": [1, 1]}),
    (READ, {"site_indices": [3]}),
    (READ, {"start_frame": 2, "end_frame": 1}),
    (READ, {"end_frame": 4}),
    (READ, {"stride": 0}),
    (READ, {"start_frame": 0}),
    (READ, {"offset": 1}),
    (TRACK, {"stride": 2}),
    (TRACK, {"pair": [1, 1]}),
    (TRACK, {"pair": [1, 2], "site_indices": [2]}),
    (TRACK, {"pair": [1, 2, 3]}),
    (TRACK, {"periodic_axes": "xy"}),
])
def test_invalid_frame_selection(system, command, params):
    wb, _ = system
    reject(wb, command, code="ARGUMENT_INVALID", **params)


@pytest.mark.parametrize("name", [READ, TRACK])
def test_page_continuation_protects_against_changed_selection_and_source(system, name):
    wb, path = system
    first = call(wb, name, limit=1)
    params = {"offset": first["next_offset"], "expected_id": first["dataset_id"]}
    assert call(wb, name, **params)["returned_rows"] == 2
    assert reject(wb, name, **params, site_indices=[2]) == "dataset_changed"
    path.write_text(xdatcar(numbers=[2, 3, 4]))
    assert reject(wb, name, **params) == "dataset_changed"


def test_block_boundaries_registration_and_single_source_pass(system, monkeypatch):
    wb, path = system
    sites = [(i / 201, 0.0001, 0.2) for i in range(201)]
    path.write_text(xdatcar([sites] * 78, group="H\n201"))
    d = call(wb, limit=256)
    assert d["blocks_per_frame"] == 2 and d["total_rows"] == 156
    assert d["next_offset"] == d["returned_rows"] < d["total_rows"]
    assert d["rows"][1]["site_indices"] == list(range(129, 202))
    assert d["rows"][1]["site_offset"] == 128
    old = Path.open
    visits = []

    def track(file, *args, **kwargs):
        if file.parent == path.parent:
            visits.append(file.name)
        return old(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    profile = call(wb, TRACK, pair=[199, 201])
    assert profile["total_rows"] == 78 and profile["mean_path_A"] == 0
    assert profile["rows"][0]["pair"]["distance_A"] == pytest.approx(10 * 2 / 201)
    assert visits == ["XDATCAR"]


def test_image_budget_shared_across_frame_cells(system, monkeypatch):
    wb, path = system
    path.write_text(xdatcar([START] * 6, repeated=True))
    monkeypatch.setattr(geometry, "_MAX_CANDIDATES", 8)
    assert reject(wb, TRACK) == "image_limit"


def test_bounded_positions_and_source_limits(system, monkeypatch):
    wb, path = system
    with monkeypatch.context() as mp:
        mp.setattr(trajectory, "_MAX_BYTES", path.stat().st_size - 1)
        assert wb.call(READ, workspace_id="md").errors
    with monkeypatch.context() as mp:
        mp.setattr(trajectory, "_MAX_POSITIONS", 5)
        assert reject(wb) == "record_limit"
    with monkeypatch.context() as mp:
        mp.setattr(trajectory, "_MAX_FRAMES", 2)
        assert reject(wb) == "record_limit"
    with monkeypatch.context() as mp:
        mp.setattr(trajectory_source, "_MAX_SELECTED", 5)
        assert reject(wb, TRACK) == "trajectory_limit"
        assert call(wb, TRACK, site_indices=[1])["selected_site_count"] == 1
    assert wb.call(READ, workspace_id="md", calculation_path="../").errors
    assert wb.call(TRACK, workspace_id="md", calculation_path=str(path.parent)).errors
    path.unlink()
    assert reject(wb) == "source_missing"


@pytest.mark.parametrize("mutation", [
    "frame", "volume", "site", "order", "label", "source", "identity", "bounds", "configuration", "definition",
    "missing", "next", "incomplete", "count",
])
def test_untrusted_public_page_cannot_silently_change_geometry(system, monkeypatch, mutation):
    wb, _ = system
    original = PluginContext.call

    def broken(context, name, **params):
        assert name == READ
        params["limit"] = 1
        response = original(context, name, **params)
        if params["offset"] != 1:
            return response
        d = response.data
        row = d["rows"][0]
        if mutation == "frame":
            row["frame_index"] = 1
        if mutation == "volume":
            row["volume_A3"] = 50
        if mutation == "site":
            row["site_indices"][0] = 2
        if mutation == "order":
            row["elements"].reverse()
        if mutation == "label":
            row["elements"][0] = TITLE
        if mutation == "source":
            d["source_files"][0]["sha256"] = "b" * 64
        if mutation == "identity":
            d["dataset_id"] = "a" * 64
        if mutation == "bounds":
            d["last_selected_frame"] = 2
        if mutation == "configuration":
            row["configuration_number"] = 2_000
        if mutation == "definition":
            d["layout_version"] = "future"
        if mutation == "missing":
            row["fractional"].pop()
        if mutation == "next":
            d["next_offset"] = 1
        if mutation == "incomplete":
            d["rows"] = []
        if mutation == "count":
            d["total_rows"] = 50_000
        return response

    monkeypatch.setattr(PluginContext, "call", broken)
    assert reject(wb, TRACK) == "trajectory_page_invalid"
