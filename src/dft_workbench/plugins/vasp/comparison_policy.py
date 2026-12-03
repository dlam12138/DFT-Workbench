"""Purpose-aware, conservative comparison policy for VASP calculation evidence."""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping, Sequence
from numbers import Real
from typing import Any

from .parser.outcar import is_safe_version_token

POLICY_VERSION = "vasp-comparison-r1.7"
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
_ELEMENT_SYMBOLS = frozenset(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni "
    "Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe "
    "Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg "
    "Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg "
    "Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og"
    .split()
)
_TITEL_ELEMENT_RE = re.compile(
    r"(?:PAW(?:_[A-Za-z0-9]+)*(?:\.[A-Za-z0-9]+)*|US(?:_[A-Za-z0-9]+)*)"
    r"\s+([A-Z][a-z]?)(?:_[A-Za-z0-9]+)?\s+\d{1,2}[A-Z][a-z]{2}\d{4}",
    re.ASCII,
)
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


def parameter_values_equal(key: str, left: Any, right: Any, tolerance: float = PARAMETER_TOLERANCE) -> bool:
    """Compare parameters while preserving only the verified PREC XML abbreviation."""
    if key == "PREC" and ((left == "Accurate" and right == "Accura") or (left == "Accura" and right == "Accurate")):
        return True
    return values_equal(left, right, tolerance)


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
        and re.fullmatch(r"[0-9a-f]{64}", digest, flags=re.IGNORECASE) is not None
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
    if (
        not gga_available
        or not isinstance(gga, str)
        or gga.casefold() != "pe"
        or not hybrid_available
        or type(hybrid) is not bool
        or hybrid is not False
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

    conflicts: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    allowed_variations: set[str] = set()
    differences: list[str] = []
    seen_conflicts: set[tuple[str, tuple[int, ...]]] = set()
    seen_unknowns: set[tuple[str, tuple[int, ...]]] = set()

    def add_conflict(code: str, indices: tuple[int, ...], message: str) -> None:
        token = (code, indices)
        if token not in seen_conflicts:
            seen_conflicts.add(token)
            conflicts.append({"code": code, "input_indices": list(indices), "severity": "blocking"})
            checks.append({"code": code, "status": "conflict", "input_indices": list(indices)})
        if message not in differences:
            differences.append(message)

    def add_unknown(code: str, indices: tuple[int, ...], reason: str) -> None:
        token = (code, indices)
        if token not in seen_unknowns:
            seen_unknowns.add(token)
            unknowns.append({"code": code, "input_indices": list(indices), "reason": reason})
            checks.append({"code": code, "status": "unknown", "input_indices": list(indices)})

    def add_check(code: str, status: str, indices: tuple[int, ...], **detail: Any) -> None:
        item = {"code": code, "status": status, "input_indices": list(indices)}
        if detail:
            item["detail"] = detail
        checks.append(item)

    all_indices = tuple(
        record.get("requested_index") if type(record.get("requested_index")) is int else index + 1
        for index, record in enumerate(records)
    )
    pairs = list(itertools.combinations(range(len(records)), 2))
    if len(records) < 2:
        add_unknown("readable_input_count", all_indices, "fewer_than_two_readable_inputs")
    version_states = [_version_state(record) for record in records]
    for index, (state, version) in enumerate(version_states):
        if state == "supported":
            add_check("version.branch", "supported", (all_indices[index],), version=version, source="OUTCAR")
        else:
            add_unknown("version.branch", (all_indices[index],), f"version_{state}")
    for left, right in pairs:
        left_version = version_states[left][1]
        right_version = version_states[right][1]
        if left_version is not None and right_version is not None and left_version != right_version:
            add_conflict(
                "version.mismatch", (all_indices[left], all_indices[right]), "Reported OUTCAR VASP versions differ."
            )

    def pairwise_field(
        code: str,
        getter,
        *,
        message: str,
        allowed: bool = False,
        required: bool = True,
        tolerance: float = PARAMETER_TOLERANCE,
        record_indices: Sequence[int] | None = None,
    ) -> list[tuple[int, Any]]:
        selected_indices = list(range(len(records))) if record_indices is None else list(record_indices)
        values: list[tuple[int, Any]] = []
        missing: list[int] = []
        for index in selected_indices:
            record = records[index]
            value, available = getter(record, index)
            if available and value is not None:
                values.append((index, value))
            else:
                missing.append(index)
        if missing and required:
            add_unknown(code, tuple(all_indices[index] for index in missing), "required_value_missing_or_invalid")
        value_indices = {index for index, _ in values}
        mismatches: list[tuple[int, int]] = []
        for left_index, right_index in itertools.combinations(selected_indices, 2):
            if left_index not in value_indices or right_index not in value_indices:
                continue
            left = next(value for index, value in values if index == left_index)
            right = next(value for index, value in values if index == right_index)
            equal = (
                parameter_values_equal(code.removeprefix("parameter."), left, right, tolerance)
                if code.startswith("parameter.")
                else values_equal(left, right, tolerance)
            )
            if not equal:
                mismatches.append((left_index, right_index))
        if mismatches and allowed:
            allowed_variations.add(code.removeprefix("parameter."))
            add_check(code, "allowed_variation", tuple(all_indices[index] for index in selected_indices))
        else:
            for left, right in mismatches:
                add_conflict(code, (all_indices[left], all_indices[right]), message)
        if values and not mismatches:
            add_check(code, "consistent", tuple(all_indices[index] for index in selected_indices))
        return values

    pairwise_field("composition", lambda record, _index: ((_structure(record) or {}).get("formula"), bool((_structure(record) or {}).get("formula"))), message="Chemical composition differs.")
    pairwise_field("atom_count", lambda record, _index: ((_structure(record) or {}).get("atom_count"), type((_structure(record) or {}).get("atom_count")) is int), message="Atom count differs.")
    pairwise_field("species_order", lambda record, _index: ((_structure(record) or {}).get("species"), bool((_structure(record) or {}).get("species"))), message="Ordered species mapping differs.")

    for fields in PARAMETER_GROUPS.values():
        for key in fields:
            if key in {"AEXX", "HFSCREEN", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "SAXIS", "ISPIN", "SIGMA"}:
                continue
            if key == "METAGGA":
                continue
            if purpose == "energy_ranking" and key in {"NSW", "IBRION", "ISIF"}:
                continue
            if purpose in SCAN_PURPOSES and key in {"NSW", "IBRION", "ISIF"}:
                continue
            pairwise_field(
                f"parameter.{key}",
                lambda record, _index, parameter_key=key: _parameter(record, parameter_key),
                message=f"{key} differs.",
                allowed=purpose == "encut_convergence" and key == "ENCUT",
                required=True,
            )
            for index, record in enumerate(records):
                if _source_conflict(record, key):
                    add_conflict(f"source_disagreement.{key}", (all_indices[index],), f"INCAR/XML source disagreement for {key}.")

    metagga_active_indices: list[int] = []
    metagga_inactive_indices: list[int] = []
    for index, record in enumerate(records):
        metagga, available = _parameter(record, "METAGGA")
        version_state, version = version_states[index]
        if available and isinstance(metagga, str) and metagga.strip():
            metagga_active_indices.append(index)
        elif _metagga_proven_inactive(record, version_state, version):
            metagga_inactive_indices.append(index)
            add_check(
                "applicability.METAGGA",
                "not_applicable",
                (all_indices[index],),
                parent="GGA",
                version=version,
            )
        else:
            reason = f"version_{version_state}" if version_state != "supported" else "complete_request_or_xc_selection_unverified"
            add_unknown("applicability.METAGGA", (all_indices[index],), reason)

    for active_index in metagga_active_indices:
        for inactive_index in metagga_inactive_indices:
            add_conflict(
                "parameter.METAGGA",
                (all_indices[active_index], all_indices[inactive_index]),
                "METAGGA is active for only one calculation in the comparison.",
            )
    pairwise_field(
        "parameter.METAGGA",
        lambda record, _index: _parameter(record, "METAGGA"),
        message="METAGGA differs.",
        required=False,
        record_indices=metagga_active_indices,
    )

    # Source disagreement is independent of conditional applicability and array validity.
    for key in ("LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ"):
        for index, record in enumerate(records):
            if _source_conflict(record, key):
                add_conflict(
                    f"source_disagreement.{key}",
                    (all_indices[index],),
                    f"INCAR/XML source disagreement for {key}.",
                )

    for parent, children in (("LHFCALC", ("AEXX", "HFSCREEN")), ("LDAU", ("LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ"))):
        active_supported: list[int] = []
        for index, record in enumerate(records):
            parent_value, parent_available = _parameter(record, parent)
            version_state, version = version_states[index]
            if not parent_available or type(parent_value) is not bool:
                for child in children:
                    add_unknown(f"applicability.{child}", (all_indices[index],), f"{parent}_switch_unknown")
                continue
            if version_state != "supported":
                for child in children:
                    add_unknown(f"applicability.{child}", (all_indices[index],), f"version_{version_state}")
                continue
            if parent_value is False:
                for child in children:
                    add_check(f"applicability.{child}", "not_applicable", (all_indices[index],), parent=parent, version=version)
                continue
            active_supported.append(index)

        if parent == "LHFCALC":
            for child in children:
                pairwise_field(
                    f"parameter.{child}",
                    lambda record, _index, parameter_key=child: _parameter(record, parameter_key),
                    message=f"{child} differs.",
                    required=True,
                    record_indices=active_supported,
                )
            continue

        pairwise_field(
            "parameter.LDAUTYPE",
            lambda record, _index: _parameter(record, "LDAUTYPE"),
            message="LDAUTYPE differs.",
            required=True,
            record_indices=active_supported,
        )
        supported_by_method: dict[int, list[int]] = {method: [] for method in SUPPORTED_LDAUTYPE}
        for index in active_supported:
            method, method_available = _parameter(records[index], "LDAUTYPE")
            if not method_available or type(method) is not int or method not in SUPPORTED_LDAUTYPE:
                add_unknown("unsupported_parameter.LDAUTYPE", (all_indices[index],), "policy_not_evaluated")
                for child in ("LDAUL", "LDAUU", "LDAUJ"):
                    add_unknown(f"applicability.{child}", (all_indices[index],), "LDAUTYPE_policy_not_evaluated")
                continue
            supported_by_method[method].append(index)

        for method_indices in supported_by_method.values():
            valid_indices_by_child: dict[str, list[int]] = {
                child: [] for child in ("LDAUL", "LDAUU", "LDAUJ")
            }
            for index in method_indices:
                expected_count = _ordered_potential_type_count(records[index])
                if expected_count is None:
                    add_unknown("u_array_species_mapping", (all_indices[index],), "ordered_potential_type_mapping_unavailable")
                    continue
                for child in valid_indices_by_child:
                    value, available = _parameter(records[index], child)
                    is_array = isinstance(value, Sequence) and not isinstance(value, (str, bytes))
                    if not available or not is_array or len(value) != expected_count:
                        add_unknown(f"parameter.{child}", (all_indices[index],), "ordered_array_length_or_value_unverified")
                    elif child == "LDAUL" and not all(type(item) is int for item in value):
                        add_unknown(f"parameter.{child}", (all_indices[index],), "ordered_array_value_unverified")
                    elif child != "LDAUL" and not all(_finite_number(item) for item in value):
                        add_unknown(f"parameter.{child}", (all_indices[index],), "ordered_array_value_unverified")
                    else:
                        valid_indices_by_child[child].append(index)

            for child, valid_indices in valid_indices_by_child.items():
                if len(valid_indices) < 2:
                    continue
                pairwise_field(
                    f"parameter.{child}",
                    lambda record, _index, parameter_key=child: _parameter(record, parameter_key),
                    message=f"{child} differs in ordered potential-type mapping.",
                    required=False,
                    record_indices=valid_indices,
                )

    spin_branches: list[bool | None] = []
    collinear_indices: list[int] = []
    active_noncollinear_indices: list[int] = []
    active_saxis_indices: list[int] = []
    for index, record in enumerate(records):
        lsorbit, lsorbit_known = _parameter(record, "LSORBIT")
        noncollinear, noncollinear_known = _parameter(record, "LNONCOLLINEAR")
        if (lsorbit_known and lsorbit is True) or (noncollinear_known and noncollinear is True):
            branch: bool | None = True
            active_noncollinear_indices.append(index)
        elif lsorbit_known and noncollinear_known and lsorbit is False and noncollinear is False:
            branch = False
            collinear_indices.append(index)
        else:
            branch = None
            add_unknown("applicability.spin_branch", (all_indices[index],), "spin_flags_missing_or_unrecognized")
        spin_branches.append(branch)

        saxis, saxis_available = _parameter(record, "SAXIS")
        if branch is True:
            if not saxis_available or saxis is None:
                add_unknown("parameter.SAXIS", (all_indices[index],), "active_spin_axis_missing")
            else:
                active_saxis_indices.append(index)
        elif branch is False:
            if saxis_available and saxis is not None:
                add_check("parameter.SAXIS", "reported_for_inactive_branch", (all_indices[index],))
            else:
                add_unknown("applicability.SAXIS", (all_indices[index],), "inactive_branch_not_evaluated")
        else:
            add_unknown("applicability.SAXIS", (all_indices[index],), "spin_branch_unknown")

        if branch is True:
            ispin, ispin_available = _parameter(record, "ISPIN")
            version_state, version = version_states[index]
            magmom, magmom_available = _parameter(record, "MAGMOM")
            if not ispin_available or type(ispin) is not int:
                add_unknown("spin.ISPIN_legality", (all_indices[index],), "ISPIN_missing_or_unrecognized")
            elif ispin == 2 and noncollinear is True:
                if version_state != "supported":
                    add_unknown("spin.ISPIN_MAGMOM_noncollinear", (all_indices[index],), f"version_{version_state}")
                elif version != "6.5.0":
                    add_check("spin.ISPIN_MAGMOM_noncollinear", "not_applicable", (all_indices[index],), version=version)
                elif magmom_available and magmom is not None:
                    add_conflict(
                        "spin.ISPIN_MAGMOM_noncollinear",
                        (all_indices[index],),
                        "VASP 6.5.0 does not accept ISPIN=2 with MAGMOM and LNONCOLLINEAR=true.",
                    )
                else:
                    add_unknown("spin.ISPIN_MAGMOM_noncollinear", (all_indices[index],), "MAGMOM_presence_unverified")
            if version_state != "supported":
                add_unknown("spin.version_legality", (all_indices[index],), f"version_{version_state}")

    pairwise_field(
        "parameter.ISPIN",
        lambda record, _index: _parameter(record, "ISPIN"),
        message="ISPIN differs in the collinear branch.",
        required=True,
        record_indices=collinear_indices,
    )
    for left_index, right_index in pairs:
        if spin_branches[left_index] is True and spin_branches[right_index] is True:
            add_check("parameter.ISPIN", "not_relevant_noncollinear", (all_indices[left_index], all_indices[right_index]))

    pairwise_field(
        "parameter.SAXIS",
        lambda record, _index: _parameter(record, "SAXIS"),
        message="SAXIS differs in the active noncollinear branch.",
        required=True,
        record_indices=active_saxis_indices,
    )

    sigma_required_indices: list[int] = []
    for index, record in enumerate(records):
        ismear, ismear_available = _parameter(record, "ISMEAR")
        version_state, version = version_states[index]
        if not ismear_available or type(ismear) is not int:
            add_unknown("applicability.SIGMA", (all_indices[index],), "ISMEAR_missing_or_unrecognized")
        elif version_state != "supported":
            add_unknown("applicability.SIGMA", (all_indices[index],), f"version_{version_state}")
        elif ismear not in SUPPORTED_ISMEAR:
            add_unknown("unsupported_parameter.ISMEAR", (all_indices[index],), "policy_not_evaluated")
        elif ismear in {-4, -5}:
            add_check("applicability.SIGMA", "not_applicable", (all_indices[index],), parent="ISMEAR", value=ismear, version=version)
        else:
            sigma_required_indices.append(index)
    pairwise_field(
        "parameter.SIGMA",
        lambda record, _index: _parameter(record, "SIGMA"),
        message="SIGMA differs for a supported smearing branch.",
        required=True,
        record_indices=sigma_required_indices,
    )

    for index, record in enumerate(records):
        for key in UNSUPPORTED_ACTIVE_FIELDS:
            value, available = _parameter(record, key)
            if available and value is not None:
                version_state, version = version_states[index]
                if _verified_inactive_parameter(record, key, value, version_state, version):
                    add_check(
                        f"applicability.{key}",
                        "not_applicable",
                        (all_indices[index],),
                        version=version,
                    )
                else:
                    add_unknown(f"unsupported_parameter.{key}", (all_indices[index],), "policy_not_evaluated")

    for index, record in enumerate(records):
        evidence = record.get("parameter_evidence")
        if isinstance(evidence, Mapping):
            for key, entry in evidence.items():
                if key in POLICY_FIELDS or key in UNSUPPORTED_ACTIVE_FIELDS:
                    if isinstance(entry, Mapping) and entry.get("source_agreement") == "conflict":
                        add_conflict(
                            f"source_disagreement.{key}",
                            (all_indices[index],),
                            f"INCAR/XML source disagreement for {key}.",
                        )

    if purpose == "kmesh_convergence":
        meshes = [regular_gamma_mesh(record.get("kpoints")) for record in records]
        for index, mesh in enumerate(meshes):
            if mesh is None:
                add_unknown("kpoints.regular_gamma_mesh", (all_indices[index],), "unshifted_regular_gamma_mesh_required")
            else:
                add_check("kpoints.regular_gamma_mesh", "observed", (all_indices[index],), source="KPOINTS")
        known_meshes = {tuple(mesh) for mesh in meshes if mesh is not None}
        if len(known_meshes) >= 2:
            allowed_variations.add("kmesh_dimensions")
        elif all(mesh is not None for mesh in meshes):
            add_unknown("kmesh_scan_points", all_indices, "two_distinct_kmeshes_required")
    else:
        k_values = pairwise_field(
            "kpoints.signature",
            lambda record, _index: (_kpoint_value(record), _kpoint_value(record) is not None),
            message="KPOINTS mesh/shift/weights differ.",
            allowed=purpose == "energy_ranking",
            required=True,
        )
    if purpose == "energy_ranking":
        allowed_variations.discard("kpoints.signature")
        known_indices = {index for index, _ in k_values}
        mismatch_pairs = [
            (a, b) for a, b in pairs
            if a in known_indices and b in known_indices
            and not values_equal(next(value for index, value in k_values if index == a), next(value for index, value in k_values if index == b))
        ]
        for left, right in mismatch_pairs:
            token = ("kpoints.signature", (all_indices[left], all_indices[right]))
            conflicts[:] = [item for item in conflicts if not (item["code"] == token[0] and item["input_indices"] == list(token[1]))]
            seen_conflicts.discard(token)
            add_unknown("kpoints.non_equivalent_sampling", (all_indices[left], all_indices[right]), "independent_sampling_evidence_absent")
        if mismatch_pairs:
            differences[:] = [item for item in differences if item != "KPOINTS mesh/shift/weights differ."]

    for key, code, message, tolerance in (("titel", "potential.titel", "POTCAR TITEL metadata differs.", 0.0), ("enmax", "potential.enmax", "POTCAR ENMAX metadata differs.", PARAMETER_TOLERANCE)):
        pairwise_field(code, lambda record, _index, metadata_key=key: _metadata_value(record, metadata_key), message=message, required=True, tolerance=tolerance)
    metadata_complete = bool(records) and all(
        _metadata_value(record, "titel")[1] and _metadata_value(record, "enmax")[1]
        for record in records
    )
    potential_metadata_consistent = metadata_complete and not any(item["code"] in {"potential.titel", "potential.enmax"} for item in conflicts)
    if potential_metadata_consistent:
        add_check("potential.metadata", "consistent_weak_evidence", all_indices)
    else:
        add_unknown("potential.execution_identity", all_indices, "no_public_execution_bound_potential_identity")

    for index, record in enumerate(records):
        selected_energy = (record.get("energies") or {}).get(energy_quantity)
        if not _finite_number(selected_energy):
            add_unknown(f"energy.{energy_quantity}", (all_indices[index],), "selected_energy_missing_or_invalid")
        else:
            add_check(f"energy.{energy_quantity}", "available", (all_indices[index],))
        energy_evidence = record.get("energy_evidence")
        quantity_evidence = energy_evidence.get(energy_quantity) if isinstance(energy_evidence, Mapping) else None
        alignment = quantity_evidence.get("alignment") if isinstance(quantity_evidence, Mapping) else None
        alignment_status = alignment.get("status") if isinstance(alignment, Mapping) else None
        if alignment_status in {"contradictory", "different_final_step", "unresolved"}:
            add_unknown(
                f"energy.source_alignment.{energy_quantity}",
                (all_indices[index],),
                str(alignment.get("reason") or alignment_status),
            )

    for axis in ("electronic", "ionic", "completed"):
        states = [(record.get("convergence") or {}).get(axis) if isinstance(record.get("convergence"), Mapping) else None for record in records]
        missing = [i for i, state in enumerate(states) if not isinstance(state, str) or not state]
        if missing and purpose != "settings_audit":
            add_unknown(f"state.{axis}", tuple(all_indices[i] for i in missing), "state_axis_unknown")
        if purpose != "settings_audit":
            required_states = {"electronic": {"converged"}, "ionic": {"converged", "not_applicable"}, "completed": {"converged"}}
            for index, state in enumerate(states):
                if state not in required_states[axis] and state != "not_converged":
                    add_unknown(f"state.{axis}", (all_indices[index],), "state_not_sufficient_for_scientific_purpose")
        if axis == "electronic":
            for index, state in enumerate(states):
                if state == "not_converged":
                    add_conflict("state.electronic_not_converged", (all_indices[index],), "At least one calculation is electronically not_converged.")
        for left, right in pairs:
            if states[left] is not None and states[right] is not None and states[left] != states[right]:
                if axis != "electronic" or "not_converged" in {states[left], states[right]}:
                    add_conflict(f"state.{axis}", (all_indices[left], all_indices[right]), f"{axis.capitalize()} convergence status differs.")

    scf_modes: list[str | None] = []
    for index, (value, available) in enumerate([_parameter(record, "ICHARG") for record in records]):
        if not available or type(value) is not int:
            scf_modes.append(None)
            add_unknown("scf_semantics", (all_indices[index],), "ICHARG_missing_or_unrecognized")
        elif value in {0, 1, 2}:
            scf_modes.append("self_consistent")
            add_check("scf_semantics", "self_consistent_initial_charge", (all_indices[index],))
        elif value in {10, 11, 12}:
            scf_modes.append("fixed_charge_non_scf")
            if purpose == "settings_audit":
                add_check("scf_semantics", "fixed_charge_non_scf_descriptive", (all_indices[index],))
            else:
                add_conflict("scf_semantics.non_scf", (all_indices[index],), "Fixed-charge/non-SCF energy is not accepted for this scientific purpose.")
        else:
            scf_modes.append(None)
            add_unknown("scf_semantics", (all_indices[index],), "ICHARG_branch_not_evaluated")
    for left, right in pairs:
        if scf_modes[left] is not None and scf_modes[right] is not None and scf_modes[left] != scf_modes[right]:
            add_conflict("scf_semantics", (all_indices[left], all_indices[right]), "Self-consistent and fixed-charge calculation semantics differ.")

    if purpose in SCAN_PURPOSES:
        static_states: list[bool | None] = []
        for record in records:
            nsw, nsw_known = _parameter(record, "NSW")
            ibrion, ibrion_known = _parameter(record, "IBRION")
            if (nsw_known and nsw == 0) or (ibrion_known and ibrion == -1):
                static_states.append(True)
            elif nsw_known and ibrion_known:
                static_states.append(False)
            else:
                static_states.append(None)
        if any(state is False for state in static_states):
            add_conflict("ionic_protocol.not_static", tuple(all_indices[i] for i, state in enumerate(static_states) if state is False), "A scan requires static or frozen-ion semantics.")
        if any(state is None for state in static_states):
            add_unknown("ionic_protocol.static_semantics", tuple(all_indices[i] for i, state in enumerate(static_states) if state is None), "static_or_frozen_ion_semantics_unknown")

    structures = [_structure(record) for record in records]
    if purpose == "settings_audit":
        for left, right in pairs:
            a, b = structures[left], structures[right]
            if a is None or b is None:
                add_unknown("geometry.audit", (all_indices[left], all_indices[right]), "structure_missing")
                continue
            if not values_equal(a.get("lattice"), b.get("lattice"), LATTICE_TOLERANCE_ANGSTROM):
                add_conflict("geometry.lattice", (all_indices[left], all_indices[right]), "Full lattice matrix differs.")
            if not _fractional_equal(a.get("fractional_coordinates"), b.get("fractional_coordinates")):
                add_conflict("geometry.coordinates", (all_indices[left], all_indices[right]), "Fractional coordinates differ.")
    if purpose == "lattice_scan":
        scales: list[float] = []
        for left, right in pairs:
            a, b = structures[left], structures[right]
            if a is None or b is None:
                add_unknown("geometry.lattice_scale", (all_indices[left], all_indices[right]), "structure_missing")
                continue
            species_ok = a.get("species") == b.get("species")
            fractional_ok = _fractional_equal(a.get("fractional_coordinates"), b.get("fractional_coordinates"))
            uniform, scale = _uniform_scale(a.get("lattice"), b.get("lattice"))
            if not species_ok or not fractional_ok or not uniform or scale is None:
                add_conflict("geometry.uniform_fixed_fractional", (all_indices[left], all_indices[right]), "Lattice scan requires positive uniform scaling with fixed ordered species and fractional coordinates.")
            else:
                scales.append(scale)
                allowed_variations.add("lattice_uniform_scale")
                add_check("geometry.uniform_fixed_fractional", "allowed_variation", (all_indices[left], all_indices[right]), scale=scale)
        if scales and all(abs(scale - 1.0) <= PARAMETER_TOLERANCE for scale in scales):
            add_unknown("geometry.lattice_scan_points", all_indices, "no_distinct_lattice_scale")
    elif purpose in {"encut_convergence", "kmesh_convergence"}:
        axis = "encut" if purpose == "encut_convergence" else "kmesh"
        geometry_code = f"geometry.fixed_for_{axis}"
        label = "ENCUT" if axis == "encut" else "K-mesh"
        for left, right in pairs:
            a, b = structures[left], structures[right]
            if a is None or b is None:
                add_unknown(geometry_code, (all_indices[left], all_indices[right]), "structure_missing")
            elif a.get("species") != b.get("species") or not values_equal(a.get("lattice"), b.get("lattice"), LATTICE_TOLERANCE_ANGSTROM) or not _fractional_equal(a.get("fractional_coordinates"), b.get("fractional_coordinates")):
                add_conflict(geometry_code, (all_indices[left], all_indices[right]), f"{label} scan requires fixed lattice and fractional coordinates.")
    elif purpose == "energy_ranking":
        allowed_variations.add("candidate_geometry")
        for index, structure in enumerate(structures):
            if structure is None or _matrix(structure.get("lattice")) is None or _coordinates(structure.get("fractional_coordinates")) is None:
                add_unknown("geometry.ranking", (all_indices[index],), "candidate_geometry_unavailable")

    if purpose == "encut_convergence":
        encut_values = [_parameter(record, "ENCUT") for record in records]
        known = [float(value) for value, available in encut_values if available and _finite_number(value)]
        if not records or len(known) != len(records):
            add_unknown("encut_scan_points", all_indices, "finite_encut_required")
        elif max(known) - min(known) <= PARAMETER_TOLERANCE:
            add_unknown("encut_scan_points", all_indices, "two_distinct_encut_values_required")
    if purpose == "lattice_scan" and len(records) > 1 and "lattice_uniform_scale" not in allowed_variations:
        add_unknown("lattice_scan_points", all_indices, "uniform_scale_not_observed")

    identity_values = execution_bound_potential_identities
    if identity_values is not None:
        if len(identity_values) != len(records) or any(not isinstance(value, str) or not value for value in identity_values):
            add_unknown("potential.execution_identity", all_indices, "execution_bound_identity_incomplete")
        elif any(value != identity_values[0] for value in identity_values[1:]):
            add_conflict("potential.execution_identity_conflict", all_indices, "Execution-bound potential identity differs.")
        else:
            add_check("potential.execution_identity", "consistent_strong_evidence", all_indices)

    if purpose == "energy_ranking" and identity_values is None:
        add_unknown("potential.execution_identity", all_indices, "public_r1_has_no_execution_bound_identity")

    has_blocker = bool(conflicts)
    has_unknown = bool(unknowns)
    if has_blocker:
        comparability = "not_comparable"
        evidence_grade = "INVALID_FOR_STATED_PURPOSE"
    elif purpose in SCAN_PURPOSES and potential_metadata_consistent and not has_unknown:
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
        "purpose": purpose,
        "energy_quantity": energy_quantity,
        "scan_protocol": scan_protocol,
        "checks": checks,
        "allowed_variations": sorted(allowed_variations),
        "unknowns": unknowns,
        "conflicts": conflicts,
        "differences": differences,
        "potential_metadata_consistent": potential_metadata_consistent,
    }
