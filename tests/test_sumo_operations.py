from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.models import ResultEnvelope
from dft_workbench.core.runtime import WORKBENCH_VERSION, Runtime
from dft_workbench.plugins.sumo.operation_services import SumoOperationService

_REAL_SUBPROCESS_RUN = subprocess.run

_API_PARAMETERS = {
    "bandplot": "filenames code prefix directory vbm_cbm_marker projection_selection mode normalise interpolate_factor color1 color2 color3 colorspace circle_size dos_file cart_coords scissor ylabel dos_label zero_line zero_energy elements lm_orbitals atoms spin total_only plot_total legend_cutoff gaussian height width ymin ymax colours yscale style no_base_style image_format dpi plt fonts title".split(),
    "dosplot": "filename code prefix directory elements lm_orbitals atoms spin subplot shift total_only plot_total legend_on legend_frame_on legend_cutoff gaussian colours height width xmin xmax num_columns xlabel ylabel yscale zero_energy zero_line style no_base_style image_format dpi plt fonts".split(),
    "phonon_bandplot": "filename poscar prefix directory dim born qmesh spg primitive_axis line_density units symprec mode kpt_list eigenvectors labels height width style no_base_style ymin ymax image_format dpi plt fonts dos to_json from_json to_web legend".split(),
    "optplot": "modes filenames codes prefix directory gaussian band_gaps labels average height width xmin xmax ymin ymax colours style no_base_style image_format dpi plt fonts units".split(),
    "bandstats": "filenames num_sample_points temperature degeneracy_tol parabolic".split(),
    "kgen": "filename code directory make_folders symprec kpts_per_split ibzkpt spg density phonon mode cart_coords kpt_list labels".split(),
}


