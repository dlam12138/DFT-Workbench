# Verified public VASP Wiki references

**Checked 2026-11-27.** The research guidance in this package uses the public VASP Wiki pages listed here as its only external scientific source. The reviewed calculation target is VASP 6.5.0; when a Wiki page describes version-dependent behavior, use its version note rather than generalizing across versions. See [Changelog, 6.5.0](https://vasp.at/wiki/index.php/Changelog#6.5.0) and [Known issues](https://vasp.at/wiki/index.php/Known_issues).

The page list is an index, not a claim that every described feature is implemented or scientifically accepted by DFT Workbench. Workbench scope is recorded separately in the current `docs/P0_STATUS.md`.

## Relaxation, static SCF, and restart

- [Structure optimization](https://vasp.at/wiki/index.php/Structure_optimization)
- [IBRION](https://vasp.at/wiki/index.php/IBRION), [ISIF](https://vasp.at/wiki/index.php/ISIF), [NSW](https://vasp.at/wiki/index.php/NSW)
- [EDIFF](https://vasp.at/wiki/index.php/EDIFF), [EDIFFG](https://vasp.at/wiki/index.php/EDIFFG)
- [PREC](https://vasp.at/wiki/index.php/PREC), [ALGO](https://vasp.at/wiki/index.php/ALGO), [LREAL](https://vasp.at/wiki/index.php/LREAL)
- [ISMEAR](https://vasp.at/wiki/index.php/ISMEAR), [SIGMA](https://vasp.at/wiki/index.php/SIGMA), [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique)
- [CONTCAR](https://vasp.at/wiki/index.php/CONTCAR), [ISTART](https://vasp.at/wiki/index.php/ISTART), [ICHARG](https://vasp.at/wiki/index.php/ICHARG), [LWAVE](https://vasp.at/wiki/index.php/LWAVE), [LCHARG](https://vasp.at/wiki/index.php/LCHARG)
- [Restart and output files cheat sheet](https://vasp.at/wiki/index.php/Restart_and_output_files_cheat_sheet)
- [Pulay stress](https://vasp.at/wiki/index.php/Pulay_stress), [Volume relaxation](https://vasp.at/wiki/index.php/Volume_relaxation)

## Numerical convergence

- [ENCUT](https://vasp.at/wiki/index.php/ENCUT), [POTCAR](https://vasp.at/wiki/index.php/POTCAR), [Energy cutoff and FFT meshes](https://vasp.at/wiki/index.php/Energy_cut_off_and_FFT_mesh)
- [KPOINTS](https://vasp.at/wiki/index.php/KPOINTS), [KSPACING](https://vasp.at/wiki/index.php/KSPACING), [KGAMMA](https://vasp.at/wiki/index.php/KGAMMA)
- [Number of k points and method for smearing](https://vasp.at/wiki/index.php/Number_of_k_points_and_method_for_smearing)
- [ISMEAR](https://vasp.at/wiki/index.php/ISMEAR), [SIGMA](https://vasp.at/wiki/index.php/SIGMA), [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique)
- [Volume relaxation](https://vasp.at/wiki/index.php/Volume_relaxation), [Surfaces, thin films, and 2D materials](https://vasp.at/wiki/index.php/Surfaces,_thin_films,_and_2D_materials)

## Surfaces, electrostatics, dispersion, and adsorption

- [Surfaces, thin films, and 2D materials](https://vasp.at/wiki/index.php/Surfaces,_thin_films,_and_2D_materials), [POSCAR](https://vasp.at/wiki/index.php/POSCAR), [ISIF](https://vasp.at/wiki/index.php/ISIF)
- [Electrostatic corrections](https://vasp.at/wiki/index.php/Electrostatic_corrections), [IDIPOL](https://vasp.at/wiki/index.php/IDIPOL), [LDIPOL](https://vasp.at/wiki/index.php/LDIPOL), [DIPOL](https://vasp.at/wiki/index.php/DIPOL)
- [Computing the work function](https://vasp.at/wiki/index.php/Computing_the_Workfunction)
- [IVDW](https://vasp.at/wiki/index.php/IVDW), [DFT-D3](https://vasp.at/wiki/index.php/DFT-D3), [DFT-D4](https://vasp.at/wiki/index.php/DFT-D4)
- [LREAL](https://vasp.at/wiki/index.php/LREAL), [Ni 111 surface high precision](https://vasp.at/wiki/index.php/Ni_111_surface_high_precision)

## DOS, projections, bands, magnetism, and hybrid functionals

- [NEDOS](https://vasp.at/wiki/index.php/NEDOS), [EMIN](https://vasp.at/wiki/index.php/EMIN), [EMAX](https://vasp.at/wiki/index.php/EMAX), [LORBIT](https://vasp.at/wiki/index.php/LORBIT), [DOSCAR](https://vasp.at/wiki/index.php/DOSCAR)
- [ICHARG](https://vasp.at/wiki/index.php/ICHARG), [LMAXMIX](https://vasp.at/wiki/index.php/LMAXMIX), [CHGCAR](https://vasp.at/wiki/index.php/CHGCAR)
- [KPOINTS](https://vasp.at/wiki/index.php/KPOINTS), [KPOINTS_OPT](https://vasp.at/wiki/index.php/KPOINTS_OPT), [Band-structure calculation using DFT](https://vasp.at/wiki/index.php/Band-structure_calculation_using_DFT)
- [Band-structure calculation using meta-GGA functionals](https://vasp.at/wiki/index.php/Band-structure_calculation_using_meta-GGA_functionals)
- [ISPIN](https://vasp.at/wiki/index.php/ISPIN), [MAGMOM](https://vasp.at/wiki/index.php/MAGMOM), [LSORBIT](https://vasp.at/wiki/index.php/LSORBIT), [LNONCOLLINEAR](https://vasp.at/wiki/index.php/LNONCOLLINEAR), [SAXIS](https://vasp.at/wiki/index.php/SAXIS)
- [LHFCALC](https://vasp.at/wiki/index.php/LHFCALC), [Band-structure calculation using hybrid functionals](https://vasp.at/wiki/index.php/Band-structure_calculation_using_hybrid_functionals), [HFRCUT](https://vasp.at/wiki/index.php/HFRCUT)
- [ISMEAR](https://vasp.at/wiki/index.php/ISMEAR), [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique)

## Phonons, elasticity, and molecular dynamics

- [IBRION](https://vasp.at/wiki/index.php/IBRION), [ISIF](https://vasp.at/wiki/index.php/ISIF), [NFREE](https://vasp.at/wiki/index.php/NFREE), [POTIM](https://vasp.at/wiki/index.php/POTIM), [EDIFF](https://vasp.at/wiki/index.php/EDIFF)
- [Phonons from finite differences](https://vasp.at/wiki/index.php/Phonons_from_finite_differences)
- [Phonons from density-functional-perturbation theory](https://vasp.at/wiki/index.php/Phonons_from_density-functional-perturbation_theory)
- [Computing the phonon dispersion and DOS](https://vasp.at/wiki/index.php/Computing_the_phonon_dispersion_and_DOS), [LPHON_DISPERSION](https://vasp.at/wiki/index.php/LPHON_DISPERSION)
- [Molecular-dynamics calculations](https://vasp.at/wiki/index.php/Molecular-dynamics_calculations), [NSW](https://vasp.at/wiki/index.php/NSW), [SMASS](https://vasp.at/wiki/index.php/SMASS), [TEBEG](https://vasp.at/wiki/index.php/TEBEG), [TEEND](https://vasp.at/wiki/index.php/TEEND), [MDALGO](https://vasp.at/wiki/index.php/MDALGO), [CONTCAR](https://vasp.at/wiki/index.php/CONTCAR)

## Troubleshooting and output interpretation

- [Troubleshooting electronic convergence](https://vasp.at/wiki/index.php/Troubleshooting_electronic_convergence), [NELM](https://vasp.at/wiki/index.php/NELM), [ALGO](https://vasp.at/wiki/index.php/ALGO), [IALGO](https://vasp.at/wiki/index.php/IALGO)
- [OSZICAR](https://vasp.at/wiki/index.php/OSZICAR), [Terminal output](https://vasp.at/wiki/index.php/Terminal_output)
- [AMIX](https://vasp.at/wiki/index.php/AMIX), [BMIX](https://vasp.at/wiki/index.php/BMIX), [AMIX_MAG](https://vasp.at/wiki/index.php/AMIX_MAG), [BMIX_MAG](https://vasp.at/wiki/index.php/BMIX_MAG), [Charge sloshing](https://vasp.at/wiki/index.php/Charge_sloshing)
- [ISYM](https://vasp.at/wiki/index.php/ISYM), [SYMPREC](https://vasp.at/wiki/index.php/SYMPREC)
- [Structure optimization: understanding the output](https://vasp.at/wiki/index.php/Structure_optimization#Understanding_the_output_2), [CO](https://vasp.at/wiki/index.php/CO), [POTIM](https://vasp.at/wiki/index.php/POTIM)
- [POTCAR](https://vasp.at/wiki/index.php/POTCAR), [ENCUT](https://vasp.at/wiki/index.php/ENCUT)
