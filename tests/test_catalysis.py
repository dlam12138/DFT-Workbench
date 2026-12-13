from __future__ import annotations

from pathlib import Path

import pytest
from static_fixtures import adsorption_fixture, static_case

from dft_workbench import Workbench
from dft_workbench.core.config import Config

ADS = "catalysis.adsorption_energy"
RXN = "catalysis.reaction_energy"
TS = "catalysis.barrier"
AUDIT = "vasp.audit_static_terms"
ADS_ARGS = dict(adsorbed_path="ads", clean_path="clean", reference_path="gas", reference_kind="half_diatomic")
PAIR = dict(calculation_paths=["ads", "clean", "gas"], roles=["periodic", "periodic", "isolated"])


@pytest.fixture
def system(config: Config, tmp_path: Path) -> tuple[Workbench, Path]:
    root = tmp_path / "terms"
    root.mkdir()
    config.set_enabled_plugins(["vasp", "catalysis"])
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="test", workspace_id="test", path=root)
    adsorption_fixture(root)
    return workbench, root


def call(bench, name=ADS, *, status="partial", **params):
    result = bench.call(name, workspace_id="test", **params)
    audit = (result.data or {}).get("audit", result.data or {})
    assert result.status == status, (result.errors, audit.get("conflicts"), audit.get("unknowns"))
    assert not result.errors
    return result.data


def test_half_diatomic_and_integer_reaction(system):
    bench, _ = system
    audit = call(bench, AUDIT, **PAIR)
    assert audit["protocol_status"] == "conditional"
    assert not audit["conflicts"] and not audit["unknowns"]
    data = call(bench, **ADS_ARGS)
    assert data["adsorption_energy_eV_per_adsorbate"] == -1
    assert data["reaction_energy_eV"] == -1
    assert data["balance"]["element_residuals"] == {"H": "0", "Si": "0"}
    assert data["balance"]["electron_residual"] == 0
    assert [row["coefficient"] for row in data["audit"]["terms"]] == ["1", "-1", "-1/2"]
    assert data["evidence_grade"] == "CONDITIONALLY_USABLE"
    assert call(bench, RXN, **PAIR, coefficients=[2, -2, -1])["reaction_energy_eV"] == -2
    assert call(bench, RXN, **PAIR, coefficients=[-2, 2, 1])["reaction_energy_eV"] == 2

def codes(data):
    return {r["code"] for key in ("unknowns", "conflicts") for r in data["audit"][key]}


@pytest.mark.parametrize(("quantity", "expected"), [
    ("energy_sigma_to_zero_eV", -1.0),
    ("energy_without_entropy_eV", -1.001),
    ("free_energy_TOTEN_eV", -0.999),
])
def test_same_energy_definition_for_all_terms(system, quantity, expected):
    bench, _ = system
    data = call(bench, **ADS_ARGS, energy_quantity=quantity)
    assert data["adsorption_energy_eV_per_adsorbate"] == pytest.approx(expected)
    assert data["audit"]["energy_quantity"] == quantity


def test_two_atoms_one_diatomic_and_an_atomic_reference(system):
    bench, root = system
    static_case(root, "double", ["Si", "Si", "H", "H"], -18.5)
    params = {**ADS_ARGS, "adsorbed_path": "double"}
    data = call(bench, **params, adsorbate_count=2)
    assert data["adsorption_energy_eV_per_adsorbate"] == -1.25
    assert data["reaction_energy_eV"] == -2.5
    assert call(bench, **{**params, "reference_kind": "molecule"})["adsorption_energy_eV_per_adsorbate"] == -2.5
    static_case(root, "magnesium", ["Mg"], -3, cell=16, mesh="1 1 1")
    static_case(root, "with_mg", ["Si", "Si", "Mg"], -12.75)
    result = call(bench, adsorbed_path="with_mg", clean_path="clean", reference_path="magnesium", reference_kind="atom")
    assert result["adsorption_energy_eV_per_adsorbate"] == 0.25


@pytest.mark.parametrize(("kind", "error"), [
    ("molecule", "elements_unbalanced"), ("atom", "reference_kind_mismatch"),
])
def test_reference_role_cannot_be_inferred_from_available_energy(system, kind, error):
    bench, _ = system
    data = call(bench, **{**ADS_ARGS, "reference_kind": kind}, status="unknown")
    assert error in data["chemistry_conflicts"]
    assert data["reaction_energy_eV"] is data["adsorption_energy_eV_per_adsorbate"] is None
    assert data["evidence_grade"] == "INVALID_FOR_STATED_PURPOSE"


