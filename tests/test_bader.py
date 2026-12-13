from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from bader_fixtures import GEOMETRY, MATCH_ARGS, SITES, acf

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.context import PluginContext
from dft_workbench.plugins.vasp import bader

READ = "vasp.read_bader"
MATCH = "structure_analysis.bader_sites"


@pytest.fixture
def system(config: Config, tmp_path: Path):
    root = tmp_path / "basins"
    root.mkdir()
    (root / "CONTCAR").write_text(GEOMETRY, encoding="utf8")
    path = root / "ACF.dat"
    path.write_text(acf(), encoding="utf8")
    config.set_enabled_plugins(["vasp", "structure_analysis"])
    wb = Workbench(config)
    wb.runtime.workspaces.add(name="test", workspace_id="test", path=root)
    return wb, path


def check(wb, name=READ, status="partial", **kw):
    if name == MATCH:
        kw = {**MATCH_ARGS, **kw}
    response = wb.call(name, workspace_id="test", **kw)
    assert not response.errors and response.status == status, (response.errors, response.data)
    payload = json.dumps(response.to_jsonable(), allow_nan=False)
    assert "private-" not in payload
    return response.to_jsonable()["data"]


def invalid(wb, name=READ, **kw):
    if name == MATCH:
        kw = {**MATCH_ARGS, **kw}
    response = wb.call(name, workspace_id="test", **kw)
    assert response.errors and response.errors[0].code == "CALCULATION_INVALID", response.to_jsonable()
    assert "private-" not in json.dumps(response.to_jsonable())
    return response.errors[0].details["reason"]


def test_bader_read_only_fixed_source_and_columns(system, monkeypatch):
    wb, path = system
    original = path.read_bytes()
    for name in ("CHGCAR", "POTCAR", "AECCAR0", "AECCAR2", "WAVECAR", "OUTCAR"):
        (path.parent / name).write_text("private-data", encoding="utf8")
    visits = []
    old = Path.open

    def track(file, *args, **kw):
        if file.parent == path.parent:
            visits.append(file.name)
        return old(file, *args, **kw)

    monkeypatch.setattr(Path, "open", track)
    d = check(wb, limit=2)
    assert visits == ["ACF.dat"]
    assert d["atom_count"] == 3 and d["total_rows"] == 3 and d["next_offset"] == 2
    assert d["length_unit"] is d["density_kind"] is d["charge_transfer_e"] is None
    assert d["charge_balance"] == "within_rounding"
    assert d["charge_rounding_bound"] == pytest.approx(2.5e-6)
    assert d["charge_residual"] == 0 and d["reported_total"] == 8
    assert d["atomic_charge_sum"] == 7.9 and d["atomic_volume_sum"] == 999
    assert d["vacuum_charge"] == 0.1 and d["vacuum_volume"] == 1
    assert d["volume_with_vacuum"] == 1000
    assert d["source_files"] == [{
        "role": "ACF.dat", "relative_path": "ACF.dat", "size_bytes": len(original),
        "sha256": hashlib.sha256(original).hexdigest(),
    }]
    assert d["rows"][0]["position"] == [5, 5, 5] and d["rows"][0]["charge"] == 6.2
    last = check(wb, offset=d["next_offset"], expected_id=d["dataset_id"])
    assert last["rows"][0]["site_index"] == 3 and last["next_offset"] is None
    assert check(wb, MATCH)["source_dataset_ids"][0] == d["dataset_id"]
    assert visits == ["ACF.dat", "ACF.dat", "ACF.dat", "CONTCAR"]
    assert path.read_bytes() == original


