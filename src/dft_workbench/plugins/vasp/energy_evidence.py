"""P0 energy selection, source record identity and final-step alignment."""

from __future__ import annotations

import itertools
import math
from pathlib import Path
from typing import Any

from .comparison_policy import ENERGY_QUANTITIES, ENERGY_SOURCE_TOLERANCE_EV, POLICY_VERSION


def finite_energy(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _pair_energy_tolerance(left: dict[str, Any], right: dict[str, Any]) -> float:
    tol = ENERGY_SOURCE_TOLERANCE_EV
    for obs in (left, right):
        if obs.get("role") == "OSZICAR":
            res = finite_energy(obs.get("printed_resolution_eV"))
            if res is not None and res > 0:
                tol = max(tol, 0.5 * res + 1e-8)
    return tol


def select_energies(
    outcar: dict[str, Any] | None,
    oszicar: dict[str, Any] | None,
    vasprun: dict[str, Any] | None,
) -> tuple[dict[str, float | None], dict[str, str | None]]:
    energies: dict[str, float | None] = {
        "free_energy_TOTEN_eV": finite_energy(outcar.get("free_energy_TOTEN_eV")) if outcar else None,
        "energy_without_entropy_eV": finite_energy(outcar.get("energy_without_entropy_eV")) if outcar else None,
        "energy_sigma_to_zero_eV": finite_energy(outcar.get("energy_sigma_to_zero_eV")) if outcar else None,
    }
    energy_source_names = {key: "OUTCAR" if value is not None else None for key, value in energies.items()}
    if oszicar and oszicar.get("ionic_steps"):
        last = oszicar["ionic_steps"][-1]
        oszicar_free = finite_energy(last.get("free_energy_TOTEN_eV"))
        oszicar_sigma = finite_energy(last.get("energy_sigma_to_zero_eV"))
        if energies["free_energy_TOTEN_eV"] is None and oszicar_free is not None:
            energies["free_energy_TOTEN_eV"] = oszicar_free
            energy_source_names["free_energy_TOTEN_eV"] = "OSZICAR"
        if energies["energy_sigma_to_zero_eV"] is None and oszicar_sigma is not None:
            energies["energy_sigma_to_zero_eV"] = oszicar_sigma
            energy_source_names["energy_sigma_to_zero_eV"] = "OSZICAR"
    if vasprun and finite_energy(vasprun.get("final_energy_eV")) is not None:
        energies["vasprun_final_energy_eV"] = finite_energy(vasprun["final_energy_eV"])
    if vasprun and vasprun.get("ionic_steps"):
        last = vasprun["ionic_steps"][-1]
        xml_free = finite_energy(last.get("free_energy_TOTEN_eV"))
        xml_without = finite_energy(last.get("energy_without_entropy_eV"))
        xml_sigma = finite_energy(last.get("energy_sigma_to_zero_eV"))
        if energies["free_energy_TOTEN_eV"] is None and xml_free is not None:
            energies["free_energy_TOTEN_eV"] = xml_free
            energy_source_names["free_energy_TOTEN_eV"] = "vasprun.xml"
        if energies["energy_without_entropy_eV"] is None and xml_without is not None:
            energies["energy_without_entropy_eV"] = xml_without
            energy_source_names["energy_without_entropy_eV"] = "vasprun.xml"
        if energies["energy_sigma_to_zero_eV"] is None and xml_sigma is not None:
            energies["energy_sigma_to_zero_eV"] = xml_sigma
            energy_source_names["energy_sigma_to_zero_eV"] = "vasprun.xml"
    return energies, energy_source_names


def build_energy_evidence(
    files: dict[str, Path | None],
    source_identities: dict[str, dict[str, Any]],
    outcar: dict[str, Any] | None,
    oszicar: dict[str, Any] | None,
    vasprun: dict[str, Any] | None,
    energies: dict[str, float | None],
    energy_source_names: dict[str, str | None],
) -> dict[str, Any]:
    parser_by_source = {"OUTCAR": outcar, "OSZICAR": oszicar, "vasprun.xml": vasprun}
    outcar_final_section = (
        outcar.get("final_energy_output_section_index") if isinstance(outcar, dict) else None
    )

    def records_for_energy(source_name: str, quantity: str) -> tuple[list[dict[str, Any]], int | None]:
        parsed = parser_by_source.get(source_name)
        if not isinstance(parsed, dict):
            return [], None
        if source_name == "OUTCAR":
            records = (parsed.get("energy_records") or {}).get(quantity, [])
            if not records and parsed.get(quantity) is not None:
                records = [{"value_eV": parsed.get(quantity)}]
            return records if isinstance(records, list) else [], len(records) if isinstance(records, list) else None
        if source_name == "OSZICAR":
            records = (parsed.get("energy_records") or {}).get(quantity, [])
            return records if isinstance(records, list) else [], len(records) if isinstance(records, list) else None
        steps = parsed.get("ionic_steps")
        if not isinstance(steps, list):
            return [], None
        records = [
            {
                "ionic_step": step.get("ionic_step", index + 1),
                "value_eV": step.get(quantity),
            }
            for index, step in enumerate(steps)
            if isinstance(step, dict)
        ]
        return records, len(steps)

    def physical_step_sequence(
        source_name: str,
        parsed: dict[str, Any] | None,
        raw_records: list[dict[str, Any]],
    ) -> tuple[int | None, bool]:
        if not isinstance(parsed, dict):
            return None, False
        if source_name == "OUTCAR":
            count = parsed.get("energy_summary_block_count")
            step_records = [record for record in raw_records if type(record.get("ionic_step")) is int]
            steps = [record.get("ionic_step") for record in step_records]
            complete = (
                type(count) is int
                and count > 0
                and all(record.get("ionic_step_sequence_complete") is True for record in raw_records)
                and len(step_records) == count
                and steps == list(range(1, count + 1))
                and all(finite_energy(record.get("value_eV")) is not None for record in step_records)
            )
        elif source_name == "OSZICAR":
            count = len(raw_records)
            steps = [record.get("ionic_step") for record in raw_records]
            complete = (
                count > 0
                and steps == list(range(1, count + 1))
                and all(finite_energy(record.get("value_eV")) is not None for record in raw_records)
            )
        else:
            source_steps = parsed.get("ionic_steps")
            if not isinstance(source_steps, list):
                return None, False
            count = len(source_steps)
            steps = [record.get("ionic_step") for record in raw_records]
            complete = (
                count > 0
                and len(raw_records) == count
                and steps == list(range(1, count + 1))
                and all(finite_energy(record.get("value_eV")) is not None for record in raw_records)
            )
        return (count if type(count) is int and count > 0 else None), complete

    energy_evidence: dict[str, Any] = {}
    for quantity in ENERGY_QUANTITIES:
        selected_name = energy_source_names.get(quantity)
        selected_identity = source_identities.get(selected_name, {}) if selected_name else {}
        observations: list[dict[str, Any]] = []
        availability: list[dict[str, Any]] = []
        records_by_source: dict[str, list[dict[str, Any]]] = {}
        step_counts_by_source: dict[str, int | None] = {}
        step_sequence_complete_by_source: dict[str, bool] = {}
        invalid_final_record_seen = False
        for source_name in ("OUTCAR", "OSZICAR", "vasprun.xml"):
            parsed = parser_by_source.get(source_name)
            raw_records, record_count = records_for_energy(source_name, quantity)
            records_by_source[source_name] = raw_records
            step_count, step_sequence_complete = physical_step_sequence(source_name, parsed, raw_records)
            step_counts_by_source[source_name] = step_count
            step_sequence_complete_by_source[source_name] = step_sequence_complete
            finite_count = 0
            nonfinite_count = 0
            invalid_final_record = (
                bool(raw_records)
                and (
                    not isinstance(raw_records[-1], dict)
                    or finite_energy(raw_records[-1].get("value_eV")) is None
                )
            )
            invalid_final_record_seen = invalid_final_record_seen or invalid_final_record
            identity = source_identities.get(source_name, {})
            for ordinal, raw_record in enumerate(raw_records, start=1):
                if not isinstance(raw_record, dict):
                    continue
                value = finite_energy(raw_record.get("value_eV"))
                if value is None:
                    nonfinite_count += 1
                    continue
                finite_count += 1
                raw_step = raw_record.get("ionic_step")
                step_index = raw_step if type(raw_step) is int and raw_step > 0 else None
                is_final_record = ordinal == record_count if type(record_count) is int else None
                if source_name == "OUTCAR" and type(outcar_final_section) is int and is_final_record is not None:
                    is_final_record = (
                        is_final_record and raw_record.get("output_section_index") == outcar_final_section
                    )
                obs_entry: dict[str, Any] = {
                    "quantity": quantity,
                    "value_eV": value,
                    "source_file": identity.get("relative_path"),
                    "role": source_name,
                    "sha256": identity.get("sha256"),
                    "evidence_kind": "reported_energy",
                    "record_ordinal": ordinal,
                    "record_count": record_count,
                    "ionic_step_index": step_index,
                    "ionic_step_count": step_count,
                    "ionic_step_sequence_complete": step_sequence_complete,
                    "is_final_record": is_final_record,
                }
                if source_name == "OSZICAR":
                    printed_res = finite_energy(raw_record.get("printed_resolution_eV"))
                    if printed_res is not None and printed_res > 0:
                        obs_entry["printed_resolution_eV"] = printed_res
                observations.append(obs_entry)
            if files[source_name] is None:
                state = "missing"
            elif parsed is None:
                state = "unavailable"
            elif isinstance(parsed, dict) and parsed.get("status") == "unreadable":
                state = "unreadable"
            elif invalid_final_record and finite_count:
                state = "invalid_final_record"
            elif finite_count:
                state = "available"
            elif nonfinite_count:
                state = "nonfinite_only"
            else:
                state = "parsed_no_value"
            availability.append(
                {
                    "role": source_name,
                    "source_file": identity.get("relative_path"),
                    "sha256": identity.get("sha256"),
                    "status": state,
                }
            )

        final_observations = [item for item in observations if item.get("is_final_record") is True]
        selected_value = finite_energy(energies.get(quantity))
        selection_matches_final: bool | None = None
        if selected_name is not None and selected_value is not None:
            # A finite value is usable only when its legacy-selected source record is the observed final record.
            selected_final_observations = [
                item for item in final_observations if item.get("role") == selected_name
            ]
            selection_matches_final = len(selected_final_observations) == 1
            if selection_matches_final:
                final_observation = selected_final_observations[0]
                selection_matches_final = (
                    final_observation.get("record_ordinal") == final_observation.get("record_count")
                    and math.isclose(final_observation["value_eV"], selected_value, rel_tol=0, abs_tol=1e-12)
                )
                if selected_name in {"OUTCAR", "OSZICAR"}:
                    selected_records = [
                        (ordinal, record)
                        for ordinal, record in enumerate(records_by_source.get(selected_name, []), start=1)
                        if isinstance(record, dict) and record.get("legacy_selected") is True
                    ]
                    selection_matches_final = selection_matches_final and len(selected_records) == 1
                    if selection_matches_final:
                        ordinal, selected_record = selected_records[0]
                        selected_record_value = finite_energy(selected_record.get("value_eV"))
                        selection_matches_final = (
                            ordinal == final_observation.get("record_ordinal")
                            and selected_record_value is not None
                            and math.isclose(selected_record_value, selected_value, rel_tol=0, abs_tol=1e-12)
                        )
                    if selection_matches_final and selected_name == "OUTCAR" and type(outcar_final_section) is int:
                        selection_matches_final = selected_record.get("output_section_index") == outcar_final_section
        comparisons: list[dict[str, Any]] = []
        for left, right in itertools.combinations(final_observations, 2):
            if left["role"] == right["role"]:
                continue
            left_step = left.get("ionic_step_index")
            right_step = right.get("ionic_step_index")
            left_record_count = left.get("record_count")
            right_record_count = right.get("record_count")
            left_step_count = step_counts_by_source.get(left["role"])
            right_step_count = step_counts_by_source.get(right["role"])
            left_sequence_complete = step_sequence_complete_by_source.get(left["role"]) is True
            right_sequence_complete = step_sequence_complete_by_source.get(right["role"]) is True
            has_identity = bool(
                left.get("sha256")
                and right.get("sha256")
                and left.get("source_file")
                and right.get("source_file")
            )
            aligned = (
                has_identity
                and type(left_step) is int
                and type(right_step) is int
                and left_step > 0
                and type(left_step_count) is int
                and left_step_count > 0
                and type(right_step_count) is int
                and right_step_count > 0
                and left_sequence_complete
                and right_sequence_complete
                and left_step == right_step
                and left_step_count == right_step_count
                and left_step == left_step_count
                and right_step == right_step_count
            )
            if (
                not has_identity
                or left_step is None
                or right_step is None
                or type(left_step_count) is not int
                or type(right_step_count) is not int
                or left_record_count is None
                or right_record_count is None
                or not left_sequence_complete
                or not right_sequence_complete
            ):
                relation = "unresolved"
                delta = None
                pair_tol: float | None = None
            elif left_step != right_step or left_step_count != right_step_count:
                relation = "different_final_step"
                delta = None
                pair_tol = None
            elif not aligned:
                relation = "unresolved"
                delta = None
                pair_tol = None
            else:
                delta = abs(left["value_eV"] - right["value_eV"])
                pair_tol = _pair_energy_tolerance(left, right)
                relation = "aligned_agree" if delta <= pair_tol else "contradictory"
            comparisons.append(
                {
                    "left_source": left["role"],
                    "right_source": right["role"],
                    "left_step_index": left_step,
                    "right_step_index": right_step,
                    "left_record_count": left_record_count,
                    "right_record_count": right_record_count,
                    "left_ionic_step_count": left_step_count,
                    "right_ionic_step_count": right_step_count,
                    "relation": relation,
                    "delta_eV": delta,
                    "effective_tolerance_eV": pair_tol,
                }
            )
        relations = {item["relation"] for item in comparisons}
        source_roles = {item["role"] for item in observations}
        has_invalid_final_record = invalid_final_record_seen
        if "contradictory" in relations:
            alignment_status = "contradictory"
            alignment_reason = "aligned_sources_disagree"
        elif has_invalid_final_record:
            alignment_status = "unresolved"
            alignment_reason = "source_final_record_invalid"
        elif selection_matches_final is False:
            alignment_status = "unresolved"
            alignment_reason = "selected_source_final_record_mismatch"
        elif not observations:
            alignment_status = "missing"
            alignment_reason = "no_finite_observation"
        elif len(source_roles) == 1:
            alignment_status = "single_source"
            alignment_reason = None
        elif "different_final_step" in relations:
            alignment_status = "different_final_step"
            alignment_reason = "final_records_do_not_align"
        elif "unresolved" in relations or not comparisons:
            alignment_status = "unresolved"
            alignment_reason = "final_record_alignment_unproven"
        else:
            alignment_status = "aligned_agree"
            alignment_reason = None

        energy_evidence[quantity] = {
            "value": energies.get(quantity),
            "unit": "eV",
            "selected_source": selected_name,
            "source_file": selected_identity.get("relative_path"),
            "role": selected_name,
            "sha256": selected_identity.get("sha256"),
            "evidence_kind": "reported_energy",
            "source_availability": availability,
            "observations": observations,
            "alignment": {
                "status": alignment_status,
                "reason": alignment_reason,
                "selected_record_matches_final": selection_matches_final,
                "tolerance_eV": ENERGY_SOURCE_TOLERANCE_EV,
                "relative_tolerance": 0,
                "comparisons": comparisons,
            },
            "policy_version": POLICY_VERSION,
        }
    if finite_energy((energies or {}).get("vasprun_final_energy_eV")) is not None:
        xml_identity = source_identities.get("vasprun.xml", {})
        xml_steps = vasprun.get("ionic_steps", []) if isinstance(vasprun, dict) else []
        final_step = len(xml_steps) if xml_steps else None
        energy_evidence["vasprun_final_energy_eV"] = {
            "value": energies["vasprun_final_energy_eV"],
            "unit": "eV",
            "selected_source": "vasprun.xml",
            "source_file": xml_identity.get("relative_path"),
            "role": "vasprun.xml",
            "sha256": xml_identity.get("sha256"),
            "evidence_kind": "pymatgen_final_energy_separate_definition",
            "observations": [
                {
                    "quantity": "vasprun_final_energy_eV",
                    "value_eV": energies["vasprun_final_energy_eV"],
                    "source_file": xml_identity.get("relative_path"),
                    "role": "vasprun.xml",
                    "sha256": xml_identity.get("sha256"),
                    "evidence_kind": "pymatgen_final_energy_separate_definition",
                    "record_ordinal": final_step,
                    "record_count": len(xml_steps) if xml_steps else None,
                    "ionic_step_index": final_step,
                    "is_final_record": True if final_step is not None else None,
                }
            ],
            "alignment": {
                "status": "separate_definition_not_compared",
                "reason": "pymatgen_final_energy_is_not_one_of_the_three_selected_definitions",
                "comparisons": [],
            },
            "policy_version": POLICY_VERSION,
        }
    return energy_evidence
