"""Synthetic PWSCF evidence, independent of the VASP engine and any executable."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest
import qe_fixtures as f

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.plugins.qe import plugin, pwscf, reader

RY = 13.605693122990
FORCE = RY / 0.529177210544
STATIC = f.HEADER + f.cycle() + f.DONE


@pytest.fixture
def qe(config: Config, tmp_path: Path):
    root = tmp_path / "raw"
    root.mkdir()
    config.set_enabled_plugins(["qe"])
    w = Workbench(config)
    w.runtime.workspaces.add(workspace_id="qe", name="QE", path=root)
    assert sorted(entry["name"] for entry in w.runtime.list_tools()) == [
        "core_echo", "qe_inspect_calculation", "qe_read_forces", "qe_read_scf",
    ]

    def call(text=STATIC, command="inspect_calculation", **params):
        if text is not None:
            (root / "pw.out").write_bytes(text.encode())
        result = w.call_dict(f"qe.{command}", workspace_id="qe", **params)
        visible = json.dumps(result, ensure_ascii=False)
        assert "private-source-do-not-echo" not in visible
        assert "Traceback" not in visible and root.as_posix() not in visible
        return result

    return call


def error(result, code="CALCULATION_INVALID", reason=None):
    item, = result["errors"]
    assert item["code"] == code
    if reason:
        assert item["details"]["reason"] == reason
    assert not result.get("data")


def test_identity_version_units_and_settings(qe, tmp_path, dftw_home):
    text = "\ufeff" + STATIC.replace("\n", "\r\n")
    result = qe(text)
    assert result["status"] == "ok" and not result["warnings"]
    d = result["data"]
    assert (d["engine"], d["program"], d["program_version"]) == ("qe", "PWSCF", "7.3.1")
    assert d["source_files"] == [{
        "role": "pwscf_stdout", "relative_path": "pw.out", "size_bytes": len(text.encode()),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
    }]
    assert d["cycle_count"] == 1 and d["iteration_count"] == 2
    assert d["final_scf_energy_Ry"] == -10.25 and d["final_scf_energy_eV"] == pytest.approx(-10.25 * RY)
    assert d["optimization"] is None
    assert d["convergence"]["electronic"] == d["convergence"]["completed"] == "converged"
    assert d["convergence"]["ionic"] == "not_applicable"
    c = d["last_cycle"]
    assert c["settings"] == {
        "atom_count": 2, "type_count": 2, "band_count": 6, "electron_count": 8.0,
        "wavefunction_cutoff_Ry": 40.0, "density_cutoff_Ry": 320.0, "scf_threshold_Ry": 1e-8,
        "reported_k_point_count": 8,
    }
    assert c["accuracy_operator"] == "<" and c["estimated_accuracy_Ry"] == 1e-11
    assert c["fermi_energy_eV"] == 5.4336 and c["highest_occupied_eV"] is None
    assert c["total_magnetization_muB"] == -0.2 and c["absolute_magnetization_muB"] == 0.9
    assert c["stress"]["pressure_GPa"] == pytest.approx(0.294)
    assert c["stress"]["tensor_kbar"][2] == [0, 0, 4.41]
    assert c["stress"]["tensor_Ry_per_bohr3"][1] == [0, 2e-5, 0]
    assert (tmp_path / "raw" / "pw.out").read_bytes() == text.encode()
    error(qe("private-source-do-not-echo"))
    for path in dftw_home.rglob("*.jsonl"):
        assert b"private-source-do-not-echo" not in path.read_bytes()


def test_forces_components_and_norms(qe):
    result = qe(STATIC, "read_forces", limit=1)
    assert result["status"] == "ok"
    d = result["data"]
    assert d["cycle_index"] == 1 and d["total_rows"] == 2 and d["next_offset"] == 1
    s = d["force_summary"]
    assert s["maximum_site_index"] == 2
    assert s["component_blocks_ignored"] == 1 and s["reported_norm_matches_all_components"]
    assert s["maximum_eV_per_A"] == pytest.approx(0.012 * FORCE)
    assert s["rms_eV_per_A"] == pytest.approx(0.013 * FORCE / math.sqrt(2))
    assert s["reported_total_Ry_per_bohr"] == pytest.approx(0.013)
    first, = d["rows"]
    assert first["force_Ry_per_bohr"] == [0.003, 0.004, 0]
    assert first["norm_eV_per_A"] == pytest.approx(0.005 * FORCE)
    page = qe(None, "read_forces", offset=1, expected_id=d["dataset_id"])["data"]
    last, = page["rows"]
    assert last["type_index"] == last["site_index"] == 2
    assert last["force_eV_per_A"] == pytest.approx([0, 0, -0.012 * FORCE])
    assert page["next_offset"] is None


def test_iteration_pages_bind_filters_and_bytes(qe):
    args = {"view": "iterations", "target_pressure_kbar": 3}
    d = qe(f.relax(), "read_scf", limit=1, **args)["data"]
    assert d["total_rows"] == 6 and d["next_offset"] == 1
    first, = d["rows"]
    assert first["energy_Ry"] == -10 and not first["marked_total"]
    next_page = dict(offset=d["next_offset"], expected_id=d["dataset_id"])
    page = qe(None, "read_scf", limit=3, **next_page, **args)["data"]
    assert [(r["cycle_index"], r["iteration_index"]) for r in page["rows"]] == [(1, 2), (2, 1), (2, 2)]
    assert [r["energy_Ry"] for r in page["rows"]] == [-10.25, -10, -11]
    assert [r["marked_total"] for r in page["rows"]] == [True, False, True]
    assert qe(None, "read_scf", offset=6, expected_id=d["dataset_id"], **args)["data"]["rows"] == []
    error(qe(None, "read_scf", offset=7, expected_id=d["dataset_id"], **args), "ARGUMENT_INVALID")
    error(qe(None, "read_scf", offset=1, **args), "ARGUMENT_INVALID")
    error(qe(None, "read_scf", **next_page, target_pressure_kbar=3), reason="dataset_changed")
    error(qe(None, "read_scf", **next_page, view="iterations", target_pressure_kbar=0), reason="dataset_changed")
    error(qe(None, "read_forces", **next_page, target_pressure_kbar=3), reason="dataset_changed")
    error(qe(f.relax().replace("private", "changed"), "read_scf", **next_page, **args), reason="dataset_changed")


def test_variable_cell_requires_explicit_pressure_and_last_cycle(qe):
    implicit = qe(f.relax())
    assert implicit["status"] == "partial"
    assert "pressure_target_missing" in implicit["data"]["diagnostics"]
    assert implicit["data"]["final_scf_energy_eV"] is None
    d = qe(None, target_pressure_kbar=3)["data"]
    assert d["convergence"]["ionic"] == "converged"
    assert d["final_scf_energy_Ry"] == -11.02
    opt = d["optimization"]
    assert opt["reported_scf_cycles"] == 2 and opt["reported_bfgs_steps"] == 1
    assert opt["reported_final_enthalpy_Ry"] == -10.85 and opt["reported_final_energy_Ry"] is None
    assert opt["reported_criteria"]["cell_pressure_kbar"] == 0.5
    assert [c["cycle_index"] for c in opt["geometry_checks"]] == [2, 3]
    assert all(c["pressure_within_limit"] for c in opt["geometry_checks"])
    rows = qe(None, "read_scf", target_pressure_kbar=3)["data"]["rows"]
    assert [c["settings"]["scf_threshold_Ry"] for c in rows] == [1e-8, 1e-8, 1e-10]
    assert [c["reported_total_energy_Ry"] for c in rows] == [-10.25, -11, -11.02]
    for target, state in ((0, "unknown"), (2.44, "unknown"), (3.44, "unknown")):
        d = qe(None, target_pressure_kbar=target)["data"]
        assert d["convergence"]["ionic"] == state
        assert d["final_scf_energy_eV"] is None
    error(qe(STATIC, target_pressure_kbar=0), "ARGUMENT_INVALID")


def test_final_scf_above_pressure_threshold_overrules_earlier_success(qe):
    final = f.STRESS.replace("2.94", "5.88").replace("1.47", "2.94").replace("4.41", "8.83")
    final = final.replace("00001000", "00002000").replace("00003000", "00006000")
    final = final.replace("0.00000000  0.00002000", "0.00000000  0.00004000")
    d = qe(f.relax().removesuffix(f.STRESS + f.DONE) + final + f.DONE, target_pressure_kbar=3)["data"]
    assert [c["pressure_within_limit"] for c in d["optimization"]["geometry_checks"]] == [True, False]
    assert d["convergence"]["ionic"] == "not_converged"
    assert d["final_scf_energy_eV"] is None


def test_relaxation_norm_mask_and_coordinate_limits(qe):
    text = f.relax(final_scf=False).replace(", cell < 5.0E-01kbar", "").replace("Final enthalpy", "Final energy")
    conflict = qe(text)["data"]
    assert "optimization_energy_conflict" in conflict["diagnostics"] and conflict["final_scf_energy_Ry"] is None
    text = text.replace("-10.85 Ry", "-11.0000000001 Ry")
    d = qe(text)["data"]
    assert d["convergence"]["ionic"] == "converged"
    assert d["optimization"]["reported_final_energy_Ry"] == -11.0000000001
    assert d["final_scf_energy_Ry"] == -11
    for old, new, reason in [
        ("0.013", "0.005", "force_mask_possible"), ("2.0E-02", "1.2E-02", "force_unconfirmed"),
        ("2.0E-02", "1.0E-04", "force_unconfirmed"), (f.OPT_YES, "", "bfgs_conflict"),
        ("2 scf cycles", "3 scf cycles", "bfgs_conflict"),
        (f.OPT_YES, "history already reset at previous step: stopping\n" + f.OPT_YES, "bfgs_history"),
        (f.OPT_YES, f.OPT_YES * 2, "bfgs_conflict"),
    ]:
        data = qe(text.replace(old, new))["data"]
        assert reason in data["diagnostics"] and data["convergence"]["ionic"] == "unknown"
        assert data["final_scf_energy_eV"] is None


def test_absent_forces_or_failed_final_scf_never_reuses_earlier_cycle(qe):
    failed = f.relax().split(f.FINAL_SCF)[0] + f.FINAL_SCF + f.BEGIN + f.END + f.NO + f.DONE
    for text in (failed, f.relax(forces=False)):
        r = qe(text, "read_forces")
        assert r["status"] == "unknown" and r["data"]["rows"] == [] and r["data"]["cycle_index"] == 3
        selected = qe(None, "read_forces", cycle_index=2)
        assert selected["status"] == "partial" and len(selected["data"]["rows"]) == 2
        assert selected["data"]["cycle_electronic"] == "converged"
        d = qe(None, target_pressure_kbar=3)["data"]
        assert d["convergence"]["ionic"] == "unknown" and d["final_scf_energy_eV"] is None
    error(qe(None, "read_forces", cycle_index=4), "ARGUMENT_INVALID")
    d = qe(f.relax(final_scf=False), target_pressure_kbar=3)["data"]
    assert "final_scf_unconfirmed" in d["diagnostics"] and d["final_scf_energy_Ry"] is None


@pytest.mark.parametrize("records,diagnostic,electronic,completed", [
    (f.cycle() + f.NO + f.DONE, "scf_unconfirmed", "unknown", "converged"),
    (f.cycle().replace(f.YES, "") + f.DONE, "scf_unconfirmed", "unknown", "converged"),
    (f.BEGIN + f.END + f.NO + f.DONE, "scf_not_converged", "not_converged", "converged"),
    (f.BEGIN + f.END + f.YES + f.DONE, "no_marked_energy", "converged", "converged"),
    (f.BEGIN + "Maximum CPU time exceeded\n" + f.DONE, "walltime", "unknown", "not_converged"),
    (f.cycle() + "Error in routine private-source-do-not-echo\n" + f.DONE,
     "execution_error", "converged", "not_converged"),
    (f.cycle(), "no_job_done", "converged", "unknown"),
    (f.cycle() + f.DONE + "opaque trailer\n", "unexpected_footer", "converged", "unknown"),
    (f.cycle() + f.OPT + "The maximum number of steps has been reached.\n" + f.OPT_END + f.DONE,
     "step_limit", "converged", "converged"),
    (f.cycle() * 2 + f.DONE, "unsupported_dynamics", "converged", "converged"),
    (f.cycle() + "Band Structure Calculation\n" + f.DONE, "non_scf", "converged", "converged"),
    ("Using Berry phase electric field\n" + f.cycle() + f.DONE, "electric_field", "converged", "converged"),
    ("electric field correction = 1 Ry\n" + f.cycle() + f.DONE, "electric_field", "converged", "converged"),
    (f.cycle() + "EXX convergence NOT achieved after 2 iterations: stopping\n" + f.DONE,
     "unsupported_electronic", "converged", "converged"),
])
def test_completion_never_implies_valid_final_energy(qe, records, diagnostic, electronic, completed):
    result = qe(f.HEADER + records)
    assert result["status"] == "partial"
    d = result["data"]
    assert d["convergence"]["electronic"] == electronic and d["convergence"]["completed"] == completed
    assert diagnostic in d["diagnostics"]
    assert d["final_scf_energy_Ry"] is None and d["final_scf_energy_eV"] is None

@pytest.mark.parametrize("tokens", [
    "Band Structure Calculation\n", "Non-self-consistent calculation\n", "! total energy = -99 Ry\n", "",
])
def test_band_run_or_unbound_energy_cannot_supply_a_total(qe, tokens):
    result = qe(f.BANNER + tokens + f.DONE)
    assert result["status"] == "unknown"
    d = result["data"]
    assert d["cycle_count"] == 0 and d["final_scf_energy_eV"] is None and d["last_cycle"] is None
    for cmd in ("read_scf", "read_forces"):
        assert qe(None, cmd)["data"]["total_rows"] == 0


def test_no_dimensions_are_never_inferred_from_other_cycles(qe):
    r = qe(f.BANNER + f.cycle(forces=False) + f.DONE)
    assert "missing_dimensions" in r["data"]["diagnostics"] and r["data"]["final_scf_energy_Ry"] is None
    assert r["data"]["last_cycle"]["settings"] == {}
    error(qe(f.BANNER + f.cycle() + f.DONE), reason="pw_force_header")


def test_spin_resolved_fermi_vector_magnetization_and_edges(qe):
    spin = STATIC.replace("8.00\n", "8.00 (up: 5.00, down: 3.00)\n")
    spin = spin.replace("the Fermi energy is   5.4336 ev", "the spin up/dw Fermi energies are 2.4 3.1 ev")
    d = qe(spin)["data"]["last_cycle"]
    assert d["spin_fermi_up_down_eV"] == [2.4, 3.1] and d["fermi_energy_eV"] is None
    vector = STATIC.replace("-0.2 Bohr", "1.0 0.2 -3 Bohr")
    c = qe(vector)["data"]["last_cycle"]
    assert c["total_magnetization_muB"] is None and c["magnetization_vector_muB"] == [1, 0.2, -3]
    assert qe(None, "read_scf", view="iterations")["data"]["rows"][1]["magnetization_vector_muB"] == [1, 0.2, -3]
    for line, lowest in (("highest occupied level (ev): 3.7", None),
                         ("highest occupied, lowest unoccupied level (ev): 3.7 5.2", 5.2)):
        c = qe(STATIC.replace("the Fermi energy is   5.4336 ev", line))["data"]["last_cycle"]
        assert c["fermi_energy_eV"] is None and c["highest_occupied_eV"] == 3.7 and c["lowest_unoccupied_eV"] == lowest


@pytest.mark.parametrize("replacement", [
    ("1.47 0.00", "1.50 0.00"), ("P=    2.94", "P=    2.96"),
])
def test_inconsistent_stress_is_withheld_independently(qe, replacement):
    r = qe(STATIC.replace(*replacement))
    assert r["status"] == "partial"
    d = r["data"]
    assert d["diagnostics"] == ["stress_inconsistent"]
    assert d["last_cycle"]["stress"] is None and d["last_cycle"]["stress_consistent"] is False
    assert d["final_scf_energy_Ry"] == -10.25
    r = qe(f.relax().replace(*replacement), target_pressure_kbar=3)
    assert r["data"]["final_scf_energy_Ry"] is None and "pressure_unconfirmed" in r["data"]["diagnostics"]


@pytest.mark.parametrize("old,new,reason", [
    (f.BANNER, "", "pw_banner"), ("7.3.1", "latest", "pw_version"),
    (f.BANNER, f.BANNER * 2, "pw_multiple_runs"), (f.DONE, f.DONE * 2, "pw_multiple_runs"),
    (f.DONE, f.DONE + f.BEGIN, "pw_multiple_runs"),
    ("40.00 Ry", "40.00 eV", "pw_setting_units"), ("320.0 Ry", "0 Ry", "pw_number"),
    ("8.00\n", "8.00 (up: 3.00, down: 2.00)\n", "pw_setting_conflict"),
    ("8.00\n", "8.00 eV\n", "pw_setting"), ("1.0D-08", "1.0D-08 eV", "pw_setting_units"),
    ("8  Gaussian", "8.0  Gaussian", "pw_count"), ("width (Ry)", "width (eV)", "pw_setting"),
    ("number of atoms/cell      =  2", "number of atoms/cell = 4097", "pw_count"),
    (f.SETTINGS, f.SETTINGS + "number of atoms/cell = 4\n", "pw_setting_conflict"),
    ("iteration #  1", "iteration #  2", "pw_scf_sequence"), (f.END, f.END * 2, "pw_scf_sequence"),
    ("beta=0.70", "beta=NaN", "pw_number"), ("ecut=40.00", "ecut=Inf", "pw_number"),
    ("!    total", "total", "pw_scf_sequence"), ("!    total", "!total", "pw_scf_format"),
    ("-10.25 Ry", "-10.25 eV", "pw_scf_format"), (f.YES, f.YES * 2, "pw_scf_sequence"),
    ("2 iterations", "1 iterations", "pw_scf_sequence"), (f.YES, f.YES + f.BEGIN.splitlines(True)[1], "pw_scf_sequence"),
    (f.YES, f.YES + "convergence not achieved\n", "pw_scf_format"),
    (f.YES, f.YES + "! malformed\n", "pw_scf_format"),
    (f.YES, f.YES + "End of self-consistent calculation?\n", "pw_scf_format"),
    (f.YES, f.YES + "highest occupied level (ev): 3.7\n", "pw_scf_sequence"),
    (f.YES, f.YES + "total magnetization = 0 1 2 Bohr mag/cell\n", "pw_scf_sequence"),
    ("Ry/au", "Ry/Ang", "pw_force_header"), ("atom 2 type", "atom 1 type", "pw_force_order"),
    ("atom 2 type 2", "atom 2 type 3", "pw_count"), (f.PART, f.PART * 2, "pw_force_block"),
    (f.PART, f.PART.replace("atom 2 type 2", "atom 2 type 1"), "pw_force_type"),
    (f.NORM, f.NORM * 2, "pw_scf_format"), (f.NORM, f.NORM + f.PART, "pw_scf_format"),
    (f.NORM, f.NORM + "atom 2 type 1 force = 2 0 0\n", "pw_scf_format"),
    (f.NORM, "", "pw_force_block"), ("0.013", "-0.013", "pw_number"),
    (f.FORCE, f.FORCE + f.NORM + f.FORCE, "pw_force_header"),
    (f.STRESS, f.STRESS * 2, "pw_stress_header"), ("(kbar)", "(GPa)", "pw_stress_units"),
    ("1.47 0.00 0.00", "1.47 0.00", "pw_stress_shape"),
    (f.DONE, "\x00", "binary_output"), (f.DONE, "x" * (16 * 1024 + 1), "record_limit"),
])
def test_malformed_records_fail_closed(qe, old, new, reason):
    assert old in STATIC
    error(qe(STATIC.replace(old, new)), reason=reason)


@pytest.mark.parametrize("value", ["NaN", "+inf", "********", "1e-999", "1e999", "-1e-101", "1e16", "1" * 80, "3..2"])
def test_rejects_float_overflow_and_underflow(qe, value):
    for token in ("-10.25", "1.0E-11", "-1.2D-02", "0.00003000"):
        error(qe(STATIC.replace(token, value)), reason="pw_number")


def test_invalid_geometry_units_or_truncated_blocks(qe):
    error(qe(f.relax().replace("Ry/Bohr", "eV/A")), reason="pw_criteria")
    error(qe(f.relax().replace("-10.85 Ry", "-10.85 eV")), reason="pw_final_units")
    error(qe(STATIC.split("atom 2")[0]), reason="truncated_block")
    error(qe(STATIC.split("4.41")[0].rsplit("\n", 1)[0]), reason="truncated_block")


@pytest.mark.parametrize("source", ["pw.out", "pwscf.out", "qe.out", "aiida.out", "scf.out", "relax.out", "vc-relax.out"])
def test_explicit_single_file_no_sibling_search(qe, tmp_path, monkeypatch, source):
    calc = tmp_path / "raw" / "calc"
    calc.mkdir()
    path = calc / source
    path.write_bytes(STATIC.encode())
    seen = []
    original = Path.open

    def observe(p, *args, **kwargs):
        if p.is_relative_to(calc):
            seen.append(p.name)
        return original(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    r = qe(None, calculation_path="calc", source=source)
    assert r["data"]["source_files"][0]["relative_path"] == f"calc/{source}"
    assert seen == [source]
    if source != "pw.out":
        error(qe(None, calculation_path="calc"), "FILE_UNREADABLE")


def test_workspace_schema_and_selection_guards(qe, tmp_path):
    for path in ("../calc", "calc/./sub", "C:/secret", str(tmp_path), "x:stream", ".git/../calc"):
        error(qe(None, calculation_path=path), "PATH_INVALID")
    for value in ("input.in", "pw.out.bak", "calc/pw.out", "UPF", "vasprun.xml", "pw.out:stream"):
        error(qe(None, source=value), "ARGUMENT_INVALID")
    for args in ({"view": "unknown"}, {"limit": True}, {"offset": -1}, {"limit": 257}, {"expected_id": "x"},
                 {"target_pressure_kbar": True}, {"target_pressure_kbar": 1e7}, {"raw": True}):
        error(qe(None, "read_scf", **args), "ARGUMENT_INVALID")
    error(qe(None, "read_forces", cycle_index=0), "ARGUMENT_INVALID")
    error(qe(None, "read_forces", cycle_index=True), "ARGUMENT_INVALID")


@pytest.mark.parametrize("module,key,limit,code", [
    (reader, "_MAX_BYTES", 8, "FILE_TOO_LARGE"), (reader, "_MAX_LINES", 2, "CALCULATION_INVALID"),
    (pwscf, "_MAX_CYCLES", 1, "CALCULATION_INVALID"), (pwscf, "MAX_ITERATIONS", 2, "CALCULATION_INVALID"),
    (pwscf, "_MAX_FORCE_ROWS", 3, "CALCULATION_INVALID"),
])
def test_budget_checked_before_unbounded_growth(qe, monkeypatch, module, key, limit, code):
    monkeypatch.setattr(module, key, limit)
    error(qe(f.relax()), code, None if code == "FILE_TOO_LARGE" else "record_limit")


def test_source_changed_after_parse_and_replaced_handle(qe, monkeypatch):
    parse = plugin.parse

    def parse_then_change(output, target):
        data = parse(output, target)
        with Path(output._file.name).open("ab") as stream:
            stream.write(b"\n")
        return data

    monkeypatch.setattr(plugin, "parse", parse_then_change)
    error(qe(), reason="source_changed")
    monkeypatch.setattr(plugin, "parse", parse)
    identity = reader._identity
    checks = 0

    def replace(stat):
        nonlocal checks
        checks += 1
        dev, ino, size, mtime = identity(stat)
        return dev, ino + (checks == 2), size, mtime

    monkeypatch.setattr(reader, "_identity", replace)
    error(qe(), reason="source_changed")


def test_large_pages_split_on_whole_records_and_preserve_order(qe):
    text = f.HEADER + f.cycle() * 270 + f.DONE
    result = qe(text, "read_scf", limit=256)
    assert result["status"] == "partial"
    assert 0 < result["data"]["returned_rows"] < 256
    indices = []
    while True:
        page = result["data"]
        assert len(json.dumps(result, separators=(",", ":")).encode()) <= 192 * 1024
        indices.extend(r["cycle_index"] for r in page["rows"])
        if page["next_offset"] is None:
            break
        result = qe(None, "read_scf", limit=256, expected_id=page["dataset_id"], offset=page["next_offset"])
    assert indices == list(range(1, 271))
    first = qe(None, "read_scf", view="iterations", limit=1)["data"]
    last = qe(None, "read_scf", view="iterations", expected_id=first["dataset_id"], offset=539)["data"]
    assert last["rows"][0]["cycle_index"] == 270 and last["next_offset"] is None

def test_eigenvalue_warnings_bound_to_iterations(qe):
    warning = " c_bands: 3 eigenvalues not converged\n"
    earlier = STATIC.replace("     iteration #  2", warning * 2 + "     iteration #  2")
    d = qe(earlier)["data"]
    assert d["last_cycle"]["eigenvalue_warning_count"] == 2
    assert d["convergence"]["electronic"] == "converged"
    steps = qe(None, "read_scf", view="iterations")["data"]["rows"]
    assert [s["eigenvalue_warning_count"] for s in steps] == [2, 0]
    d = qe(STATIC.replace(f.END, warning + f.END))["data"]
    assert "final_eigenvalue_warning" in d["diagnostics"]
    assert d["convergence"]["electronic"] == "unknown" and d["final_scf_energy_Ry"] is None
    assert qe(None, "read_forces")["data"]["rows"] == []

def test_pressure_target_and_enthalpy_must_agree(qe):
    d = qe(f.relax(), target_pressure_kbar=3)["data"]
    assert d["optimization"]["final_scf_volume_bohr3"] == 7355.2539
    assert d["optimization"]["optimization_value_consistent"] is True
    d = qe(None, target_pressure_kbar=2.94)["data"]
    assert all(c["pressure_within_limit"] for c in d["optimization"]["geometry_checks"])
    assert d["optimization"]["optimization_value_consistent"] is False
    assert "optimization_energy_conflict" in d["diagnostics"] and d["final_scf_energy_Ry"] is None
    no_volume = f.relax().replace("     unit-cell volume = 7355.2539 (a.u.)^3\n", "")
    d = qe(no_volume, target_pressure_kbar=3)["data"]
    assert "final_volume_missing" in d["diagnostics"] and d["final_scf_energy_Ry"] is None
    error(qe(f.relax().replace("(a.u.)^3", "Ang^3")), reason="pw_final_volume")
    text = no_volume.replace("-10.85 Ry", "-11.0000000001 Ry")
    d = qe(text, target_pressure_kbar=0)["data"]
    assert d["optimization"]["optimization_value_consistent"] is True
    assert d["convergence"]["ionic"] == "not_converged"