def test_heteronuclear_half_reference_and_residuals(system):
    bench, root = system
    static_case(root, "hetero", ["H", "O"], -9, mesh="1 1 1")
    data = call(bench, **{**ADS_ARGS, "reference_path": "hetero"}, status="unknown")
    assert {"reference_kind_mismatch", "electrons_unbalanced", "elements_unbalanced"} <= set(data["chemistry_conflicts"])
    assert data["balance"]["element_residuals"] == {"H": "1/2", "O": "-1/2", "Si": "0"}
    assert data["reaction_energy_eV"] is None


def test_surface_cells_must_balance_independently(system):
    bench, root = system
    static_case(root, "double_clean", ["Si"] * 4, -20)
    data = call(bench, RXN, calculation_paths=["clean", "double_clean"],
                roles=["periodic", "periodic"], coefficients=[-2, 1], status="unknown")
    assert data["chemistry_conflicts"] == ["periodic_cells_unbalanced"]
    assert data["balance"]["element_residuals"] == {"Si": "0"}
    assert data["reaction_energy_eV"] is None


@pytest.mark.parametrize(("options", "expected"), [
    ({"variant": "_pv"}, "potential.shared_element"),
    ({"mesh": "1 1 1"}, "kpoints.periodic"),
    ({"cell": 9}, "geometry.periodic_cell"),
    ({"version": "6.4.3"}, "version.mismatch"),
    ({"version": "5.4.4"}, "version.branch"),
    ({"request": {"ENCUT": 500}}, "parameter.ENCUT"),
    ({"report": {"ENMAX": 500}}, "method.effective_encut"),
    ({"request": {"EDIFF": 1e-4}}, "parameter.EDIFF"),
    ({"request": {"SIGMA": 0.05}}, "parameter.SIGMA"),
    ({"request": {"GGA": "PS"}}, "parameter.GGA"),
    ({"request": {"IVDW": 12}}, "unsupported_parameter.IVDW"),
    ({"report": {"LDIPOL": True}}, "unsupported_parameter.LDIPOL"),
    ({"request": {"ISPIN": 2}}, "source_disagreement.ISPIN"),
    ({"request": {"ISPIN": 2}, "report": {"ISPIN": 2}}, "method.unsupported.ISPIN"),
    ({"report": {"LDAU": True}}, "method.unsupported.LDAU"),
    ({"report": {"LHFCALC": True}}, "method.unsupported.LHFCALC"),
    ({"report": {"LNONCOLLINEAR": True}}, "method.unsupported.LNONCOLLINEAR"),
    ({"report": {"LSORBIT": True}}, "method.unsupported.LSORBIT"),
    ({"report": {"ICHARG": 11}}, "scf_semantics.non_scf"),
    ({"report": {"NELECT": 7.5}}, "charge.non_neutral"),
    ({"request": {"NSW": 8, "IBRION": 2}}, "ionic_protocol.not_static"),
])
def test_bad_periodic_reference_cannot_license_an_energy(system, options, expected):
    bench, root = system
    static_case(root, "other", ["Si", "Si"], -10, **options)
    data = call(bench, **{**ADS_ARGS, "clean_path": "other"}, status="unknown")
    assert expected in codes(data)
    assert data["reaction_energy_eV"] is data["adsorption_energy_eV_per_adsorbate"] is None


