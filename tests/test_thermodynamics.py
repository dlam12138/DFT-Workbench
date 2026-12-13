from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest
from vibration_fixtures import GAS, H2_MODES, modes_text, modes_with_defaults

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import WorkbenchError
from dft_workbench.plugins.thermodynamics.source import read_modes

READ = "vasp.read_vibrations"
HARMONIC = "thermodynamics.harmonic"
IDEAL = "thermodynamics.ideal_gas"
KB = 8.617333262145179e-5
TRANSLATION = [4, 5, 6]


@pytest.fixture
def molecule(config: Config, tmp_path: Path) -> tuple[Workbench, Path]:
    root = tmp_path / "molecule"
    root.mkdir()
    path = root / "OUTCAR"
    path.write_text(modes_text(), encoding="utf-8")
    config.set_enabled_plugins(["vasp", "thermodynamics"])
    wb = Workbench(config)
    wb.runtime.workspaces.add(name="test", workspace_id="test", path=root)
    return wb, path


def check(wb, command=READ, status="partial", **params):
    result = wb.call(command, workspace_id="test", **params)
    assert result.status == status, (result.errors, result.data.get("blocking_reasons") if result.data else None)
    assert not result.errors
    assert "never-copy-this-marker" not in json.dumps(result.to_jsonable(), allow_nan=False)
    return result.data


