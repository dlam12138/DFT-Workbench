"""Tests for ADR 0034 explicit multi-segment XDATCAR linking and site exchange verification."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest
from trajectory_fixtures import CUBE, xdatcar

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.runtime import Runtime
from dft_workbench.interfaces import cli
from dft_workbench.plugins.structure_analysis import exchange, geometry, trajectory_source

TRACK = "structure_analysis.trajectory"


def _write_seg(root: Path, rel: str, text: str) -> Path:
    directory = root / rel
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "XDATCAR"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def ws(config: Config, tmp_path: Path) -> tuple[Config, Workbench, Path]:
    config.set_enabled_plugins(["vasp", "structure_analysis", "data_export"])
    root = tmp_path / "md"
    root.mkdir()
    wb = Workbench(config)
    wb.runtime.workspaces.add(name="md", workspace_id="md", path=root)
    return config, wb, root


def _ok(wb: Workbench, **kwargs: Any) -> dict[str, Any]:
    reply = wb.call(TRACK, workspace_id="md", **kwargs)
    assert not reply.errors, reply.to_jsonable()
    assert reply.status.value == "partial"
    return reply.to_jsonable()["data"]


def _err(wb: Workbench, code: str = "CALCULATION_INVALID", **kwargs: Any) -> str | None:
    reply = wb.call(TRACK, workspace_id="md", **kwargs)
    assert reply.errors and reply.errors[0].code == code, reply.to_jsonable()
    return reply.errors[0].details.get("reason")


# ---------------------------------------------------------------------------
# Backward compatibility (single-segment trajectory-1 + data_export)
# ---------------------------------------------------------------------------


def test_single_segment_defaults_preserve_trajectory1_and_table_export(ws: tuple[Config, Workbench, Path]) -> None:
    _config, wb, root = ws
    frames = [[(0.0, 0.0, 0.0), (0.5, 0.0, 0.0)], [(0.05, 0.0, 0.0), (0.52, 0.0, 0.0)]]
    _write_seg(root, "run1", xdatcar(frames, group="H He\n1 1", numbers=[1, 2]))

    default_data = _ok(wb, calculation_path="run1")
    explicit_false = _ok(wb, calculation_path="run1", check_site_exchange=False, deduplicate_overlap=False)
    assert default_data == explicit_false
    assert default_data["layout_version"] == "trajectory-1"
    assert "site_exchange_check" not in default_data
    assert "segment_continuity" not in default_data
    assert "exchange_step" not in default_data["rows"][0]
    assert default_data["elapsed_time_fs"] is None

    exported = wb.call(
        "data_export.export_table",
        workspace_id="md",
        calculation_path="run1",
        dataset="trajectory",
        format="json",
        output_path="tables/traj-legacy.json",
    )
    assert not exported.errors, exported.to_jsonable()
    validated = wb.call("data_export.validate", manifest_path=exported.data["manifest_path"])
    assert validated.data["verified"] is True


# ---------------------------------------------------------------------------
# Explicit multi-segment XDATCAR restart linking (trajectory-2)
# ---------------------------------------------------------------------------


def test_overlap_restart_linking_retention_dedup_and_single_frame_seg(ws: tuple[Config, Workbench, Path]) -> None:
    _config, wb, root = ws
    f1 = [(0.1, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f2 = [(0.2, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f3 = [(0.3, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f4 = [(0.4, 0.0, 0.0), (0.5, 0.0, 0.0)]
    _write_seg(root, "seg1", xdatcar([f1, f2], group="H He\n1 1", numbers=[1, 2]))
    _write_seg(root, "seg2", xdatcar([f2, f3], group="H He\n1 1", numbers=[1, 2]))
    _write_seg(root, "seg3", xdatcar([f3], group="H He\n1 1", numbers=[1, 2]))
    _write_seg(root, "seg4", xdatcar([f3, f4], group="H He\n1 1", numbers=[1, 2]))

    # Without deduplication: retains duplicate overlap boundary frames and warns.
    retained = _ok(wb, segment_paths=["seg1", "seg2"])
    assert retained["layout_version"] == "trajectory-2"
    assert retained["source_frame_count"] == 4
    assert retained["configuration_interval"] is None
    assert retained["elapsed_time_fs"] is None
    seam = retained["segment_continuity"]["seams"][0]
    assert seam["continuity_status"] == "overlap_duplicate"
    assert seam["deduplicated"] is False
    assert seam["configuration_relation"] == "restarted_from_1"
    assert seam["duplicate_source_sha256"] is False
    assert seam["seam_step_frame_index"] == 3
    assert [(r["segment_index"], r["segment_frame_index"]) for r in retained["rows"]] == [
        (1, 1), (1, 2), (2, 1), (2, 2),
    ]
    assert retained["final_unwrapped_msd_A2"] == pytest.approx(2.0)

    # With deduplication: drops verified duplicate frames across 4 segments (including 1-frame seg3).
    dedup = _ok(wb, segment_paths=["seg1", "seg2", "seg3", "seg4"], deduplicate_overlap=True)
    assert dedup["source_frame_count"] == 4
    assert [(r["segment_index"], r["segment_frame_index"]) for r in dedup["rows"]] == [
        (1, 1), (1, 2), (2, 2), (4, 2),
    ]
    seg_info = dedup["segment_continuity"]["segments"]
    assert seg_info[2]["emitted_frame_count"] == 0
    assert seg_info[2]["linked_start_frame"] is None
    assert seg_info[2]["linked_end_frame"] is None
    assert dedup["segment_continuity"]["seams"][1]["seam_step_frame_index"] is None
    assert dedup["segment_continuity"]["seams"][2]["seam_step_frame_index"] == 4
    # H moved 0.1 -> 0.4 in 10 A box = 3.0 A; He stationary -> MSD = (9 + 0) / 2 = 4.5 A^2.
    assert dedup["final_unwrapped_msd_A2"] == pytest.approx(4.5)
    assert dedup["mean_path_A"] == pytest.approx(1.5)


def test_continued_step_cell_change_duplicate_sha_and_pagination(ws: tuple[Config, Workbench, Path]) -> None:
    _config, wb, root = ws
    f1 = [(0.1, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f2 = [(0.2, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f3 = [(0.3, 0.0, 0.0), (0.5, 0.0, 0.0)]
    _write_seg(root, "c1", xdatcar([f1, f2], group="H He\n1 1", numbers=[1, 2]))
    _write_seg(root, "c2", xdatcar([f3], group="H He\n1 1", numbers=[3]))

    # deduplicate_overlap=True MUST NOT drop a continued_step frame.
    cont = _ok(wb, segment_paths=["c1", "c2"], deduplicate_overlap=True)
    seam = cont["segment_continuity"]["seams"][0]
    assert seam["continuity_status"] == "continued_step"
    assert seam["deduplicated"] is False
    assert seam["configuration_relation"] == "monotonic_continued"
    assert cont["source_frame_count"] == 3
    assert cont["final_unwrapped_msd_A2"] == pytest.approx(2.0)

    # Cell change at seam stops unwrapped MSD and records lattice_max_diff_A.
    stretched = "2 0 0\n0 1 0\n0 0 1"
    _write_seg(root, "v2", xdatcar([f2], group="H He\n1 1", numbers=[1], lattices=[stretched]))
    cell_var = _ok(wb, segment_paths=["c1", "v2"])
    v_seam = cell_var["segment_continuity"]["seams"][0]
    assert v_seam["continuity_status"] == "cell_change_at_seam"
    assert v_seam["cell_changed"] is True
    assert v_seam["lattice_max_diff_A"] == pytest.approx(10.0)
    assert cell_var["variable_cell"] is True
    assert cell_var["final_unwrapped_msd_A2"] is None

    # Identical file in two distinct dirs flags duplicate_source_sha256.
    _write_seg(root, "dup_a", xdatcar([f1], group="H He\n1 1", numbers=[1]))
    _write_seg(root, "dup_b", xdatcar([f1], group="H He\n1 1", numbers=[1]))
    dup = _ok(wb, segment_paths=["dup_a", "dup_b"])
    assert dup["segment_continuity"]["seams"][0]["duplicate_source_sha256"] is True
    assert dup["segment_continuity"]["seams"][0]["configuration_relation"] == "repeated_boundary_number"

    # Pagination + slicing + pair + dataset_changed guard on segment edit or option change.
    page1 = _ok(wb, segment_paths=["c1", "c2"], start_frame=1, end_frame=3, pair=[1, 2], limit=2)
    assert page1["next_offset"] == 2 and len(page1["rows"]) == 2
    assert page1["pair_elements"] == ["H", "He"]
    page2 = _ok(
        wb,
        segment_paths=["c1", "c2"],
        start_frame=1,
        end_frame=3,
        pair=[1, 2],
        offset=2,
        expected_id=page1["dataset_id"],
    )
    assert page2["next_offset"] is None and len(page2["rows"]) == 1
    assert _err(
        wb,
        segment_paths=["c1", "c2"],
        deduplicate_overlap=True,
        offset=2,
        expected_id=page1["dataset_id"],
    ) == "dataset_changed"
    _write_seg(root, "c2", xdatcar([f3, f1], group="H He\n1 1", numbers=[3, 4]))
    assert _err(
        wb,
        segment_paths=["c1", "c2"],
        start_frame=1,
        end_frame=3,
        pair=[1, 2],
        offset=2,
        expected_id=page1["dataset_id"],
    ) == "dataset_changed"


def test_linked_guardrails_full_species_limits_and_single_open_per_segment(
    ws: tuple[Config, Workbench, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _config, wb, root = ws
    p1 = _write_seg(root, "s1", xdatcar([[(0.0, 0.0, 0.0), (0.3, 0.0, 0.0), (0.6, 0.0, 0.0)]], group="H He O\n1 1 1"))
    p2 = _write_seg(root, "s2", xdatcar([[(0.0, 0.0, 0.0), (0.3, 0.0, 0.0), (0.6, 0.0, 0.0)]], group="H He C\n1 1 1"))
    _write_seg(root, "s3", xdatcar([[(0.0, 0.0, 0.0), (0.3, 0.0, 0.0), (0.6, 0.0, 0.0)]], group="H He O\n1 1 1"))

    # Parameter validation errors.
    _err(wb, code="ARGUMENT_INVALID", calculation_path="s1", segment_paths=["s1", "s3"])
    _err(wb, code="ARGUMENT_INVALID", segment_paths=["s1", "s1"])
    _err(wb, code="ARGUMENT_INVALID", segment_paths=["s1"])
    _err(wb, code="ARGUMENT_INVALID", calculation_path="s1", deduplicate_overlap=True)
    _err(wb, code="ARGUMENT_INVALID", calculation_path="s1", seam_overlap_tolerance_a=0.01)
    _err(wb, code="PATH_INVALID", segment_paths=["s1", "../escape"])

    # Full-species check MUST catch mismatch in atom 3 even when site_indices=[1, 2] matches!
    assert _err(wb, segment_paths=["s1", "s2"], site_indices=[1, 2]) == "segment_species_mismatch"

    # Single open per segment XDATCAR file (table_reader cache reused for read_full_species).
    real_open = Path.open
    opened: list[str] = []

    def spy_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "XDATCAR" and self.parent.parent == root:
            opened.append(self.parent.name)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy_open)
    _ok(wb, segment_paths=["s1", "s3"], site_indices=[1, 2])
    assert opened == ["s1", "s3"]
    assert p1.is_file() and p2.is_file()

    # Combined position & image budgets.
    with monkeypatch.context() as mp:
        mp.setattr(trajectory_source, "_MAX_LINKED_RAW_POSITIONS", 5)
        assert _err(wb, segment_paths=["s1", "s3"]) == "record_limit"
    with monkeypatch.context() as mp:
        mp.setattr(trajectory_source, "_MAX_SELECTED", 3)
        assert _err(wb, segment_paths=["s1", "s3"]) == "trajectory_limit"
    with monkeypatch.context() as mp:
        mp.setattr(geometry, "_MAX_CANDIDATES", 2)
        assert _err(wb, segment_paths=["s1", "s3"]) == "image_limit"


# ---------------------------------------------------------------------------
# Intermediate-frame atom-exchange verification (check_site_exchange=True)
# ---------------------------------------------------------------------------


def test_exchange_smooth_two_atom_and_three_atom_cycles(ws: tuple[Config, Workbench, Path]) -> None:
    _config, wb, root = ws
    # 5-frame smooth concerted 2-atom swap along a semicircle (radius 0.15 in 10 A cell).
    # Each step moves ~0.117 * 10 = 1.17 A, far less than swapping distance ~2.1 A.
    angles = [0.0, math.pi / 4, math.pi / 2, 3 * math.pi / 4, math.pi]
    frames_2 = [
        [
            (0.5 + 0.15 * math.cos(theta), 0.5 + 0.15 * math.sin(theta), 0.0),
            (0.5 - 0.15 * math.cos(theta), 0.5 - 0.15 * math.sin(theta), 0.0),
        ]
        for theta in angles
    ]
    _write_seg(root, "ex2", xdatcar(frames_2, group="H\n2", numbers=[1, 2, 3, 4, 5]))
    d2 = _ok(wb, calculation_path="ex2", check_site_exchange=True)
    chk2 = d2["site_exchange_check"]
    assert chk2["verdict"] == "physical_exchange_supported"
    assert chk2["reassignment_step_count"] == 0
    assert chk2["ambiguous_step_count"] == 0
    assert chk2["tracked_endpoint_cycles"] == []
    assert chk2["endpoint_check"]["outcome"] == "lower_rms"
    assert chk2["endpoint_check"]["cycles"] == [[1, 2]]
    assert d2["rows"][0]["exchange_step"] is None
    assert d2["rows"][1]["exchange_step"]["outcome"] == "file_order_minimum"

    # 3-atom smooth cyclic exchange over 7 frames (each atom advances +2*pi/3,
    # so initial site 1's position is now occupied by final site 3, 3 by 2, 2 by 1).
    cx, cy, r = 0.5, 0.5, 0.2
    frames_3 = [
        [
            (cx + r * math.cos(base + k * (2 * math.pi / 18)), cy + r * math.sin(base + k * (2 * math.pi / 18)), 0.0)
            for base in (0.0, 2 * math.pi / 3, 4 * math.pi / 3)
        ]
        for k in range(7)
    ]
    _write_seg(root, "ex3", xdatcar(frames_3, group="H\n3", numbers=list(range(1, 8))))
    d3 = _ok(wb, calculation_path="ex3", check_site_exchange=True)
    chk3 = d3["site_exchange_check"]
    assert chk3["verdict"] == "physical_exchange_supported"
    assert chk3["endpoint_check"]["cycles"] == [[1, 3, 2]]


def test_exchange_abrupt_seam_swap_two_frame_swap_and_swap_back(ws: tuple[Config, Workbench, Path]) -> None:
    _config, wb, root = ws
    # Abrupt swap RIGHT on the restart seam between seg1 and seg2.
    a = (0.2, 0.2, 0.0)
    b = (0.4, 0.2, 0.0)
    _write_seg(root, "seam1", xdatcar([[a, b], [a, b]], group="H\n2", numbers=[1, 2]))
    _write_seg(root, "seam2", xdatcar([[b, a], [b, a]], group="H\n2", numbers=[1, 2]))
    linked = _ok(wb, segment_paths=["seam1", "seam2"], check_site_exchange=True)
    chk = linked["site_exchange_check"]
    assert chk["verdict"] == "step_reassignment_detected"
    assert chk["reassignment_step_count"] == 1
    assert chk["tracked_endpoint_cycles"] == [[1, 2]]
    event = chk["reassignment_events"][0]
    assert event["from_frame_index"] == 2
    assert event["frame_index"] == 3
    assert event["at_segment_seam"] is True
    assert event["cycles"] == [[1, 2]]

    # 2-frame abrupt swap MUST be step_reassignment_detected (never physical_exchange_supported).
    _write_seg(root, "two", xdatcar([[a, b], [b, a]], group="H\n2", numbers=[1, 2]))
    chk_two = _ok(wb, calculation_path="two", check_site_exchange=True)["site_exchange_check"]
    assert chk_two["verdict"] == "step_reassignment_detected"

    # Swap and swap back: endpoints match, yet intermediate step swap MUST still be caught!
    _write_seg(root, "back", xdatcar([[a, b], [a, b], [b, a], [a, b]], group="H\n2", numbers=[1, 2, 3, 4]))
    chk_back = _ok(wb, calculation_path="back", check_site_exchange=True)["site_exchange_check"]
    assert chk_back["verdict"] == "step_reassignment_detected"
    assert chk_back["reassignment_step_count"] == 2
    assert chk_back["tracked_endpoint_cycles"] == []
    assert chk_back["endpoint_check"]["outcome"] == "file_order_minimum"


def test_exchange_ambiguous_normal_single_subset_and_budget(
    ws: tuple[Config, Workbench, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _config, wb, root = ws
    # Ambiguous intermediate step (both H atoms reach exact midpoint 0.25/0.75 from 0/0.5).
    _write_seg(
        root,
        "amb_step",
        xdatcar(
            [[(0.0, 0.0, 0.0), (0.5, 0.0, 0.0)], [(0.25, 0.0, 0.0), (0.75, 0.0, 0.0)]],
            group="H\n2",
            numbers=[1, 2],
        ),
    )
    amb = _ok(wb, calculation_path="amb_step", check_site_exchange=True)["site_exchange_check"]
    assert amb["verdict"] == "ambiguous_intermediate_step"
    assert amb["ambiguous_step_frames"] == [2]
    assert amb["ambiguous_elements"] == ["H"]
    assert amb["tracked_endpoint_cycles"] is None

    # Endpoint ambiguous while every intermediate step is uniquely file_order_minimum.
    _write_seg(
        root,
        "amb_end",
        xdatcar(
            [
                [(0.0, 0.0, 0.0), (0.5, 0.0, 0.0)],
                [(0.125, 0.0, 0.0), (0.625, 0.0, 0.0)],
                [(0.25, 0.0, 0.0), (0.75, 0.0, 0.0)],
            ],
            group="H\n2",
            numbers=[1, 2, 3],
        ),
    )
    amb_end = _ok(wb, calculation_path="amb_end", check_site_exchange=True)["site_exchange_check"]
    assert amb_end["verdict"] == "endpoint_ambiguous_steps_consistent"
    assert amb_end["ambiguous_step_count"] == 0
    assert amb_end["tracked_endpoint_cycles"] == []

    # Normal motion -> no_exchange_detected.
    _write_seg(
        root,
        "norm",
        xdatcar(
            [[(0.0, 0.0, 0.0), (0.5, 0.0, 0.0)], [(0.02, 0.0, 0.0), (0.51, 0.0, 0.0)]],
            group="H\n2",
            numbers=[1, 2],
        ),
    )
    norm = _ok(wb, calculation_path="norm", check_site_exchange=True)["site_exchange_check"]
    assert norm["verdict"] == "no_exchange_detected"

    # Single frame -> not_applicable.
    single = _ok(wb, calculation_path="norm", start_frame=1, end_frame=1, check_site_exchange=True)["site_exchange_check"]
    assert single["verdict"] == "not_applicable"
    assert single["steps_checked"] == 0

    # Subset site_indices scope warning.
    sub_reply = wb.call(TRACK, workspace_id="md", calculation_path="norm", site_indices=[1], check_site_exchange=True)
    assert sub_reply.data["site_exchange_check"]["scope"] == "selected_sites"
    assert any("unselected like-element sites" in w for w in sub_reply.warnings)

    # Total pair-evaluation budget cap (site_exchange_limit).
    monkeypatch.setattr(exchange, "_MAX_TOTAL_PAIR_EVALS", 7)
    assert _err(wb, calculation_path="norm", check_site_exchange=True) == "site_exchange_limit"
    assert CUBE


# ---------------------------------------------------------------------------
# Three-entry parity (Python API / CLI / MCP tool call)
# ---------------------------------------------------------------------------


def test_three_entry_parity_for_linked_and_exchange(
    ws: tuple[Config, Workbench, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    config, wb, root = ws
    f1 = [(0.1, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f2 = [(0.2, 0.0, 0.0), (0.5, 0.0, 0.0)]
    f3 = [(0.5, 0.0, 0.0), (0.2, 0.0, 0.0)]
    _write_seg(root, "p1", xdatcar([f1, f2], group="H\n2", numbers=[1, 2]))
    _write_seg(root, "p2", xdatcar([f2, f3], group="H\n2", numbers=[1, 2]))

    params = {
        "workspace_id": "md",
        "segment_paths": ["p1", "p2"],
        "deduplicate_overlap": True,
        "check_site_exchange": True,
    }
    py_env = wb.call(TRACK, **params).to_jsonable()
    mcp_env = Runtime(config).call_mcp_tool("structure_analysis_trajectory", params).to_jsonable()
    rc = cli.main(
        [
            "--home", str(config.home), "--config", str(config.home / "config.toml"), "--json",
            "call", TRACK, "--params", json.dumps(params),
        ]
    )
    assert rc == 0
    cli_env = json.loads(capsys.readouterr().out)

    for key in ("status", "data", "warnings"):
        assert py_env[key] == mcp_env[key] == cli_env[key]
    assert py_env["data"]["layout_version"] == "trajectory-2"
    assert py_env["data"]["site_exchange_check"]["verdict"] == "step_reassignment_detected"
