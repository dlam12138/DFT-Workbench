"""Scientific tables published through the same bounded, manifest-last protocol as existing exports."""

from __future__ import annotations

import csv
import hashlib
import json
import os

import pytest
from bader_fixtures import GEOMETRY, MATCH_ARGS, acf
from qe_fixtures import DONE, HEADER, cycle, relax
from trajectory_fixtures import CUBE, MIDDLE, START, TITLE, xdatcar
from vibration_fixtures import modes_text, modes_with_defaults

from dft_workbench import Workbench
from dft_workbench.core.config import Config, default_config
from dft_workbench.core.context import PluginContext
from dft_workbench.plugins.data_export.table_contract import binding

EXPORT = "data_export.export_table"
VERIFY = "data_export.validate"
PLUGINS = ["vasp", "data_export", "structure_analysis", "qe"]
SENSITIVE = ("private-structure-tag", TITLE, "never-copy-this-marker", "private-source-do-not-echo")
OPTIONS = {
    "bader_sites": MATCH_ARGS, "trajectory": {"pair": [1, 2]},
    **{f"qe_{k}": {"target_pressure_kbar": 3} for k in ("cycles", "iterations", "forces")},
}


def require_parser(dataset):
    if dataset in {"structure", "relaxation", "bader_sites"}:
        pytest.importorskip("pymatgen.core")


@pytest.fixture
def archive(config, tmp_path):
    source = tmp_path / "raw" / "sample"
    source.mkdir(parents=True)
    for name, content in {
        "POSCAR": GEOMETRY, "CONTCAR": GEOMETRY, "ACF.dat": acf(),
        "XDATCAR": xdatcar(), "OUTCAR": modes_text(), "pw.out": relax(),
    }.items():
        (source / name).write_bytes(content.encode())
    config.set_enabled_plugins(PLUGINS)
    work = Workbench(config)
    work.runtime.workspaces.add(workspace_id="lab", name="Example", path=source.parent)
    return work, source, config.security.output_root


def export(work, dataset, fmt="json", **kw):
    return work.call_dict(EXPORT, workspace_id="lab", calculation_path="sample", dataset=dataset, format=fmt, **kw)


def published(archive, dataset, fmt="json", **kw):
    work, _, root = archive
    result = export(work, dataset, fmt, **kw)
    assert result["status"] in ("ok", "partial"), result["errors"]
    data = result["data"]
    return data, root / data["output_path"], root / data["manifest_path"]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def independent_consumer(root):
    raw = default_config()
    raw["security"]["output_root"] = str(root)
    home = root.parent / "consumer"
    consumer = Workbench(Config(home=home, config_path=home / "config.toml", raw=raw, source=None))
    assert not consumer.runtime.workspaces.list()
    assert not any(t["name"].startswith(("qe_", "structure_analysis_")) for t in consumer.list_tools())
    return consumer


