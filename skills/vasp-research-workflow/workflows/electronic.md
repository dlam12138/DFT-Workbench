# DOS, projections, and bands

**Source and scope.** The scientific method notes and links use public VASP Wiki pages checked on 2026-11-27 for VASP 6.5.0. The Workbench real-data evidence is narrower: VASP 6.5.0 GaAs, ISPIN=1, without SOC or hybrid functionals. Other versions, materials, layouts, spin/SOC/hybrid combinations, and broader scientific applicability remain unverified by that evidence. See current `docs/P0_STATUS.md` and the [reference index](../references/vasp.md).

## Choose a calculation and analysis path

1. Establish the registered workspace and calculation-relative path. Use `vasp.read_electronic_context` and the relevant bounded reader: `vasp.read_doscar`, `vasp.read_eigenval`, or `vasp.read_procar`. These return source data and context within their declared layouts; they do not perform high-level analysis.
2. For a DOS or PDOS analysis, use `electronic_structure.dos` and record the energy reference, energy window, spin, sites/orbitals, and grouping. `LORBIT=10` and `11` provide different PAW projections; state the projection definition. A sum of selected site projections is not guaranteed to equal the total DOS. `NEDOS` controls the energy grid density; check narrow peaks and integrated DOS rather than assuming a particular value is sufficient. [NEDOS](https://vasp.at/wiki/index.php/NEDOS) · [LORBIT](https://vasp.at/wiki/index.php/LORBIT) · [DOSCAR](https://vasp.at/wiki/index.php/DOSCAR)
3. For bands, `electronic_structure.bands` requires a reciprocal line-mode `KPOINTS` path that can be checked against EIGENVAL ordering. The path can identify edges sampled on that path only; do not claim global Brillouin-zone extrema from it. State the energy zero used to align the result. [KPOINTS](https://vasp.at/wiki/index.php/KPOINTS) · [Band-structure calculation using DFT](https://vasp.at/wiki/index.php/Band-structure_calculation_using_DFT)
4. `electronic_structure.band_gap` reports sampled-path edges, not a full-zone search. `electronic_structure.d_band_center` is a derived, projection- and energy-window-dependent quantity; preserve its definition and null/reason when insufficient evidence is returned.
5. For figures, prefer Sumo: query `sumo.capabilities` when backend or input support is uncertain, then use the fixed typed operation and validate its artifacts. Use `data_export.export_electronic` for structured derived datasets and `data_export.validate` for its manifest.

## Check settings and prerequisites

- For DOS integration, use a suitable Brillouin-zone mesh. The tetrahedron method `ISMEAR=-5` requires a suitable Gamma-centered mesh with enough points to form tetrahedra; a line-mode path by itself is not such a mesh. [ISMEAR](https://vasp.at/wiki/index.php/ISMEAR) · [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique)
- `ICHARG=11` reads and fixes a charge density for supported non-self-consistent work. The preceding SCF should cover the full Brillouin zone. For d/f systems and especially DFT+U, the Wiki notes `LMAXMIX=4/6` as relevant when generating the charge-density file. VASP 6.5.0 meta-GGA bands that require kinetic-energy density use the retained regular-grid approach described by the Wiki. [ICHARG](https://vasp.at/wiki/index.php/ICHARG) · [LMAXMIX](https://vasp.at/wiki/index.php/LMAXMIX) · [CHGCAR](https://vasp.at/wiki/index.php/CHGCAR) · [Band-structure calculation using meta-GGA functionals](https://vasp.at/wiki/index.php/Band-structure_calculation_using_meta-GGA_functionals)
- This Skill and Workbench checks never open or expose CHGCAR, WAVECAR, or POTCAR body text. Refer to VASP method pages for their roles without asking the agent to inspect their contents.
- Magnetism, SOC, noncollinearity, and hybrid functionals require additional input and sampling checks. VASP 6.5.0 `LSORBIT` enables noncollinear calculations and requires suitable PAW data and `vasp_ncl`; verify `SAXIS`, symmetry, and k sampling. Hybrid band paths need the documented regular-grid exchange points and path handling; do not apply the LDA/GGA fixed-charge recipe to them. [ISPIN](https://vasp.at/wiki/index.php/ISPIN) · [MAGMOM](https://vasp.at/wiki/index.php/MAGMOM) · [LSORBIT](https://vasp.at/wiki/index.php/LSORBIT) · [LNONCOLLINEAR](https://vasp.at/wiki/index.php/LNONCOLLINEAR) · [SAXIS](https://vasp.at/wiki/index.php/SAXIS) · [LHFCALC](https://vasp.at/wiki/index.php/LHFCALC) · [Band-structure calculation using hybrid functionals](https://vasp.at/wiki/index.php/Band-structure_calculation_using_hybrid_functionals) · [KPOINTS_OPT](https://vasp.at/wiki/index.php/KPOINTS_OPT)

Before interpreting derived output, check electronic convergence and source conflicts with Workbench tools. An input request alone does not establish an executed setting. Keep the Workbench real-data boundary separate from the broader VASP methods above.

## Deterministic recipe for bundled post-processing

When combining electronic context, optional band-gap or d-band-center analysis, strict V2 export, and optional Sumo plotting on a trusted local shell, prefer the versioned recipe:

```text
dftw workflow run <workspace_id> --task <task> --recipe electronic_bundle --calculation-path <calc> --export-dataset dos --export-format csv
dftw workflow verify <workspace_id> --task <task> --verify-exports
dftw workflow review <workspace_id> --task <task> --gate visual_review --decision approved --note "<inspection summary>"
```

Including a Sumo plot always opens a `visual_review` judgment gate even when numerical readback and manifest verification succeed. Keep `visual_reviewed=false` until the actual rendered images have been inspected.
