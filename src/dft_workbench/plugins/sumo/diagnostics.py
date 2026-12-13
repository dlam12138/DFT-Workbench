"""Fixed, standard-library-only Sumo worker diagnostic allowlists."""

from __future__ import annotations

_OPERATION_FAILURES = frozenset({
    ('CALCULATION_INVALID', 'atoms_selector_invalid'),
    ('CALCULATION_INVALID', 'atoms_selector_out_of_range'),
    ('CALCULATION_INVALID', 'atoms_structure_required'),
    ('CALCULATION_INVALID', 'band_files_required'),
    ('CALCULATION_INVALID', 'band_gaps_invalid'),
    ('CALCULATION_INVALID', 'band_kpoints_opt_data_invalid'),
    ('CALCULATION_INVALID', 'band_kpoints_opt_mismatch'),
    ('CALCULATION_INVALID', 'band_kpoints_opt_missing'),
    ('CALCULATION_INVALID', 'band_kpoints_opt_projection_invalid'),
    ('CALCULATION_INVALID', 'band_kpoints_opt_projection_unsupported'),
    ('CALCULATION_INVALID', 'bandstats_metallic_path'),
    ('CALCULATION_INVALID', 'castep_dos_scissor_upstream_unsupported'),
    ('CALCULATION_INVALID', 'colour_invalid'),
    ('CALCULATION_INVALID', 'colour_limit'),
    ('CALCULATION_INVALID', 'colour_selector_duplicate'),
    ('CALCULATION_INVALID', 'colour_selector_invalid'),
    ('CALCULATION_INVALID', 'dos_code_unsupported'),
    ('CALCULATION_INVALID', 'dos_file_required'),
    ('CALCULATION_INVALID', 'dos_subplot_count_invalid'),
    ('CALCULATION_INVALID', 'electronic_band_count_incompatible'),
    ('CALCULATION_INVALID', 'electronic_hamiltonian_incompatible'),
    ('CALCULATION_INVALID', 'electronic_not_converged'),
    ('CALCULATION_INVALID', 'electronic_pseudopotential_incompatible'),
    ('CALCULATION_INVALID', 'electronic_spin_incompatible'),
    ('CALCULATION_INVALID', 'electronic_structure_incompatible'),
    ('CALCULATION_INVALID', 'electronic_vasp_version_incompatible'),
    ('CALCULATION_INVALID', 'font_not_allowed'),
    ('CALCULATION_INVALID', 'hdf5_data_limit'),
    ('CALCULATION_INVALID', 'hdf5_external_storage_denied'),
    ('CALCULATION_INVALID', 'hdf5_indirect_link_denied'),
    ('CALCULATION_INVALID', 'hdf5_object_limit'),
    ('CALCULATION_INVALID', 'hdf5_recursive_group_denied'),
    ('CALCULATION_INVALID', 'hybrid_band_kpoints_mismatch'),
    ('CALCULATION_INVALID', 'hybrid_band_path_missing'),
    ('CALCULATION_INVALID', 'hybrid_ibzkpt_vasp_only'),
    ('CALCULATION_INVALID', 'image_format_not_allowed'),
    ('CALCULATION_INVALID', 'input_key_invalid'),
    ('CALCULATION_INVALID', 'input_string_limit'),
    ('CALCULATION_INVALID', 'input_structure_limit'),
    ('CALCULATION_INVALID', 'json_object_tag_denied'),
    ('CALCULATION_INVALID', 'json_root_invalid'),
    ('CALCULATION_INVALID', 'json_size_limit'),
    ('CALCULATION_INVALID', 'kpoint_labels_invalid'),
    ('CALCULATION_INVALID', 'kpoint_labels_mismatch'),
    ('CALCULATION_INVALID', 'kpoint_path_invalid'),
    ('CALCULATION_INVALID', 'kpoints_count_mismatch'),
    ('CALCULATION_INVALID', 'matrix_shape_invalid'),
    ('CALCULATION_INVALID', 'matrix_singular'),
    ('CALCULATION_INVALID', 'matrix_value_invalid'),
    ('CALCULATION_INVALID', 'non_finite_value'),
    ('CALCULATION_INVALID', 'operation_unknown'),
    ('CALCULATION_INVALID', 'optical_code_count_mismatch'),
    ('CALCULATION_INVALID', 'optical_files_required'),
    ('CALCULATION_INVALID', 'output_type_unsupported'),
    ('CALCULATION_INVALID', 'phonon_dos_file_required'),
    ('CALCULATION_INVALID', 'phonon_dos_requires_force_data'),
    ('CALCULATION_INVALID', 'phonon_file_dos_requires_force_data'),
    ('CALCULATION_INVALID', 'phonon_force_input_missing'),
    ('CALCULATION_INVALID', 'phonon_frequency_unit_unsupported'),
    ('CALCULATION_INVALID', 'phonon_input_required'),
    ('CALCULATION_INVALID', 'phonon_kgen_code_unsupported'),
    ('CALCULATION_INVALID', 'phonon_mesh_limit'),
    ('CALCULATION_INVALID', 'phonon_overlay_bands_invalid'),
    ('CALCULATION_INVALID', 'phonon_poscar_required_for_dos'),
    ('CALCULATION_INVALID', 'phonon_qmesh_required'),
    ('CALCULATION_INVALID', 'phonon_web_requires_eigenvectors'),
    ('CALCULATION_INVALID', 'phonopy_supercell_dimension_required'),
    ('CALCULATION_INVALID', 'phonopy_supercell_matrix_not_integer'),
    ('CALCULATION_INVALID', 'plot_pixel_limit'),
    ('CALCULATION_INVALID', 'primitive_axis_conflict'),
    ('CALCULATION_INVALID', 'projected_bands_vasp_only'),
    ('CALCULATION_INVALID', 'projection_selector_invalid'),
    ('CALCULATION_INVALID', 'projection_selector_limit'),
    ('CALCULATION_INVALID', 'questaal_cwd_companion_collision'),
    ('CALCULATION_INVALID', 'questaal_multiple_band_files_upstream_unsupported'),
    ('CALCULATION_INVALID', 'questaal_preprocessing_or_structure_unsupported'),
    ('CALCULATION_INVALID', 'questaal_preprocessing_unsupported'),
    ('CALCULATION_INVALID', 'questaal_split_upstream_unsupported'),
    ('CALCULATION_INVALID', 'questaal_structure_filename_invalid'),
    ('CALCULATION_INVALID', 'rgb_projection_limit'),
    ('CALCULATION_INVALID', 'spin_channel_missing'),
    ('CALCULATION_INVALID', 'split_band_reference_incompatible'),
    ('CALCULATION_INVALID', 'structure_file_required'),
    ('CALCULATION_INVALID', 'style_not_allowed'),
    ('CALCULATION_INVALID', 'supercell_size_limit'),
    ('CALCULATION_INVALID', 'yaml_alias_denied'),
    ('CALCULATION_INVALID', 'yaml_depth_limit'),
    ('CALCULATION_INVALID', 'yaml_node_limit'),
    ('CALCULATION_INVALID', 'yaml_object_tag_denied'),
    ('CALCULATION_INVALID', 'yaml_root_invalid'),
    ('CALCULATION_INVALID', 'yaml_size_limit'),
    ('PLOT_BACKEND_UNAVAILABLE', 'phonopy_total_dos_api_incompatible'),
    ('PLOT_VERIFICATION_FAILED', 'bandstats_kpoint_readback_failed'),
    ('PLOT_VERIFICATION_FAILED', 'castep_kgen_readback_failed'),
    ('PLOT_VERIFICATION_FAILED', 'kgen_output_missing'),
    ('PLOT_VERIFICATION_FAILED', 'kgen_readback_failed'),
    ('PLOT_VERIFICATION_FAILED', 'non_finite_scientific_artist'),
    ('PLOT_VERIFICATION_FAILED', 'output_budget_exceeded'),
    ('PLOT_VERIFICATION_FAILED', 'output_root_invalid'),
    ('PLOT_VERIFICATION_FAILED', 'output_symlink_denied'),
    ('PLOT_VERIFICATION_FAILED', 'phonon_dos_shape_invalid'),
    ('PLOT_VERIFICATION_FAILED', 'plot_has_no_axes'),
    ('PLOT_VERIFICATION_FAILED', 'plot_numeric_artists_missing'),
    ('PLOT_VERIFICATION_FAILED', 'plot_point_or_artist_limit'),
    ('PLOT_VERIFICATION_FAILED', 'questaal_kgen_readback_failed'),
    ('PLOT_VERIFICATION_FAILED', 'scientific_artist_source_mismatch'),
})
_DYNAMIC_SELECTOR_FAILURES = frozenset({
    ("CALCULATION_INVALID", "atoms_selector_limit"),
    ("CALCULATION_INVALID", "elements_selector_limit"),
    ("CALCULATION_INVALID", "elements_selector_invalid"),
    ("CALCULATION_INVALID", "lm_orbitals_selector_limit"),
    ("CALCULATION_INVALID", "lm_orbitals_selector_invalid"),
    ("CALCULATION_INVALID", "projection_selector_limit"),
})
_OPERATION_FAILURES |= _DYNAMIC_SELECTOR_FAILURES