@pytest.mark.parametrize("dataset,count,status,column,unit", [
    ("structure", 3, "ok", "cartesian_y", "angstrom"),
    ("relaxation", 3, "ok", "displacement_norm_A", "angstrom"),
    ("xdatcar", 6, "ok", "fractional_a", "fractional"),
    ("trajectory", 3, "partial", "unwrapped_msd_A2", "angstrom^2"),
    ("bader", 3, "partial", "charge", "source integral"),
    ("bader_sites", 3, "partial", "atomic_volume_A3", "angstrom^3"),
    ("vibrations", 6, "partial", "energy_meV", "meV"),
    ("qe_cycles", 3, "ok", "pressure_GPa", "GPa"),
    ("qe_iterations", 6, "ok", "total_magnetization_muB", "mu_B"),
    ("qe_forces", 2, "ok", "force_eV_per_A_x", "eV/angstrom"),
])
@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_publish_and_verify_without_source_or_analysis_plugin(archive, dataset, count, status, column, unit, fmt):
    require_parser(dataset)
    _, source, root = archive
    before = {f: sha(f) for f in source.iterdir()}
    opts = OPTIONS.get(dataset, {})
    data, path, manifest = published(archive, dataset, fmt, **opts)
    assert data["output_path"] == f"exports/lab/sample/{dataset}.{fmt}"
    assert data["manifest_path"] == data["output_path"] + ".manifest.json"
    assert data["output_sha256"] == sha(path)
    assert data["manifest_sha256"] == sha(manifest)
    assert data["verification"]["rows_read_back"] == count == data["row_count"]
    assert data["verification"]["values_match"] is True
    meta = json.loads(manifest.read_bytes())
    assert meta == data["manifest"]
    assert meta["schema_version"] == "2.0" and meta["publication_state"] == "committed"
    table = meta["table"]
    assert meta["status"] == table["scientific_status"] == status
    assert meta["dataset_kind"] == "table." + dataset and table["dataset"] == dataset
    assert table["selection"] == opts and table["row_count"] == count
    assert table["source_rows"] == (3 if dataset == "xdatcar" else count)
    assert meta["parser_name"] == ("qe" if dataset.startswith("qe_") else "vasp")
    assert meta["columns"] == data["columns"]
    assert {c["name"]: c["unit"] for c in data["columns"]}[column] == unit
    for record in meta["source_files"]:
        assert before[source.parent / record["relative_path"]] == record["sha256"]
    assert before == {f: sha(f) for f in source.iterdir()}
    if fmt == "json":
        payload = json.loads(path.read_bytes())
        assert payload["schema_version"] == "1.0" and payload["dataset_kind"] == meta["dataset_kind"]
        assert payload["columns"] == meta["columns"]
        rows = payload["rows"]
    else:
        with path.open(newline="", encoding="utf-8") as stream:
            reader = csv.DictReader(stream, strict=True)
            assert reader.fieldnames == [c["name"] for c in meta["columns"]]
            rows = list(reader)
    assert len(rows) == count and all(column in row for row in rows)
    assert not any(marker in json.dumps(data) + path.read_text(encoding="utf-8") for marker in SENSITIVE)
    source.rename(source.with_name("offline"))
    check = independent_consumer(root).call_dict(VERIFY, manifest_path=data["manifest_path"])
    assert check["status"] == "ok" and check["data"]["verified"] is True
    assert check["data"]["status"] == status


@pytest.mark.parametrize("dataset,options", [
    ("structure", {"source": "pw.out"}), ("bader", {"source": "CONTCAR"}),
    ("bader_sites", {}), ("bader_sites", {"source": "POSCAR", "length_unit": "angstrom"}),
    ("bader_sites", {"source": "pw.out", "length_unit": "bohr", "density_kind": "spin_density"}),
    ("xdatcar", {"pair": [1, 2]}), ("trajectory", {"stride": 1}),
    ("trajectory", {"pair": [1, 1]}), ("trajectory", {"site_indices": [1, 1]}),
    ("qe_cycles", {"source": "CONTCAR"}), ("qe_iterations", {"cycle_index": 1}),
    ("vibrations", {"target_pressure_kbar": 0}), ("structure", {"assume_default_masses": False}),
    ("vibrations", {"density_kind": "electron_density"}), ("qe_forces", {"periodic_axes": "none"}),
    ("bader", {"constraint_tolerance": 0}), ("qe_forces", {"cycle_index": True}),
    ("qe_iterations", {"source": "custom.out"}), ("trajectory", {"pair": [1, 3], "site_indices": [2, 1]}),
])
def test_unrelated_or_missing_options_never_ignored(archive, dataset, options):
    result = export(archive[0], dataset, **options)
    assert result["errors"][0]["code"] == "ARGUMENT_INVALID"
    assert not (archive[2] / "exports").exists()


@pytest.mark.parametrize("dataset", ["trajectory", "relaxation", "qe_iterations", "qe_forces"])
def test_optional_commands_not_enabled(archive, config, dataset):
    config.set_enabled_plugins(["vasp", "data_export"])
    result = export(Workbench(config), dataset)
    assert result["errors"][0]["code"] == "PLUGIN_DEPENDENCY_MISSING"


def test_no_fallback_to_earlier_forces_and_no_implicit_pressure(archive):
    work, source, _ = archive
    (source / "scf.out").write_text(relax(forces=False))
    result = export(work, "qe_forces", source="scf.out")
    assert result["errors"][0]["details"]["reason"] == "missing_source"
    earlier, path, _ = published(archive, "qe_forces", source="scf.out", cycle_index=1)
    assert earlier["manifest"]["status"] == "partial"
    assert all(row["cycle_index"] == 1 for row in json.loads(path.read_bytes())["rows"])
    (source / "pw.out").write_text(HEADER + cycle() + DONE)
    assert export(work, "qe_cycles", target_pressure_kbar=0)["errors"][0]["code"] == "ARGUMENT_INVALID"


def test_bader_wrong_units_block_assignment(archive):
    require_parser("bader_sites")
    work, _, _ = archive
    result = export(work, "bader_sites", **{**MATCH_ARGS, "length_unit": "bohr"})
    assert result["errors"][0]["details"]["reason"] == "missing_source"