@pytest.fixture
def operation_runtime(config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config.set_enabled_plugins(["sumo"])
    config.raw["plugins"]["sumo"] = {"python_executable": sys.executable}
    config.save()
    runtime = Runtime(Config.load(home=config.home))
    source = tmp_path / "source"
    source.mkdir()
    for name, body in {
        "vasprun.xml": "<modeling />",
        "KPOINTS": "Line-mode\nreciprocal\n",
        "band.yaml": "phonon:\n  - q-position: [0, 0, 0]\n",
        "POSCAR": "structure input",
    }.items():
        (source / name).write_text(body, encoding="utf-8")
    runtime.workspaces.add(name="source", path=source, workspace_id="source")

    calls = []

    def fake_run(args, **kwargs):
        request_path = Path(args[-1])
        request = json.loads(request_path.read_text(encoding="utf-8"))
        calls.append(request)
        output = Path(request["output_root"])
        operation = request["operation"]
        (output / "plot_data.json").write_text(json.dumps({
            "schema": "dftw.sumo.plot-data/2", "operation": operation,
            "axes_count": 1, "axes": [{"units": {"energy": "eV", "frequency": "THz"}, "xlim": [0, 1], "ylim": [0, 1]}],
            "point_count": 2, "artists": [{"axis": 0, "points": [[0, 1], [1, 1]], "scientific": True,
            "transform": "data", "kind": "line", "channel": {"observable": {"bandplot": "band", "dosplot": "dos", "phonon_bandplot": "phonon_band", "optplot": "optical_response"}.get(operation, "test"), "mode": "absorption"}, "attributes": {"rgba": [[0, 0, 0, 1]]}}],
            "energy_reference": {"value_eV": 0, "shifted": False},
            "source_coordinate_check": {"status": "unknown"}}), encoding="utf-8")
        if operation == "bandplot" and request["parameters"].get("dos_file"):
            path = output / "plot_data.json"
            plot = json.loads(path.read_text())
            plot["artists"].append({**plot["artists"][0], "axis": 1, "channel": {"observable": "dos"}})
            plot["axes"].append(dict(plot["axes"][0]))
            plot["axes_count"] = 2
            plot["point_count"] += 2
            path.write_text(json.dumps(plot), encoding="utf-8")
        (output / f"sumo_{operation}.pdf").write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\nstartxref\n0\n%%EOF\n")
        (output / "validation.json").write_text(json.dumps({"schema": "dftw.sumo.validation/2", "operation": operation}), encoding="utf-8")
        files = ["plot_data.json", "validation.json", f"sumo_{operation}.pdf"]
        if operation in {"bandplot", "dosplot", "phonon_bandplot"}:
            plot = json.loads((output / "plot_data.json").read_text())
            (output / "source_data.json").write_text(json.dumps({"schema": "dftw.sumo.source-series/1", "operation": operation, "frequency_unit": "THz" if operation == "phonon_bandplot" else None, "energy_reference": plot["energy_reference"], "series": [{"channel": artist["channel"], "points": artist["points"]} for artist in plot["artists"]]}), encoding="utf-8")
            files.append("source_data.json")
        if operation == "bandstats":
            point = {"fractional_coordinates": [0, 0, 0], "cartesian_coordinates": [0, 0, 0]}
            row = {"effective_mass_m0": 0.5, "energies_eV": [0, 0.1, 0.2], "distances_1_per_angstrom": [0, 1, 2], "band_id_zero_based": 1, "spin": "up", "start_kpoint": point, "end_kpoint": point}
            (output / "analysis.json").write_text(json.dumps({"schema": "dftw.sumo.bandstats/1", "band_gap": {"energy": 1.2}, "effective_masses": {"hole_data": [row], "electron_data": [row]}}), encoding="utf-8")
            files.append("analysis.json")
        elif operation == "kgen":
            (output / "KPOINTS_band").write_text("test\n2\nReciprocal\n0 0 0 1\n0.5 0 0 1\n", encoding="utf-8")
            (output / "analysis.json").write_text(json.dumps({"schema": "dftw.sumo.kgen/1", "code": "vasp", "generated_kpoints": [{"file": "KPOINTS_band", "point_count": 2}], "calculation_started": False}), encoding="utf-8")
            files.extend(["analysis.json", "KPOINTS_band"])
        result = {
            "ok": True,
            "operation": request["operation"],
            "files": files,
            "warnings": [],
            "versions": {"sumo": "3.0.0", "pymatgen": "test", "phonopy": "test"},
            "metadata": {"api": f"sumo.cli.{request['operation']}.{request['operation']}"},
            "visual_reviewed": False
            if request["operation"] in {"bandplot", "dosplot", "phonon_bandplot", "optplot"}
            else None,
        }
        (output / ".result.json").write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr("dft_workbench.plugins.sumo.operation_services.subprocess.run", fake_run)
    return runtime, source, calls


@pytest.mark.parametrize(
    ("operation", "parameters"),
    [
        ("bandplot", {"filenames": ["vasprun.xml"]}),
        ("dosplot", {"filename": "vasprun.xml"}),
        ("phonon_bandplot", {"filename": "band.yaml"}),
        ("optplot", {"filenames": ["vasprun.xml"]}),
        ("bandstats", {"filenames": ["vasprun.xml"]}),
        ("kgen", {"filename": "POSCAR"}),
    ],
)
def test_each_operation_has_a_guarded_execution_and_validation_path(operation_runtime, operation, parameters):
    runtime, source, calls = operation_runtime
    result = runtime.call(
        f"sumo.{operation}",
        {"workspace_id": "source", **parameters},
    )

    assert result.status.value == "partial"
    assert result.data["verified"] is True
    assert result.data["numeric_readback"] is True
    assert result.data["scientific_status"] == "not_assessed"
    expected_visual_review = False if operation in {"bandplot", "dosplot", "phonon_bandplot", "optplot"} else None
    assert result.data["visual_reviewed"] is expected_visual_review
    assert calls[0]["operation"] == operation
    assert calls[0]["output_root"].endswith(result.data["run_id"])
    assert not (Path(calls[0]["output_root"]) / ".inputs").exists()
    assert (source / "vasprun.xml").read_text(encoding="utf-8") == "<modeling />"

    checked = runtime.call("sumo.validate", {"manifest_path": result.data["manifest_path"]})
    assert checked.data["verified"] is True
    assert checked.data["numeric_readback"] is True
    assert checked.data["scientific_status"] == "not_assessed"


def test_capabilities_cover_every_public_parameter_without_unmapped_fields(operation_runtime, monkeypatch):
    runtime, _, _ = operation_runtime
    probe = {
        "available": True,
        "sumo_version": "3.0.0",
        "operations": {
            name: {"available": True, "python_parameters": parameters}
            for name, parameters in _API_PARAMETERS.items()
        },
        "phonopy_compatibility": {"version": "4.10.0", "computed_dos": "public_method_adapter"},
    }
    monkeypatch.setattr(SumoOperationService, "_probe", lambda self, python, timeout: probe)

    result = runtime.call("sumo.capabilities", {})

    assert result.status.value == "ok"
    assert {row["operation"] for row in result.data["operations"]} == set(_API_PARAMETERS)
    for row in result.data["operations"]:
        assert row["upstream_available"] is True
        assert row["adapter_available"] is True
        assert set(row["parameter_coverage"]) == set(_API_PARAMETERS[row["operation"]])
        assert all(value["status"] != "unmapped" for value in row["parameter_coverage"].values())
    bandstats = next(row for row in result.data["operations"] if row["operation"] == "bandstats")
    assert bandstats["parameter_coverage"]["temperature"]["status"] == "upstream_unimplemented"
    kgen = next(row for row in result.data["operations"] if row["operation"] == "kgen")
    assert kgen["parameter_coverage"]["make_folders"]["status"] == "server_restricted"


def test_unsupported_file_roles_are_rejected_before_the_worker(operation_runtime, monkeypatch):
    runtime, source, _ = operation_runtime
    (source / "POTCAR").write_text("forbidden", encoding="utf-8")

    def forbidden(*args, **kwargs):
        pytest.fail("An unsupported input reached the Sumo worker")

    monkeypatch.setattr("dft_workbench.plugins.sumo.operation_services.subprocess.run", forbidden)
    result = runtime.call("sumo.bandplot", {"workspace_id": "source", "filenames": ["POTCAR"]})

    assert result.status.value == "invalid"


def test_legacy_spin_request_routes_through_typed_operation_and_keeps_validation_shape(config, tmp_path, monkeypatch):
    config.set_enabled_plugins(["sumo"])
    config.raw["plugins"]["sumo"] = {"python_executable": sys.executable}
    config.save()
    runtime = Runtime(Config.load(home=config.home))
    source = tmp_path / "source"
    source.mkdir()
    (source / "vasprun.xml").write_text("<modeling />", encoding="utf-8")
    (source / "KPOINTS").write_text("line mode", encoding="utf-8")
    runtime.workspaces.add(name="source", path=source, workspace_id="source")
    route = {
        "features": ["spin"],
        "energy_zero_ev": 1.25,
        "science": {
            "energy_reference": {"kind": "explicit", "value_eV": 1.25, "source": "user"},
            "units": {"energy": "eV", "k_distance": "1/angstrom"},
            "formula": "plotted_energy_eV = XML_absolute_energy_eV - reference_eV",
            "vasp_versions": {"band": "6.5.0"},
        },
    }

    def fake_worker(args, **kwargs):
        request = json.loads(Path(args[-1]).read_text(encoding="utf-8"))
        (Path(request["output_root"]) / ".result.json").write_text(
            json.dumps({"ok": True, "route_to_typed_operations": route}), encoding="utf-8"
        )
        return subprocess.CompletedProcess(args, 0, b"", b"")

    def fake_typed_run(service, operation, parameters):
        op_run = service.ctx.output_root / "sumo" / parameters["run_id"]
        op_run.mkdir(parents=True)
        for name, body in {
            "plot_data.json": "{}",
            "validation.json": '{"numeric_readback":true}',
            "sumo_bandplot.png": "image bytes",
        }.items():
            (op_run / name).write_text(body, encoding="utf-8")
        manifest_path = f"sumo/{parameters['run_id']}/manifest.json"
        (op_run / "manifest.json").write_text('{"backend_versions":{"sumo":"3.0.0"}}', encoding="utf-8")
        return ResultEnvelope(
            command=f"sumo.{operation}",
            status="partial",
            data={
                "run_id": parameters["run_id"],
                "manifest_path": manifest_path,
                "files": [
                    f"sumo/{parameters['run_id']}/plot_data.json",
                    f"sumo/{parameters['run_id']}/validation.json",
                    f"sumo/{parameters['run_id']}/sumo_bandplot.png",
                ],
                "verified": True,
                "numeric_readback": True,
            },
        )

    monkeypatch.setattr("dft_workbench.plugins.sumo.services.subprocess.run", fake_worker)
    monkeypatch.setattr(SumoOperationService, "run", fake_typed_run)
    monkeypatch.setattr(
        SumoOperationService,
        "validate_manifest",
        lambda self, manifest_path: ResultEnvelope(
            command="sumo.validate", status="ok", data={"verified": True}
        ),
    )

    result = runtime.call(
        "sumo.plot",
        {
            "workspace_id": "source",
            "plot_types": ["band"],
            "band_path": ".",
            "energy_reference": "explicit",
            "energy_zero_ev": 1.25,
            "formats": ["png"],
            "run_id": "legacy-spin",
        },
    )

    assert result.status.value == "partial"
    assert result.data["verified"] is True
    assert result.data["scientific_status"] == "not_assessed"
    assert result.data["component_manifests"]
    assert any("routed" in warning for warning in result.warnings)
    manifest = runtime.config.security.output_root / result.data["manifest_path"]
    manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
    assert manifest_data["scientific_status"] == "not_assessed"
    assert manifest_data["workbench_version"] == WORKBENCH_VERSION
    checked = runtime.call("sumo.validate", {"manifest_path": result.data["manifest_path"]})
    assert checked.data["verified"] is True
    assert (source / "vasprun.xml").read_text(encoding="utf-8") == "<modeling />"



@pytest.mark.parametrize(("kind", "entry"), [
    ("atoms", "Sn:0,,1"), ("atoms", "Sn:0,0"), ("atoms", "Sn:0."),
    ("elements", "Bi:s,"), ("elements", "Bi:s..p"), ("elements", "Bi:s:s"),
])
def test_selectors_reject_unconsumed_empty_or_duplicate_fields(kind, entry):
    from dft_workbench.plugins.sumo.operations_worker import OperationFailure, _split_selectors
    with pytest.raises(OperationFailure):
        _split_selectors([entry], kind=kind)


def test_selector_wildcard_expands_real_element_local_indices(monkeypatch):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo import operations_worker as worker
    monkeypatch.setattr(worker, "_input_structure", lambda code, path: [SimpleNamespace(specie=x) for x in ["O", "Sn", "O"]])
    monkeypatch.setitem(sys.modules, "pymatgen.core", SimpleNamespace(get_el_sp=lambda x: x))
    assert worker._expanded_atoms({"atoms": ["O:*"]}, "fixture") == {"O": (0, 1)}
    assert worker._expanded_atoms({"atoms": ["O:0,1"]}, "fixture") == {"O": (0, 1)}
    with pytest.raises(worker.OperationFailure):
        worker._expanded_atoms({"atoms": ["O:2"]}, "fixture")


def test_duplicate_colour_selectors_are_rejected():
    from dft_workbench.plugins.sumo.operations_worker import OperationFailure, _colours
    with pytest.raises(OperationFailure, match="colour_selector_duplicate"):
        _colours(["Sn:s=#FF0000", "Sn.s=#0000FF"], nested=True)


def _refresh_output_hashes(runtime, manifest_path):
    from dft_workbench.core.security import sha256_file
    path = runtime.config.security.output_root / manifest_path
    manifest = json.loads(path.read_text(encoding="utf-8"))
    for item in manifest["output_files"]:
        output = runtime.config.security.output_root / item["relative_path"]
        if output.exists():
            item.update(size_bytes=output.stat().st_size, sha256=sha256_file(output))
    path.write_text(json.dumps(manifest), encoding="utf-8")


def test_bool_only_manifest_cannot_claim_verification(operation_runtime):
    from dft_workbench.core.security import sha256_file
    runtime, _, _ = operation_runtime
    root = runtime.config.security.output_root / "forged"
    root.mkdir(parents=True)
    validation = root / "validation.json"
    validation.write_text('{"numeric_readback":true}', encoding="utf-8")
    manifest = {"schema_version": "2.0", "kind": "sumo.operation", "operation": "bandplot", "validation_path": "forged/validation.json", "output_files": [{"relative_path": "forged/validation.json", "size_bytes": validation.stat().st_size, "sha256": sha256_file(validation)}]}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = runtime.call("sumo.validate", {"manifest_path": "forged/manifest.json"})
    assert result.data["verified"] is False
    assert result.data["numeric_readback"] is False


@pytest.mark.parametrize("mutation", ["decoration", "nonfinite", "source_mismatch", "missing_image"])
def test_plot_validation_reparses_scientific_evidence_after_hash_refresh(operation_runtime, mutation):
    runtime, _, _ = operation_runtime
    generated = runtime.call("sumo.bandplot", {"workspace_id": "source", "filenames": ["vasprun.xml"]})
    manifest_path = generated.data["manifest_path"]
    root = (runtime.config.security.output_root / manifest_path).parent
    path = root / "plot_data.json"
    plot = json.loads(path.read_text(encoding="utf-8"))
    if mutation == "decoration":
        plot["artists"][0]["transform"] = "axes"
    elif mutation == "nonfinite":
        plot["artists"][0]["points"][0][1] = float("nan")
    elif mutation == "source_mismatch":
        plot["artists"][0]["points"][0][1] = 20
    else:
        (root / "sumo_bandplot.pdf").write_bytes(b"invalid image")
    path.write_text(json.dumps(plot), encoding="utf-8")
    _refresh_output_hashes(runtime, manifest_path)
    result = runtime.call("sumo.validate", {"manifest_path": manifest_path})
    assert result.data["verified"] is False
    assert result.data["numeric_readback"] is False


@pytest.mark.parametrize(("operation", "parameters"), [("bandstats", {"filenames": ["vasprun.xml"]}), ("kgen", {"filename": "POSCAR"})])
def test_empty_analysis_or_changed_kpoints_cannot_claim_numeric_readback(operation_runtime, operation, parameters):
    runtime, _, _ = operation_runtime
    generated = runtime.call(f"sumo.{operation}", {"workspace_id": "source", **parameters})
    manifest_path = generated.data["manifest_path"]
    root = (runtime.config.security.output_root / manifest_path).parent
    if operation == "bandstats":
        (root / "analysis.json").write_text("{}", encoding="utf-8")
    else:
        (root / "KPOINTS_band").write_text("test\n3\nReciprocal\n0 0 0 1\n0.5 0 0 1\n", encoding="utf-8")
    _refresh_output_hashes(runtime, manifest_path)
    result = runtime.call("sumo.validate", {"manifest_path": manifest_path})
    assert result.data["verified"] is False
    assert result.data["numeric_readback"] is False


def test_aggregate_compressed_input_budget_counts_expanded_bytes(operation_runtime, monkeypatch):
    import gzip

    from dft_workbench.plugins.sumo import operation_services
    runtime, source, calls = operation_runtime
    for name in ("first.xml.gz", "second.xml.gz"):
        (source / name).write_bytes(gzip.compress(b"x" * 700))
    monkeypatch.setattr(operation_services, "_MAX_INPUT_TOTAL_BYTES", 1024)
    result = runtime.call("sumo.bandplot", {"workspace_id": "source", "filenames": ["first.xml.gz", "second.xml.gz"]})
    assert result.errors[0].code == "FILE_TOO_LARGE"
    assert calls == []


def test_optics_external_gap_is_guarded_and_parallel_arrays_are_not_dropped(operation_runtime):
    runtime, source, calls = operation_runtime
    (source / "gap.xml").write_text("<modeling />", encoding="utf-8")
    result = runtime.call("sumo.optplot", {"workspace_id": "source", "filenames": ["vasprun.xml"], "band_gaps": ["gap.xml"], "ymin_series": [None], "ymax_series": ["12.5"]})
    assert result.data["verified"] is True
    assert calls[0]["inputs"]["band_gap_indices"] == [0]
    assert calls[0]["inputs"]["band_gap_files"][0].endswith("gap-001\\gap.xml")
    assert calls[0]["parameters"]["ymin_series"] == [None]
    invalid = runtime.call("sumo.optplot", {"workspace_id": "source", "filenames": ["vasprun.xml"], "band_gaps": ["../gap.xml"]})
    assert invalid.status.value == "invalid"
    assert len(calls) == 1


def test_optics_numeric_gap_alias_and_limits_have_boundaries(operation_runtime):
    runtime, _, calls = operation_runtime
    result = runtime.call("sumo.optplot", {"workspace_id": "source", "filenames": ["vasprun.xml"], "band_gap_values": [1.25]})
    assert result.data["verified"] is True
    assert calls[0]["parameters"]["band_gap_values"] == [1.25]
    for parameters in ({"band_gaps": ["auto"], "band_gap_values": [1.25]}, {"ymin_series": ["1", "2"]}, {"ymin_series": ["3"], "ymax_series": ["2"]}):
        invalid = runtime.call("sumo.optplot", {"workspace_id": "source", "filenames": ["vasprun.xml"], **parameters})
        assert invalid.status.value == "invalid"
    assert len(calls) == 1


@pytest.mark.parametrize("conflict", ["hamiltonian", "spin", "vasp_version"])
def test_known_electronic_incompatibility_is_rejected_and_unknown_stays_unknown(monkeypatch, conflict):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo import operations_worker as worker
    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace())
    a = {"structure": None, "parameters": {"ENCUT": 400}, "spins": ["1"]}
    b = {"structure": None, "parameters": {"ENCUT": 400}, "spins": ["1"]}
    if conflict == "vasp_version":
        a["vasp_version"] = "6.4.2"
        b["vasp_version"] = "6.4.3"
    elif conflict == "hamiltonian":
        b["parameters"] = {"ENCUT": 500}
    else:
        b["spins"] = ["1", "-1"]
    with pytest.raises(worker.OperationFailure):
        worker._compatible_records([a, b], roles=["band", "dos"])
    result = worker._compatible_records([a, a], roles=["band", "dos"])
    assert "structure" in result["unknown"]
    assert "electronic_convergence" in result["unknown"]
    if conflict == "vasp_version":
        b["vasp_version"] = None
        assert "vasp_version" in worker._compatible_records([a, b], roles=["band", "dos"])["unknown"]