@pytest.mark.parametrize(("name", "old", "new", "reason"), [
    ("KPOINTS", "1 1 1", "2 2 1", "kpoints.isolated_gamma_only"),
    ("KPOINTS", "0 0 0", "0.1 0 0", "kpoints.regular_gamma"),
    ("INCAR", "ENCUT = 460", "ENCUT = 470", "request.xml_disagreement.ENCUT"),
    ("OUTCAR", "ZVAL = 1", "ZVAL = 2", "charge.non_neutral"),
    ("OUTCAR", "ZVAL = 1", "ZVAL = 1 2", "potential.mapping"),
    ("OUTCAR", "ZVAL = 1", "ZVAL = NaN", "potential.mapping"),
    ("OUTCAR", "ZVAL = 1", "ZVAL = 1\n ZVAL = 1", "potential.mapping"),
    ("OUTCAR", "ions per type = 2", "ions per type = 1", "potential.atom_counts"),
    ("OUTCAR", "number of electron 2.", "number of electron 3.", "charge.outcar_disagreement"),
    ("OUTCAR", " TITEL =", " OMIT =", "potential.mapping"),
    ("OUTCAR", "ENMAX = 245", "ENMAX = 241", "potential.shared_element"),
    ("OUTCAR", "01Jan2001", "02Jan2001", "potential.xml_disagreement"),
    ("OUTCAR", " EDIFF is reached", " no convergence", "state.static_convergence"),
    ("OUTCAR", "General timing", "No timing", "state.completed"),
    ("OUTCAR", "General timing", "BRMIX private-text\n General timing", "state.outcar_diagnostics"),
    ("OUTCAR", "vasp.6.5.0", "vasp.6.5.0\n vasp.6.5.0", "version.single_run"),
    ("OUTCAR", "-6.00000000", "-6.50000000", "energy.contradictory"),
    ("OSZICAR", "-6.00000000", "-6.50000000", "energy.contradictory"),
    ("vasprun.xml", "-6.00000000", "-6.50000000", "energy.contradictory"),
    ("vasprun.xml", "</modeling>", "", "energy.outcar_xml_alignment"),
    ("vasprun.xml", 'name="divisions">1 1 1', 'name="divisions">2 2 2', "kpoints.xml_disagreement"),
    ("vasprun.xml", "6.5.0", "6.4.3", "version.source_conflict"),
    ("POSCAR", "0.200000", "0.400000", "geometry.static_disagreement"),
    ("CONTCAR", "0.200000", "0.500000", "geometry.static_disagreement"),
])
def test_disagreeing_or_incomplete_sources(system, name, old, new, reason):
    bench, root = system
    path = root / "gas" / name
    original = path.read_text(encoding="utf-8")
    assert old in original
    path.write_text(original.replace(old, new), encoding="utf-8")
    data = call(bench, status="unknown", **ADS_ARGS)
    assert reason in codes(data)
    assert "private-text" not in repr(data)
    assert data["reaction_energy_eV"] is None


@pytest.mark.parametrize("file", ["INCAR", "OUTCAR", "vasprun.xml", "KPOINTS", "POSCAR"])
def test_missing_required_file_never_replaced_by_other_sources(system, file):
    bench, root = system
    (root / "gas" / file).unlink()
    data = call(bench, status="unknown", **ADS_ARGS)
    assert "input.required_files" in codes(data)
    assert data["adsorption_energy_eV_per_adsorbate"] is None


def test_optional_files_can_be_absent(system):
    bench, root = system
    for file in ("OSZICAR", "CONTCAR"):
        (root / "gas" / file).unlink()
    assert call(bench, **ADS_ARGS)["reaction_energy_eV"] == -1

@pytest.mark.parametrize(("command", "kwargs"), [
    (AUDIT, {**PAIR, "roles": ["periodic", "isolated"]}),
    (RXN, {**PAIR, "coefficients": [1, 0, -1]}),
    (RXN, {**PAIR, "coefficients": [1, -1]}),
    (RXN, {**PAIR, "coefficients": [True, -1, -1]}),
    (RXN, {**PAIR, "coefficients": [1, -1, -0.5]}),
    (RXN, {**PAIR, "coefficients": [1, -1, -1], "roles": ["isolated"] * 3}),
    (RXN, {**PAIR, "coefficients": [1, 1, -1]}),
    (RXN, {**PAIR, "coefficients": [1, -1, -1], "roles": ["periodic", "periodic", "dynamic"]}),
    (ADS, {**ADS_ARGS, "adsorbate_count": 0}),
    (ADS, {**ADS_ARGS, "clean_path": "ads"}),
    (ADS, {**ADS_ARGS, "reference_kind": "assumed"}),
    (ADS, {**ADS_ARGS, "energy_quantity": "vasprun_final_energy_eV"}),
    (ADS, {**ADS_ARGS, "ignore_unknowns": True}),
])
def test_invalid_requests_fail_before_arithmetic(system, command, kwargs):
    bench, _ = system
    result = bench.call(command, workspace_id="test", **kwargs)
    assert result.errors[0].code == "ARGUMENT_INVALID"
    assert result.data is None