def test_vibrations_missing_masses_and_explicit_fallback(archive):
    _, source, _ = archive
    (source / "OUTCAR").write_text(modes_with_defaults())
    a, pa, _ = published(archive, "vibrations")
    b, pb, _ = published(archive, "vibrations", assume_default_masses=True, output_path="assumed.json")
    assert a["manifest"]["table"]["facts"]["mass_source"] == "unavailable"
    assert b["manifest"]["table"]["facts"]["mass_source"] == "assumed_potential_defaults"
    assert all(r["translation_fraction"] is None for r in json.loads(pa.read_bytes())["rows"])
    rows = json.loads(pb.read_bytes())["rows"]
    assert all(r["translation_fraction"] is not None for r in rows)
    assert [r["mode_index"] for r in rows if r["kind"] == "imaginary"] == [5, 6]
    assert rows[3]["energy_meV"] == 0 and rows[4]["energy_meV"] == pytest.approx(0.1)

def test_stride_and_ordered_sites_are_bound_and_expanded(archive):
    opts = {"site_indices": [2, 1], "stride": 2}
    data, path, _ = published(archive, "xdatcar", **opts)
    assert data["manifest"]["table"]["selection"] == opts
    assert data["manifest"]["table"]["source_rows"] == 2
    rows = json.loads(path.read_bytes())["rows"]
    assert [(r["frame_index"], r["element"], r["site_index"]) for r in rows] == [
        (1, "He", 2), (1, "H", 1), (3, "He", 2), (3, "H", 1),
    ]


def test_multi_block_xdatcar_and_variable_cell_trajectory(archive):
    _, source, _ = archive
    frames = [[(i / 150, 0, 0) for i in range(130)]] * 2
    (source / "XDATCAR").write_text(xdatcar(frames, group="H\n130", lattices=[CUBE, CUBE.replace("1 0 0", "2 0 0")]))
    data, path, _ = published(archive, "xdatcar")
    assert data["manifest"]["table"]["source_rows"] == 4
    rows = json.loads(path.read_bytes())["rows"]
    assert len(rows) == 260
    assert [r["site_index"] for r in rows] == list(range(1, 131)) * 2
    _, path, _ = published(archive, "trajectory", site_indices=[130, 1], pair=[130, 1])
    a, b = json.loads(path.read_bytes())["rows"]
    assert a["mean_A"] is None and a["unwrapped_msd_A2"] == 0
    assert b["mean_A"] == 0 and b["unwrapped_msd_A2"] is None
    assert b["pair_distance_A"] == pytest.approx(2 * a["pair_distance_A"])


def test_ambiguous_motion_never_fills_msd_or_image_direction(archive):
    _, source, _ = archive
    (source / "XDATCAR").write_text(xdatcar([START, [(0.4, 0, 0), (0.9, 0, 0)], MIDDLE]))
    _, path, _ = published(archive, "trajectory", pair=[1, 2])
    rows = json.loads(path.read_bytes())["rows"]
    assert rows[1]["ambiguous_sites"] == 1 and rows[1]["nearest_image_count"] == 2
    assert all(rows[1]["image_" + a] is None for a in "abc")
    assert [row["unwrapped_msd_A2"] for row in rows] == [0, None, None]


@pytest.mark.parametrize("dataset,filename", [
    ("qe_iterations", "pw.out"), ("trajectory", "XDATCAR"), ("structure", "POSCAR"),
])
def test_in_call_cache_rechecks_sources_and_does_not_outlive_publication(archive, monkeypatch, dataset, filename):
    from dft_workbench.plugins.qe import plugin as pwscf
    from dft_workbench.plugins.structure_analysis import trajectory
    from dft_workbench.plugins.vasp import structure

    require_parser(dataset)
    work, source, root = archive
    path = source / filename
    module, method, body, count, steps = {
        "qe_iterations": (pwscf, "parse", HEADER + cycle() * 130 + DONE, 260, 1),
        "trajectory": (trajectory, "_motion", xdatcar([START, MIDDLE] * 130), 260, 259),
        "structure": (structure, "_geometry", "sample\n1\n" + CUBE + "\nH\n260\nDirect\n" + "0 0 0\n" * 260, 260, 1),
    }[dataset]
    path.write_bytes(body.encode())
    actual = getattr(module, method)
    visits = 0

    def observe(*args, **kw):
        nonlocal visits
        visits += 1
        return actual(*args, **kw)

    monkeypatch.setattr(module, method, observe)
    for i in range(2):
        meta, _, _ = published(archive, dataset, output_path=f"round-{i}.json")
        assert meta["row_count"] == count and visits == (i + 1) * steps
    call = PluginContext.call

    def edit_after_first(context, name, **params):
        page = call(context, name, **params)
        if context.plugin_name == "data_export" and not params["offset"]:
            assert page.data["next_offset"]
            path.write_bytes(body.encode() + b"\n")
        return page

    monkeypatch.setattr(PluginContext, "call", edit_after_first)
    failed = export(work, dataset)
    assert failed["errors"][0]["code"] == "CALCULATION_INVALID"
    assert failed["errors"][0]["details"]["reason"] == "source_changed"
    assert not (root / "exports").exists()


