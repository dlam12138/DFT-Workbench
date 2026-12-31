"""Constants and source-bound evidence predicates for VASP calculation comparison."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from numbers import Real
from typing import Any

from .elements import _ELEMENT_SYMBOLS
from .parser.outcar import is_safe_version_token

POLICY_VERSION = "vasp-comparison-r1.10"
SCAN_PURPOSES = ("encut_convergence", "lattice_scan", "kmesh_convergence")
PURPOSES = ("settings_audit", *SCAN_PURPOSES, "energy_ranking")
ENERGY_QUANTITIES = (
    "free_energy_TOTEN_eV",
    "energy_without_entropy_eV",
    "energy_sigma_to_zero_eV",
)
SCAN_PROTOCOLS = ("uniform_fixed_fractional",)
PARAMETER_GROUPS: dict[str, tuple[str, ...]] = {
    "hamiltonian": ("GGA", "METAGGA", "LHFCALC", "AEXX", "HFSCREEN", "LDAU", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ"),
    "charge_spin": ("NELECT", "ISPIN", "LSORBIT", "LNONCOLLINEAR", "SAXIS", "NUPDOWN"),
    "occupation_scf": ("ISMEAR", "SIGMA", "ICHARG", "NELM", "EDIFF"),
    "numeric_protocol": ("ENCUT", "PREC", "LREAL", "ALGO", "ADDGRID", "LASPH", "LMAXMIX"),
    "ionic_protocol": ("NSW", "IBRION", "ISIF"),
}
POLICY_FIELDS = frozenset(key for fields in PARAMETER_GROUPS.values() for key in fields)
XC_SCALING_FIELDS = ("ALDAX", "ALDAC", "AGGAX", "AGGAC", "AMGGAX", "AMGGAC")
UNSUPPORTED_ACTIVE_FIELDS = (
    "IVDW", "LUSE_VDW", "EFIELD", "LDIPOL", "IDIPOL", "I_CONSTRAINED_M",
    "M_CONSTR", "MAGMOM", "IMAGES", "SPRING", "LCLIMB", "XC", "XC_C", *XC_SCALING_FIELDS,
)
PARAMETER_TOLERANCE = 1e-8
LATTICE_TOLERANCE_ANGSTROM = 1e-4
FRACTIONAL_TOLERANCE = 1e-4
ENERGY_SOURCE_TOLERANCE_EV = 1e-5

SUPPORTED_VASP_VERSIONS = frozenset({"6.4.0", "6.4.1", "6.4.2", "6.4.3", "6.5.0"})
XC_PROJECTION_VERSIONS = frozenset({"6.4.3", "6.5.0"})
SUPPORTED_LDAUTYPE = frozenset({1, 2, 4})
_TITEL_ELEMENT_RE = re.compile(
    r"(?:PAW(?:_[A-Za-z0-9]+)*(?:\.[A-Za-z0-9]+)*|US(?:_[A-Za-z0-9]+)*)"
    r"\s+([A-Z][a-z]?)(?:_[A-Za-z0-9]+)?\s+\d{1,2}[A-Z][a-z]{2}\d{4}",
    re.ASCII,
)
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
SUPPORTED_ISMEAR = frozenset({-5, -4, -1, 0, 1, 2, 3})
FIELD_UNITS = {
    "GGA": "not_applicable", "METAGGA": "not_applicable", "LHFCALC": "not_applicable",
    "AEXX": "dimensionless", "HFSCREEN": "1/Angstrom", "LDAU": "not_applicable",
    "LDAUTYPE": "not_applicable", "LDAUL": "dimensionless", "LDAUU": "eV", "LDAUJ": "eV",
    "NELECT": "electron", "ISPIN": "dimensionless", "LSORBIT": "not_applicable",
    "LNONCOLLINEAR": "not_applicable", "SAXIS": "dimensionless", "NUPDOWN": "electron",
    "ISMEAR": "not_applicable", "SIGMA": "eV", "ICHARG": "not_applicable", "NELM": "step",
    "EDIFF": "eV", "ENCUT": "eV", "PREC": "not_applicable", "LREAL": "not_applicable",
    "ALGO": "not_applicable", "ADDGRID": "not_applicable", "LASPH": "not_applicable",
    "LMAXMIX": "angular_momentum_index", "NSW": "step", "IBRION": "not_applicable",
    "ISIF": "not_applicable",
}


def _finite_number(value: Any) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(float(value))


def values_equal(left: Any, right: Any, tolerance: float = PARAMETER_TOLERANCE) -> bool:
    """Compare JSON-safe scientific values with fixed absolute, zero-relative tolerance."""
    if _finite_number(left) and _finite_number(right):
        return math.isclose(float(left), float(right), rel_tol=0.0, abs_tol=tolerance)
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return set(left) == set(right) and all(values_equal(left[key], right[key], tolerance) for key in left)
    if isinstance(left, Sequence) and isinstance(right, Sequence) and not isinstance(left, (str, bytes)) and not isinstance(right, (str, bytes)):
        return len(left) == len(right) and all(values_equal(a, b, tolerance) for a, b in zip(left, right, strict=True))
    return type(left) is type(right) and left == right


def _canonical_lreal_mode(value: Any) -> bool | str | None:
    """Return canonical LREAL mode (bool, 'Auto', or 'On'), or None if unrecognized."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        norm = value.strip().casefold()
        if norm in {"auto", "a"}:
            return "Auto"
        if norm in {"on", "o"}:
            return "On"
    return None