def test_new_audit_does_not_license_old_comparison_purposes(system):
    bench, _ = system
    result = bench.call("vasp.compare_calculations", workspace_id="test", calculation_paths=["ads", "clean"],
                        purpose="static_terms")
    assert result.errors[0].code == "ARGUMENT_INVALID"
    ranking = bench.call("vasp.compare_calculations", workspace_id="test", calculation_paths=["ads", "clean"],
                         purpose="energy_ranking")
    assert ranking.data["comparability"] == "not_comparable"
    assert "composition" in {item["code"] for item in ranking.data["conflicts"]}


@pytest.mark.parametrize(("candidate", "expected"), [(-12.9, True), (-14.1, False)])
def test_candidate_barrier_requires_a_maximum_but_does_not_claim_a_saddle(system, candidate, expected):
    bench, root = system
    static_case(root, "candidate", ["Si", "Si", "H"], candidate, shift=0.08)
    static_case(root, "final", ["Si", "Si", "H"], -14.5, shift=0.12)
    data = call(bench, TS, initial_path="ads", transition_path="candidate", final_path="final",
                status="partial" if expected else "unknown")
    assert data["transition_state_verified"] is False
    if expected:
        assert data["forward_barrier_eV"] == pytest.approx(1.1)
        assert data["reverse_barrier_eV"] == pytest.approx(1.6)
        assert data["reaction_energy_eV"] == pytest.approx(-0.5)
    else:
        assert data["chemistry_conflicts"] == ["candidate_below_endpoint"]
        assert data["forward_barrier_eV"] is data["reverse_barrier_eV"] is data["reaction_energy_eV"] is None


def test_candidate_barrier_requires_ordered_species_and_distinct_geometries(system):
    bench, root = system
    static_case(root, "candidate", ["H", "Si", "Si"], -13, shift=0.08)
    static_case(root, "final", ["Si", "Si", "H"], -14.5)
    data = call(bench, TS, status="unknown", initial_path="ads", transition_path="candidate", final_path="final")
    assert "ordered_species_mismatch" in data["chemistry_conflicts"]
    assert "geometry.repeated_state" in codes(data)
    assert data["forward_barrier_eV"] is None


def test_unreadable_and_outside_references_do_not_return_a_subset(system):
    bench, _ = system
    for path in ("missing", "../escaped", "C:/missing"):
        reply = bench.call(ADS, workspace_id="test", **{**ADS_ARGS, "reference_path": path})
        assert reply.errors and reply.data is None
        assert "escaped" not in repr(reply.to_jsonable())


def test_static_group_never_probes_prohibited_files_and_binds_all_hashes(system, monkeypatch):
    import hashlib

    bench, root = system
    excluded = {"POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT"}
    for name in excluded:
        (root / "clean" / name).write_bytes(b"private-content")
    watched = []
    original_open, original_stat = Path.open, Path.stat

    def record(fn):
        def observe(path, *args, **kwargs):
            if path.name in excluded:
                watched.append(path.name)
            return fn(path, *args, **kwargs)
        return observe

    monkeypatch.setattr(Path, "open", record(original_open))
    monkeypatch.setattr(Path, "stat", record(original_stat))
    audit = call(bench, **ADS_ARGS)["audit"]
    assert not watched
    assert "private-content" not in repr(audit) and str(root) not in repr(audit)
    for term in audit["terms"]:
        assert len(term["source_files"]) == 7
        for item in term["source_files"]:
            assert item["sha256"] == hashlib.sha256((root / item["relative_path"]).read_bytes()).hexdigest()


def test_source_mutation_and_cumulative_budget_block_terms(system, monkeypatch):
    from dft_workbench.plugins.vasp import static_terms
    from dft_workbench.plugins.vasp.services import VaspService

    bench, root = system
    with monkeypatch.context() as patch:
        patch.setattr(static_terms, "_MAX_GROUP_BYTES", 50)
        result = bench.call(ADS, workspace_id="test", **ADS_ARGS)
        assert result.errors[0].code == "FILE_TOO_LARGE"
    original = VaspService.inspect_files

    def mutate(self, *args, **kwargs):
        with (root / "ads" / "INCAR").open("a", encoding="utf-8") as stream:
            stream.write("\n")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(VaspService, "inspect_files", mutate)
    result = bench.call(ADS, workspace_id="test", **ADS_ARGS)
    assert result.errors[0].code == "CALCULATION_INVALID"