def test_nested_readers_isolate_return_values_and_selections(archive):
    work, _, _ = archive

    def probe(context, _params):
        def read(cmd, **kw):
            return context.call(cmd, workspace_id="lab", calculation_path="sample", **kw).data

        args = {"target_pressure_kbar": 3}
        first = read("qe.inspect_calculation", **args)
        first["source_files"][0]["sha256"] = "changed"
        original = read("qe.read_scf", **args)
        assert original["source_files"][0]["sha256"] != "changed"
        original["rows"][0]["settings"]["scf_threshold_Ry"] = -1
        again = read("qe.read_scf", **args)
        assert again["rows"][0]["settings"]["scf_threshold_Ry"] > 0
        assert again["convergence"]["ionic"] == "converged"
        mismatched = read("qe.read_scf", target_pressure_kbar=0)
        assert mismatched["convergence"]["ionic"] == "unknown"
        assert "optimization_energy_conflict" in mismatched["diagnostics"]
        command = "structure_analysis.trajectory"
        selected = read(command, pair=[1, 2])
        selected["rows"][0]["pair"]["distance_A"] = -1
        assert read(command, pair=[1, 2])["rows"][0]["pair"]["distance_A"] == pytest.approx(4)
        assert read(command)["rows"][0]["pair"] is None
        assert read(command, periodic_axes="none", pair=[1, 2])["rows"][1]["pair"]["distance_A"] == pytest.approx(5)
        assert read(command, start_frame=2)["rows"][0]["step"] is None
        return {"checked": True}

    work.runtime.registry.command("core.table_probe", probe, owner="core")
    assert work.runtime.call_native("core.table_probe") == {"checked": True}


def test_structure_cache_is_private_and_keyed_by_source(archive):
    require_parser("structure")
    work, source, _ = archive
    (source / "CONTCAR").write_text(GEOMETRY.replace("0.50 0.50 0.50", "0.12 0.34 0.56"))

    def probe(context, _params):
        def read(name):
            return context.call("vasp.read_structure", workspace_id="lab", calculation_path="sample", source=name).data

        poscar = read("POSCAR")
        poscar["rows"][0]["fractional"][0] = 0.08
        poscar["lattice_A"][0][0] = -1
        assert read("CONTCAR")["rows"][0]["fractional"][0] == pytest.approx(0.12)
        other = read("POSCAR")
        assert other["lattice_A"][0][0] == 10
        assert other["rows"][0]["fractional"][0] == 0.5
        return {}

    work.runtime.registry.command("core.structure_probe", probe, owner="core")
    assert work.runtime.call_native("core.structure_probe") == {}


@pytest.mark.parametrize("change", ["offset", "next", "count", "role", "identity", "warning", "rows", "unit",
                                    "boolean", "shape", "cycle", "terminal", "selection", "source_path"])
def test_broken_public_pages_fail_closed(archive, monkeypatch, change):
    work, source, root = archive
    (source / "pw.out").write_text(HEADER + cycle() * 130 + DONE)
    call = PluginContext.call

    def damage(context, name, **params):
        response = call(context, name, **params)
        data = response.data
        if params["offset"]:
            match change:
                case "identity":
                    data["dataset_id"] = "a" * 64
                case "warning":
                    response.warnings.append("private-source-do-not-echo")
                case "terminal":
                    data["next_offset"] = data["total_rows"]
            return response
        match change:
            case "offset":
                data["offset"] = False
            case "next":
                data["next_offset"] = 0
            case "count":
                data["returned_rows"] -= 1
            case "role":
                data["source_files"][0]["role"] = "POSCAR"
            case "source_path":
                data["source_files"][0]["relative_path"] = "another/pw.out"
            case "rows":
                data["rows"] = []
            case "unit":
                data["conversion"]["eV_per_Ry"] *= 2
            case "boolean":
                data["rows"][0]["cycle_index"] = True
            case "shape":
                data["rows"][0]["magnetization_vector_muB"] = [0, 1]
            case "cycle":
                data["rows"][0]["iteration_index"] = 2
            case "selection":
                data["view"] = "cycles"
        return response

    monkeypatch.setattr(PluginContext, "call", damage)
    result = export(work, "qe_iterations")
    assert result["errors"][0]["code"] == "CALCULATION_INVALID"
    assert "private-source-do-not-echo" not in json.dumps(result)
    assert not (root / "exports").exists()