@pytest.mark.parametrize(("unit", "factor"), [("angstrom", 1), ("bohr", 0.529177210544)])
def test_conditional_assignment_and_length_conversion(system, unit, factor):
    wb, path = system
    path.write_text(acf(unit=factor))
    d = check(wb, MATCH, length_unit=unit)
    assert d["element_integrals"] == [
        {"element": "H", "site_count": 2, "integral": pytest.approx(1.7)},
        {"element": "O", "site_count": 1, "integral": 6.2},
    ]
    assert d["density_source_verified"] is False and d["charge_transfer_e"] is None
    assert not d["blocking_reasons"]
    assert d["volume_with_vacuum_A3"] == pytest.approx(1000)
    assert d["maximum_position_error_A"] < 1e-6
    assert [r["atomic_volume_A3"] for r in d["rows"]] == pytest.approx([500, 250, 249])
    assert [r["minimum_distance_A"] for r in d["rows"]] == pytest.approx([0.4] * 3)
    assert all(r["charge_transfer_e"] is None for r in d["rows"])
    assert [s["role"] for s in d["source_files"]] == ["ACF.dat", "CONTCAR"]


def test_charge_balance_uses_each_printed_decimal(system):
    wb, path = system
    for value, reported, expected in [
        ("6.200049", "8.0000", "within_rounding"),
        ("6.200049", "8.0001", "within_rounding"),
        ("6.200048", "8.0001", "within_rounding"),
        ("6.200047", "8.0001", "mismatch"),
    ]:
        path.write_text(acf().replace("8.000000", reported).replace("6.200000", value))
        d = check(wb)
        assert d["charge_rounding_bound"] == pytest.approx(0.000052)
        assert d["charge_balance"] == expected
    path.write_text(acf(precision=1))
    assert check(wb)["charge_balance"] == "insufficient_precision"


def test_absent_vacuum_is_never_zero(system):
    wb, path = system
    path.write_text(acf(footer=False, total=7.9))
    d = check(wb)
    assert d["charge_balance"] == "missing_vacuum"
    assert d["charge_residual"] is d["charge_rounding_bound"] is d["volume_with_vacuum"] is None
    assert d["vacuum_charge"] is d["vacuum_volume"] is None
    blocked = check(wb, MATCH, status="unknown")
    assert blocked["blocking_reasons"] == ["unverified_integral_balance"]
    assert blocked["element_integrals"] is None and blocked["rows"] == []


def test_spin_and_electron_interpretations_are_distinct(system):
    wb, path = system
    path.write_text(acf(charge=[1.0, -0.9, 0.1], vacuum=-0.1))
    assert check(wb)["charge_balance"] == "within_rounding"
    assert check(wb, MATCH, status="unknown")["blocking_reasons"] == ["electron_density_sign"]
    result = check(wb, MATCH, density_kind="spin_density")
    assert result["rows"][1]["integral"] == -0.9
    assert result["declared_density_kind"] == "spin_density"
    assert result["charge_transfer_e"] is None


def test_same_position_across_periodic_boundary_and_skew_cell(system):
    wb, path = system
    (path.parent / "CONTCAR").write_text(GEOMETRY.replace("0 10 0", "4 10 0"))
    path.write_text(acf(sites=[(11, 15, 5), (7.9, 5.5, 5), (6.5, 5.5, 5)]))
    d = check(wb, MATCH)
    assert d["rows"][0]["image"] == [0, -1, 0]
    assert d["maximum_position_error_A"] < 1e-10
    assert "positions_mismatch" in check(wb, MATCH, periodic_axes="ac", status="unknown")["blocking_reasons"]


