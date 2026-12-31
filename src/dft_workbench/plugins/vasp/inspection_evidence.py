"""Source-bound VASP version, parameter and potential metadata for P0 inspection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .comparison_policy import (
    FIELD_UNITS,
    POLICY_FIELDS,
    POLICY_VERSION,
    SUPPORTED_VASP_VERSIONS,
    UNSUPPORTED_ACTIVE_FIELDS,
    _canonical_lreal_mode,
    _ordered_potential_type_count,
    parameter_source_agrees,
)
from .energy_evidence import finite_energy
from .parser.outcar import is_safe_version_token


def outcar_potcar_fallback(
    outcar: dict[str, Any] | None,
    structure: Any,
    source_identity: dict[str, Any],
) -> dict[str, Any] | None:
    candidate = outcar.get("potcar_metadata") if isinstance(outcar, dict) else None
    if not isinstance(candidate, dict) or candidate.get("status") != "ok":
        return None
    structure_data = structure.model_dump(mode="json") if hasattr(structure, "model_dump") else structure
    species = structure_data.get("species") if isinstance(structure_data, dict) else None
    titles, enmax, vrhfin = (
        candidate.get("titel"), candidate.get("enmax"), candidate.get("vrhfin_elements")
    )
    if (
        not isinstance(species, list)
        or not species
        or not isinstance(titles, list)
        or not isinstance(enmax, list)
        or not isinstance(vrhfin, list)
        or len(titles) != len(enmax)
        or len(titles) != len(vrhfin)
        or not all(type(title) is str and title for title in titles)
        or not all(finite_energy(value) is not None and value > 0 for value in enmax)
    ):
        return None
    ordered_groups: list[str] = []
    for symbol in species:
        if type(symbol) is not str or not symbol:
            return None
        if not ordered_groups or symbol != ordered_groups[-1]:
            ordered_groups.append(symbol)
    if not ordered_groups or len(set(ordered_groups)) != len(ordered_groups):
        return None

    blocks = list(zip(titles, enmax, vrhfin, strict=True))
    expected_count = len(ordered_groups)
    if len(blocks) == 2 * expected_count and expected_count >= 2 and blocks[:expected_count] == blocks[expected_count:]:
        blocks = blocks[:expected_count]
    if (
        len(blocks) != expected_count
        or [block[2] for block in blocks] != ordered_groups
    ):
        return None
    metadata = {"status": "ok", "titel": [block[0] for block in blocks], "enmax": [block[1] for block in blocks]}
    record = {"structure_final": structure_data, "potcar_metadata": metadata}
    if _ordered_potential_type_count(record) != expected_count:
        return None
    relative_path = source_identity.get("relative_path")
    sha256 = source_identity.get("sha256")
    if (
        source_identity.get("role") != "OUTCAR"
        or not isinstance(relative_path, str)
        or not relative_path
        or relative_path.startswith(("/", "\\"))
        or (len(relative_path) > 1 and relative_path[1] == ":")
        or any(part == ".." for part in relative_path.replace("\\", "/").split("/"))
        or not isinstance(sha256, str)
        or len(sha256) != 64
        or any(character not in "0123456789abcdef" for character in sha256)
    ):
        return None
    return {
        **metadata,
        "max_enmax": max(block[1] for block in blocks),
        "evidence_kind": "outcar_potcar_headers_weak",
        "source_role": "OUTCAR",
        "source_file": relative_path,
        "sha256": sha256,
    }


def build_version_evidence(
    outcar: dict[str, Any] | None,
    vasprun: dict[str, Any] | None,
    source_identities: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    outcar = outcar or {}
    vasprun = vasprun or {}
    outcar_versions = sorted({
        value for value in outcar.get("vasp_versions", []) if is_safe_version_token(value)
    })
    marker_count = outcar.get("vasp_version_marker_count", 0)
    unrecognized_count = outcar.get("vasp_version_unrecognized_count", 0)
    xml_version = vasprun.get("vasp_version")
    xml_unrecognized = vasprun.get("vasp_version_unrecognized") is True
    versions_by_source = {
        "OUTCAR": outcar_versions,
        "vasprun.xml": [xml_version] if is_safe_version_token(xml_version) else [],
    }
    reported = sorted({version for versions in versions_by_source.values() for version in versions})
    observations = [
        {"version": version, "source_file": identity.get("relative_path"), "role": role, "sha256": identity["sha256"]}
        for role, versions in versions_by_source.items()
        if (identity := source_identities.get(role)) and identity.get("sha256")
        for version in versions
    ]
    if len(reported) > 1:
        status = "conflicting"
    elif unrecognized_count or xml_unrecognized or (marker_count and not outcar_versions):
        status = "unrecognized"
    elif not outcar_versions:
        status = "missing"
    elif any(versions and not source_identities.get(role) for role, versions in versions_by_source.items()):
        status = "identity_unavailable"
    else:
        status = "observed_supported" if outcar_versions[0] in SUPPORTED_VASP_VERSIONS else "unsupported"
    return {
        "status": status,
        "reported_versions": reported,
        "marker_count": marker_count,
        "unrecognized_marker_count": unrecognized_count,
        "xml_unrecognized_count": int(xml_unrecognized),
        "observations": observations,
    }


def build_parameter_evidence(
    files: dict[str, Path | None],
    source_identities: dict[str, dict[str, Any]],
    incar: dict[str, Any] | None,
    vasprun: dict[str, Any] | None,
    incar_parameters: dict[str, Any],
    xml_parameters: dict[str, Any],
) -> dict[str, Any]:
    known_evidence_keys = set(POLICY_FIELDS) | set(UNSUPPORTED_ACTIVE_FIELDS)
    evidence_keys = sorted(known_evidence_keys | set(incar_parameters) | set(xml_parameters))
    unit_by_field = FIELD_UNITS

    def parameter_source_entry(field_name: str, source_name: str, values: dict[str, Any], evidence_kind: str) -> dict[str, Any]:
        identity = source_identities.get(source_name, {})
        present = field_name in values
        available = present and values[field_name] is not None
        source_parse = incar if source_name == "INCAR" else vasprun
        parsed = isinstance(source_parse, dict) and (
            source_name != "vasprun.xml" or source_parse.get("status") == "ok"
        )
        return {
            "present": present,
            "available": available,
            "value": values.get(field_name) if available else None,
            "source_file": identity.get("relative_path"),
            "role": source_name,
            "sha256": identity.get("sha256"),
            "evidence_kind": evidence_kind,
            "unit": unit_by_field.get(field_name),
            "read_status": "parsed" if parsed else (
                "missing" if files[source_name] is None else "unavailable"
            ),
        }

    parameter_evidence: dict[str, Any] = {}
    for key in evidence_keys:
        incar_side = parameter_source_entry(key, "INCAR", incar_parameters, "input_request")
        xml_side = parameter_source_entry(key, "vasprun.xml", xml_parameters, "xml_reported_parameter")
        if incar_side["available"] and xml_side["available"]:
            agreement = "agree" if parameter_source_agrees(key, incar_side["value"], xml_side["value"]) else "conflict"
        elif incar_side["available"] or xml_side["available"]:
            agreement = "single_source"
        else:
            agreement = "unknown"
        if (
            key == "LREAL"
            and agreement == "agree"
            and incar_side["available"]
            and xml_side["available"]
            and xml_side["value"] is True
            and _canonical_lreal_mode(incar_side["value"]) in {"Auto", "On"}
        ):
            selected = incar_side
        else:
            selected = xml_side if xml_side["available"] else incar_side
        parameter_evidence[key] = {
            "unit": unit_by_field.get(key),
            "applicability": (
                "conditional" if key in {"AEXX", "HFSCREEN", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "SAXIS"}
                else "policy_field" if key in POLICY_FIELDS
                else "policy_not_evaluated"
            ),
            "incar_request": incar_side,
            "xml_reported": xml_side,
            "comparison_value": {
                "available": selected["available"],
                "value": selected["value"],
                "selected_source": selected["role"] if selected["available"] else None,
            },
            "source_agreement": agreement,
            "policy_version": POLICY_VERSION,
        }
    return parameter_evidence