@pytest.mark.parametrize("mutation", ["volume", "first", "last", "offset", "axes", "metadata_type", "flags"])
def test_xdatcar_blocks_agree_with_the_original_header(archive, monkeypatch, mutation):
    work, _, root = archive
    call = PluginContext.call

    def incompatible(context, name, **params):
        page = call(context, name, **params)
        data, row = page.data, page.data["rows"][0]
        match mutation:
            case "volume":
                row["volume_A3"] = 100
            case "first":
                data["first_configuration"] = 2
            case "last":
                data["last_configuration"] = 5
            case "offset":
                row["site_offset"] = False
            case "axes":
                row["fractional"][1] = [1, 2]
            case "metadata_type":
                data["configuration_interval"] = True
            case "flags":
                data["variable_cell"] = True
        return page

    monkeypatch.setattr(PluginContext, "call", incompatible)
    result = export(work, "xdatcar")
    assert result["errors"] and result["errors"][0]["code"] == "CALCULATION_INVALID"
    assert not list(root.rglob("*.manifest.json"))


def test_same_size_same_timestamp_source_edit_is_caught_by_final_hash(archive, monkeypatch):
    work, source, root = archive
    path = source / "pw.out"
    call = PluginContext.call

    def change(context, name, **params):
        response = call(context, name, **params)
        info = path.stat()
        path.write_bytes(path.read_bytes().replace(b"-11.02", b"-12.03"))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        assert (info.st_mtime_ns, info.st_size) == (path.stat().st_mtime_ns, path.stat().st_size)
        return response

    monkeypatch.setattr(PluginContext, "call", change)
    failed = export(work, "qe_cycles")
    assert failed["errors"][0]["code"] == "CALCULATION_INVALID"
    assert not (root / "exports").exists()


@pytest.mark.parametrize("budget", ["rows", "expanded", "buffer", "serialized", "manifest"])
def test_table_limits_leave_no_pair(archive, monkeypatch, budget):
    from dft_workbench.plugins.data_export import publication, table_pages

    work, _, root = archive
    if budget in {"rows", "expanded"}:
        monkeypatch.setattr(table_pages, "MAX_ROWS", 2 if budget == "rows" else 5)
    elif budget == "buffer":
        monkeypatch.setattr(table_pages, "MAX_BYTES", 255)
    elif budget == "serialized":
        monkeypatch.setattr(publication, "MAX_BYTES", 300)
    else:
        monkeypatch.setattr(publication, "MAX_MANIFEST", 100)
    result = export(work, "xdatcar")
    if budget in {"rows", "expanded"}:
        assert result["errors"][0]["details"]["reason"] == "record_limit"
    else:
        assert result["errors"][0]["code"] == "FILE_TOO_LARGE"
    assert not (root / "exports").exists()


def test_relative_output_no_overwrite_and_path_escape(archive):
    work, _, root = archive
    _, data, manifest = published(archive, "qe_iterations", "csv", output_path="custom/steps.csv")
    assert data == root / "custom" / "steps.csv"
    original = sha(data), sha(manifest)
    collision = export(work, "qe_cycles", "csv", output_path="custom/steps.csv")
    assert collision["errors"][0]["code"] == "OUTPUT_EXISTS" and (sha(data), sha(manifest)) == original
    assert export(work, "bader", output_path="../escape.json")["errors"][0]["code"] == "PATH_INVALID"
    assert not (root.parent / "escape.json").exists()


def update_pair(path, manifest, meta, content, *, rebind=False):
    path.write_bytes(content)
    for record in (meta["output_files"][0], meta["staged_numeric_readback"]):
        record.update(size_bytes=len(content), sha256=sha(path))
    if rebind:
        table = meta["table"]
        table["binding_sha256"] = binding(table, meta["source_files"], meta["warnings"], json.loads(content)["rows"])
    manifest.write_text(json.dumps(meta), encoding="utf-8")