@pytest.mark.parametrize(("source", "reason"), [
    (acf(total=7.8), "unverified_integral_balance"),
    (acf(precision=1), "insufficient_coordinate_precision"),
    (acf(volume=[500, 250, 248]), "volume_mismatch"),
    (acf(volume=[500, 499, 0]), "nonpositive_basin_volume"),
    (acf(sites=[SITES[0], SITES[2], SITES[1]]), "positions_mismatch"),
    (acf(sites=[(5.002, 5, 5), *SITES[1:]]), "positions_mismatch"),
    (acf(charge=[7.9], volume=[999], sites=[SITES[0]]), "site_count_mismatch"),
])
def test_mismatches_retain_evidence_without_element_assignment(system, source, reason):
    wb, path = system
    path.write_text(source)
    data = check(wb, MATCH, status="unknown")
    assert reason in data["blocking_reasons"]
    assert data["element_integrals"] is None and data["charge_transfer_e"] is None
    assert not data["rows"] and data["total_rows"] == 0


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda s: "", "bader_header"),
    (lambda s: s.replace("ATOMIC VOL", "PERCENTAGE"), "bader_header"),
    (lambda s: s.replace("    2  ", "    3  "), "bader_order"),
    (lambda s: s.replace("0.900000", "1e-5"), "bader_number"),
    (lambda s: s.replace("6.200000", "nan"), "bader_number"),
    (lambda s: s.replace("6.200000", "********"), "bader_number"),
    (lambda s: s.replace("5.000000", "1000001.0", 1), "bader_range"),
    (lambda s: s.replace("250.000000", "-1.0"), "bader_range"),
    (lambda s: s.replace("0.400000", "-0.1"), "bader_range"),
    (lambda s: s.replace("1.000000\n NUMBER", "-0.1\n NUMBER"), "bader_range"),
    (lambda s: s.replace("6.200000", "1 1"), "bader_row"),
    (lambda s: s.split("    2  ")[0], "bader_row"),
    (lambda s: s.split("NUMBER OF ELECTRONS")[0], "bader_footer"),
    (lambda s: s.replace(" VACUUM VOLUME: 1.000000\n", ""), "bader_footer"),
    (lambda s: s + " NUMBER OF ELECTRONS: 10.0\n", "bader_footer"),
    (lambda s: s + "private-footer\n", "bader_footer"),
    (lambda s: "\n".join(s.splitlines()[:2] + s.splitlines()[-4:]), "bader_empty"),
    (lambda s: "\n" * 8200 + s, "record_limit"),
    (lambda s: "x" * 16385 + s, "record_limit"),
])
def test_reject_ambiguous_or_truncated_acf(system, mutate, reason):
    wb, path = system
    path.write_text(mutate(acf()))
    assert invalid(wb, limit=1) == reason
    assert invalid(wb, MATCH) == reason


def test_guarded_directory_limit_and_missing_data(system, monkeypatch):
    wb, path = system
    assert wb.call(READ, workspace_id="test", calculation_path="../").errors
    assert wb.call(READ, workspace_id="test", calculation_path=str(path.parent)).errors
    assert wb.call(READ, workspace_id="test", source="CHGCAR").errors[0].code == "ARGUMENT_INVALID"
    with monkeypatch.context() as mp:
        mp.setattr(bader, "_MAX_BYTES", path.stat().st_size - 1)
        assert wb.call(READ, workspace_id="test").errors[0].code == "FILE_TOO_LARGE"
    path.unlink()
    assert invalid(wb) == "source_missing"


@pytest.mark.parametrize("name", [READ, MATCH])
def test_changed_source_or_selection_requires_new_pages(system, name):
    wb, path = system
    d = check(wb, name, limit=1)
    args = {"expected_id": d["dataset_id"], "offset": 1}
    assert check(wb, name, **args)["next_offset"] is None
    if name == MATCH:
        assert invalid(wb, MATCH, **args, periodic_axes="ab") == "dataset_changed"
        (path.parent / "CONTCAR").write_text(GEOMETRY.replace("private-structure-tag", "private-revised"))
        assert invalid(wb, MATCH, **args) == "dataset_changed"
    else:
        path.write_text(acf(charge=[6.1, 0.8, 1.0]))
        assert invalid(wb, **args) == "dataset_changed"


@pytest.mark.parametrize("mutation", ["count", "identity", "position", "volume", "order", "balance", "residual", "next"])
def test_corrupt_source_page_cannot_assign_elements(system, monkeypatch, mutation):
    wb, _ = system
    original = PluginContext.call

    def corrupt(context, name, **params):
        if name != READ:
            return original(context, name, **params)
        params["limit"] = 1
        result = original(context, name, **params)
        d = result.data
        if mutation == "residual":
            d["charge_residual"] = 100
        elif params["offset"] == 2:
            match mutation:
                case "identity":
                    d["source_files"][0]["sha256"] = "b" * 64
                case "count":
                    d["total_rows"] = 4
                case "position":
                    d["rows"][0]["position"] = [float("nan"), 0, 0]
                case "volume":
                    d["rows"][0]["atomic_volume"] = 10
                case "order":
                    d["rows"][0]["site_index"] = 1
                case "balance":
                    d["rows"][0]["charge"] = 50
                case "next":
                    d["next_offset"] = 1
        return result

    monkeypatch.setattr(PluginContext, "call", corrupt)
    expected = "invalid_geometry" if mutation == "position" else "bader_page_invalid"
    assert invalid(wb, MATCH) == expected