def test_band_and_dos_with_same_basename_use_separate_snapshots(operation_runtime):
    runtime, source, calls = operation_runtime
    (source / "dos").mkdir()
    (source / "dos" / "vasprun.xml").write_text("<modeling different='dos' />", encoding="utf-8")
    result = runtime.call("sumo.bandplot", {"workspace_id": "source", "filenames": ["vasprun.xml"], "dos_file": "dos/vasprun.xml"})
    assert result.data["verified"] is True
    request = calls[0]
    assert Path(request["inputs"]["filenames"][0]).parent != Path(request["inputs"]["dos_file"][0]).parent
    assert (source / "dos" / "vasprun.xml").read_text() == "<modeling different='dos' />"


@pytest.mark.parametrize("missing", ["spin", "branch", "dos_projection"])
def test_source_to_artist_reverse_coverage_rejects_missing_channel(missing):
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    observable = "dos" if missing == "dos_projection" else "band"
    channel = {"observable": observable}
    first = {"channel": {**channel, missing: 0}, "points": [[0, 0], [1, 1]]}
    second = {"channel": {**channel, missing: 1}, "points": [[0, 2], [1, 3]]}
    operation = "dosplot" if observable == "dos" else "bandplot"
    reference = {"schema": "dftw.sumo.source-series/1", "operation": operation, "energy_reference": None, "series": [first, second]}
    data = {"operation": operation, "energy_reference": None, "artists": [{"kind": "line", "axis": 0, "channel": first["channel"], "points": first["points"], "attributes": {}}]}
    with pytest.raises(ValueError, match="source_series_not_rendered"):
        _source_coordinates(data, reference, {})
    data["artists"].append({"kind": "line", "axis": 0, "channel": second["channel"], "points": second["points"], "attributes": {}})
    assert _source_coordinates(data, reference, {})["render_coverage"]["status"] == "complete"