def rejected_data(work, name):
    check = work.call_dict(VERIFY, manifest_path=name)
    assert check["status"] == "partial" and check["data"]["verified"] is False
    assert check["data"]["output_checks"][0]["reason"] == "data_unreadable"
    assert "private-source-do-not-echo" not in json.dumps(check)


@pytest.mark.parametrize("dataset,index,field,value", [
    ("structure", 0, "cartesian_x", 5.1), ("structure", 0, "movable_abc", "TTT"),
    ("relaxation", 0, "displacement_norm_A", 1.0), ("relaxation", 1, "fixed_delta_c", 0.0),
    ("xdatcar", 1, "site_index", 1), ("xdatcar", 0, "lattice_a_x", 11.0),
    ("xdatcar", 2, "element", "C"), ("xdatcar", 4, "configuration_number", 4),
    ("trajectory", 0, "mean_A", 0.0), ("trajectory", 1, "maximum_site", 9),
    ("trajectory", 2, "mean_path_A", 0.0), ("trajectory", 1, "unwrapped_msd_A2", None),
    ("trajectory", 1, "mean_A", 100.0), ("trajectory", 0, "image_a", None),
    ("bader", 1, "charge", 0.99), ("bader", 0, "atomic_volume", 499.0),
    ("bader_sites", 0, "integral", -1.0), ("bader_sites", 0, "position_error_A", 0.2),
    ("vibrations", 2, "kind", "imaginary"), ("vibrations", 2, "energy_meV", 50.0),
    ("vibrations", 0, "translation_fraction", 0.5), ("vibrations", 2, "mode_index", 4),
    ("qe_cycles", 0, "pressure_GPa", 2.94), ("qe_cycles", 1, "electronic", "not_converged"),
    ("qe_cycles", 2, "iteration_count", 3), ("qe_cycles", 0, "reported_total_energy_eV", -10.25),
    ("qe_iterations", 1, "iteration_index", 3), ("qe_iterations", 0, "marked_total", True),
    ("qe_iterations", 0, "magnetization_x", 0.1), ("qe_iterations", 0, "accuracy_operator", None),
    ("qe_forces", 0, "site_index", 2), ("qe_forces", 1, "norm_eV_per_A", 0.1),
    ("qe_forces", 1, "force_eV_per_A_z", -0.012), ("qe_forces", 0, "cycle_index", 1),
])
def test_recomputed_digests_cannot_hide_inconsistent_scientific_values(archive, dataset, index, field, value):
    require_parser(dataset)
    data, path, manifest = published(archive, dataset, **OPTIONS.get(dataset, {}))
    meta = json.loads(manifest.read_bytes())
    payload = json.loads(path.read_bytes())
    assert payload["rows"][index][field] != value
    payload["rows"][index][field] = value
    update_pair(path, manifest, meta, json.dumps(payload).encode(), rebind=True)
    rejected_data(archive[0], data["manifest_path"])


def test_binding_covers_a_plausible_but_edited_position(archive):
    data, path, manifest = published(archive, "xdatcar")
    meta = json.loads(manifest.read_bytes())
    payload = json.loads(path.read_bytes())
    payload["rows"][1]["fractional_a"] = 0.23
    update_pair(path, manifest, meta, json.dumps(payload).encode())
    rejected_data(archive[0], data["manifest_path"])