_LEGACY_FAILURES = frozenset({
    ("CALCULATION_INVALID", "invalid_calculation"),
    ("CALCULATION_INVALID", "upstream_rejected_input"),
    ("PLOT_BACKEND_FAILED", "upstream_operation_failed"),
})
_ARTIFACT_READBACK_REASONS = frozenset({
    'analysis_schema_invalid',
    'artist_attributes_missing',
    'artist_axis_invalid',
    'artist_channel_missing',
    'artist_colours_invalid',
    'artist_observable_missing',
    'artist_panel_not_in_source',
    'artist_sizes_invalid',
    'band_edge_reference_invalid',
    'band_gap_invalid',
    'castep_kpoints_invalid',
    'combined_dos_missing',
    'decorative_artist_invalid',
    'effective_mass_invalid',
    'effective_masses_missing',
    'energy_reference_missing',
    'generated_kpoints_count_mismatch',
    'generated_kpoints_file_missing',
    'generated_kpoints_invalid',
    'generated_kpoints_missing',
    'image_format_invalid',
    'jpeg_container_invalid',
    'json_type_invalid',
    'json_root_invalid',
    'json_size_limit',
    'json_structure_limit',
    'kgen_metadata_invalid',
    'kgen_scientific_points_missing',
    'kpoints_coordinates_invalid',
    'kpoints_count_mismatch',
    'kpoints_header_missing',
    'kpoints_mode_invalid',
    'mass_channel_invalid',
    'mass_family_missing',
    'mass_fit_samples_invalid',
    'mass_kpoint_invalid',
    'mass_kpoint_missing',
    'non_finite_scientific_value',
    'numeric_table_empty',
    'numeric_table_header_invalid',
    'numeric_table_non_finite',
    'numeric_table_row_limit',
    'numeric_table_shape_invalid',
    'operation_analysis_missing',
    'operation_image_missing',
    'operation_invalid',
    'optical_channels_missing',
    'optical_mode_artifacts_missing',
    'parameters_schema_invalid',
    'pdf_container_invalid',
    'phonon_axis_unit_mismatch',
    'phonon_dos_missing',
    'phonon_source_series_missing',
    'phonon_source_unit_mismatch',
    'plot_axes_invalid',
    'plot_data_missing',
    'plot_limits_invalid',
    'plot_panel_role_mismatch',
    'plot_schema_invalid',
    'plot_units_missing',
    'png_chunk_invalid',
    'png_crc_invalid',
    'png_dimensions_invalid',
    'png_header_invalid',
    'png_incomplete',
    'png_signature_invalid',
    'projected_render_source_missing',
    'questaal_kpoints_invalid',
    'requested_phonon_export_missing',
    'required_observable_missing',
    'scientific_artists_missing',
    'scientific_coordinates_invalid',
    'scientific_point_count_mismatch',
    'scientific_point_limit',
    'scientific_series_empty',
    'source_applicability_invalid',
    'source_combined_dos_not_requested',
    'source_coordinates_or_render_mismatch',
    'source_observable_invalid',
    'source_outside_view_claim_invalid',
    'source_panel_context_mismatch',
    'source_panel_invalid',
    'source_panel_missing',
    'source_panel_role_conflict',
    'source_phonon_dos_not_requested',
    'source_projection_sizes_invalid',
    'source_reference_mismatch',
    'source_render_invalid',
    'source_render_series_missing',
    'source_series_file_missing',
    'source_series_invalid',
    'source_series_limit',
    'source_series_missing',
    'source_series_non_finite',
    'source_series_not_rendered',
    'source_series_schema_invalid',
    'source_zero_weight_claim_invalid',
    'svg_container_invalid',
    'svg_entity_denied',
    'svg_root_invalid',
    'validation_record_missing',
    'validation_schema_invalid',
})
_OPERATION_FAILURES |= frozenset(
    ("PLOT_VERIFICATION_FAILED", reason)
    for reason in _ARTIFACT_READBACK_REASONS | {"artifact_readback_failed"}
)
_PROBE_ROOT_REASONS = frozenset({
    "backend_not_configured",
    "backend_probe_failed",
    "backend_probe_invalid",
    "sumo_distribution_missing",
})
_PROBE_OPERATION_REASONS = frozenset({"api_import_failed"})


