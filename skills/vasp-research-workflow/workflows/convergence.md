# Numerical convergence

**Source and scope.** This workflow follows public VASP Wiki pages checked on 2026-11-27 for VASP 6.5.0. The settings are method guidance, not Workbench scientific acceptance. Check the current `docs/P0_STATUS.md` for the Workbench evidence boundary. See the [reference index](../references/vasp.md).

## Define the target before scanning

Write down the quantity, units, reference state, and a tolerance that is meaningful for the research question. Converge the quantity that will be reported: energy differences, forces, stress, frequencies, adsorption energies, or another observable need not share the same tolerance.

## Build a comparable series

1. **Cutoff:** `ENCUT` is in eV. Under the usual `PREC=Normal` setup, its default is based on the largest `ENMAX` in the potential set. Starting at that value is only a first point. For calculations entering the same energy difference, use a common explicit cutoff that has been checked for the target quantity. [ENCUT](https://vasp.at/wiki/index.php/ENCUT) · [POTCAR](https://vasp.at/wiki/index.php/POTCAR) · [Energy cutoff and FFT meshes](https://vasp.at/wiki/index.php/Energy_cut_off_and_FFT_mesh)
2. **k points:** record the actual mesh, centering, and shift. `KSPACING` and `KGAMMA` generate a mesh only when a `KPOINTS` file is absent; with `KPOINTS` present they are ignored. In a volume series, inspect the actual mesh at every cell because the generated mesh can change discretely. [KPOINTS](https://vasp.at/wiki/index.php/KPOINTS) · [KSPACING](https://vasp.at/wiki/index.php/KSPACING) · [KGAMMA](https://vasp.at/wiki/index.php/KGAMMA)
3. **Occupations:** for metals, verify `ISMEAR`, `SIGMA`, and the entropy contribution. The Wiki gives `<1 meV/atom` for `abs(T*S)/NIONS` as a metal-relaxation reference, not a universal accuracy test. For an unknown or gapped system with a sparse mesh, small Gaussian broadening of `0.03–0.1 eV` is a possible starting point. Tetrahedron integration has mesh requirements; metallic forces and stress can differ from suitable finite-smearing results. [ISMEAR](https://vasp.at/wiki/index.php/ISMEAR) · [SIGMA](https://vasp.at/wiki/index.php/SIGMA) · [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique) · [Number of k points and method for smearing](https://vasp.at/wiki/index.php/Number_of_k_points_and_method_for_smearing)
4. **Cell and vacuum:** keep bulk cell scans distinct from slab thickness and vacuum scans. For surfaces, vary slab thickness and vacuum independently; if lateral size changes, record the associated coverage or periodic-image spacing change. [Volume relaxation](https://vasp.at/wiki/index.php/Volume_relaxation) · [Surfaces, thin films, and 2D materials](https://vasp.at/wiki/index.php/Surfaces,_thin_films,_and_2D_materials)

## Use Workbench evidence

- Inspect each calculation with `vasp.inspect_calculation` and `vasp.check_convergence`; keep missing and conflicting observations visible.
- For an explicitly defined cutoff or lattice scan, use `vasp.compare_calculations` with the corresponding supported purpose and inspect its `comparability`, coverage, parameter evidence, and scan points. It reports evidence; it does not return an energy ranking.
- Check that composition, structure/reference definition, potential identity, functional, magnetic state, energy definition, and the unscanned numerical settings are controlled as required by the comparison. Do not interpret a difference until the relevant settings are established as comparable.
- Recheck the selected endpoint at higher cutoff and denser k mesh. For Gaussian occupations, test the target as `SIGMA` is reduced. Keep null and unknown values as such.

The VASP Wiki's smearing examples note that forces and stress correspond to the finite-smearing free energy, so validate them directly for the intended setup. [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique)