@pytest.mark.parametrize("fmt,change", [
    ("csv", "formula"), ("csv", "duplicate_header"), ("csv", "extra"), ("csv", "blank"),
    ("csv", "space"), ("csv", "nonfinite"), ("csv", "underflow"), ("csv", "utf8"),
    ("json", "bool"), ("json", "string"), ("json", "extra"), ("json", "unit"),
    ("json", "duplicate"), ("json", "nonfinite"), ("json", "underflow"), ("json", "utf8"),
])
def test_malformed_cells_and_schema_even_when_hashes_match(archive, fmt, change):
    data, path, manifest = published(archive, "qe_iterations", fmt)
    meta = json.loads(manifest.read_bytes())
    raw = path.read_bytes()
    if change == "utf8":
        raw = raw[:12] + b"\xff" + raw[13:]
    elif fmt == "csv":
        lines = raw.decode().splitlines()
        cells = lines[1].split(",")
        if change == "duplicate_header":
            lines[0] = lines[0].replace("energy_eV", "energy_Ry")
        elif change == "extra":
            cells.append("private-source-do-not-echo")
        elif change == "blank":
            lines.append("")
        elif change == "space":
            cells[7] = " "
        else:
            cells[2] = {"formula": "=1+1", "nonfinite": "NaN", "underflow": "1e-900"}[change]
        lines[1] = ",".join(cells)
        raw = ("\n".join(lines) + "\n").encode()
    else:
        payload = json.loads(raw)
        row = payload["rows"][0]
        if change == "unit":
            payload["columns"][2]["unit"] = "eV"
        elif change == "extra":
            row["source"] = "private-source-do-not-echo"
        elif change == "bool":
            row["cycle_index"] = True
        elif change == "string":
            row["energy_Ry"] = str(row["energy_Ry"])
        raw = json.dumps(payload).encode()
        if change == "duplicate":
            raw = raw.replace(b'"rows":', b'"rows": [], "rows":', 1)
        if change in {"underflow", "nonfinite"}:
            raw = raw.replace(b"-10.0,", b"1e-800," if change == "underflow" else b"NaN,", 1)
    update_pair(path, manifest, meta, raw)
    rejected_data(archive[0], data["manifest_path"])

@pytest.mark.parametrize("change", [
    "bad_name", "wrong_parser", "column", "role", "mismatch", "extra", "unknown_fact", "bool_count",
    "pressure_boolean", "unrelated", "warning", "count", "pressure_missing", "false_completed", "no_job",
    "foreign_key", "analysis", "oversized", "duplicate_key", "invalid_json_number",
])
def test_manifest_facts_reject_unknown_or_incompatible_claims(archive, change):
    data, path, manifest = published(archive, "qe_cycles", target_pressure_kbar=3)
    meta = json.loads(manifest.read_bytes())
    table = meta["table"]
    facts = table["facts"]
    match change:
        case "bad_name":
            meta["source_files"][0]["relative_path"] = "sample/result.out"
        case "wrong_parser":
            meta["parser_name"] = "vasp"
        case "column":
            meta["columns"][0]["unit"] = "eV"
        case "role":
            meta["source_files"][0].update(role="OUTCAR", relative_path="sample/OUTCAR")
        case "mismatch":
            meta["source_files"][0]["relative_path"] = "sample/scf.out"
        case "extra":
            table["unreviewed_payload"] = "private-source-do-not-echo"
        case "unknown_fact":
            facts["band_gap"] = 0
        case "bool_count":
            facts["cycle_count"] = True
        case "pressure_boolean":
            table["selection"]["target_pressure_kbar"] = True
        case "unrelated":
            table["selection"]["cycle_index"] = 1
        case "warning":
            meta["warnings"].append("private-source-do-not-echo")
        case "count":
            table["source_rows"] += 1
        case "pressure_missing":
            facts["diagnostics"].append("pressure_target_missing")
            meta["status"] = table["scientific_status"] = "partial"
            meta["warnings"].append("Check pressure.")
        case "false_completed":
            facts["completed"] = "not_applicable"
        case "no_job":
            facts["job_done"] = False
        case "foreign_key":
            table["command"] = "qe.read_forces"
        case "analysis":
            meta["analysis"] = None
    update_pair(path, manifest, meta, path.read_bytes(), rebind=True)
    if change == "oversized":
        manifest.write_bytes(b" " * (192 * 1024) + manifest.read_bytes())
    elif change == "duplicate_key":
        manifest.write_bytes(b'{"table": {},' + manifest.read_bytes()[1:])
    elif change == "invalid_json_number":
        manifest.write_bytes(manifest.read_bytes().replace(b'"target_pressure_kbar": 3', b'"target_pressure_kbar": 1e-999'))
    result = archive[0].call_dict(VERIFY, manifest_path=data["manifest_path"])
    code = "FILE_TOO_LARGE" if change == "oversized" else "EXPORT_MANIFEST_INVALID"
    assert result["errors"] and result["errors"][0]["code"] == code
    assert "private-source-do-not-echo" not in json.dumps(result)