def test_reader_modes_units_projections_and_pages(molecule):
    wb, path = molecule
    raw = path.read_bytes()
    page = check(wb, limit=2)
    assert page["source_files"] == [{
        "role": "OUTCAR", "relative_path": "OUTCAR", "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }]
    assert page["completed"] and page["vasp_version"] == "6.4.3" and not page["mass_divided_repeat"]
    assert (page["imaginary_count"], page["zero_energy_count"], page["total_rows"]) == (2, 1, 6)
    assert page["rigid_motion"]["rotation_rank"] == 2
    assert page["rigid_motion"]["linear_moment_u_A2"] == pytest.approx(2 * 1.008 * 0.37**2)
    assert page["rigid_motion"]["mass_u"] == pytest.approx(2.016)
    assert page["rigid_motion"]["moment_product_u3_A6"] is None
    second = check(wb, offset=page["next_offset"], expected_id=page["dataset_id"])
    assert second["next_offset"] is None and second["returned_rows"] == 4
    rows = page["rows"] + second["rows"]
    assert [m["kind"] for m in rows] == 4 * ["real"] + 2 * ["imaginary"]
    assert [m["energy_meV"] for m in rows] == [500, 3, 2, 0, 0.1, 0.2]
    assert [m["translation_fraction"] for m in rows] == pytest.approx([0, 0, 0, 1, 1, 1])
    assert [m["rigid_motion_fraction"] for m in rows] == pytest.approx([0, 1, 1, 1, 1, 1])
    assert rows[0]["frequency_THz"] == pytest.approx(500 / 4.135667696)
    assert rows[0]["wavenumber_cm_inverse"] == pytest.approx(4032.772)
    assert rows[0]["angular_frequency_rad_per_ps"] == pytest.approx(2 * math.pi * 500 / 4.135667696)
    assert path.read_bytes() == raw
    assert wb.call(READ, workspace_id="test", offset=2).errors[0].code == "ARGUMENT_INVALID"
    path.write_text(modes_text(repeat=True), encoding="utf-8")
    assert check(wb)["mass_divided_repeat"]
    result = wb.call(READ, workspace_id="test", offset=2, expected_id=page["dataset_id"])
    assert result.errors[0].details["reason"] == "dataset_changed"


@pytest.mark.parametrize("ibrion", [5, 6, 7, 8])
def test_full_table_not_limited_to_number_of_symmetry_displacements(molecule, ibrion):
    wb, path = molecule
    path.write_text(modes_text([500, 3, 2, 1, 0.1, 0.01], ibrion=ibrion, dof=6 if ibrion == 5 else 2))
    data = check(wb, status="ok")
    assert data["mode_scope"] == "full_3N" and data["ibrion"] == ibrion
    for temperature in (0, 1e-15, 0.001, 300, 10000):
        result = check(wb, HARMONIC, temperature_k=temperature)
        assert result["retained_modes"] == 6 and result["pressure_Pa"] is None
        assert result["gibbs_correction_eV"] is None and result["ideal_gas"] is None
        assert result["source_dataset_id"] == data["dataset_id"]
        assert result["vibrations"]["zpe_eV"] == pytest.approx(0.253055)


@pytest.mark.parametrize(("edit", "reason"), [
    (lambda s: s + s, "mode_multiple_runs"),
    (lambda s: s.replace("5 ionic", "2 ionic"), "mode_method"),
    (lambda s: s.replace("NIONS = 2", "NIONS = 1025"), "record_limit"),
    (lambda s: s.replace("NIONS = 2", "NIONS = 5"), "mode_mass_mapping"),
    (lambda s: s.replace(" per type = 2", " per type = 1 1"), "mode_mass_mapping"),
    (lambda s: s.replace("DOF = 6", "DOF = 5"), "mode_count"),
    (lambda s: s.replace("500.000000 meV", "80.000000 meV"), "mode_units"),
    (lambda s: s.replace("500.000000 meV", "-500.000000 meV"), "mode_sign"),
    (lambda s: s.replace("500.000000 meV", "1e-999 meV"), "vibration_number"),
    (lambda s: s.replace("500.000000 meV", "******** meV"), "mode_format"),
    (lambda s: s.replace("500.000000 meV", "1e300 meV"), "vibration_number"),
    (lambda s: s.replace("Y Z dx", "Y Z"), "mode_vector_header"),
    (lambda s: s.replace("2 f =", "3 f ="), "mode_sequence"),
    (lambda s: s.replace("0.37000000", "0.38000000", 1), "mode_positions"),
    (lambda s: s.replace("-0.37000000", "", 1), "mode_vector_shape"),
    (lambda s: s.replace("-0.37000000", "NaN", 1), "vibration_number"),
    (lambda s: s.replace("POMASS = 1.008\n", "POMASS = 0\n"), "mode_mass"),
    (lambda s: s + "Eigenvectors and eigenvalues of the dynamical matrix\n", "mode_table_header"),
    (lambda s: s.replace("Eigenvectors and eigenvalues of the dynamical matrix", ""), "mode_outside_table"),
    (lambda s: s.split(" 5 f/i")[0], "mode_count"),
    (lambda s: "\n".join(s.splitlines()[:-2]), "shape_mismatch"),
    (lambda s: "never-copy-this-marker\n", "mode_table_missing"),
    (lambda s: "A" * 16385 + "\n" + s, "record_limit"),
    (lambda s: modes_text(repeat=True).replace("2 f =", "2 f/i =", 1), "mode_repeat_conflict"),
    (lambda s: modes_text(vectors=[(0,) * 6, *H2_MODES[1:]]), "mode_zero_vector"),
])
def test_corrupt_tables_fail_closed(molecule, edit, reason):
    wb, path = molecule
    path.write_text(edit(modes_text()), encoding="utf-8")
    for cmd, params in [(READ, {}), (IDEAL, GAS)]:
        result = wb.call(cmd, workspace_id="test", **params)
        assert result.errors[0].code == "CALCULATION_INVALID", result.errors
        assert result.errors[0].details["reason"] == reason
        assert "never-copy-this-marker" not in json.dumps(result.to_jsonable())


def test_harmonic_quantities_and_limits(molecule):
    wb, path = molecule
    path.write_text(modes_text([50]))
    zero = check(wb, HARMONIC, temperature_k=0)
    assert zero["mode_scope"] == "reported_subspace"
    assert zero["vibrations"] == {
        "zpe_eV": 0.025, "thermal_vibrational_energy_eV": 0, "vibrational_internal_energy_eV": 0.025,
        "vibrational_entropy_eV_per_K": 0, "vibrational_heat_capacity_eV_per_K": 0,
        "vibrational_TS_eV": 0, "vibrational_helmholtz_eV": 0.025,
    }
    t = 773
    x = 0.05 / (KB * t)
    result = check(wb, HARMONIC, temperature_k=t)["vibrations"]
    expected_f = KB * t * math.log(2 * math.sinh(x / 2))
    expected_u = 0.025 / math.tanh(x / 2)
    assert result["vibrational_helmholtz_eV"] == pytest.approx(expected_f)
    assert result["vibrational_internal_energy_eV"] == pytest.approx(expected_u)
    assert result["vibrational_entropy_eV_per_K"] == pytest.approx((expected_u - expected_f) / t)
    assert result["vibrational_heat_capacity_eV_per_K"] == pytest.approx(KB * (x / 2 / math.sinh(x / 2)) ** 2)
    path.write_text(modes_text([0.000001]))
    classical = check(wb, HARMONIC, temperature_k=10000)["vibrations"]
    assert classical["vibrational_heat_capacity_eV_per_K"] == pytest.approx(KB)
    assert classical["vibrational_internal_energy_eV"] == pytest.approx(KB * 10000)


def test_default_retains_zero_and_imaginary_modes(molecule):
    wb, _ = molecule
    blocked = check(wb, HARMONIC, status="unknown", temperature_k=300)
    assert blocked["blocking_reasons"] == ["imaginary_modes_remaining", "zero_modes_remaining"]
    assert blocked["vibrations"] is None and blocked["requested_exclusions"] == []
    assert blocked["unresolved_mode_indices"] == [4, 5, 6]
    result = check(wb, HARMONIC, temperature_k=300, translation_modes=TRANSLATION)
    assert result["retained_modes"] == 3
    assert result["vibrations"]["zpe_eV"] == pytest.approx(0.2525)
    assert [r["mode_index"] for r in result["requested_exclusions"]] == TRANSLATION
    assert result["unresolved_mode_indices"] == []


def test_only_declared_imaginary_reaction_coordinate_may_be_removed(molecule):
    wb, path = molecule
    path.write_text(modes_text([-20, 3, 2, 0, -0.1, -0.2]))
    data = check(wb, HARMONIC, temperature_k=300, translation_modes=TRANSLATION, reaction_coordinate=1)
    assert not data["transition_state_verified"] and data["retained_modes"] == 2
    assert data["requested_exclusions"][-1]["reason"] == "reaction_coordinate"
    assert data["vibrations"]["zpe_eV"] == pytest.approx(0.0025)
    for mode, reason in [(5, "reaction_coordinate_is_translation"), (2, "reaction_coordinate_not_imaginary")]:
        bad = check(wb, HARMONIC, status="unknown", temperature_k=300, reaction_coordinate=mode)
        assert reason in bad["blocking_reasons"]
        assert "imaginary_modes_remaining" in bad["blocking_reasons"]
    path.write_text(modes_text([-20]))
    empty = check(wb, HARMONIC, status="unknown", temperature_k=0, reaction_coordinate=1)
    assert empty["blocking_reasons"] == ["no_vibrational_modes"]


def test_classical_linear_rrho_against_partition_function(molecule):
    wb, _ = molecule
    result = check(wb, IDEAL, **GAS)
    assert result["retained_modes"] == 1 and result["vibrations"]["zpe_eV"] == 0.25
    assert result["gibbs_free_energy_eV"] is result["electronic_energy_eV"] is result["solvation_correction_eV"] is None
    t = GAS["temperature_k"]
    kbt = KB * t
    kbt_j = 1.380649e-23 * t
    h = 6.62607015e-34
    mass = 2.016 * 1.66053906892e-27
    wavelength = h / math.sqrt(2 * math.pi * mass * kbt_j)
    q_trans = kbt_j / GAS["pressure_pa"] / wavelength**3
    inertia = mass * (0.37e-10) ** 2
    q_rot = 8 * math.pi**2 * inertia * kbt_j / (h**2 * 2)
    q_vib = 1 / (2 * math.sinh(0.25 / kbt))
    expected = -kbt * math.log(q_trans * q_rot * q_vib)
    assert result["gibbs_correction_eV"] == pytest.approx(expected, abs=1e-13)
    gas = result["ideal_gas"]
    assert gas["gibbs_correction_eV"] == result["gibbs_correction_eV"]
    assert gas["enthalpy_correction_eV"] == pytest.approx(3.5 * kbt + 0.25 / math.tanh(0.25 / kbt))
    assert gas["pV_eV"] == pytest.approx(kbt)
    for key, value, ratio in [
        ("pressure_pa", 1e6, 10), ("pressure_pa", 1e-28, 1e-33),
        ("electronic_degeneracy", 3, 1 / 3), ("symmetry_number", 1, 0.5),
    ]:
        modified = check(wb, IDEAL, **{**GAS, key: value})
        assert modified["gibbs_correction_eV"] - expected == pytest.approx(kbt * math.log(ratio))
        assert modified["ideal_gas"]["enthalpy_correction_eV"] == gas["enthalpy_correction_eV"]


def test_nonlinear_asymmetric_rotor_and_translation_invariance(molecule):
    np = pytest.importorskip("numpy")
    wb, path = molecule
    sites = np.array([[0, 0, 0], [0.76, 0.59, 0], [-0.76, 0.59, 0]])
    mass = np.array([15.999, 1.008, 1.008])
    centered = sites - np.average(sites, axis=0, weights=mass)
    inertia = sum(m * (np.eye(3) * r.dot(r) - np.outer(r, r)) for m, r in zip(mass, centered, strict=True))
    moments = np.linalg.eigvalsh(inertia)
    translations = [np.tile(axis, (3, 1)) for axis in np.eye(3)]
    rotations = [np.cross(axis, centered) for axis in np.eye(3)]
    rigid = np.array([v * np.sqrt(mass[:, None]) for v in translations + rotations]).reshape(6, 9)
    _, _, vectors = np.linalg.svd(rigid, full_matrices=True)
    selection = {**GAS, "geometry": "nonlinear", "rigid_modes": [1, 2, 3, 4, 5, 6]}
    for offset in (0, 7.321):
        text = modes_text(
            [0, 0, 0, 0, 0, 0, 200, 450, 470], sites=sites + offset, vectors=vectors,
            masses=(15.999, 1.008), counts=(1, 2),
        )
        path.write_text(text, encoding="utf-8")
        result = check(wb, IDEAL, **selection)
        detail = result["rigid_motion"]
        assert detail["rotation_rank"] == 3 and detail["linear_moment_u_A2"] is None
        assert np.allclose(detail["inertia_tensor_u_A2"], inertia)
        assert detail["moment_product_u3_A6"] == pytest.approx(np.prod(moments))
        t = selection["temperature_k"]
        prefactor = 8 * math.pi**2 * 1.380649e-23 * t / (6.62607015e-34) ** 2
        q_rot = math.sqrt(math.pi * np.prod(moments * 1.66053906892e-47 * prefactor)) / 2
        assert result["ideal_gas"]["rotational_entropy_eV_per_K"] == pytest.approx(KB * (1.5 + math.log(q_rot)))
        assert result["ideal_gas"]["rotational_energy_eV"] == pytest.approx(1.5 * KB * t)
        assert result["vibrations"]["zpe_eV"] == pytest.approx(0.56)
        assert "molecular_geometry_mismatch" in check(wb, IDEAL, status="unknown", **GAS)["blocking_reasons"]


@pytest.mark.parametrize(("text", "reason"), [
    (modes_text(masses=()), "missing_mass_evidence"),
    (modes_text(completed=False), "completion_unverified"),
    (modes_text(vectors=H2_MODES[:5] + [H2_MODES[4]]), "rigid_projection_incomplete"),
    (modes_text(vectors=[*H2_MODES[:3], H2_MODES[0], *H2_MODES[4:]]), "rigid_projection_too_small"),
    (modes_text() + " aborting loop because NELM was reached\n", "nelm_reached"),
    (modes_text() + " stress and forces are not correct\n", "unreliable_forces"),
    (modes_text([-500, 3, 2, 0, 0, 0]), "imaginary_modes_remaining"),
    (modes_text([0, 3, 2, 0, 0, 0]), "zero_modes_remaining"),
    (modes_text([500, 3, 2, 0, 0], sites=[(-1, 0, 0), (1, 0, 0)]), "partial_hessian_rigid_motion"),
])
def test_gas_unknown_when_evidence_inadequate(molecule, text, reason):
    wb, path = molecule
    path.write_text(text, encoding="utf-8")
    params = GAS if reason != "partial_hessian_rigid_motion" else {**GAS, "rigid_modes": [1, 2, 3, 4, 5]}
    result = check(wb, IDEAL, status="unknown", **params)
    assert reason in result["blocking_reasons"]
    assert result["ideal_gas"] is result["vibrations"] is result["gibbs_correction_eV"] is None


@pytest.mark.parametrize(("command", "args"), [
    (IDEAL, {k: v for k, v in GAS.items() if k != "geometry"}),
    (IDEAL, {**GAS, "geometry": "nonlinear"}),
    (IDEAL, {**GAS, "rigid_modes": [1, 1, 2, 3, 4]}),
    (IDEAL, {**GAS, "rigid_modes": [2, 3, 4, 5, 7]}),
    (IDEAL, {**GAS, "temperature_k": 0}),
    (IDEAL, {**GAS, "pressure_pa": 0}),
    (IDEAL, {**GAS, "symmetry_number": True}),
    (IDEAL, {**GAS, "electronic_degeneracy": 0}),
    (HARMONIC, {"temperature_k": -1}),
    (HARMONIC, {"temperature_k": 300, "translation_modes": [4, 5]}),
    (HARMONIC, {"temperature_k": 300, "translation_modes": [4, 5, 6], "reaction_coordinate": 4}),
    (HARMONIC, {"temperature_k": 300, "pressure_pa": 10}),
])
def test_required_model_inputs_and_invalid_indices(molecule, command, args):
    wb, _ = molecule
    assert wb.call(command, workspace_id="test", **args).errors[0].code == "ARGUMENT_INVALID"


def test_multi_page_modes_read_source_once_and_bind_identity(molecule, monkeypatch):
    wb, path = molecule
    sites = [(i, 0, 0) for i in range(90)]
    vectors = [[int(i == j) for j in range(270)] for i in range(270)]
    path.write_text(modes_text([1] * 270, sites=sites, vectors=vectors, counts=(90,)), encoding="utf8")
    original = Path.open
    opens = []

    def track(file, *a, **kw):
        if file == path:
            opens.append(file)
        return original(file, *a, **kw)

    monkeypatch.setattr(Path, "open", track)
    data = check(wb, HARMONIC, temperature_k=0)
    assert len(opens) == 1
    assert data["reported_modes"] == 270 and data["vibrations"]["zpe_eV"] == pytest.approx(0.135)
    assert data["source_dataset_id"] == check(wb, status="ok")["dataset_id"]


@pytest.mark.parametrize("mutation", [
    "incomplete", "reordered", "source", "dataset", "zero", "projection", "mass", "count", "nan", "no_next",
])
def test_inconsistent_pages_cannot_contribute(molecule, mutation):
    wb, _ = molecule
    args = {"workspace_id": "test", "calculation_path": "."}
    first = wb.call(READ, **args, limit=3)
    second = wb.call(READ, **args, offset=3, expected_id=first.data["dataset_id"])
    pages = [first, second]
    target = second.data
    if mutation == "incomplete":
        target["rows"].pop()
    elif mutation == "reordered":
        target["rows"].reverse()
    elif mutation == "source":
        target["source_files"][0]["sha256"] = "a" * 64
    elif mutation == "dataset":
        target["dataset_id"] = "b" * 64
    elif mutation == "zero":
        target["rows"][0]["energy_meV"] = 0.1
    elif mutation == "projection":
        target["rows"][0]["translation_fraction"] = 1.1
    elif mutation == "mass":
        for page in pages:
            page.data["rigid_motion"]["mass_u"] = -1
    elif mutation == "count":
        for page in pages:
            page.data["imaginary_count"] = 123
    elif mutation == "nan":
        target["rows"][0]["energy_meV"] = float("nan")
    elif mutation == "no_next":
        target.pop("next_offset")

    def respond(command, **kw):
        assert command == READ
        if kw["offset"] != 0:
            assert kw["expected_id"] == first.data["dataset_id"]
        return pages.pop(0)

    with pytest.raises(WorkbenchError) as error:
        read_modes(SimpleNamespace(call=respond), args)
    assert error.value.code == "CALCULATION_INVALID"


def test_reader_obeys_workspace_and_file_limits(molecule, monkeypatch):
    from dft_workbench.plugins.vasp import vibrations

    wb, path = molecule
    assert wb.call(READ, workspace_id="test", calculation_path="../").errors
    assert wb.call(IDEAL, workspace_id="test", calculation_path=str(path.parent), **GAS).errors
    monkeypatch.setattr(vibrations, "_MAX_FILE_BYTES", path.stat().st_size - 1)
    assert wb.call(READ, workspace_id="test").errors
    path.unlink()
    assert wb.call(READ, workspace_id="test").errors[0].details["reason"] == "source_missing"

def test_summary_always_takes_precedence_over_potential_defaults(molecule):
    wb, path = molecule
    path.write_text(modes_with_defaults(masses=(2.014,)), encoding="utf8")
    for allow in (True, False):
        d = check(wb, IDEAL, **GAS, assume_default_masses=allow)
        assert d["mass_evidence"]["source"] == "outcar_summary"
        assert d["mass_evidence"]["species_masses_u"] == [2.014]
        assert d["rigid_motion"]["mass_u"] == pytest.approx(4.028)


def test_explicit_mass_request_required_and_bound_to_mode_pages(molecule):
    wb, path = molecule
    path.write_text(modes_with_defaults(), encoding="utf8")
    protected = check(wb, limit=2)
    assert protected["mass_evidence"] == {
        "source": "unavailable", "species_masses_u": None, "ions_per_type": [2], "defaults_available": True,
    }
    assert protected["rigid_motion"] is None
    assert all(row["translation_fraction"] is None for row in protected["rows"])
    assert "missing_mass_evidence" in check(wb, IDEAL, status="unknown", **GAS)["blocking_reasons"]
    assumed = check(wb, limit=2, assume_default_masses=True)
    assert assumed["mass_evidence"] == {
        "source": "assumed_potential_defaults", "species_masses_u": [1.008],
        "ions_per_type": [2], "defaults_available": True,
    }
    assert assumed["dataset_id"] != protected["dataset_id"]
    for allow, other in [(True, protected), (False, assumed)]:
        changed = wb.call(READ, workspace_id="test", offset=2, expected_id=other["dataset_id"], assume_default_masses=allow)
        assert changed.errors[0].details["reason"] == "dataset_changed"
    correction = wb.call(IDEAL, workspace_id="test", **GAS, assume_default_masses=True)
    assert correction.status == "partial" and correction.data["gibbs_correction_eV"] is not None
    assert correction.data["source_dataset_id"] == assumed["dataset_id"]
    assert correction.data["mass_evidence"] == assumed["mass_evidence"]
    assert any("assume unmodified potential masses" in warning for warning in correction.warnings)
    path.write_text(modes_text(), encoding="utf8")
    summary = check(wb, IDEAL, **GAS)
    assert correction.data["gibbs_correction_eV"] == summary["gibbs_correction_eV"]


@pytest.mark.parametrize("edit", [
    lambda s: s.replace("TITEL", "missing"),
    lambda s: s.replace("TITEL =", "TITEL = X\n TITEL ="),
    lambda s: s.replace("POMASS", "POMASS = 2; ZVAL = 1\n POMASS"),
    lambda s: s.replace("POMASS = 1.008", "POMASS = nan"),
    lambda s: s.replace("POMASS = 1.008", "POMASS = 0"),
    lambda s: s.replace("POMASS = 1.008", "POMASS = 1e-90"),
    lambda s: s.replace("ZVAL = 1.0", "ZVAL = unknown"),
    lambda s: s.replace("per type = 2", "per type = 1 1"),
    lambda s: s.replace("per type", "per group"),
    lambda s: s.replace(" NIONS", " WARNING: mass on POTCAR and INCAR are incompatible.\n NIONS"),
    lambda s: s + " WARNING: mass on POTCAR and INCAR are incompatible.\n",
    lambda s: s + " WARNING: MASS  on POTCAR and INCAR\tare incompatible.\n",
    lambda s: s + " TITEL = X\n POMASS = 2; ZVAL = 1\n",
])
def test_default_masses_are_not_a_fallback_for_inconsistent_headers(molecule, edit):
    wb, path = molecule
    path.write_text(edit(modes_with_defaults()), encoding="utf8")
    page = check(wb, assume_default_masses=True)
    assert page["mass_evidence"]["source"] == "unavailable" and page["rigid_motion"] is None
    assert not page["mass_evidence"]["defaults_available"]
    assert all(row["rigid_motion_fraction"] is None for row in page["rows"])
    result = check(wb, IDEAL, **GAS, assume_default_masses=True, status="unknown")
    assert result["gibbs_correction_eV"] is None and "missing_mass_evidence" in result["blocking_reasons"]


@pytest.mark.parametrize("change", [
    {"source": "assumed_potential_defaults", "defaults_available": True},
    {"source": "unavailable"}, {"source": "guessed"}, {"species_masses_u": [4.0]},
    {"ions_per_type": [True]}, {"ions_per_type": [1]}, {"defaults_available": "yes"},
    {"arbitrary": "never-copy-this-marker"},
])
def test_unexpected_mass_evidence_cannot_be_used(molecule, change):
    wb, _ = molecule
    params = {"workspace_id": "test", "calculation_path": "."}
    page = wb.call(READ, **params)
    page.data["mass_evidence"].update(change)
    with pytest.raises(WorkbenchError, match="incomplete or inconsistent"):
        read_modes(SimpleNamespace(call=lambda *a, **kw: page), params)


def test_same_top_level_call_does_not_share_mass_assumptions(molecule, monkeypatch):
    from dft_workbench.core.context import PluginContext

    wb, path = molecule
    path.write_text(modes_with_defaults(), encoding="utf8")
    original = PluginContext.call

    def alternate(ctx, command, **kwargs):
        if command == READ:
            alternate_params = {**kwargs, "assume_default_masses": not kwargs["assume_default_masses"]}
            other = original(ctx, command, **alternate_params)
            assert (other.data["rigid_motion"] is not None) == alternate_params["assume_default_masses"]
        return original(ctx, command, **kwargs)

    monkeypatch.setattr(PluginContext, "call", alternate)
    assert check(wb, IDEAL, status="unknown", **GAS)["gibbs_correction_eV"] is None
    assert check(wb, IDEAL, assume_default_masses=True, **GAS)["gibbs_correction_eV"] is not None