def test_multiple_pages_and_no_cache_after_call(system, monkeypatch):
    wb, path = system
    sites = [(i / 10, j, k) for i in range(10) for j in range(6) for k in range(5)]
    source = acf(charge=[1.0] * 300, volume=[3.0] * 300, sites=sites, vacuum=0, vacuum_volume=100)
    path.write_text(source)
    body = "\n".join(" ".join(map(str, r)) for r in sites)
    (path.parent / "CONTCAR").write_text("test\n1\n10 0 0\n0 10 0\n0 0 10\nC\n300\nCartesian\n" + body + "\n")
    visits = []
    old = Path.open

    def track(file, *a, **kw):
        if file == path:
            visits.append(file.name)
        return old(file, *a, **kw)

    monkeypatch.setattr(Path, "open", track)
    d = check(wb, MATCH, limit=256)
    assert visits == ["ACF.dat"] and d["atom_count"] == 300
    assert d["element_integrals"] == [{"element": "C", "site_count": 300, "integral": 300}]
    last = check(wb, MATCH, offset=d["next_offset"], expected_id=d["dataset_id"])
    assert visits == ["ACF.dat", "ACF.dat"]
    assert last["rows"][-1]["site_index"] == 300

@pytest.mark.parametrize("position", [0.5, 1.5, -0.50005])
def test_coincident_sites_cannot_be_assigned_even_in_file_order(system, position):
    wb, path = system
    (path.parent / "CONTCAR").write_text(GEOMETRY.replace("0.57 0.55 0.50", f"{position} 0.50 0.50"))
    path.write_text(acf(sites=[SITES[0], (position * 10, 5, 5), SITES[2]]))
    blocked = check(wb, MATCH, status="unknown")
    assert blocked["blocking_reasons"] == ["ambiguous_site_match"]
    assert blocked["rows"] == [] and blocked["element_integrals"] is None
    if position != 0.5:
        assert check(wb, MATCH, periodic_axes="bc")["total_rows"] == 3


def test_signed_integrals_survive_large_cancellation_without_rounding_a_difference_away(system):
    wb, path = system
    source = acf(charge=(10, -10, 0.3), vacuum=0, total=0.300001)
    path.write_text(source.replace(" 10.000000", " 999999999999.000001").replace("-10.000000", "-999999999999.000000"))
    assert invalid(wb) == "bader_precision"
    path.write_text(source.replace(" 10.000000", " 999999999.000001").replace("-10.000000", "-999999999.000000"))
    assert check(wb, MATCH, density_kind="spin_density")["charge_residual"] == 0


@pytest.mark.parametrize("mutation", ["directory", "structure", "charge", "footer", "bound", "atom", "precision"])
def test_reject_consistent_but_misidentified_pages_and_bad_print_precision(system, monkeypatch, mutation):
    wb, _ = system
    original = PluginContext.call

    def corrupt(context, name, **params):
        result = original(context, name, **params)
        d = result.data
        if name == READ:
            match mutation:
                case "directory":
                    d["source_files"][0]["relative_path"] = "other/ACF.dat"
                case "charge":
                    d["charge_rounding_bound"] = 0.001
                case "bound":
                    d["volume_rounding_bound"] = 1e-9
                case "atom":
                    d["rows"][0]["charge_rounding_bound"] = 0.005
                case "footer":
                    d["vacuum_charge_rounding_bound"] = 0
                case "precision":
                    d["rows"][0]["coordinate_rounding_bound"] = 1e-8
        elif name == "vasp.read_structure" and mutation == "structure":
            d["source_files"][0]["relative_path"] = "other/CONTCAR"
        return result

    monkeypatch.setattr(PluginContext, "call", corrupt)
    assert invalid(wb, MATCH) == "bader_page_invalid"