def test_stacked_projection_coverage_uses_source_marker_areas_not_artist_labels():
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    points = [[0, 1], [1, 2]]
    rows = [{"channel": {"observable": "projected_band", "projection": i}, "points": points, "render": {"kind": "points", "sizes": sizes}} for i, sizes in enumerate([[1, 2], [4, 9]])]
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "bandplot", "energy_reference": None, "series": rows, "render_series": rows}
    data = {"operation": "bandplot", "energy_reference": None, "artists": [{"kind": "points", "axis": 0, "points": points, "attributes": {"sizes": [1, 2]}, "channel": {"observable": "projected_band", "projection": "all"}}]}
    with pytest.raises(ValueError, match="source_series_not_rendered"):
        _source_coordinates(data, reference, {"projection_selection": ["O:s", "O:p"]})
    data["artists"].append({"kind": "points", "axis": 0, "channel": {"observable": "projected_band"}, "points": points, "attributes": {"sizes": [4, 9]}})
    assert _source_coordinates(data, reference, {"projection_selection": ["O:s", "O:p"]})["render_coverage"]["covered_render_items"] == 2


def test_coincident_and_outside_view_source_curves_have_explicit_coverage_semantics():
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    visible = [[0, 1], [1, 1]]  # a legitimate flat band
    rows = [{"channel": {"observable": "band", "band": i}, "points": points} for i, points in enumerate([visible, visible, [[0, 10], [1, 10]]])]
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "bandplot", "energy_reference": None, "series": rows}
    data = {"operation": "bandplot", "energy_reference": None, "artists": [{"kind": "line", "axis": 0, "channel": {"observable": "band"}, "points": visible, "attributes": {}}]}
    check = _source_coordinates(data, reference, {"ymin": -2, "ymax": 2})["render_coverage"]
    assert check["status"] == "complete_with_coincident_geometry"
    assert check["coincident_source_count"] == 2
    assert check["not_applicable_count"] == 1
    assert check["not_applicable"][0]["reason"] == "outside_view"