def parameter_values_equal(key: str, left: Any, right: Any, tolerance: float = PARAMETER_TOLERANCE) -> bool:
    """Compare parameters while preserving verified PREC and LREAL canonical aliases."""
    if key == "PREC" and ((left == "Accurate" and right == "Accura") or (left == "Accura" and right == "Accurate")):
        return True
    if key == "LREAL":
        left_mode = _canonical_lreal_mode(left)
        right_mode = _canonical_lreal_mode(right)
        if left_mode is not None and right_mode is not None:
            return type(left_mode) is type(right_mode) and left_mode == right_mode
    return values_equal(left, right, tolerance)


def parameter_source_agrees(
    key: str,
    incar_value: Any,
    xml_value: Any,
    tolerance: float = PARAMETER_TOLERANCE,
) -> bool:
    """Check directional INCAR-request vs XML-reported parameter agreement."""
    if parameter_values_equal(key, incar_value, xml_value, tolerance):
        return True
    if key == "LREAL" and xml_value is True and _canonical_lreal_mode(incar_value) in {"Auto", "On"}:
        return True
    return False


def _parameter(record: Mapping[str, Any], key: str) -> tuple[Any, bool]:
    """Return the preferred reported value and whether a value was actually reported."""
    evidence = record.get("parameter_evidence")
    entry = evidence.get(key) if isinstance(evidence, Mapping) else None
    if isinstance(entry, Mapping):
        selected = entry.get("comparison_value")
        if isinstance(selected, Mapping) and selected.get("available") is True:
            return selected.get("value"), selected.get("value") is not None
        for source_key in ("xml_reported", "incar_request"):
            source = entry.get(source_key)
            if isinstance(source, Mapping) and source.get("available") is True:
                return source.get("value"), source.get("value") is not None
    parameters = record.get("parameters")
    if isinstance(parameters, Mapping) and key in parameters:
        return parameters.get(key), parameters.get(key) is not None
    return None, False