@pytest.mark.parametrize("dataset,key,value", [
    ("bader", "vacuum_volume", -1.0), ("bader", "reported_total_rounding_bound", -1.0),
    ("bader_sites", "density_source_verified", True), ("bader_sites", "maximum_position_error_A", 0.1),
    ("vibrations", "mass_source", "assumed_potential_defaults"), ("vibrations", "ions_per_type", [True, 1]),
    ("trajectory", "selected_site_count", 1), ("qe_forces", "cycle_index", 2),
    ("qe_forces", "reported_norm_matches_all_components", False),
])
def test_rebound_metadata_and_status(archive, dataset, key, value):
    require_parser(dataset)
    data, path, manifest = published(archive, dataset, **OPTIONS.get(dataset, {}))
    meta = json.loads(manifest.read_bytes())
    assert meta["table"]["facts"][key] != value
    meta["table"]["facts"][key] = value
    update_pair(path, manifest, meta, path.read_bytes(), rebind=True)
    result = archive[0].call_dict(VERIFY, manifest_path=data["manifest_path"])
    if result["errors"]:
        assert result["errors"][0]["code"] == "EXPORT_MANIFEST_INVALID"
    else:
        assert result["status"] == "partial" and not result["data"]["verified"]


def test_cannot_upgrade_a_partial_history_by_deleting_warnings(archive):
    data, path, manifest = published(archive, "xdatcar")
    assert data["manifest"]["status"] == "ok"
    _, source, _ = archive
    (source / "XDATCAR").write_text(xdatcar(numbers=[2, 4, 7]))
    data, path, manifest = published(archive, "xdatcar", output_path="irregular.json", start_frame=2, end_frame=2)
    meta = json.loads(manifest.read_bytes())
    assert meta["status"] == "partial" and meta["warnings"]
    meta["status"] = meta["table"]["scientific_status"] = "ok"
    meta["warnings"] = []
    update_pair(path, manifest, meta, path.read_bytes(), rebind=True)
    result = archive[0].call_dict(VERIFY, manifest_path=data["manifest_path"])
    assert result["errors"][0]["code"] == "EXPORT_MANIFEST_INVALID"


def test_variable_cell_subset_can_have_constant_lattice(archive):
    _, source, _ = archive
    (source / "XDATCAR").write_text(xdatcar(lattices=[CUBE, CUBE, CUBE.replace("1 0 0", "2 0 0")]))
    data, _, _ = published(archive, "xdatcar", end_frame=2)
    assert data["manifest"]["table"]["facts"]["variable_cell"]
    assert data["row_count"] == 4


def test_unbalanced_and_unassigned_integrals_stay_distinct(archive):
    _, source, _ = archive
    for index, (opts, label) in enumerate([
        ({"footer": False}, "missing_vacuum"), ({"total": 9}, "mismatch"),
        ({"precision": 1}, "insufficient_precision"),
    ]):
        (source / "ACF.dat").write_text(acf(**opts))
        data, _, _ = published(archive, "bader", output_path=f"raw-{index}.json")
        assert data["manifest"]["table"]["facts"]["charge_balance"] == label
        assert data["manifest"]["status"] == "partial"


def test_missing_modes_or_cycles_cannot_create_placeholder_files(archive):
    work, source, root = archive
    for dataset, name, text in [("vibrations", "OUTCAR", "no modes\n"), ("qe_cycles", "pw.out", HEADER + DONE)]:
        (source / name).write_text(text)
        failed = export(work, dataset)
        assert failed["errors"][0]["code"] == "CALCULATION_INVALID"
    assert not list(root.rglob("*.manifest.json"))

@pytest.mark.parametrize("edit", ["growth", "mtime"])
def test_source_recheck_is_bounded_and_checks_open_identity(archive, monkeypatch, edit):
    from pathlib import Path

    work, source, root = archive
    path = source / "pw.out"
    limit = path.stat().st_size
    original_call, original_open = PluginContext.call, Path.open
    seen = []

    class ChangingFile:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def fileno(self):
            return self.stream.fileno()

        def read(self, count):
            if not seen:
                if edit == "growth":
                    with original_open(path, "ab") as other:
                        other.write(b" " * 65536)
                else:
                    stat = path.stat()
                    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
            chunk = self.stream.read(count)
            seen.append(len(chunk))
            return chunk

    def arm(context, name, **params):
        page = original_call(context, name, **params)

        def intercept(file, mode="r", *args, **kwargs):
            stream = original_open(file, mode, *args, **kwargs)
            if file == path and mode == "rb":
                return ChangingFile(stream)
            return stream

        monkeypatch.setattr(Path, "open", intercept)
        return page

    monkeypatch.setattr(PluginContext, "call", arm)
    failed = export(work, "qe_cycles")
    assert seen and sum(seen) <= limit + 1
    assert failed["errors"] and failed["errors"][0]["code"] == "CALCULATION_INVALID"
    assert not list(root.rglob("*.manifest.json"))