@pytest.mark.parametrize("mismatch", [None, "energy", "spin", "band"])
def test_singleton_band_branch_requires_endpoint_evidence(mismatch):
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates

    channel = {"observable": "band", "spin": "up", "band": 4, "branch": 0}
    points = [[0, 0], [1, 1]]
    singleton = {"channel": {**channel, "branch": 1}, "points": [[1, 1]]}
    if mismatch == "energy":
        singleton["points"] = [[1, 1.01]]
    elif mismatch == "spin":
        singleton["channel"]["spin"] = "down"
    elif mismatch == "band":
        singleton["channel"]["band"] = 5
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "bandplot", "energy_reference": None,
                 "series": [singleton, {"channel": channel, "points": points}]}
    data = {"operation": "bandplot", "energy_reference": None,
            "artists": [{"kind": "line", "axis": 0, "channel": channel, "points": points, "attributes": {}}]}

    if mismatch:
        with pytest.raises(ValueError, match="source_series_invalid"):
            _source_coordinates(data, reference, {})
    else:
        coverage = _source_coordinates(data, reference, {})["render_coverage"]
        assert coverage["covered_render_items"] == 1
        assert coverage["not_applicable"][0]["reason"] == "duplicate_band_endpoint"


def test_phonon_reference_label_cannot_replace_source_series(operation_runtime):
    runtime, _, _ = operation_runtime
    result = runtime.call("sumo.phonon_bandplot", {"workspace_id": "source", "filename": "band.yaml"})
    manifest = result.data["manifest_path"]
    path = (runtime.config.security.output_root / manifest).parent / "plot_data.json"
    data = json.loads(path.read_text())
    data["artists"][0].update(points=[[0, 0], [1, 0]], label="zero reference", channel={"observable": "phonon_band"})
    path.write_text(json.dumps(data), encoding="utf-8")
    _refresh_output_hashes(runtime, manifest)
    check = runtime.call("sumo.validate", {"manifest_path": manifest})
    assert check.data["numeric_readback"] is False
    assert check.data["verified"] is False


@pytest.mark.parametrize(("parameters", "expected"), [({}, "unknown"), ({"NSW": None}, "unknown"), ({"NSW": "bad"}, "unknown"), ({"NSW": 5}, "unknown"), ({"NSW": 0}, "not_applicable")])
def test_missing_or_unusable_nsw_is_not_inferred_static(tmp_path, monkeypatch, parameters, expected):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo.operations_worker import _vasp_record
    source = tmp_path / "run.xml"
    source.write_text("<modeling><calculation><scstep /></calculation></modeling>")
    parsed = SimpleNamespace(parameters={"NELM": 60, **parameters}, final_structure=None, potcar_symbols=[], efermi=0)
    monkeypatch.setitem(sys.modules, "pymatgen.io.vasp.outputs", SimpleNamespace(BSVasprun=lambda *a, **kw: parsed, Vasprun=lambda *a, **kw: parsed))
    _, record = _vasp_record(str(source), band=True)
    assert record["convergence"]["ionic"] == expected


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        ([], None),
        ([" 6.4.2 ", "6.4.2"], "6.4.2"),
        (["6.4.3.1"], "6.4.3.1"),
        (["6.4.2", "6.4.3"], None),
        (["6.4.2", "6.4.2-build"], None),
        (["6.4.2", "6.4.2<child/>"], None),
    ],
)
def test_sumo_vasp_version_uses_unambiguous_top_level_generator(tmp_path, versions, expected):
    from dft_workbench.plugins.sumo.operations_worker import _vasp_xml_observations

    entries = "".join(f'<i name="version">{version}</i>' for version in versions)
    source = tmp_path / "vasprun.xml"
    source.write_text(
        f'<modeling><generator>{entries}</generator><calculation><scstep/></calculation>'
        '<calculation><scstep/><scstep/><generator><i name="version">6.5.0</i></generator></calculation></modeling>',
        encoding="utf-8",
    )
    assert _vasp_xml_observations(source) == (2, expected)


@pytest.mark.parametrize("claim", ["outside_view", "zero_weight"])
def test_applicability_exemptions_must_follow_numeric_source_values(claim):
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    row = {"channel": {"observable": "projected_band"}, "points": [[0, 1], [1, 2]], "render": {"kind": "points", "sizes": [1, 2], "applicability": claim}}
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "bandplot", "energy_reference": None, "series": [row], "render_series": [row]}
    data = {"operation": "bandplot", "energy_reference": None, "artists": []}
    with pytest.raises(ValueError, match="claim_invalid"):
        _source_coordinates(data, reference, {"projection_selection": ["O:p"]})



