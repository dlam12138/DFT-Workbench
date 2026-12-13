# Quantum ESPRESSO PWSCF

Use this optional read-only engine on an existing PWSCF text output. No VASP plugin or executable is required.
Use a registered workspace, a relative calculation directory, and one explicit output name. The default is
`pw.out`. Other supported names are `pwscf.out`, `qe.out`, `aiida.out`, `scf.out`, `relax.out` and `vc-relax.out`.

1. Call `qe.inspect_calculation` first. Read diagnostics, program version, electronic and ionic evidence,
   and the termination marker separately. A final SCF total can differ from an earlier BFGS optimization
   value. Keep energy and enthalpy distinct. Never substitute a previous cycle or an unmarked estimate.
   For a variable-cell criterion, supply `target_pressure_kbar` only from known input evidence. Do not assume zero.
   Check both geometry records and the optimizer energy or enthalpy. If printed site forces differ from the
   reported norm, review fixed coordinates. A large unmasked component may belong to a fixed coordinate.
2. Call `qe.read_scf` for cycles or set `view="iterations"` for electronic iterations. Iteration numbering
   restarts within each SCF cycle. Preserve the printed accuracy operator, Ry and eV units.
3. Call `qe.read_forces` for the last observed cycle or specify a 1-based `cycle_index`. Per-atom forces
   use Cartesian Ry/bohr and eV/Å. Extra decomposition blocks are excluded. Inspect force and stress
   evidence independently of geometry optimization.
4. For later pages use the last `next_offset` and `dataset_id` as `offset` and `expected_id`. Keep all
   other selection parameters unchanged. Restart at zero if the source or selection changes.

Check pseudopotentials, composition, functional, cell, k points, occupations and convergence independently.
These tools do not rank energies, establish cross-engine compatibility, parse XML, run calculations or read
pseudopotentials. Do not use band-only output to establish a self-consistent total.
