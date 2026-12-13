"""Dependency-free, bounded readback of operation artifacts.

Used both after rendering and on later manifest validation. A saved boolean is
never evidence: every required scientific artifact is parsed again. This checks
serialization/coordinates, not scientific correctness or image appearance.
"""

from __future__ import annotations

import json
import math
import re
import struct
import zlib

PLOTS = {"bandplot", "dosplot", "phonon_bandplot", "optplot"}
MAX_POINTS = 250_000
MAX_JSON = 64 * 1024 * 1024


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _json(path):
    _require(path.stat().st_size <= MAX_JSON, "json_size_limit")
    data = json.loads(path.read_text(encoding="utf-8"))
    budget = [2_000_000]

    def visit(value, depth=0):
        budget[0] -= 1
        _require(budget[0] >= 0 and depth <= 64, "json_structure_limit")
        if value is None or isinstance(value, (str, bool)):
            return
        if type(value) in (int, float):
            _require(_number(value), "non_finite_scientific_value")
        elif isinstance(value, list):
            for item in value:
                visit(item, depth + 1)
        elif isinstance(value, dict):
            for item in value.values():
                visit(item, depth + 1)
        else:
            raise ValueError("json_type_invalid")

    visit(data)
    _require(isinstance(data, dict), "json_root_invalid")
    return data


