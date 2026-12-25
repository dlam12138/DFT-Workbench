# Catalysis

Use `catalysis.adsorption_energy` for a clean slab, adsorbed slab and explicitly identified reference. Supply the number adsorbed per cell. For atomic H relative to half of H₂ select `half_diatomic`. Check the reference state and its spin first.

Use `catalysis.reaction_energy` for a balanced surface equation. Mark matching cells as `periodic`, isolated Gamma-only species as `isolated`. Negative integer coefficients consume reactants. Positive ones produce products. State the equation and energy definition. The answer scales with the entire written equation.

Use `catalysis.barrier` for three specified, ordered, static states. A uniform translation or reordering of equivalent atoms does not create another state. Check `geometry.repeated_state` and `geometry.match_limit` before interpreting endpoints. Optionally link `neb_path` (with `vasp.read_neb`) and `vibration_path` (with `vasp.read_vibrations`) to check converged CI-NEB geometry binding and unique significant imaginary mode; `transition_state_verified` is true only when both are verified with matching geometries and no conflicts or unknowns. Inspect `saddle_verification_level` and `spin_state_consistent`.

Use `catalysis.free_energy` to combine audited static electronic energies with per-term `harmonic`, `ideal_gas`, or explicit `none` thermal corrections (on-demand `thermodynamics` plugin call; fails with `PLUGIN_DEPENDENCY_MISSING` if disabled). Keep `solvation_correction_eV` null. Pass optional `low_frequency_cutoff_cm_inverse` only when Truhlar entropy flooring for low positive real modes is scientifically justified.

All four call `vasp.audit_static_terms` (default `neutral-static-pbe-v1`, opt-in `catalysis-static-pbe-v2` for collinear `ISPIN=2`, `IVDW` 0/10/11/12, dipole correction, `ISMEAR` 0/1/2, `ALGO`/`IALGO` matching, and `spin_audit`). Report conflicts or missing evidence with their input indices. Never fill a withheld value by subtracting raw energies yourself. A partial result needs a review of the weak potential identity, reference, spin, coverage, structure, vacuum and numerical convergence.
