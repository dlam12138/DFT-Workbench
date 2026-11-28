# Surfaces and adsorption

**Source and scope.** The method notes and links below use public VASP Wiki pages checked on 2026-11-27 for VASP 6.5.0. The method applies subject to the page's stated conditions; it does not imply Workbench scientific acceptance. Check the current `docs/P0_STATUS.md`. See the [reference index](../references/vasp.md).

## Model and relax the slab

Record surface orientation, both terminations, number of layers, vacuum direction and thickness, lateral cell, fixed/mobile atoms, and coverage on each side. `Selective dynamics` flags are interpreted along direct-lattice directions during relaxation, even when positions were supplied in Cartesian coordinates. `ISIF=2` keeps cell shape and volume fixed while ions may move. Test slab thickness, vacuum, and lateral size separately against the property of interest. [Surfaces, thin films, and 2D materials](https://vasp.at/wiki/index.php/Surfaces,_thin_films,_and_2D_materials) · [POSCAR](https://vasp.at/wiki/index.php/POSCAR) · [ISIF](https://vasp.at/wiki/index.php/ISIF)

## Electrostatic setup

- For a slab, choose the `IDIPOL` direction that matches the surface normal. `IDIPOL=3` is appropriate only when the third lattice vector is normal to the surface; the potential-correction geometry also has the stated orthogonality requirement. [IDIPOL](https://vasp.at/wiki/index.php/IDIPOL)
- `LDIPOL` defaults to false. When enabled, it also corrects potential and forces and requires `IDIPOL`. The Wiki recommends first preconverging orbitals because the correction can slow SCF. `DIPOL` is a reference center in direct coordinates; VASP estimates one if it is omitted. [LDIPOL](https://vasp.at/wiki/index.php/LDIPOL) · [DIPOL](https://vasp.at/wiki/index.php/DIPOL) · [Electrostatic corrections](https://vasp.at/wiki/index.php/Electrostatic_corrections)
- Symmetric, neutral slabs without a net dipole usually do not need a dipole correction. For asymmetric termination or one-sided adsorption, inspect the normal dipole and vacuum potential; the two sides may have different vacuum plateaus. Use the work-function procedure appropriate to the model. [Electrostatic corrections](https://vasp.at/wiki/index.php/Electrostatic_corrections) · [Computing the work function](https://vasp.at/wiki/index.php/Computing_the_Workfunction)

## Compare adsorption and dispersion consistently

The Wiki's Ni(111)/CO example defines adsorption energy as `E(slab+CO) - E(clean slab) - E(CO)` and recomputes the clean slab at a common cutoff. Use one explicit sign convention and normalization. Pair the adsorbed and clean slab with the same supercell, sampling, numerical settings, and compatible physical model. Separately converge an isolated reference state and keep PAW, functional, cutoff, dispersion treatment, and energy definition compatible. Differences in coverage or chemical reference state must remain explicit. [Ni 111 surface high precision](https://vasp.at/wiki/index.php/Ni_111_surface_high_precision)

If using dispersion, record method, damping, functional, and relevant linked-library support. Version matters: the Wiki notes that the new D4 API adaptation starts in VASP 6.6.0, `IVDW=15` is available from 6.6.0, and the listed `IVDW` methods are documented for finite-difference vibrational calculations without corresponding DFPT support. Do not assume those newer options apply to VASP 6.5.0. [IVDW](https://vasp.at/wiki/index.php/IVDW) · [DFT-D3](https://vasp.at/wiki/index.php/DFT-D3) · [DFT-D4](https://vasp.at/wiki/index.php/DFT-D4)

## Workbench review

Use `vasp.inspect_calculation`, `vasp.check_convergence`, and `vasp.compare_calculations` for registered read-only evidence. Compare paired structures only after recording composition, coverage, reference states, energy definition, and the parameters that differ. Do not rank energies when the comparison is not established as comparable. If this Workbench installation exposes only bounded parsers or analysis tools, do not infer that it can calculate a slab, apply a correction, or read arbitrary source files.