def test_identical_dos_subplots_cannot_share_required_curve_coverage():
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates, source_panel
    parameters = {"subplot": True}
    points = [[0, 1], [1, 2]]
    rows = [{"channel": {"observable": "dos", "subplot": axis}, "points": points} for axis in (0, 1)]
    for row in rows:
        row["panel"] = source_panel("dosplot", parameters, row["channel"])
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "dosplot", "energy_reference": None, "series": rows}
    artist = {"kind": "line", "axis": 0, "channel": {"observable": "dos"}, "points": points, "attributes": {}}
    data = {"operation": "dosplot", "energy_reference": None, "artists": [artist]}
    with pytest.raises(ValueError, match="source_series_not_rendered"):
        _source_coordinates(data, reference, parameters)
    data["artists"].append({**artist, "axis": 1})
    check = _source_coordinates(data, reference, parameters)["render_coverage"]
    assert check["status"] == "complete"
    assert check["coincident_source_count"] == 0
    assert [panel["axis"] for panel in check["panels"]] == [0, 1]


def test_identical_band_and_dos_geometry_requires_both_physical_panels():
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    points = [[0, 1], [1, 2]]
    rows = [{"channel": {"observable": observable}, "points": points} for observable in ("band", "dos")]
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "bandplot", "energy_reference": None, "series": rows}
    artist = {"kind": "line", "axis": 0, "channel": {"observable": "band"}, "points": points, "attributes": {}}
    data = {"operation": "bandplot", "energy_reference": None, "artists": [artist]}
    parameters = {"dos_file": "matching-dos.xml"}
    with pytest.raises(ValueError, match="source_series_not_rendered"):
        _source_coordinates(data, reference, parameters)
    # An observable label on the wrong physical axis cannot supply that panel.
    data["artists"].append({**artist, "channel": {"observable": "dos"}})
    with pytest.raises(ValueError, match="source_coordinates_or_render_mismatch"):
        _source_coordinates(data, reference, parameters)
    data["artists"][-1]["axis"] = 1
    assert _source_coordinates(data, reference, parameters)["render_coverage"]["coincident_source_count"] == 0


def test_phonon_dos_observable_is_bound_to_its_source_panel_and_geometry():
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    points = [[0, 1], [1, 2]]
    rows = [{"channel": {"observable": observable}, "points": points} for observable in ("phonon_band", "phonon_dos")]
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "phonon_bandplot", "energy_reference": None, "series": rows}
    artist = {"kind": "line", "axis": 0, "channel": {"observable": "phonon_band"}, "points": points, "attributes": {}}
    data = {"operation": "phonon_bandplot", "energy_reference": None, "artists": [artist, {**artist, "axis": 1}]}
    parameters = {"dos_mode": "file"}
    with pytest.raises(ValueError, match="source_coordinates_or_render_mismatch"):
        _source_coordinates(data, reference, parameters)
    data["artists"][1]["channel"] = {"observable": "phonon_dos"}
    check = _source_coordinates(data, reference, parameters)["render_coverage"]
    assert check["status"] == "complete"
    assert check["coincident_source_count"] == 0


def test_zero_markers_remain_a_numeric_applicability_exemption_with_panel_binding():
    from dft_workbench.plugins.sumo.artifact_validation import _source_coordinates
    points = [[0, 1], [1, 2]]
    rows = [{"channel": {"observable": "projected_band", "projection": index}, "points": points,
             "render": {"kind": "points", "sizes": sizes, "applicability": status}}
            for index, sizes, status in [(0, [0, 0], "zero_weight"), (1, [1, 2], "required")]]
    reference = {"schema": "dftw.sumo.source-series/1", "operation": "bandplot", "energy_reference": None, "series": rows, "render_series": rows}
    data = {"operation": "bandplot", "energy_reference": None,
            "artists": [{"kind": "points", "axis": 0, "channel": {"observable": "projected_band"}, "points": points, "attributes": {"sizes": [1, 2]}}]}
    check = _source_coordinates(data, reference, {"projection_selection": ["O:s", "O:p"]})["render_coverage"]
    assert check["not_applicable_count"] == 1
    assert check["not_applicable"][0]["reason"] == "zero_weight"
def test_parent_worker_failure_allowlist_preserves_known_and_rejects_forged_reason(operation_runtime, monkeypatch):
    runtime, _, _ = operation_runtime

    def run_with_result(payload):
        def fake_run(args, **kwargs):
            request = json.loads(Path(args[-1]).read_text(encoding="utf-8"))
            output = Path(request["output_root"])
            (output / ".result.json").write_text(json.dumps(payload), encoding="utf-8")
            return subprocess.CompletedProcess(args, 1, b"", b"")
        monkeypatch.setattr("dft_workbench.plugins.sumo.operation_services.subprocess.run", fake_run)
        return runtime.call("sumo.bandplot", {"workspace_id": "source", "filenames": ["vasprun.xml"]})

    known = run_with_result({"ok": False, "error": "CALCULATION_INVALID", "reason_code": "operation_unknown"})
    assert known.errors[0].code == "CALCULATION_INVALID"
    assert known.errors[0].details["reason_code"] == "operation_unknown"

    readback = run_with_result({"ok": False, "error": "PLOT_VERIFICATION_FAILED", "reason_code": "svg_container_invalid"})
    assert readback.errors[0].code == "PLOT_VERIFICATION_FAILED"
    assert readback.errors[0].details["reason_code"] == "svg_container_invalid"

    for payload in (
        {"ok": False, "error": "CALCULATION_INVALID", "reason_code": "reason_secret_canary"},
        {"ok": False, "error": "reason_secret_canary", "reason_code": "operation_unknown"},
        {"ok": False, "error": "CALCULATION_INVALID", "reason_code": ["reason_secret_canary"]},
    ):
        result = run_with_result(payload)
        assert result.errors[0].code == "PLOT_BACKEND_FAILED"
        assert "reason_code" not in result.errors[0].details
        assert "reason_secret_canary" not in result.model_dump_json()