def is_operation_failure(code: object, reason_code: object) -> bool:
    return type(code) is str and type(reason_code) is str and (code, reason_code) in _OPERATION_FAILURES


def safe_worker_failure(code: object, reason_code: object) -> tuple[str, str | None]:
    if type(code) is str and reason_code is None and code == "PLOT_BACKEND_UNAVAILABLE":
        return code, None
    if type(code) is str and type(reason_code) is str:
        pair = (code, reason_code)
        if pair in _OPERATION_FAILURES or pair in _LEGACY_FAILURES:
            return pair
    return "PLOT_BACKEND_FAILED", None


def is_artifact_readback_reason(value: object) -> bool:
    return type(value) is str and value in _ARTIFACT_READBACK_REASONS


def sanitize_probe_payload(value: object) -> dict:
    if type(value) is not dict:
        return {"available": False, "reason_code": "backend_probe_invalid", "operations": {}}
    result = dict(value)
    if "reason_code" in result and (
        type(result["reason_code"]) is not str or result["reason_code"] not in _PROBE_ROOT_REASONS
    ):
        result["reason_code"] = "backend_probe_failed"
        result["available"] = False
    if "operations" not in result:
        return result
    operations = result["operations"]
    if type(operations) is not dict:
        result["operations"] = {}
        result["available"] = False
        result["reason_code"] = "backend_probe_invalid"
        return result
    sanitized = {}
    for name, item in operations.items():
        if type(name) is not str:
            continue
        if type(item) is not dict:
            sanitized[name] = {"available": False, "reason_code": "api_import_failed"}
            continue
        copied = dict(item)
        if "reason_code" in copied and (
            type(copied["reason_code"]) is not str
            or copied["reason_code"] not in _PROBE_OPERATION_REASONS
        ):
            copied = {"available": False, "reason_code": "api_import_failed"}
        sanitized[name] = copied
    result["operations"] = sanitized
    return result
