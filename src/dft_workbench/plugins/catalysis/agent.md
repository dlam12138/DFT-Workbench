# Catalysis

Use `catalysis.adsorption_energy` for a clean slab, adsorbed slab and explicitly identified reference. Supply the number adsorbed per cell. For atomic H relative to half of H₂ select `half_diatomic`. Check the reference state and its spin first.

Use `catalysis.reaction_energy` for a balanced surface equation. Mark matching cells as `periodic`, isolated Gamma-only species as `isolated`. Negative integer coefficients consume reactants. Positive ones produce products. State the equation and energy definition. The answer scales with the entire written equation.

Use `catalysis.barrier` only for three specified, ordered, static states. A uniform translation or reordering of equivalent atoms does not create another state. Check `geometry.repeated_state` and `geometry.match_limit` before interpreting endpoints. Confirm a saddle independently before interpreting the candidate barriers.

All three call `vasp.audit_static_terms` and require neutral static, nonmagnetic PBE evidence. Report conflicts or missing evidence with their input indices. Never fill a withheld value by subtracting the raw energies yourself. A partial result needs a review of the weak potential identity, reference, spin, coverage, structure, vacuum and numerical convergence. No temperature or pressure corrections are included.