def test_artifact_readback_allowlist_matches_fixed_validator_reasons():
    import ast

    from dft_workbench.plugins.sumo import diagnostics

    source = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/artifact_validation.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    expected = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else None
        if (
            name == "_require"
            and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)
            and type(node.args[1].value) is str
        ):
            expected.add(node.args[1].value)
        elif (
            name == "ValueError"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and type(node.args[0].value) is str
        ):
            expected.add(node.args[0].value)

    assert diagnostics._ARTIFACT_READBACK_REASONS == expected
    fallback = ("PLOT_VERIFICATION_FAILED", "artifact_readback_failed")
    assert fallback in diagnostics._OPERATION_FAILURES
    assert diagnostics.safe_worker_failure(*fallback) == fallback


def _actual_readback_wrapper_source() -> str:
    return r'''import importlib.util
import sys

worker_path, mode, request_path = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("runtime_readback_fixture", worker_path)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
original_load = worker._load_sibling

def load_sibling(name, filename):
    module = original_load(name, filename)
    if filename == "operations_worker.py":
        def bypass_backend(operation, parameters, inputs, output):
            if mode == "invalid-json":
                (output / "plot_data.json").write_text("{", encoding="utf-8")
                (output / "sumo_bandplot.pdf").write_bytes(
                    b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\nstartxref\n0\n%%EOF\n"
                )
        module._call = bypass_backend
    return module

worker._load_sibling = load_sibling
sys.argv = [worker_path, request_path]
raise SystemExit(worker.main())
'''


@pytest.mark.parametrize(
    ("mode", "expected_reason"),
    (("empty", "plot_data_missing"), ("invalid-json", "artifact_readback_failed")),
)
def test_parent_runtime_preserves_validator_reasons_from_real_worker(
    operation_runtime, monkeypatch, tmp_path: Path, mode: str, expected_reason: str
):
    from dft_workbench.plugins.sumo import operation_services

    runtime, _, _ = operation_runtime
    worker = Path(operation_services.__file__).with_name("worker.py")
    wrapper = tmp_path / "actual-worker-readback-wrapper.py"
    wrapper.write_text(_actual_readback_wrapper_source(), encoding="utf-8")
    process_records = []

    def run_actual_worker(args, **kwargs):
        assert Path(args[2]) == worker
        actual_args = [
            args[0],
            args[1],
            str(wrapper),
            str(worker),
            mode,
            str(args[3]),
        ]
        completed = _REAL_SUBPROCESS_RUN(actual_args, **kwargs)
        process_records.append(
            {
                "argv": actual_args,
                "cwd": str(kwargs["cwd"]),
                "exit_code": completed.returncode,
                    "mode": mode,
                    "environment": {
                        key: kwargs["env"].get(key)
                        for key in ("DFTW_CONFIG", "TEMP", "TMP", "TMPDIR", "MPLCONFIGDIR")
                    },
                "stdout_redirected": kwargs.get("stdout") is subprocess.DEVNULL,
                "stderr_redirected": kwargs.get("stderr") is subprocess.DEVNULL,
            }
        )
        return completed

    monkeypatch.setattr(operation_services.subprocess, "run", run_actual_worker)
    result = runtime.call(
        "sumo.bandplot",
        {"workspace_id": "source", "filenames": ["vasprun.xml"]},
    )
    assert len(process_records) == 1
    assert process_records[0]["exit_code"] == 1
    assert process_records[0]["stdout_redirected"]
    assert process_records[0]["stderr_redirected"]
    assert result.errors[0].code == "PLOT_VERIFICATION_FAILED"
    assert result.errors[0].details["reason_code"] == expected_reason
    assert "Traceback" not in result.model_dump_json()
    assert "invalid-json" not in result.model_dump_json()
    assert "READBACK_CANARY" not in result.model_dump_json()
    response_path = tmp_path / f"runtime-result-{mode}.json"
    response_path.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
    (tmp_path / f"runtime-worker-process-{mode}.json").write_text(
        json.dumps(process_records, indent=2) + "\n",
        encoding="utf-8",
    )