def test_upstream_unknowns_cannot_be_discarded(system, monkeypatch):
    from dft_workbench.core.context import PluginContext

    bench, _ = system
    original = PluginContext.call

    def inconsistent(self, name, **params):
        record = original(self, name, **params)
        assert name == AUDIT
        record.data["unknowns"].append({"code": "version.branch", "input_indices": [2]})
        return record

    monkeypatch.setattr(PluginContext, "call", inconsistent)
    result = bench.call(ADS, workspace_id="test", **ADS_ARGS)
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.data is None

def test_rigid_translation_and_periodic_wrapping_are_not_new_states(system):
    bench, root = system
    other = static_case(root, "translated", ["Si", "Si", "H"], -15)
    for filename in ("POSCAR", "CONTCAR", "vasprun.xml"):
        path = other / filename
        text = path.read_text(encoding="utf-8")
        for old, new in (("0.000000", "0.750000"), ("0.200000", "0.950000"), ("0.400000", "0.150000")):
            text = text.replace(old + " 0.1 0.2", new + " 0.1 0.2")
        path.write_text(text, encoding="utf-8")
    data = call(bench, RXN, status="unknown", calculation_paths=["ads", "translated"],
                roles=["periodic"] * 2, coefficients=[-1, 1])
    assert "geometry.repeated_state" in codes(data)
    assert data["reaction_energy_eV"] is None


def test_same_spin_branch_and_cancelling_charges_cannot_hide_charged_states(system):
    bench, root = system
    static_case(root, "a", ["Si", "Si"], -11, report={"NELECT": 9.0})
    static_case(root, "b", ["Si", "Si"], -11.2, report={"NELECT": 9.0}, shift=0.03)
    data = call(bench, RXN, status="unknown", calculation_paths=["a", "b"],
                roles=["periodic"] * 2, coefficients=[-1, 1])
    assert data["balance"]["electron_residual"] == 0
    assert "charge.non_neutral" in codes(data)
    assert data["reaction_energy_eV"] is None


@pytest.mark.parametrize(("species", "coords"), [
    (["Si", "Si", "H"], [(0.2, 0.1, 0.2), (0, 0.1, 0.2), (0.4, 0.1, 0.2)]),
    (["Si", "Si", "H"], [(0.15, 0.05, 1.01), (0.95, 0.05, 0.01), (0.35, 0.05, 0.01)]),
    (["H", "Si", "Si"], [(0.4, 0.1, 0.2), (0.2, 0.1, 0.2), (0, 0.1, 0.2)]),
])
def test_reordered_translated_sites_cannot_create_a_reaction(system, species, coords):
    bench, root = system
    static_case(root, "permuted", species, -12, coordinates=coords)
    for pair in (["ads", "permuted"], ["permuted", "ads"]):
        data = call(bench, RXN, calculation_paths=pair, roles=["periodic"] * 2,
                    coefficients=[-1, 1], status="unknown")
        assert data["audit"]["conflicts"] == [{"code": "geometry.repeated_state", "input_indices": [1, 2]}]
        assert data["reaction_energy_eV"] is None


def test_reordered_silicon_pair_does_not_create_a_barrier(system):
    bench, root = system
    static_case(root, "swapped", ["Si", "Si", "H"], -12,
                coordinates=[(0.2, 0.1, 0.2), (0, 0.1, 0.2), (0.4, 0.1, 0.2)])
    static_case(root, "end", ["Si", "Si", "H"], -14.5, shift=0.06)
    data = call(bench, TS, initial_path="ads", transition_path="swapped", final_path="end", status="unknown")
    assert "geometry.repeated_state" in codes(data)
    assert data["forward_barrier_eV"] is data["reverse_barrier_eV"] is data["reaction_energy_eV"] is None