def _image(path):
    """Basic container readback only; does not assert visual acceptance."""
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == ".png":
        _require(raw.startswith(b"\x89PNG\r\n\x1a\n"), "png_signature_invalid")
        pos, chunks, ended = 8, [], False
        raw_view = memoryview(raw)
        while pos + 12 <= len(raw):
            size = struct.unpack(">I", raw[pos:pos + 4])[0]
            kind = raw[pos + 4:pos + 8]
            _require(size <= len(raw) - pos - 12, "png_chunk_invalid")
            crc = struct.unpack(">I", raw[pos + 8 + size:pos + 12 + size])[0]
            crc_val = zlib.crc32(kind)
            if size:
                crc_val = zlib.crc32(raw_view[pos + 8:pos + 8 + size], crc_val)
            _require((crc_val & 0xFFFFFFFF) == crc, "png_crc_invalid")
            if kind == b"IHDR":
                chunk = raw[pos + 8:pos + 8 + size]
                _require(len(chunk) == 13, "png_header_invalid")
                width, height = struct.unpack(">II", chunk[:8])
                _require(width > 0 and height > 0 and width * height <= 30_000_000, "png_dimensions_invalid")
            chunks.append(kind)
            pos += 12 + size
            if kind == b"IEND":
                ended = True
                break
        _require(ended and b"IHDR" in chunks and b"IDAT" in chunks and pos == len(raw), "png_incomplete")
    elif suffix == ".pdf":
        _require(raw.startswith(b"%PDF-") and b"%%EOF" in raw[-1024:] and re.search(rb"/Type\s*/Page\b", raw) and b"startxref" in raw, "pdf_container_invalid")
    elif suffix == ".svg":
        import xml.etree.ElementTree as ET

        _require(b"<!ENTITY" not in raw, "svg_entity_denied")
        try:
            _require(ET.fromstring(raw).tag.rsplit("}", 1)[-1] == "svg", "svg_root_invalid")
        except ET.ParseError:
            raise ValueError("svg_container_invalid") from None
    elif suffix == ".jpg":
        _require(raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9"), "jpeg_container_invalid")
    else:
        raise ValueError("image_format_invalid")


def _line_style(value):
    return "solid" if value in (None, "-", "solid") else "dashed" if value in ("--", "dashed") else str(value)


def _point_key(points):
    return tuple((round(x, 6), round(y, 6)) for x, y in points)


def source_panel(operation, parameters, channel):
    """Expected physical panel from source context and the requested layout."""
    observable = channel.get("observable")
    if operation == "bandplot" and observable in {"band", "projected_band"}:
        axis, role = 0, "electronic_band"
    elif operation == "bandplot" and observable == "dos":
        _require(bool(parameters.get("dos_file")), "source_combined_dos_not_requested")
        axis, role = 1, "electronic_dos"
    elif operation == "dosplot" and observable == "dos":
        axis = channel.get("subplot", 0) if parameters.get("subplot") else 0
        role = "electronic_dos"
    elif operation == "phonon_bandplot" and observable == "phonon_band":
        axis, role = 0, "phonon_band"
    elif operation == "phonon_bandplot" and observable == "phonon_dos":
        _require(parameters.get("dos_mode", "none") in {"compute", "file"}, "source_phonon_dos_not_requested")
        axis, role = 1, "phonon_dos"
    else:
        raise ValueError("source_observable_invalid")
    _require(type(axis) is int and 0 <= axis < 40, "source_panel_invalid")
    return {"axis": axis, "role": role, "observable": observable}


def _source_coordinates(data, reference, parameters):
    _require(reference.get("schema") == "dftw.sumo.source-series/1" and reference.get("operation") == data["operation"], "source_series_schema_invalid")
    _require(reference.get("energy_reference") == data.get("energy_reference"), "source_reference_mismatch")
    series = reference.get("series")
    _require(isinstance(series, list) and series, "source_series_missing")
    render_series = reference.get("render_series")
    if parameters.get("projection_selection"):
        _require(isinstance(render_series, list) and render_series, "projected_render_source_missing")
    rows = render_series if render_series is not None else series
    _require(isinstance(rows, list) and rows, "source_render_series_missing")
    expected, actual, point_total = {}, {}, 0
    required_keys, row_keys = set(), []
    not_applicable, coincident, panel_roles = [], [], {}
    band_endpoints, singleton_band_rows = set(), []

    def keys(points, render, panel):
        kind = render.get("kind", "line")
        geometry = _point_key(points)
        style = _line_style(render.get("linestyle")) if "linestyle" in render else None
        context = (panel["axis"], panel["role"], panel["observable"])
        if kind == "segments":
            return {(context, kind, (left, right), style) for left, right in zip(geometry, geometry[1:], strict=False)}
        sizes = render.get("sizes")
        size_key = tuple(round(value, 6) for value in sizes) if sizes is not None else None
        return {(context, kind, geometry, style, size_key)}

    for index, row in enumerate(rows):
        _require(isinstance(row, dict), "source_series_invalid")
        channel, points = row.get("channel"), row.get("points")
        _require(isinstance(channel, dict) and isinstance(points, list) and points, "source_series_invalid")
        _require(all(isinstance(pair, list) and len(pair) == 2 and all(_number(v) for v in pair) for pair in points), "source_series_non_finite")
        point_total += len(points)
        _require(point_total <= MAX_POINTS, "source_series_limit")
        render = row.get("render", {"kind": "line"})
        _require(isinstance(render, dict) and render.get("kind") in {"line", "segments", "points"}, "source_render_invalid")
        if "sizes" in render:
            _require(isinstance(render["sizes"], list) and len(render["sizes"]) == len(points) and all(_number(x) and x >= 0 for x in render["sizes"]), "source_projection_sizes_invalid")
        panel = source_panel(data["operation"], parameters, channel)
        _require(row.get("panel", panel) == panel, "source_panel_context_mismatch")
        _require(panel_roles.get(panel["axis"], panel["role"]) == panel["role"], "source_panel_role_conflict")
        panel_roles[panel["axis"]] = panel["role"]
        if "axes" in data:
            _require(panel["axis"] < len(data["axes"]), "source_panel_missing")
            _require(data["axes"][panel["axis"]].get("role", panel["role"]) == panel["role"], "plot_panel_role_mismatch")
        applicability = render.get("applicability", "required")
        observable = channel.get("observable")
        projected_segment = observable == "projected_band" and render["kind"] == "segments"
        band_line = render_series is None and observable == "band" and render["kind"] == "line"
        if (
            (band_line or (projected_segment and applicability == "required"))
            and channel.get("spin") in ("up", "down") and type(channel.get("band")) is int
        ):
            identity = (panel["axis"], observable, channel["spin"], channel["band"], _line_style(render.get("linestyle")))
            if len(points) == 1:
                # Repeated symmetry points may appear as singleton branches in the upstream path split.
                singleton_band_rows.append((index, channel, (*identity, *points[0])))
                row_keys.append(set())
                continue
            band_endpoints.update(((*identity, *points[0]), (*identity, *points[-1])))
        singleton_scatter = observable == "projected_band" and render["kind"] == "points" and "sizes" in render
        _require(
            len(points) >= 2 or singleton_scatter or (projected_segment and applicability == "outside_view"),
            "source_series_invalid",
        )
        row_set = keys(points, render, panel)
        row_keys.append(row_set)
        for key in row_set:
            expected.setdefault(key, []).append(index)
        # The normal electronic renderer retains off-window bands. They need
        # not be visibly represented, and this exception is explicit below.
        if channel.get("observable") == "band" and render_series is None:
            if max(y for _, y in points) < parameters.get("ymin", -6) or min(y for _, y in points) > parameters.get("ymax", 6):
                applicability = "outside_view"
        _require(applicability in {"required", "outside_view", "zero_weight"}, "source_applicability_invalid")
        if applicability == "outside_view":
            padding = .05 if channel.get("observable") == "projected_band" else 0
            _require(channel.get("observable") in {"band", "projected_band"} and (
                max(y for _, y in points) <= parameters.get("ymin", -6) - padding
                or min(y for _, y in points) >= parameters.get("ymax", 6) + padding
            ), "source_outside_view_claim_invalid")
        if applicability == "zero_weight":
            _require(render["kind"] == "points" and "sizes" in render and all(value == 0 for value in render["sizes"]), "source_zero_weight_claim_invalid")
        if applicability == "required":
            required_keys.update(row_set)
        else:
            not_applicable.append({"source": index, "channel": channel, "reason": applicability})
    for index, channel, endpoint in singleton_band_rows:
        _require(endpoint in band_endpoints, "source_series_invalid")
        not_applicable.append({"source": index, "channel": channel, "reason": "duplicate_band_endpoint"})
    matched = 0
    for artist in data["artists"]:
        attributes = artist["attributes"]
        render = {"kind": artist["kind"]}
        # Only compare a style/size when the canonical reader declares it.
        axis = artist.get("axis")
        _require(type(axis) is int and axis in panel_roles, "artist_panel_not_in_source")
        channel = artist.get("channel")
        _require(isinstance(channel, dict) and channel.get("observable"), "artist_observable_missing")
        # The physical axis comes from the artist; the panel role comes from
        # the canonical layout. A claimed observable must then match source
        # geometry/render requirements in that same panel.
        panel = {"axis": axis, "role": panel_roles[axis], "observable": channel["observable"]}
        candidates = keys(artist["points"], render, panel)
        selected_keys = []
        for key in candidates:
            choices = [key]
            if artist["kind"] == "segments":
                choices.insert(0, (key[0], key[1], key[2], _line_style(attributes.get("linestyle"))))
            else:
                sizes = attributes.get("sizes")
                size_key = tuple(round(value, 6) for value in sizes) if sizes is not None else None
                choices = [(key[0], key[1], key[2], _line_style(attributes.get("linestyle")), size_key),
                           (key[0], key[1], key[2], None, size_key),
                           (key[0], key[1], key[2], _line_style(attributes.get("linestyle")), None), key]
            selected = next((value for value in choices if value in expected), None)
            _require(selected is not None, "source_coordinates_or_render_mismatch")
            selected_keys.append(selected)
        for key in selected_keys:
            actual[key] = actual.get(key, 0) + 1
        matched += len(artist["points"])
    _require(required_keys.issubset(actual), "source_series_not_rendered")
    # Equal canonical geometries can legitimately overlap. One rendered path
    # covers the same visible geometry; do not require an arbitrary artist count.
    for index, row_set in enumerate(row_keys):
        peers = set().union(*(set(expected[key]) for key in row_set)) - {index}
        if peers:
            coincident.append({"source": index, "equivalent_sources": sorted(peers)[:16]})
    return {"status": "verified", "matched_points": matched, "coordinate_tolerance": 1e-6,
            "render_coverage": {"status": "complete_with_coincident_geometry" if coincident else "complete",
                                "expected_series": len(rows), "required_render_items": len(required_keys),
                                "covered_render_items": len(required_keys.intersection(actual)),
                                "not_applicable_count": len(not_applicable), "not_applicable": not_applicable[:32],
                                "coincident_source_count": len(coincident), "coincident_sources": coincident[:32],
                                "panels": [{"axis": axis, "role": role} for axis, role in sorted(panel_roles.items())],
                                "overlap_semantics": "Only the same physical panel and observable can share coincident coordinates/render attributes; independent physical channel distinguishability is not established by counting artists."}}


def _plot(path, operation, parameters, files):
    data = _json(path)
    _require(data.get("schema") == "dftw.sumo.plot-data/2" and data.get("operation") == operation, "plot_schema_invalid")
    axes, artists = data.get("axes"), data.get("artists")
    _require(isinstance(axes, list) and 1 <= len(axes) <= 40 and data.get("axes_count") == len(axes), "plot_axes_invalid")
    _require(isinstance(artists, list) and 1 <= len(artists) <= 10_000, "scientific_artists_missing")
    points = 0
    science_axes = set()
    for axis in axes:
        _require(isinstance(axis, dict) and isinstance(axis.get("units"), dict) and axis["units"], "plot_units_missing")
        for key in ("xlim", "ylim"):
            _require(isinstance(axis.get(key), list) and len(axis[key]) == 2 and all(_number(x) for x in axis[key]), "plot_limits_invalid")
    for artist in artists:
        _require(isinstance(artist, dict) and artist.get("scientific") is True and artist.get("transform") == "data", "decorative_artist_invalid")
        axis = artist.get("axis")
        _require(type(axis) is int and 0 <= axis < len(axes), "artist_axis_invalid")
        channel = artist.get("channel")
        _require(isinstance(channel, dict) and channel.get("observable"), "artist_channel_missing")
        min_points = 1 if artist.get("kind") == "points" and channel["observable"] == "projected_band" else 2
        values = artist.get("points")
        _require(isinstance(values, list) and len(values) >= min_points, "scientific_series_empty")
        _require(all(isinstance(row, list) and len(row) == 2 and all(_number(v) for v in row) for row in values), "scientific_coordinates_invalid")
        points += len(values)
        _require(points <= MAX_POINTS, "scientific_point_limit")
        attributes = artist.get("attributes")
        _require(isinstance(attributes, dict) and attributes, "artist_attributes_missing")
        colours = attributes.get("rgba", [])
        _require(isinstance(colours, list) and all(isinstance(row, list) and len(row) == 4 and all(_number(v) and 0 <= v <= 1 for v in row) for row in colours), "artist_colours_invalid")
        sizes = attributes.get("sizes", [])
        _require(isinstance(sizes, list) and all(_number(v) and v >= 0 for v in sizes), "artist_sizes_invalid")
        science_axes.add(axis)
    _require(points == data.get("point_count"), "scientific_point_count_mismatch")
    if operation == "optplot":
        modes = parameters.get("modes", ["absorption"])
        _require(len(science_axes) >= len(modes), "optical_mode_artifacts_missing")
        _require({artist["channel"].get("mode") for artist in artists} >= set(modes), "optical_channels_missing")
    source_check = data.get("source_coordinate_check")
    if operation in {"bandplot", "dosplot"}:
        reference = data.get("energy_reference")
        _require(isinstance(reference, dict) and _number(reference.get("value_eV")) and isinstance(reference.get("shifted"), bool), "energy_reference_missing")
        _require("source_data.json" in files, "source_series_file_missing")
        source_check = _source_coordinates(data, _json(files["source_data.json"]), parameters)
        observables = {artist["channel"].get("observable") for artist in artists}
        _require(("dos" in observables) if operation == "dosplot" else bool(observables & {"band", "projected_band"}), "required_observable_missing")
        if operation == "bandplot" and parameters.get("dos_file"):
            _require("dos" in observables, "combined_dos_missing")
    if operation == "phonon_bandplot":
        _require("source_data.json" in files, "phonon_source_series_missing")
        reference = _json(files["source_data.json"])
        _require(reference.get("frequency_unit") == parameters.get("units", "THz"), "phonon_source_unit_mismatch")
        _require(all(axis["units"].get("frequency") == reference["frequency_unit"] for axis in axes), "phonon_axis_unit_mismatch")
        source_check = _source_coordinates(data, reference, parameters)
    if operation == "phonon_bandplot" and parameters.get("dos_mode", "none") != "none":
        _require({artist["channel"].get("observable") for artist in artists} >= {"phonon_band", "phonon_dos"}, "phonon_dos_missing")
    return {"file": path.name, "scientific_artists": len(artists), "scientific_points": points, "scope": "scientific_artist_coordinates_and_render_attributes", "source_coordinate_check": source_check}


def _kpoint_count(path, code):
    lines = path.read_text(encoding="utf-8").splitlines()
    count = 0
    if code == "vasp":
        _require(len(lines) >= 4, "kpoints_header_missing")
        expected = int(lines[1].strip())
        _require(expected > 0 and lines[2].strip().lower().startswith(("r", "c", "k")), "kpoints_mode_invalid")
        rows = [row for row in lines[3:] if row.strip()]
        _require(len(rows) == expected, "kpoints_count_mismatch")
        for row in rows:
            values = row.split("!", 1)[0].split()
            _require(len(values) >= 3 and all(_number(float(x)) for x in values[:3]), "kpoints_coordinates_invalid")
            count += 1
    elif code == "castep":
        active = False
        for line in lines:
            text = line.strip().lower()
            if text.startswith("%block") and any(key in text for key in ("spectral_kpoint_list", "phonon_fine_kpoint_list")):
                active = True
            elif text.startswith("%endblock"):
                active = False
            elif active and text:
                values = re.split(r"[!#]", text, maxsplit=1)[0].split()
                _require(len(values) >= 3 and all(_number(float(x)) for x in values[:3]), "castep_kpoints_invalid")
                count += 1
    elif code == "questaal":
        for line in lines:
            values = line.split()
            if not values:
                continue
            if len(values) >= 7:
                _require(int(values[0]) >= 0 and all(_number(float(x)) for x in values[1:7]), "questaal_kpoints_invalid")
                count += int(values[0])
            else:
                _require(len(values) == 3 and all(_number(float(x)) for x in values), "questaal_kpoints_invalid")
                count += 1
    _require(count > 0, "kgen_scientific_points_missing")
    return count


def _analysis(path, operation, files, resolved_parameters):
    data = _json(path)
    _require(data.get("schema") == f"dftw.sumo.{operation}/1", "analysis_schema_invalid")
    if operation == "bandstats":
        gap, masses = data.get("band_gap"), data.get("effective_masses")
        _require(isinstance(gap, dict) and _number(gap.get("energy")) and gap["energy"] >= 0, "band_gap_invalid")
        reference = data.get("band_edge_reference")
        counts = None
        if "band_edge_reference" in data:
            _require(isinstance(reference, dict), "band_edge_reference_invalid")
            counts = reference.get("occupied_bands_per_spin")
            _require(
                reference.get("source") == "vasprun.xml:kpoints_opt_dos_fermi"
                and _number(reference.get("value_eV")) and _number(reference.get("primary_fermi_eV"))
                and gap["energy"] > 0 and isinstance(counts, dict) and set(counts) in ({"up"}, {"up", "down"})
                and all(type(count) is int and count > 0 for count in counts.values()),
                "band_edge_reference_invalid",
            )
        if resolved_parameters is not None:
            _require(
                isinstance(resolved_parameters, dict)
                and ("band_edge_reference" in data) == ("band_edge_reference" in resolved_parameters)
                and json.dumps(reference, sort_keys=True)
                == json.dumps(resolved_parameters.get("band_edge_reference"), sort_keys=True),
                "band_edge_reference_invalid",
            )
        _require(isinstance(masses, dict), "effective_masses_missing")
        count = 0
        for key in ("hole_data", "electron_data"):
            rows = masses.get(key)
            _require(isinstance(rows, list) and rows, "mass_family_missing")
            for row in rows:
                _require(isinstance(row, dict) and _number(row.get("effective_mass_m0")) and row["effective_mass_m0"] != 0, "effective_mass_invalid")
                energies, distances = row.get("energies_eV"), row.get("distances_1_per_angstrom")
                _require(isinstance(energies, list) and isinstance(distances, list) and len(energies) == len(distances) >= 3 and all(_number(x) for x in energies + distances), "mass_fit_samples_invalid")
                _require(type(row.get("band_id_zero_based")) is int and row["band_id_zero_based"] >= 0 and row.get("spin") in {"up", "down"}, "mass_channel_invalid")
                if counts is not None:
                    occupied = counts.get(row["spin"])
                    _require(
                        occupied is not None and (row["band_id_zero_based"] < occupied) == (key == "hole_data"),
                        "band_edge_reference_invalid",
                    )
                for name in ("start_kpoint", "end_kpoint"):
                    point = row.get(name)
                    _require(isinstance(point, dict), "mass_kpoint_missing")
                    for coords in ("fractional_coordinates", "cartesian_coordinates"):
                        _require(isinstance(point.get(coords), list) and len(point[coords]) == 3 and all(_number(x) for x in point[coords]), "mass_kpoint_invalid")
                count += 1
        return {"file": path.name, "mass_fits": count, "scope": "band_gap_and_effective_mass_fit_samples"}
    generated = data.get("generated_kpoints")
    code = data.get("code")
    _require(code in {"vasp", "castep", "questaal"} and data.get("calculation_started") is False, "kgen_metadata_invalid")
    _require(isinstance(generated, list) and generated, "generated_kpoints_missing")
    checked = []
    for entry in generated:
        _require(isinstance(entry, dict), "generated_kpoints_invalid")
        name = entry.get("file")
        _require(isinstance(name, str) and name in files, "generated_kpoints_file_missing")
        count = _kpoint_count(files[name], code)
        _require(count == entry.get("point_count"), "generated_kpoints_count_mismatch")
        checked.append({"file": name, "point_count": count})
    return {"file": path.name, "generated_kpoints": checked, "scope": "generated_coordinates_and_counts"}


def validate_artifacts(operation, files, parameters=None, *, resolved_parameters=None, require_validation=True):
    """``files`` maps guarded paths relative to one run to their resolved Paths."""
    parameters = parameters or {}
    _require(isinstance(parameters, dict), "parameters_schema_invalid")
    numeric = []
    if operation in PLOTS:
        _require("plot_data.json" in files, "plot_data_missing")
        formats = parameters.get("image_formats") or parameters.get("_server_image_formats") or [parameters.get("image_format", "pdf")]
        for suffix in formats:
            name = f"sumo_{operation}.{suffix}"
            _require(name in files, "operation_image_missing")
            _image(files[name])
        numeric.append(_plot(files["plot_data.json"], operation, parameters, files))
        for name, path in files.items():
            if name.endswith(".json") and name not in {"plot_data.json", "source_data.json", "validation.json"}:
                _json(path)
        if operation == "phonon_bandplot":
            for flag, name in (("export_json", "sumo_phonon.json"), ("export_web_json", "sumo_phonon_web.json")):
                _require(not parameters.get(flag) or name in files, "requested_phonon_export_missing")
    elif operation in {"bandstats", "kgen"}:
        _require("analysis.json" in files, "operation_analysis_missing")
        numeric.append(_analysis(files["analysis.json"], operation, files, resolved_parameters))
    else:
        raise ValueError("operation_invalid")
    if require_validation:
        _require("validation.json" in files, "validation_record_missing")
        saved = _json(files["validation.json"])
        _require(saved.get("schema") == "dftw.sumo.validation/2" and saved.get("operation") == operation, "validation_schema_invalid")
        # numeric_readback / verified in saved files are informational only.
    for name, path in files.items():
        if name.endswith((".dat", ".csv")):
            rows, columns, headers = 0, None, 0
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.startswith(("#", "!")):
                        continue
                    try:
                        values = [float(cell) for cell in re.split(r"[\s,]+", line)]
                    except ValueError:
                        headers += 1
                        _require(rows == 0 and headers <= 20, "numeric_table_header_invalid")
                        continue
                    _require(values and all(_number(value) for value in values), "numeric_table_non_finite")
                    columns = columns or len(values)
                    _require(len(values) == columns and columns <= 1024, "numeric_table_shape_invalid")
                    rows += 1
                    _require(rows <= 2_000_000, "numeric_table_row_limit")
            _require(rows > 0, "numeric_table_empty")
            numeric.append({"file": name, "rows": rows, "columns": columns, "scope": "finite_numeric_table"})
    return {"numeric_readback": True, "numeric_files": numeric, "file_count": len(files), "total_output_bytes": sum(path.stat().st_size for path in files.values()), "visual_reviewed": False if operation in PLOTS else None}