def test_capabilities_reports_fixed_failure_from_probe_child(operation_runtime, monkeypatch, tmp_path: Path):
    import shutil

    from dft_workbench.plugins.sumo import operation_services

    runtime, _, _ = operation_runtime
    worker_dir = tmp_path / "probe-failure-worker"
    worker_dir.mkdir()
    source_dir = Path(operation_services.__file__).parent
    for name in ("worker.py", "diagnostics.py"):
        shutil.copyfile(source_dir / name, worker_dir / name)
    (worker_dir / "operations_worker.py").write_text(
        'raise RuntimeError("PARENT_PROBE_CANARY " + __file__)\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(operation_services, "__file__", str(worker_dir / "operation_services.py"))
    monkeypatch.setattr(SumoOperationService, "_backend", lambda self: (sys.executable, 10))

    result = runtime.call("sumo.capabilities", {})
    assert result.status.value == "partial"
    assert result.data["backend_available"] is False
    assert all(not item["upstream_available"] for item in result.data["operations"])
    serialized = result.model_dump_json()
    assert "PARENT_PROBE_CANARY" not in serialized
    assert str(worker_dir) not in serialized
    assert "Traceback" not in serialized


@pytest.mark.parametrize("failure", ("import_system_exit", "call_system_exit"))
def test_parent_capabilities_safely_reports_probe_system_exit(
    operation_runtime, monkeypatch, tmp_path: Path, failure: str
):
    import hashlib
    import shutil

    from dft_workbench.plugins.sumo import operation_services

    runtime, _, _ = operation_runtime
    worker_dir = tmp_path / failure
    worker_dir.mkdir()
    source_dir = Path(operation_services.__file__).parent
    for name in ("worker.py", "diagnostics.py"):
        shutil.copyfile(source_dir / name, worker_dir / name)
    canary = "PROBE_SYSTEMEXIT_CANARY /synthetic/private"
    if failure == "import_system_exit":
        operations_source = f"raise SystemExit({canary!r})\n"
    else:
        operations_source = "def probe():\n" f"    raise SystemExit({canary!r})\n"
    (worker_dir / "operations_worker.py").write_text(operations_source, encoding="utf-8")
    monkeypatch.setattr(operation_services, "__file__", str(worker_dir / "operation_services.py"))
    monkeypatch.setattr(SumoOperationService, "_backend", lambda self: (sys.executable, 10))

    capture = tmp_path / "captures" / failure
    capture.mkdir(parents=True)
    process_records = []

    def run_probe_child(args, **kwargs):
        child_kwargs = dict(kwargs)
        child_kwargs["stderr"] = subprocess.PIPE
        completed = _REAL_SUBPROCESS_RUN(args, **child_kwargs)
        stdout = completed.stdout or b""
        stderr = completed.stderr or b""
        stdout_path = capture / "stdout.bin"
        stderr_path = capture / "stderr.bin"
        stdout_path.write_bytes(stdout)
        stderr_path.write_bytes(stderr)
        process_records.append(
            {
                "argv": args,
                "cwd": str(kwargs["cwd"]),
                "exit_code": completed.returncode,
                "environment": {
                    key: kwargs["env"].get(key)
                    for key in ("DFTW_CONFIG", "TEMP", "TMP", "TMPDIR", "MPLCONFIGDIR")
                },
                "stdout": {
                    "path": str(stdout_path),
                    "bytes": len(stdout),
                    "sha256": hashlib.sha256(stdout).hexdigest(),
                },
                "stderr": {
                    "path": str(stderr_path),
                    "bytes": len(stderr),
                    "sha256": hashlib.sha256(stderr).hexdigest(),
                },
            }
        )
        return completed

    monkeypatch.setattr(operation_services.subprocess, "run", run_probe_child)
    result = runtime.call("sumo.capabilities", {})
    assert result.status.value == "partial"
    assert result.data["backend_available"] is False
    assert all(not item["upstream_available"] for item in result.data["operations"])
    serialized = result.model_dump_json()
    assert canary not in serialized
    assert str(worker_dir) not in serialized
    assert "Traceback" not in serialized
    assert len(process_records) == 1
    assert process_records[0]["exit_code"] == 1
    assert process_records[0]["stderr"]["bytes"] == 0
    assert json.loads((capture / "stdout.bin").read_text(encoding="utf-8")) == {
        "available": False,
        "reason_code": "backend_probe_failed",
        "operations": {},
    }
    assert canary.encode() not in (capture / "stdout.bin").read_bytes()
    (capture / "command-result.json").write_text(
        json.dumps(process_records, indent=2) + "\n",
        encoding="utf-8",
    )
    (capture / "capabilities-result.json").write_text(
        result.model_dump_json(indent=2) + "\n",
        encoding="utf-8",
    )


def test_capability_probe_sanitizes_untrusted_reason_fields(operation_runtime, monkeypatch):
    runtime, _, _ = operation_runtime
    probe = {
        "available": False,
        "reason_code": "reason_secret_canary",
        "operations": {"bandplot": {"available": False, "reason_code": "reason_secret_canary"}},
    }
    monkeypatch.setattr(SumoOperationService, "_probe", lambda self, python, timeout: probe)
    result = runtime.call("sumo.capabilities", {})
    assert result.status.value in {"ok", "partial", "unknown"}
    assert "reason_secret_canary" not in result.model_dump_json()


def test_readback_maps_only_fixed_reason_codes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo import operations_worker

    output = tmp_path / "readback"
    output.mkdir()
    for message, expected in (("svg_container_invalid", "svg_container_invalid"), ("reason_secret_canary", "artifact_readback_failed")):
        def fail(*args, _message=message, **kwargs):
            raise ValueError(_message)
        monkeypatch.setattr(operations_worker, "_artifact_validation_module", lambda: SimpleNamespace(validate_artifacts=fail))
        with pytest.raises(operations_worker.OperationFailure) as caught:
            operations_worker._readback("bandplot", output)
        assert caught.value.code == "PLOT_VERIFICATION_FAILED"
        assert caught.value.reason_code == expected


def test_operation_failure_allowlist_covers_fixed_worker_failures():
    import ast

    from dft_workbench.plugins.sumo import diagnostics

    source = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/operations_worker.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    expected = {
        (node.args[0].value, node.args[1].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "OperationFailure"
        and len(node.args) >= 2
        and all(isinstance(argument, ast.Constant) and isinstance(argument.value, str) for argument in node.args[:2])
    }
    assert expected <= diagnostics._OPERATION_FAILURES
    for kind in ("atoms", "elements", "lm_orbitals", "projection"):
        for suffix in ("selector_limit", "selector_invalid"):
            assert ("CALCULATION_INVALID", f"{kind}_{suffix}") in diagnostics._OPERATION_FAILURES
    assert {
        ("PLOT_VERIFICATION_FAILED", reason)
        for reason in diagnostics._ARTIFACT_READBACK_REASONS
    } <= diagnostics._OPERATION_FAILURES


def test_compatible_records_detects_conflict_after_unknown_first_record(monkeypatch):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo import operations_worker as worker

    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace())
    records = [
        {"structure": None, "parameters": {"ENCUT": None}, "potcar_symbols": ["Si"], "spins": ["1"]},
        {"structure": None, "parameters": {"ENCUT": 400}, "potcar_symbols": ["Si"], "spins": ["1"]},
        {"structure": None, "parameters": {"ENCUT": 500}, "potcar_symbols": ["Si"], "spins": ["1"]},
    ]
    with pytest.raises(worker.OperationFailure) as exc:
        worker._compatible_records(records, roles=["band-1", "band-2", "dos"])
    assert exc.value.reason_code == "electronic_hamiltonian_incompatible"


def test_compatible_records_checks_nontransitive_numeric_tolerance_chain(monkeypatch):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo import operations_worker as worker

    monkeypatch.setitem(sys.modules, "numpy", SimpleNamespace())
    records = [
        {"structure": None, "parameters": {"ENCUT": 400.0}, "potcar_symbols": ["Si"], "spins": ["1"]},
        {"structure": None, "parameters": {"ENCUT": 400.000000006}, "potcar_symbols": ["Si"], "spins": ["1"]},
        {"structure": None, "parameters": {"ENCUT": 400.000000012}, "potcar_symbols": ["Si"], "spins": ["1"]},
    ]
    with pytest.raises(worker.OperationFailure) as exc:
        worker._compatible_records(records, roles=["band-1", "band-2", "dos"])
    assert exc.value.reason_code == "electronic_hamiltonian_incompatible"