@pytest.mark.parametrize("action", ["earlier", "same_size", "add_optional", "remove_optional", "future"])
def test_static_inputs_are_rechecked_as_a_group(system, monkeypatch, action):
    import os

    from dft_workbench.plugins.vasp.services import VaspService

    bench, root = system
    optional = root / "ads" / "OSZICAR"
    if action == "add_optional":
        optional.unlink()
    original = VaspService.inspect_files

    def mutate(self, workspace_id, base, files, *, static_terms):
        record = original(self, workspace_id, base, files, static_terms=static_terms)
        if base.name == "clean":
            if action == "earlier":
                (root / "ads" / "INCAR").write_bytes(b"")
            elif action == "same_size":
                path = root / "ads" / "INCAR"
                info = path.stat()
                path.write_bytes(path.read_bytes().replace(b"460", b"465"))
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            elif action == "add_optional":
                optional.write_bytes(b"")
            elif action == "remove_optional":
                optional.unlink()
            else:
                with (root / "gas" / "POSCAR").open("a", encoding="utf-8") as stream:
                    stream.write("\n")
        return record

    monkeypatch.setattr(VaspService, "inspect_files", mutate)
    result = bench.call(ADS, workspace_id="test", **ADS_ARGS)
    assert result.errors and result.errors[0].code == "CALCULATION_INVALID"
    assert result.data is None


def test_static_pair_limit_never_licenses_differences(system, monkeypatch):
    from dft_workbench.plugins.vasp import static_terms
    from dft_workbench.plugins.vasp.static_geometry import MatchBudget

    bench, root = system
    static_case(root, "other", ["Si", "Si", "H"], -13.5, shift=0.08)
    monkeypatch.setattr(static_terms, "MatchBudget", lambda: MatchBudget(1))
    data = call(bench, RXN, calculation_paths=["ads", "other"], roles=["periodic"] * 2,
                coefficients=[-1, 1], status="unknown")
    assert data["audit"]["unknowns"] == [{"code": "geometry.match_limit", "input_indices": [1, 2]}]
    assert data["evidence_grade"] == "NOT_YET_TRUSTED"
    assert data["reaction_energy_eV"] is None


def test_same_coordinates_with_unlike_species_exchanged_are_distinct(system):
    bench, root = system
    static_case(root, "other", ["Si", "Si", "H"], -12,
                coordinates=[(0, 0.1, 0.2), (0.4, 0.1, 0.2), (0.2, 0.1, 0.2)])
    data = call(bench, RXN, calculation_paths=["ads", "other"], roles=["periodic"] * 2, coefficients=[-1, 1])
    assert data["reaction_energy_eV"] == 2.0


def test_static_geometry_matches_are_bijective_and_periodic():
    from dft_workbench.plugins.vasp.static_geometry import MatchBudget, same_static_geometry

    def structure(xs):
        return {"species": ["O", "H", "H"], "fractional_coordinates": [[x, 0.0, 0.0] for x in xs]}

    # Greedily taking the first close H leaves the second H without a partner.
    a = structure([0.5, 0.0, 0.00013])
    b = structure([0.5, 0.00005, 0.99993])
    assert same_static_geometry(a, b, MatchBudget()) is True
    c = structure([0.5, 0.00005, 0.4])
    assert same_static_geometry(a, c, MatchBudget()) is False
    assert same_static_geometry(c, a, MatchBudget()) is False


def test_static_permutations_match_brute_force():
    import itertools
    import math
    import random

    from dft_workbench.plugins.vasp.static_geometry import MatchBudget, same_static_geometry

    rng = random.Random(8027)
    for n in range(2, 7):
        elements = ["Si"] * n
        for sample in range(12):
            a = [[rng.uniform(-1, 2) for _ in range(3)] for _ in range(n)]
            shift = [rng.random() for _ in range(3)]
            b = [[(x + s) % 1 for x, s in zip(row, shift, strict=True)] for row in a]
            rng.shuffle(b)
            if sample % 2:
                b[-1][2] += 0.07
            expected = any(
                all(
                    abs(math.remainder((p[k] - a[0][k]) - (q[k] - perm[0][k]), 1)) <= 1e-4
                    for p, q in zip(a, perm, strict=True) for k in range(3)
                )
                for perm in itertools.permutations(b)
            )
            assert same_static_geometry(
                {"species": elements, "fractional_coordinates": a},
                {"species": elements, "fractional_coordinates": b},
                MatchBudget(),
            ) is expected


def test_reject_multiply_linked_static_input_before_open(system, monkeypatch):
    import os

    bench, root = system
    other = root / "gas" / "unrelated"
    linked = root / "gas" / "INCAR"
    os.link(linked, other)
    original = Path.open

    def trace(path, *args, **kwargs):
        if path == linked or path == other:
            pytest.fail("Ambiguous static input was opened")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", trace)
    result = bench.call(ADS, workspace_id="test", **ADS_ARGS)
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.data is None
