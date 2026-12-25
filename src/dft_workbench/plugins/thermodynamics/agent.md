# Thermodynamic corrections

Inspect `vasp.read_vibrations` first. Confirm the reported frequencies, imaginary labels, source identity, geometry, electronic convergence and extent of the Hessian. Projection fractions are diagnostic evidence. Do not infer which modes to exclude from magnitude alone.

Keep `assume_default_masses` off by default. When the OUTCAR run mass summary is absent, only use this option after independently confirming that the calculation used unmodified potential masses. Recheck projections with the same selection. State the assumption, `mass_evidence.source` and masses in the report.

Use `thermodynamics.harmonic` at an explicit temperature for fixed-geometry contributions. Include all physical modes. Specify three rigid translations only when justified. A single imaginary reaction coordinate can be identified for a candidate saddle. This does not verify the saddle.

Use `thermodynamics.ideal_gas` for one whole unwrapped isolated molecule. Check the printed masses and rigid geometry. Supply an explicit positive partial pressure in pascals, temperature in kelvin, linear or nonlinear geometry, rotational symmetry number, ground-state degeneracy and the indices of all rigid modes. Verify the ideal-gas and classical-rotation approximations independently.

Report the actual temperature, pressure, mode exclusions, `low_frequency_treatment` and model. Optional `low_frequency_cutoff_cm_inverse` (1–500 cm⁻¹) applies a Truhlar entropy floor only to positive real modes (ZPE, internal energy and heat capacity remain unclamped; zero and imaginary modes stay blocked). Withheld contributions stay unknown. A correction alone does not supply an electronic energy, solution free energy, reaction free energy or stability claim; use `catalysis.free_energy` to combine audited static and thermal terms.