def _structure(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for key in ("structure_final", "structure_initial"):
        value = record.get(key)
        if isinstance(value, Mapping):
            return value
    return None


def _matrix(value: Any) -> list[list[float]] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 3:
        return None
    result: list[list[float]] = []
    for row in value:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or len(row) != 3 or not all(_finite_number(item) for item in row):
            return None
        result.append([float(item) for item in row])
    return result


def _coordinates(value: Any) -> list[list[float]] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    result: list[list[float]] = []
    for row in value:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or len(row) != 3 or not all(_finite_number(item) for item in row):
            return None
        result.append([float(item) for item in row])
    return result


def _fractional_equal(left: Any, right: Any) -> bool:
    a, b = _coordinates(left), _coordinates(right)
    if a is None or b is None or len(a) != len(b):
        return False
    return all(abs(((x - y + 0.5) % 1.0) - 0.5) <= FRACTIONAL_TOLERANCE for row_a, row_b in zip(a, b, strict=True) for x, y in zip(row_a, row_b, strict=True))


def _uniform_scale(left: Any, right: Any) -> tuple[bool, float | None]:
    a, b = _matrix(left), _matrix(right)
    if a is None or b is None:
        return False, None
    denominator = sum(value * value for row in a for value in row)
    if denominator <= 0:
        return False, None
    scale = sum(a[i][j] * b[i][j] for i in range(3) for j in range(3)) / denominator
    if scale <= 0 or not math.isfinite(scale):
        return False, None
    residual = max(abs(b[i][j] - scale * a[i][j]) for i in range(3) for j in range(3))
    return residual <= LATTICE_TOLERANCE_ANGSTROM, scale


def _kpoint_value(record: Mapping[str, Any]) -> Any:
    item = record.get("kpoints")
    if not isinstance(item, Mapping):
        return None
    keys = ("style", "num_kpts", "kpts", "kpts_shift", "kpts_weights", "coord_type")
    if item.get("style") is None or item.get("kpts") is None:
        return None
    if item.get("style") in {"Gamma", "Monkhorst"} and type(item.get("num_kpts")) is int and item["num_kpts"] == 0:
        shift = item.get("kpts_shift")
        if not isinstance(shift, (list, tuple)) or len(shift) != 3 or any(
            type(component) not in (int, float) for component in shift
        ):
            return None
        try:
            if not all(math.isfinite(component) for component in shift):
                return None
        except OverflowError:
            return None
    return {key: item.get(key) for key in keys}


def regular_gamma_mesh(kpoints: Any) -> list[int] | None:
    """Return the three declared subdivisions of an unshifted regular Gamma mesh."""
    if (
        not isinstance(kpoints, Mapping)
        or kpoints.get("style") != "Gamma"
        or kpoints.get("unshifted_gamma_verified") is not True
    ):
        return None
    count = kpoints.get("num_kpts")
    if type(count) is not int or count != 0 or kpoints.get("kpts_weights") is not None or kpoints.get("coord_type") is not None:
        return None
    shift = kpoints.get("kpts_shift")
    if not isinstance(shift, (list, tuple)) or len(shift) != 3 or not all(
        type(component) in (int, float) and component == 0 for component in shift
    ):
        return None
    points = kpoints.get("kpts")
    if not isinstance(points, (list, tuple)) or len(points) != 1:
        return None
    mesh = points[0]
    if not isinstance(mesh, (list, tuple)) or len(mesh) != 3 or not all(
        type(component) is int and component > 0 for component in mesh
    ):
        return None
    return list(mesh)


def _source_conflict(record: Mapping[str, Any], key: str) -> bool:
    evidence = record.get("parameter_evidence")
    entry = evidence.get(key) if isinstance(evidence, Mapping) else None
    return isinstance(entry, Mapping) and entry.get("source_agreement") == "conflict"


def _metadata_value(record: Mapping[str, Any], key: str) -> tuple[Any, bool]:
    metadata = record.get("potcar_metadata")
    if not isinstance(metadata, Mapping) or metadata.get("status") != "ok":
        return None, False
    value = metadata.get(key)
    return value, value is not None


def _version_state(record: Mapping[str, Any]) -> tuple[str, str | None]:
    """Trust only a parsed OUTCAR version bound to that source file identity."""
    evidence = record.get("version_evidence")
    if not isinstance(evidence, Mapping):
        return "missing", None
    status = evidence.get("status")
    if status in ("conflicting", "unrecognized", "identity_unavailable"):
        return status, None
    if status not in ("observed_supported", "unsupported"):
        return "missing", None
    observations = evidence.get("observations")
    if not isinstance(observations, Sequence) or isinstance(observations, (str, bytes)):
        return "missing", None
    versions: set[str] = set()
    for item in observations:
        if not isinstance(item, Mapping):
            continue
        version = item.get("version")
        source_file = item.get("source_file")
        digest = item.get("sha256")
        if (
            item.get("role") == "OUTCAR"
            and is_safe_version_token(version)
            and isinstance(source_file, str)
            and source_file
            and not source_file.startswith(("/", "\\"))
            and not (len(source_file) > 1 and source_file[1] == ":")
            and not any(part == ".." for part in source_file.replace("\\", "/").split("/"))
            and isinstance(digest, str)
            and len(digest) == 64
            and all(character in "0123456789abcdef" for character in digest.lower())
        ):
            versions.add(version)
    if not versions:
        return "missing", None
    if len(versions) != 1:
        return "conflicting", None
    version = next(iter(versions))
    if status == "unsupported" or version not in SUPPORTED_VASP_VERSIONS:
        return "unsupported", version
    return "supported", version


def _source_parameter(record: Mapping[str, Any], key: str, source_name: str) -> Mapping[str, Any] | None:
    evidence = record.get("parameter_evidence")
    entry = evidence.get(key) if isinstance(evidence, Mapping) else None
    source = entry.get(source_name) if isinstance(entry, Mapping) else None
    return source if isinstance(source, Mapping) else None


def _parameter_source_is_bound(source: Mapping[str, Any]) -> bool:
    path = source.get("source_file")
    digest = source.get("sha256")
    return (
        source.get("read_status") == "parsed"
        and isinstance(path, str)
        and bool(path)
        and not path.startswith(("/", "\\"))
        and not (len(path) > 1 and path[1] == ":")
        and not any(part == ".." for part in path.replace("\\", "/").split("/"))
        and isinstance(digest, str)
        and _SHA256_HEX_RE.fullmatch(digest) is not None
    )


def _request_proves_absent(record: Mapping[str, Any], key: str) -> bool:
    source = _source_parameter(record, key, "incar_request")
    return (
        source is not None
        and _parameter_source_is_bound(source)
        and source.get("present") is False
        and source.get("available") is False
    )


def _request_value(record: Mapping[str, Any], key: str) -> tuple[Any, bool]:
    source = _source_parameter(record, key, "incar_request")
    if (
        source is None
        or not _parameter_source_is_bound(source)
        or source.get("present") is not True
        or source.get("available") is not True
    ):
        return None, False
    return source.get("value"), source.get("value") is not None


def _xml_source_proves_absent(record: Mapping[str, Any], key: str) -> bool:
    source = _source_parameter(record, key, "xml_reported")
    return (
        source is not None
        and _parameter_source_is_bound(source)
        and source.get("present") is False
        and source.get("available") is False
    )


def _xml_source_proves_scalar_one(record: Mapping[str, Any], key: str) -> bool:
    source = _source_parameter(record, key, "xml_reported")
    if (
        source is None
        or not _parameter_source_is_bound(source)
        or source.get("present") is not True
        or source.get("available") is not True
    ):
        return False
    value = source.get("value")
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(float(value)) and float(value) == 1.0
    except OverflowError:
        return False


def _verified_default_pbe_xc_projection(record: Mapping[str, Any], version: str | None) -> bool:
    if version not in XC_PROJECTION_VERSIONS:
        return False
    gga, gga_available = _request_value(record, "GGA")
    hybrid, hybrid_available = _request_value(record, "LHFCALC")
    hybrid_xml = _source_parameter(record, "LHFCALC", "xml_reported")
    hybrid_request_nonhybrid = (
        (hybrid_available and type(hybrid) is bool and hybrid is False)
        or _request_proves_absent(record, "LHFCALC")
    )
    if (
        not gga_available
        or not isinstance(gga, str)
        or gga.casefold() != "pe"
        or not hybrid_request_nonhybrid
        or hybrid_xml is None
        or not _parameter_source_is_bound(hybrid_xml)
        or hybrid_xml.get("present") is not True
        or hybrid_xml.get("available") is not True
        or type(hybrid_xml.get("value")) is not bool
        or hybrid_xml.get("value") is not False
    ):
        return False

    request_absences = ("METAGGA", "XC", "XC_C", *XC_SCALING_FIELDS)
    if not all(_request_proves_absent(record, key) for key in request_absences):
        return False
    if not all(_xml_source_proves_absent(record, key) for key in ("METAGGA", "XC")):
        return False
    xc_c_absent = _xml_source_proves_absent(record, "XC_C")
    if not xc_c_absent and not _xml_source_proves_scalar_one(record, "XC_C"):
        return False
    if not all(
        _xml_source_proves_scalar_one(record, key) or (xc_c_absent and _xml_source_proves_absent(record, key))
        for key in XC_SCALING_FIELDS
    ):
        return False

    checked_fields = ("GGA", "LHFCALC", "METAGGA", "XC", "XC_C", *XC_SCALING_FIELDS)
    return not any(_source_conflict(record, key) for key in checked_fields)


def _reported_parameter_is_bound(record: Mapping[str, Any], key: str) -> bool:
    evidence = record.get("parameter_evidence")
    entry = evidence.get(key) if isinstance(evidence, Mapping) else None
    selected = entry.get("comparison_value") if isinstance(entry, Mapping) else None
    if not isinstance(selected, Mapping) or selected.get("available") is not True:
        return False
    source_name = {"INCAR": "incar_request", "vasprun.xml": "xml_reported"}.get(selected.get("selected_source"))
    source = entry.get(source_name) if isinstance(entry, Mapping) and source_name else None
    return (
        isinstance(source, Mapping)
        and _parameter_source_is_bound(source)
        and source.get("present") is True
        and source.get("available") is True
    )


def _metagga_proven_inactive(record: Mapping[str, Any], version_state: str, version: str | None) -> bool:
    if version_state != "supported":
        return False
    gga, gga_available = _request_value(record, "GGA")
    if not gga_available or not isinstance(gga, str) or gga.casefold() != "pe":
        return False
    xml_projection_reported = False
    for key in ("METAGGA", "XC", "XC_C", *XC_SCALING_FIELDS):
        if not _request_proves_absent(record, key):
            return False
        xml_source = _source_parameter(record, key, "xml_reported")
        if isinstance(xml_source, Mapping) and (xml_source.get("present") is True or xml_source.get("available") is True):
            if key in {"METAGGA", "XC"}:
                return False
            xml_projection_reported = True
    if xml_projection_reported and not _verified_default_pbe_xc_projection(record, version):
        return False
    return not any(_source_conflict(record, key) for key in ("GGA", "METAGGA", "XC", "XC_C", *XC_SCALING_FIELDS))


def _magmom_is_default_for_unpolarized_run(record: Mapping[str, Any], value: Any) -> bool:
    if not _request_proves_absent(record, "MAGMOM"):
        return False
    for key, expected in (("ISPIN", 1), ("LSORBIT", False), ("LNONCOLLINEAR", False)):
        current, available = _parameter(record, key)
        if (
            not available
            or current != expected
            or _source_conflict(record, key)
            or not _reported_parameter_is_bound(record, key)
        ):
            return False
        if key == "ISPIN" and type(current) is not int:
            return False
        if key != "ISPIN" and type(current) is not bool:
            return False
    structure = _structure(record)
    atom_count = structure.get("atom_count") if isinstance(structure, Mapping) else None
    if type(atom_count) is not int or atom_count < 1:
        return False
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != atom_count:
        return False
    try:
        return all(type(item) in (int, float) and math.isfinite(float(item)) and float(item) == 1.0 for item in value)
    except OverflowError:
        return False


def _finite_numeric_zero(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(float(value)) and float(value) == 0.0
    except OverflowError:
        return False


def _verified_inactive_parameter(
    record: Mapping[str, Any], key: str, value: Any, version_state: str, version: str | None
) -> bool:
    if version_state != "supported" or _source_conflict(record, key) or not _reported_parameter_is_bound(record, key):
        return False
    if key == "IVDW":
        return _finite_numeric_zero(value)
    if key == "LUSE_VDW":
        return type(value) is bool and value is False
    if key == "EFIELD":
        return _finite_numeric_zero(value)
    if key == "LDIPOL":
        return type(value) is bool and value is False
    if key == "IDIPOL":
        enabled, available = _parameter(record, "LDIPOL")
        return (
            type(value) is int
            and value == 0
            and available
            and type(enabled) is bool
            and enabled is False
            and not _source_conflict(record, "LDIPOL")
            and _reported_parameter_is_bound(record, "LDIPOL")
        )
    if key == "I_CONSTRAINED_M":
        return type(value) is int and value == 0
    if key == "XC_C" or key in XC_SCALING_FIELDS:
        return _verified_default_pbe_xc_projection(record, version) and _xml_source_proves_scalar_one(record, key)
    if key == "MAGMOM":
        return _magmom_is_default_for_unpolarized_run(record, value)
    return False


def _ordered_potential_type_count(record: Mapping[str, Any]) -> int | None:
    """Return a type count only when every ordered structure/TITEL mapping is explicit."""
    structure = _structure(record)
    species = structure.get("species") if isinstance(structure, Mapping) else None
    metadata = record.get("potcar_metadata")
    titles = metadata.get("titel") if isinstance(metadata, Mapping) and metadata.get("status") == "ok" else None
    if (
        not isinstance(species, Sequence)
        or isinstance(species, (str, bytes))
        or not species
        or not all(type(item) is str and item in _ELEMENT_SYMBOLS for item in species)
        or not isinstance(titles, Sequence)
        or isinstance(titles, (str, bytes))
        or not titles
        or not all(type(item) is str and 0 < len(item) <= 256 for item in titles)
    ):
        return None

    ordered_groups = [species[0]]
    for symbol in species[1:]:
        if symbol != ordered_groups[-1]:
            ordered_groups.append(symbol)
    # Repeated noncontiguous elements cannot distinguish same-element potential kinds
    # from an uncertain POSCAR species boundary using the currently allowed metadata.
    if len(set(ordered_groups)) != len(ordered_groups) or len(ordered_groups) != len(titles):
        return None

    title_elements: list[str] = []
    for title in titles:
        match = _TITEL_ELEMENT_RE.fullmatch(title)
        if match is None:
            return None
        element = match.group(1)
        if element not in _ELEMENT_SYMBOLS:
            return None
        title_elements.append(element)
    if len(set(title_elements)) != len(title_elements) or title_elements != ordered_groups:
        return None
    return len(ordered_groups)
