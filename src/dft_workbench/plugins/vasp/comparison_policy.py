"""Purpose-aware, conservative comparison policy for VASP calculation evidence."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .comparison_evidence import (
    ENERGY_QUANTITIES,
    ENERGY_SOURCE_TOLERANCE_EV,
    FIELD_UNITS,
    FRACTIONAL_TOLERANCE,
    LATTICE_TOLERANCE_ANGSTROM,
    PARAMETER_GROUPS,
    PARAMETER_TOLERANCE,
    POLICY_FIELDS,
    POLICY_VERSION,
    PURPOSES,
    SCAN_PROTOCOLS,
    SCAN_PURPOSES,
    SUPPORTED_ISMEAR,
    SUPPORTED_LDAUTYPE,
    SUPPORTED_VASP_VERSIONS,
    UNSUPPORTED_ACTIVE_FIELDS,
    XC_PROJECTION_VERSIONS,
    XC_SCALING_FIELDS,
    _canonical_lreal_mode,
    _coordinates,
    _finite_number,
    _fractional_equal,
    _kpoint_value,
    _matrix,
    _metadata_value,
    _metagga_proven_inactive,
    _ordered_potential_type_count,
    _parameter,
    _source_conflict,
    _structure,
    _uniform_scale,
    _verified_default_pbe_xc_projection,
    _verified_inactive_parameter,
    _version_state,
    parameter_source_agrees,
    parameter_values_equal,
    regular_gamma_mesh,
    values_equal,
)

__all__ = [
    "ENERGY_QUANTITIES",
    "ENERGY_SOURCE_TOLERANCE_EV",
    "FIELD_UNITS",
    "FRACTIONAL_TOLERANCE",
    "LATTICE_TOLERANCE_ANGSTROM",
    "PARAMETER_GROUPS",
    "PARAMETER_TOLERANCE",
    "POLICY_FIELDS",
    "POLICY_VERSION",
    "PURPOSES",
    "SCAN_PROTOCOLS",
    "SCAN_PURPOSES",
    "SUPPORTED_ISMEAR",
    "SUPPORTED_LDAUTYPE",
    "SUPPORTED_VASP_VERSIONS",
    "UNSUPPORTED_ACTIVE_FIELDS",
    "XC_PROJECTION_VERSIONS",
    "XC_SCALING_FIELDS",
    "_canonical_lreal_mode",
    "_coordinates",
    "_finite_number",
    "_fractional_equal",
    "_matrix",
    "_ordered_potential_type_count",
    "_verified_default_pbe_xc_projection",
    "_version_state",
    "evaluate_comparison",
    "evaluate_term_settings",
    "parameter_source_agrees",
    "parameter_values_equal",
    "regular_gamma_mesh",
    "values_equal",
]


@dataclass
class _ComparisonAccumulator:
    """Mutable audit ledger shared across comparison policy stages."""

    records: list[dict[str, Any]]
    purpose: str
    energy_quantity: str
    scan_protocol: str | None
    static_terms: bool
    static_protocol: str
    all_indices: tuple[int, ...]
    pairs: list[tuple[int, int]]
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    unknowns: list[dict[str, Any]] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    allowed_variations: set[str] = field(default_factory=set)
    differences: list[str] = field(default_factory=list)
    seen_conflicts: set[tuple[str, tuple[int, ...]]] = field(default_factory=set)
    seen_unknowns: set[tuple[str, tuple[int, ...]]] = field(default_factory=set)

    def add_conflict(self, code: str, indices: tuple[int, ...], message: str) -> None:
        token = (code, indices)
        if token not in self.seen_conflicts:
            self.seen_conflicts.add(token)
            self.conflicts.append({"code": code, "input_indices": list(indices), "severity": "blocking"})
            self.checks.append({"code": code, "status": "conflict", "input_indices": list(indices)})
        if message not in self.differences:
            self.differences.append(message)

    def add_unknown(self, code: str, indices: tuple[int, ...], reason: str) -> None:
        token = (code, indices)
        if token not in self.seen_unknowns:
            self.seen_unknowns.add(token)
            self.unknowns.append({"code": code, "input_indices": list(indices), "reason": reason})
            self.checks.append({"code": code, "status": "unknown", "input_indices": list(indices)})

    def add_check(self, code: str, status: str, indices: tuple[int, ...], **detail: Any) -> None:
        item = {"code": code, "status": status, "input_indices": list(indices)}
        if detail:
            item["detail"] = detail
        self.checks.append(item)

    def pairwise_field(
        self,
        code: str,
        getter: Callable[[Mapping[str, Any], int], tuple[Any, bool]],
        *,
        message: str,
        allowed: bool = False,
        required: bool = True,
        tolerance: float = PARAMETER_TOLERANCE,
        record_indices: Sequence[int] | None = None,
    ) -> list[tuple[int, Any]]:
        selected_indices = list(range(len(self.records))) if record_indices is None else list(record_indices)
        values: list[tuple[int, Any]] = []
        missing: list[int] = []
        for index in selected_indices:
            record = self.records[index]
            value, available = getter(record, index)
            if available and value is not None:
                values.append((index, value))
            else:
                missing.append(index)
        if missing and required:
            self.add_unknown(code, tuple(self.all_indices[index] for index in missing), "required_value_missing_or_invalid")
        value_by_index = dict(values)
        mismatches: list[tuple[int, int]] = []
        for left_index, right_index in itertools.combinations(selected_indices, 2):
            if left_index not in value_by_index or right_index not in value_by_index:
                continue
            left = value_by_index[left_index]
            right = value_by_index[right_index]
            equal = (
                parameter_values_equal(code.removeprefix("parameter."), left, right, tolerance)
                if code.startswith("parameter.")
                else values_equal(left, right, tolerance)
            )
            if not equal:
                mismatches.append((left_index, right_index))
        if mismatches and allowed:
            self.allowed_variations.add(code.removeprefix("parameter."))
            self.add_check(code, "allowed_variation", tuple(self.all_indices[index] for index in selected_indices))
        else:
            for left, right in mismatches:
                self.add_conflict(code, (self.all_indices[left], self.all_indices[right]), message)
        if values and not mismatches:
            self.add_check(code, "consistent", tuple(self.all_indices[index] for index in selected_indices))
        return values


def _check_versions(acc: _ComparisonAccumulator) -> list[tuple[str, str | None]]:
    if len(acc.records) < 2:
        acc.add_unknown("readable_input_count", acc.all_indices, "fewer_than_two_readable_inputs")
    version_states = [_version_state(record) for record in acc.records]
    for index, (state, version) in enumerate(version_states):
        if state == "supported":
            acc.add_check("version.branch", "supported", (acc.all_indices[index],), version=version, source="OUTCAR")
        else:
            acc.add_unknown("version.branch", (acc.all_indices[index],), f"version_{state}")
        if state == "conflicting":
            acc.add_conflict(
                "version.source_conflict",
                (acc.all_indices[index],),
                "VASP version observations disagree within one calculation directory.",
            )
    for left, right in acc.pairs:
        left_version = version_states[left][1]
        right_version = version_states[right][1]
        if left_version is not None and right_version is not None and left_version != right_version:
            acc.add_conflict(
                "version.mismatch",
                (acc.all_indices[left], acc.all_indices[right]),
                "Reported OUTCAR VASP versions differ.",
            )
    return version_states


def _check_structure_and_base_parameters(acc: _ComparisonAccumulator) -> None:
    v2 = acc.static_terms and acc.static_protocol == "catalysis-static-pbe-v2"
    acc.pairwise_field(
        "composition",
        lambda record, _index: ((_structure(record) or {}).get("formula"), bool((_structure(record) or {}).get("formula"))),
        message="Chemical composition differs.",
        allowed=acc.static_terms,
    )
    acc.pairwise_field(
        "atom_count",
        lambda record, _index: ((_structure(record) or {}).get("atom_count"), type((_structure(record) or {}).get("atom_count")) is int),
        message="Atom count differs.",
        allowed=acc.static_terms,
    )
    acc.pairwise_field(
        "species_order",
        lambda record, _index: ((_structure(record) or {}).get("species"), bool((_structure(record) or {}).get("species"))),
        message="Ordered species mapping differs.",
        allowed=acc.static_terms,
    )

    for fields in PARAMETER_GROUPS.values():
        for key in fields:
            if key in {"AEXX", "HFSCREEN", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "SAXIS", "ISPIN", "SIGMA"}:
                continue
            if key == "METAGGA":
                continue
            if acc.purpose == "energy_ranking" and key in {"NSW", "IBRION", "ISIF"}:
                continue
            if acc.purpose in SCAN_PURPOSES and key in {"NSW", "IBRION", "ISIF"}:
                continue
            acc.pairwise_field(
                f"parameter.{key}",
                lambda record, _index, parameter_key=key: _parameter(record, parameter_key),
                message=f"{key} differs.",
                allowed=(
                    (acc.purpose == "encut_convergence" and key == "ENCUT")
                    or (acc.static_terms and key == "NELECT")
                    or (v2 and key in {"NUPDOWN", "ISMEAR", "ALGO"})
                ),
                required=True,
            )
            for index, record in enumerate(acc.records):
                if _source_conflict(record, key):
                    acc.add_conflict(
                        f"source_disagreement.{key}",
                        (acc.all_indices[index],),
                        f"INCAR/XML source disagreement for {key}.",
                    )


def _check_metagga(acc: _ComparisonAccumulator, version_states: list[tuple[str, str | None]]) -> None:
    metagga_active_indices: list[int] = []
    metagga_inactive_indices: list[int] = []
    for index, record in enumerate(acc.records):
        metagga, available = _parameter(record, "METAGGA")
        version_state, version = version_states[index]
        if available and isinstance(metagga, str) and metagga.strip():
            metagga_active_indices.append(index)
        elif _metagga_proven_inactive(record, version_state, version):
            metagga_inactive_indices.append(index)
            acc.add_check(
                "applicability.METAGGA",
                "not_applicable",
                (acc.all_indices[index],),
                parent="GGA",
                version=version,
            )
        else:
            reason = f"version_{version_state}" if version_state != "supported" else "complete_request_or_xc_selection_unverified"
            acc.add_unknown("applicability.METAGGA", (acc.all_indices[index],), reason)

    for active_index in metagga_active_indices:
        for inactive_index in metagga_inactive_indices:
            acc.add_conflict(
                "parameter.METAGGA",
                (acc.all_indices[active_index], acc.all_indices[inactive_index]),
                "METAGGA is active for only one calculation in the comparison.",
            )
    acc.pairwise_field(
        "parameter.METAGGA",
        lambda record, _index: _parameter(record, "METAGGA"),
        message="METAGGA differs.",
        required=False,
        record_indices=metagga_active_indices,
    )


def _check_hybrid_and_ldau(acc: _ComparisonAccumulator, version_states: list[tuple[str, str | None]]) -> None:
    # Source disagreement is independent of conditional applicability and array validity.
    for key in ("LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ"):
        for index, record in enumerate(acc.records):
            if _source_conflict(record, key):
                acc.add_conflict(
                    f"source_disagreement.{key}",
                    (acc.all_indices[index],),
                    f"INCAR/XML source disagreement for {key}.",
                )

    for parent, children in (("LHFCALC", ("AEXX", "HFSCREEN")), ("LDAU", ("LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ"))):
        active_supported: list[int] = []
        for index, record in enumerate(acc.records):
            parent_value, parent_available = _parameter(record, parent)
            version_state, version = version_states[index]
            if not parent_available or type(parent_value) is not bool:
                for child in children:
                    acc.add_unknown(f"applicability.{child}", (acc.all_indices[index],), f"{parent}_switch_unknown")
                continue
            if version_state != "supported":
                for child in children:
                    acc.add_unknown(f"applicability.{child}", (acc.all_indices[index],), f"version_{version_state}")
                continue
            if parent_value is False:
                for child in children:
                    acc.add_check(f"applicability.{child}", "not_applicable", (acc.all_indices[index],), parent=parent, version=version)
                continue
            active_supported.append(index)

        if parent == "LHFCALC":
            for child in children:
                acc.pairwise_field(
                    f"parameter.{child}",
                    lambda record, _index, parameter_key=child: _parameter(record, parameter_key),
                    message=f"{child} differs.",
                    required=True,
                    record_indices=active_supported,
                )
            continue

        acc.pairwise_field(
            "parameter.LDAUTYPE",
            lambda record, _index: _parameter(record, "LDAUTYPE"),
            message="LDAUTYPE differs.",
            required=True,
            record_indices=active_supported,
        )
        supported_by_method: dict[int, list[int]] = {method: [] for method in SUPPORTED_LDAUTYPE}
        for index in active_supported:
            method, method_available = _parameter(acc.records[index], "LDAUTYPE")
            if not method_available or type(method) is not int or method not in SUPPORTED_LDAUTYPE:
                acc.add_unknown("unsupported_parameter.LDAUTYPE", (acc.all_indices[index],), "policy_not_evaluated")
                for child in ("LDAUL", "LDAUU", "LDAUJ"):
                    acc.add_unknown(f"applicability.{child}", (acc.all_indices[index],), "LDAUTYPE_policy_not_evaluated")
                continue
            supported_by_method[method].append(index)

        for method_indices in supported_by_method.values():
            valid_indices_by_child: dict[str, list[int]] = {
                child: [] for child in ("LDAUL", "LDAUU", "LDAUJ")
            }
            for index in method_indices:
                expected_count = _ordered_potential_type_count(acc.records[index])
                if expected_count is None:
                    acc.add_unknown("u_array_species_mapping", (acc.all_indices[index],), "ordered_potential_type_mapping_unavailable")
                    continue
                for child in valid_indices_by_child:
                    value, available = _parameter(acc.records[index], child)
                    is_array = isinstance(value, Sequence) and not isinstance(value, (str, bytes))
                    if not available or not is_array or len(value) != expected_count:
                        acc.add_unknown(f"parameter.{child}", (acc.all_indices[index],), "ordered_array_length_or_value_unverified")
                    elif child == "LDAUL" and not all(type(item) is int for item in value):
                        acc.add_unknown(f"parameter.{child}", (acc.all_indices[index],), "ordered_array_value_unverified")
                    elif child != "LDAUL" and not all(_finite_number(item) for item in value):
                        acc.add_unknown(f"parameter.{child}", (acc.all_indices[index],), "ordered_array_value_unverified")
                    else:
                        valid_indices_by_child[child].append(index)

            for child, valid_indices in valid_indices_by_child.items():
                if len(valid_indices) < 2:
                    continue
                acc.pairwise_field(
                    f"parameter.{child}",
                    lambda record, _index, parameter_key=child: _parameter(record, parameter_key),
                    message=f"{child} differs in ordered potential-type mapping.",
                    required=False,
                    record_indices=valid_indices,
                )


def _check_spin_and_saxis(acc: _ComparisonAccumulator, version_states: list[tuple[str, str | None]]) -> None:
    spin_branches: list[bool | None] = []
    collinear_indices: list[int] = []
    active_saxis_indices: list[int] = []
    for index, record in enumerate(acc.records):
        lsorbit, lsorbit_known = _parameter(record, "LSORBIT")
        noncollinear, noncollinear_known = _parameter(record, "LNONCOLLINEAR")
        if (lsorbit_known and lsorbit is True) or (noncollinear_known and noncollinear is True):
            branch: bool | None = True
        elif lsorbit_known and noncollinear_known and lsorbit is False and noncollinear is False:
            branch = False
            collinear_indices.append(index)
        else:
            branch = None
            acc.add_unknown("applicability.spin_branch", (acc.all_indices[index],), "spin_flags_missing_or_unrecognized")
        spin_branches.append(branch)

        saxis, saxis_available = _parameter(record, "SAXIS")
        if branch is True:
            if not saxis_available or saxis is None:
                acc.add_unknown("parameter.SAXIS", (acc.all_indices[index],), "active_spin_axis_missing")
            else:
                active_saxis_indices.append(index)
        elif branch is False:
            if saxis_available and saxis is not None:
                acc.add_check("parameter.SAXIS", "reported_for_inactive_branch", (acc.all_indices[index],))
            else:
                acc.add_unknown("applicability.SAXIS", (acc.all_indices[index],), "inactive_branch_not_evaluated")
        else:
            acc.add_unknown("applicability.SAXIS", (acc.all_indices[index],), "spin_branch_unknown")

        if branch is True:
            ispin, ispin_available = _parameter(record, "ISPIN")
            version_state, version = version_states[index]
            magmom, magmom_available = _parameter(record, "MAGMOM")
            if not ispin_available or type(ispin) is not int:
                acc.add_unknown("spin.ISPIN_legality", (acc.all_indices[index],), "ISPIN_missing_or_unrecognized")
            elif ispin == 2 and noncollinear is True:
                if version_state != "supported":
                    acc.add_unknown("spin.ISPIN_MAGMOM_noncollinear", (acc.all_indices[index],), f"version_{version_state}")
                elif version != "6.5.0":
                    acc.add_check("spin.ISPIN_MAGMOM_noncollinear", "not_applicable", (acc.all_indices[index],), version=version)
                elif magmom_available and magmom is not None:
                    acc.add_conflict(
                        "spin.ISPIN_MAGMOM_noncollinear",
                        (acc.all_indices[index],),
                        "VASP 6.5.0 does not accept ISPIN=2 with MAGMOM and LNONCOLLINEAR=true.",
                    )
                else:
                    acc.add_unknown("spin.ISPIN_MAGMOM_noncollinear", (acc.all_indices[index],), "MAGMOM_presence_unverified")
            if version_state != "supported":
                acc.add_unknown("spin.version_legality", (acc.all_indices[index],), f"version_{version_state}")

    acc.pairwise_field(
        "parameter.ISPIN",
        lambda record, _index: _parameter(record, "ISPIN"),
        message="ISPIN differs in the collinear branch.",
        required=True,
        record_indices=collinear_indices,
    )
    for left_index, right_index in acc.pairs:
        if spin_branches[left_index] is True and spin_branches[right_index] is True:
            acc.add_check("parameter.ISPIN", "not_relevant_noncollinear", (acc.all_indices[left_index], acc.all_indices[right_index]))

    acc.pairwise_field(
        "parameter.SAXIS",
        lambda record, _index: _parameter(record, "SAXIS"),
        message="SAXIS differs in the active noncollinear branch.",
        required=True,
        record_indices=active_saxis_indices,
    )


def _check_smearing_sigma(acc: _ComparisonAccumulator, version_states: list[tuple[str, str | None]]) -> None:
    sigma_required_indices: list[int] = []
    for index, record in enumerate(acc.records):
        ismear, ismear_available = _parameter(record, "ISMEAR")
        version_state, version = version_states[index]
        if not ismear_available or type(ismear) is not int:
            acc.add_unknown("applicability.SIGMA", (acc.all_indices[index],), "ISMEAR_missing_or_unrecognized")
        elif version_state != "supported":
            acc.add_unknown("applicability.SIGMA", (acc.all_indices[index],), f"version_{version_state}")
        elif ismear not in SUPPORTED_ISMEAR:
            acc.add_unknown("unsupported_parameter.ISMEAR", (acc.all_indices[index],), "policy_not_evaluated")
        elif ismear in {-4, -5}:
            acc.add_check("applicability.SIGMA", "not_applicable", (acc.all_indices[index],), parent="ISMEAR", value=ismear, version=version)
        else:
            sigma_required_indices.append(index)
    v2 = acc.static_terms and acc.static_protocol == "catalysis-static-pbe-v2"
    acc.pairwise_field(
        "parameter.SIGMA",
        lambda record, _index: _parameter(record, "SIGMA"),
        message="SIGMA differs for a supported smearing branch.",
        allowed=v2,
        required=True,
        record_indices=sigma_required_indices,
    )


def _check_unsupported_and_source_conflicts(acc: _ComparisonAccumulator, version_states: list[tuple[str, str | None]]) -> None:
    v2 = acc.static_terms and acc.static_protocol == "catalysis-static-pbe-v2"
    v2_managed = {"IVDW", "LDIPOL", "IDIPOL", "MAGMOM"} if v2 else set()
    for index, record in enumerate(acc.records):
        for key in UNSUPPORTED_ACTIVE_FIELDS:
            if key in v2_managed:
                continue
            value, available = _parameter(record, key)
            if available and value is not None:
                version_state, version = version_states[index]
                if _verified_inactive_parameter(record, key, value, version_state, version):
                    acc.add_check(
                        f"applicability.{key}",
                        "not_applicable",
                        (acc.all_indices[index],),
                        version=version,
                    )
                else:
                    acc.add_unknown(f"unsupported_parameter.{key}", (acc.all_indices[index],), "policy_not_evaluated")

    for index, record in enumerate(acc.records):
        evidence = record.get("parameter_evidence")
        if isinstance(evidence, Mapping):
            for key, entry in evidence.items():
                if key in POLICY_FIELDS or key in UNSUPPORTED_ACTIVE_FIELDS:
                    if isinstance(entry, Mapping) and entry.get("source_agreement") == "conflict":
                        acc.add_conflict(
                            f"source_disagreement.{key}",
                            (acc.all_indices[index],),
                            f"INCAR/XML source disagreement for {key}.",
                        )


def _check_kpoints(acc: _ComparisonAccumulator) -> None:
    k_values: list[tuple[int, Any]] = []
    if acc.purpose == "kmesh_convergence":
        meshes = [regular_gamma_mesh(record.get("kpoints")) for record in acc.records]
        for index, mesh in enumerate(meshes):
            if mesh is None:
                acc.add_unknown("kpoints.regular_gamma_mesh", (acc.all_indices[index],), "unshifted_regular_gamma_mesh_required")
            else:
                acc.add_check("kpoints.regular_gamma_mesh", "observed", (acc.all_indices[index],), source="KPOINTS")
        known_meshes = {tuple(mesh) for mesh in meshes if mesh is not None}
        if len(known_meshes) >= 2:
            acc.allowed_variations.add("kmesh_dimensions")
        elif all(mesh is not None for mesh in meshes):
            acc.add_unknown("kmesh_scan_points", acc.all_indices, "two_distinct_kmeshes_required")
    else:
        k_values = acc.pairwise_field(
            "kpoints.signature",
            lambda record, _index: ((val := _kpoint_value(record)), val is not None),
            message="KPOINTS mesh/shift/weights differ.",
            allowed=acc.purpose == "energy_ranking" or acc.static_terms,
            required=True,
        )
    if acc.purpose == "energy_ranking":
        acc.allowed_variations.discard("kpoints.signature")
        k_map = dict(k_values)
        mismatch_pairs = [
            (a, b) for a, b in acc.pairs
            if a in k_map and b in k_map
            and not values_equal(k_map[a], k_map[b])
        ]
        for left, right in mismatch_pairs:
            token = ("kpoints.signature", (acc.all_indices[left], acc.all_indices[right]))
            acc.conflicts[:] = [item for item in acc.conflicts if not (item["code"] == token[0] and item["input_indices"] == list(token[1]))]
            acc.seen_conflicts.discard(token)
            acc.add_unknown("kpoints.non_equivalent_sampling", (acc.all_indices[left], acc.all_indices[right]), "independent_sampling_evidence_absent")
        if mismatch_pairs:
            acc.differences[:] = [item for item in acc.differences if item != "KPOINTS mesh/shift/weights differ."]


def _check_potentials(acc: _ComparisonAccumulator) -> bool:
    for key, code, message, tolerance in (
        ("titel", "potential.titel", "POTCAR TITEL metadata differs.", 0.0),
        ("enmax", "potential.enmax", "POTCAR ENMAX metadata differs.", PARAMETER_TOLERANCE),
    ):
        acc.pairwise_field(
            code,
            lambda record, _index, metadata_key=key: _metadata_value(record, metadata_key),
            message=message,
            required=True,
            tolerance=tolerance,
            allowed=acc.static_terms,
        )
    metadata_complete = bool(acc.records) and all(
        _metadata_value(record, "titel")[1] and _metadata_value(record, "enmax")[1]
        for record in acc.records
    )
    potential_metadata_consistent = metadata_complete and not any(item["code"] in {"potential.titel", "potential.enmax"} for item in acc.conflicts)
    if acc.static_terms:
        # Whole-list equality is undefined across compositions. Do not imply equivalence.
        return False
    if potential_metadata_consistent:
        acc.add_check("potential.metadata", "consistent_weak_evidence", acc.all_indices)
    else:
        acc.add_unknown("potential.execution_identity", acc.all_indices, "no_public_execution_bound_potential_identity")
    return potential_metadata_consistent


def _check_energies_and_convergence(acc: _ComparisonAccumulator) -> None:
    for index, record in enumerate(acc.records):
        selected_energy = (record.get("energies") or {}).get(acc.energy_quantity)
        if not _finite_number(selected_energy):
            acc.add_unknown(f"energy.{acc.energy_quantity}", (acc.all_indices[index],), "selected_energy_missing_or_invalid")
        else:
            acc.add_check(f"energy.{acc.energy_quantity}", "available", (acc.all_indices[index],))
        energy_evidence = record.get("energy_evidence")
        quantity_evidence = energy_evidence.get(acc.energy_quantity) if isinstance(energy_evidence, Mapping) else None
        alignment = quantity_evidence.get("alignment") if isinstance(quantity_evidence, Mapping) else None
        alignment_status = alignment.get("status") if isinstance(alignment, Mapping) else None
        if alignment_status in {"contradictory", "different_final_step", "unresolved"}:
            acc.add_unknown(
                f"energy.source_alignment.{acc.energy_quantity}",
                (acc.all_indices[index],),
                str(alignment.get("reason") or alignment_status),
            )

    for axis in ("electronic", "ionic", "completed"):
        states = [(record.get("convergence") or {}).get(axis) if isinstance(record.get("convergence"), Mapping) else None for record in acc.records]
        missing = [i for i, state in enumerate(states) if not isinstance(state, str) or not state]
        if missing and acc.purpose != "settings_audit":
            acc.add_unknown(f"state.{axis}", tuple(acc.all_indices[i] for i in missing), "state_axis_unknown")
        if acc.purpose != "settings_audit":
            required_states = {"electronic": {"converged"}, "ionic": {"converged", "not_applicable"}, "completed": {"converged"}}
            for index, state in enumerate(states):
                if state not in required_states[axis] and state != "not_converged":
                    acc.add_unknown(f"state.{axis}", (acc.all_indices[index],), "state_not_sufficient_for_scientific_purpose")
        if axis == "electronic":
            for index, state in enumerate(states):
                if state == "not_converged":
                    acc.add_conflict("state.electronic_not_converged", (acc.all_indices[index],), "At least one calculation is electronically not_converged.")
        for left, right in acc.pairs:
            if states[left] is not None and states[right] is not None and states[left] != states[right]:
                if axis != "electronic" or "not_converged" in {states[left], states[right]}:
                    acc.add_conflict(f"state.{axis}", (acc.all_indices[left], acc.all_indices[right]), f"{axis.capitalize()} convergence status differs.")


def _check_scf_and_ionic_protocol(acc: _ComparisonAccumulator) -> None:
    scf_modes: list[str | None] = []
    for index, (value, available) in enumerate([_parameter(record, "ICHARG") for record in acc.records]):
        if not available or type(value) is not int:
            scf_modes.append(None)
            acc.add_unknown("scf_semantics", (acc.all_indices[index],), "ICHARG_missing_or_unrecognized")
        elif value in {0, 1, 2}:
            scf_modes.append("self_consistent")
            acc.add_check("scf_semantics", "self_consistent_initial_charge", (acc.all_indices[index],))
        elif value in {10, 11, 12}:
            scf_modes.append("fixed_charge_non_scf")
            if acc.purpose == "settings_audit":
                acc.add_check("scf_semantics", "fixed_charge_non_scf_descriptive", (acc.all_indices[index],))
            else:
                acc.add_conflict("scf_semantics.non_scf", (acc.all_indices[index],), "Fixed-charge/non-SCF energy is not accepted for this scientific purpose.")
        else:
            scf_modes.append(None)
            acc.add_unknown("scf_semantics", (acc.all_indices[index],), "ICHARG_branch_not_evaluated")
    for left, right in acc.pairs:
        if scf_modes[left] is not None and scf_modes[right] is not None and scf_modes[left] != scf_modes[right]:
            acc.add_conflict("scf_semantics", (acc.all_indices[left], acc.all_indices[right]), "Self-consistent and fixed-charge calculation semantics differ.")

    if acc.purpose in SCAN_PURPOSES:
        static_states: list[bool | None] = []
        for record in acc.records:
            nsw, nsw_known = _parameter(record, "NSW")
            ibrion, ibrion_known = _parameter(record, "IBRION")
            if (nsw_known and nsw == 0) or (ibrion_known and ibrion == -1):
                static_states.append(True)
            elif nsw_known and ibrion_known:
                static_states.append(False)
            else:
                static_states.append(None)
        if any(state is False for state in static_states):
            acc.add_conflict("ionic_protocol.not_static", tuple(acc.all_indices[i] for i, state in enumerate(static_states) if state is False), "A scan requires static or frozen-ion semantics.")
        if any(state is None for state in static_states):
            acc.add_unknown("ionic_protocol.static_semantics", tuple(acc.all_indices[i] for i, state in enumerate(static_states) if state is None), "static_or_frozen_ion_semantics_unknown")


def _check_geometry_and_scan_points(acc: _ComparisonAccumulator) -> None:
    structures = [_structure(record) for record in acc.records]
    if acc.purpose == "settings_audit":
        for left, right in acc.pairs:
            a, b = structures[left], structures[right]
            if a is None or b is None:
                acc.add_unknown("geometry.audit", (acc.all_indices[left], acc.all_indices[right]), "structure_missing")
                continue
            if not values_equal(a.get("lattice"), b.get("lattice"), LATTICE_TOLERANCE_ANGSTROM):
                acc.add_conflict("geometry.lattice", (acc.all_indices[left], acc.all_indices[right]), "Full lattice matrix differs.")
            if not _fractional_equal(a.get("fractional_coordinates"), b.get("fractional_coordinates")):
                acc.add_conflict("geometry.coordinates", (acc.all_indices[left], acc.all_indices[right]), "Fractional coordinates differ.")
    if acc.purpose == "lattice_scan":
        scales: list[float] = []
        for left, right in acc.pairs:
            a, b = structures[left], structures[right]
            if a is None or b is None:
                acc.add_unknown("geometry.lattice_scale", (acc.all_indices[left], acc.all_indices[right]), "structure_missing")
                continue
            species_ok = a.get("species") == b.get("species")
            fractional_ok = _fractional_equal(a.get("fractional_coordinates"), b.get("fractional_coordinates"))
            uniform, scale = _uniform_scale(a.get("lattice"), b.get("lattice"))
            if not species_ok or not fractional_ok or not uniform or scale is None:
                acc.add_conflict("geometry.uniform_fixed_fractional", (acc.all_indices[left], acc.all_indices[right]), "Lattice scan requires positive uniform scaling with fixed ordered species and fractional coordinates.")
            else:
                scales.append(scale)
                acc.allowed_variations.add("lattice_uniform_scale")
                acc.add_check("geometry.uniform_fixed_fractional", "allowed_variation", (acc.all_indices[left], acc.all_indices[right]), scale=scale)
        if scales and all(abs(scale - 1.0) <= PARAMETER_TOLERANCE for scale in scales):
            acc.add_unknown("geometry.lattice_scan_points", acc.all_indices, "no_distinct_lattice_scale")
    elif acc.purpose in {"encut_convergence", "kmesh_convergence"}:
        axis = "encut" if acc.purpose == "encut_convergence" else "kmesh"
        geometry_code = f"geometry.fixed_for_{axis}"
        label = "ENCUT" if axis == "encut" else "K-mesh"
        for left, right in acc.pairs:
            a, b = structures[left], structures[right]
            if a is None or b is None:
                acc.add_unknown(geometry_code, (acc.all_indices[left], acc.all_indices[right]), "structure_missing")
            elif a.get("species") != b.get("species") or not values_equal(a.get("lattice"), b.get("lattice"), LATTICE_TOLERANCE_ANGSTROM) or not _fractional_equal(a.get("fractional_coordinates"), b.get("fractional_coordinates")):
                acc.add_conflict(geometry_code, (acc.all_indices[left], acc.all_indices[right]), f"{label} scan requires fixed lattice and fractional coordinates.")
    elif acc.purpose == "energy_ranking":
        acc.allowed_variations.add("candidate_geometry")
        for index, structure in enumerate(structures):
            if structure is None or _matrix(structure.get("lattice")) is None or _coordinates(structure.get("fractional_coordinates")) is None:
                acc.add_unknown("geometry.ranking", (acc.all_indices[index],), "candidate_geometry_unavailable")

    if acc.purpose == "encut_convergence":
        encut_values = [_parameter(record, "ENCUT") for record in acc.records]
        known = [float(value) for value, available in encut_values if available and _finite_number(value)]
        if not acc.records or len(known) != len(acc.records):
            acc.add_unknown("encut_scan_points", acc.all_indices, "finite_encut_required")
        elif max(known) - min(known) <= PARAMETER_TOLERANCE:
            acc.add_unknown("encut_scan_points", acc.all_indices, "two_distinct_encut_values_required")
    if acc.purpose == "lattice_scan" and len(acc.records) > 1 and "lattice_uniform_scale" not in acc.allowed_variations:
        acc.add_unknown("lattice_scan_points", acc.all_indices, "uniform_scale_not_observed")


def _check_execution_bound_potentials(
    acc: _ComparisonAccumulator,
    execution_bound_potential_identities: list[str | None] | None,
) -> None:
    if execution_bound_potential_identities is not None:
        if len(execution_bound_potential_identities) != len(acc.records) or any(
            not isinstance(value, str) or not value for value in execution_bound_potential_identities
        ):
            acc.add_unknown("potential.execution_identity", acc.all_indices, "execution_bound_identity_incomplete")
        elif any(value != execution_bound_potential_identities[0] for value in execution_bound_potential_identities[1:]):
            acc.add_conflict("potential.execution_identity_conflict", acc.all_indices, "Execution-bound potential identity differs.")
        else:
            acc.add_check("potential.execution_identity", "consistent_strong_evidence", acc.all_indices)

    if acc.purpose == "energy_ranking" and execution_bound_potential_identities is None:
        acc.add_unknown("potential.execution_identity", acc.all_indices, "public_r1_has_no_execution_bound_identity")


def _finalize_verdict(acc: _ComparisonAccumulator, potential_metadata_consistent: bool) -> dict[str, Any]:
    if acc.static_terms:
        return {"conflicts": acc.conflicts, "unknowns": acc.unknowns}

    has_blocker = bool(acc.conflicts)
    has_unknown = bool(acc.unknowns)
    if has_blocker:
        comparability = "not_comparable"
        evidence_grade = "INVALID_FOR_STATED_PURPOSE"
    elif acc.purpose in SCAN_PURPOSES and potential_metadata_consistent and not has_unknown:
        comparability = "partially_comparable"
        evidence_grade = "CONDITIONALLY_USABLE"
    elif has_unknown:
        comparability = "unknown"
        evidence_grade = "NOT_YET_TRUSTED"
    else:
        comparability = "comparable"
        evidence_grade = "TRUSTED_FOR_STATED_PURPOSE"

    return {
        "comparability": comparability,
        "evidence_grade": evidence_grade,
        "policy_version": POLICY_VERSION,
        "purpose": acc.purpose,
        "energy_quantity": acc.energy_quantity,
        "scan_protocol": acc.scan_protocol,
        "checks": acc.checks,
        "allowed_variations": sorted(acc.allowed_variations),
        "unknowns": acc.unknowns,
        "conflicts": acc.conflicts,
        "differences": acc.differences,
        "potential_metadata_consistent": potential_metadata_consistent,
    }


def evaluate_comparison(
    records: list[dict[str, Any]],
    *,
    purpose: str,
    energy_quantity: str,
    scan_protocol: str,
    execution_bound_potential_identities: list[str | None] | None = None,
) -> dict[str, Any]:
    """Evaluate inspected records. Strong potential identities are test-only policy input."""
    if purpose not in PURPOSES or energy_quantity not in ENERGY_QUANTITIES or scan_protocol not in SCAN_PROTOCOLS:
        raise ValueError("unsupported comparison option")

    return _evaluate(
        records, purpose=purpose, energy_quantity=energy_quantity, scan_protocol=scan_protocol,
        execution_bound_potential_identities=execution_bound_potential_identities,
    )


def evaluate_term_settings(
    records: list[dict[str, Any]],
    energy_quantity: str,
    *,
    protocol: str = "neutral-static-pbe-v1",
) -> dict[str, Any]:
    """Run common checks only. Term roles, neutral cells and shared elements are audited separately."""
    if energy_quantity not in ENERGY_QUANTITIES:
        raise ValueError("unsupported energy quantity")
    if protocol not in {"neutral-static-pbe-v1", "catalysis-static-pbe-v2"}:
        raise ValueError("unsupported static term protocol")
    return _evaluate(records, purpose="static_terms", energy_quantity=energy_quantity, static_protocol=protocol)


def _evaluate(
    records: list[dict[str, Any]],
    *,
    purpose: str,
    energy_quantity: str,
    scan_protocol: str | None = None,
    static_protocol: str = "neutral-static-pbe-v1",
    execution_bound_potential_identities: list[str | None] | None = None,
) -> dict[str, Any]:
    all_indices = tuple(
        record.get("requested_index") if type(record.get("requested_index")) is int else index + 1
        for index, record in enumerate(records)
    )
    acc = _ComparisonAccumulator(
        records=records,
        purpose=purpose,
        energy_quantity=energy_quantity,
        scan_protocol=scan_protocol,
        static_terms=purpose == "static_terms",
        static_protocol=static_protocol,
        all_indices=all_indices,
        pairs=list(itertools.combinations(range(len(records)), 2)),
    )
    version_states = _check_versions(acc)
    _check_structure_and_base_parameters(acc)
    _check_metagga(acc, version_states)
    _check_hybrid_and_ldau(acc, version_states)
    _check_spin_and_saxis(acc, version_states)
    _check_smearing_sigma(acc, version_states)
    _check_unsupported_and_source_conflicts(acc, version_states)
    _check_kpoints(acc)
    potential_metadata_consistent = _check_potentials(acc)
    _check_energies_and_convergence(acc)
    _check_scf_and_ionic_protocol(acc)
    _check_geometry_and_scan_points(acc)
    _check_execution_bound_potentials(acc, execution_bound_potential_identities)
    return _finalize_verdict(acc, potential_metadata_consistent)
