---
name: vasp-sumo-plots
description: "Use the local DFT Workbench Sumo integration for electronic/phonon bands, DOS/PDOS, optical response, band statistics and k-point generation. Choose a fixed operation from the real input and requested observable; use Origin separately for editable OPJU."
---

# Sumo scientific plotting and analysis

Resolve the registered workspace and actual relative input paths. When backend or format support is uncertain, call `sumo.capabilities` to inspect available APIs, required companions, typed schema and evidence limits. Prefer Sumo for its supported scientific plots. It never requires a material-specific tool. The historical skill name does not restrict calculator codes: use the per-operation VASP/CASTEP/Questaal matrix.

| Requested output | Workbench command / MCP name |
|---|---|
| Electronic bands, RGB/stacked projections or band + DOS | `sumo.bandplot` / `sumo_bandplot` |
| Total or element/orbital/lm/atom/spin DOS | `sumo.dosplot` / `sumo_dosplot` |
| Phonon bands, optional force-derived DOS or safe JSON overlays | `sumo.phonon_bandplot` / `sumo_phonon_bandplot` |
| Absorption, loss, real/imaginary dielectric response or refractive index | `sumo.optplot` / `sumo_optplot` |
| Band edges and effective-mass fits | `sumo.bandstats` / `sumo_bandstats` |
| New electronic/phonon k-point paths | `sumo.kgen` / `sumo_kgen` |
| Existing five VASP figures with common SCF reference and CSV contract | `sumo.plot` / `sumo_plot` |

Read the repository's `docs/SUMO_AGENT_GUIDE.md` for mode-specific mappings and fixed upstream exclusions; `tools.toml` is the unique parameter contract. Use only declared fields, no arbitrary kwargs, CLI flags, Python, external styles or absolute input paths. Backend Python is trusted local configuration, never a tool argument. Report an unavailable backend without silently installing dependencies or changing profiles.

The legacy five-figure request remains:

```json
{"workspace_id":"gaas","band_path":"7-band","dos_path":"6-dos","scf_path":"5-scf","plot_types":["band","dos","element_pdos","orbital_pdos","band_dos"]}
```

That legacy workflow uses the regular SCF XML Fermi energy crosschecked with OUTCAR. `energy_reference=explicit` requires `energy_zero_ev` and omits `scf_path`. Its real-data accepted scope remains VASP 6.5.0 GaAs, ISPIN=1 without SOC/hybrid; other cases use available typed APIs with separate evidence. New `bandplot` defaults to the upstream VBM/metal Fermi; `dosplot` uses the parsed DOS reference, `shift=false` keeps absolute energies, and explicit `zero_energy` overrides default shifting. Read the actual numeric reference in returned metadata; never subtract a reference twice or assume a sample GaAs value applies elsewhere.

Electronic combinations check structure/settings/spin/convergence and shared reference on snapshots; known conflict fails, missing evidence stays unknown. Do not apply that same-system gate to multi-material optical/phonon comparisons. Atom indices are element-local and zero-based; `O:*` expands using the real structure. Optical gap markers support typed numeric values or null/auto/guarded XML, and per-mode limits have bounded arrays. Inspect the declared schema instead of guessing parameter encodings.

`sumo.validate` / `sumo_validate` accepts the returned manifest path relative to output_root. It re-parses required images/scientific coordinates, electronic source series, analysis samples or generated k points. Numeric readback does not certify physical projection weights or scientific correctness. Keep verified, numeric_readback, scientific_status and visual_reviewed separate; inspect actual figures before visual acceptance. A sampled gap is not a full-zone search, and projections need not sum to total DOS.

Raw calculations are read-only; derived outputs belong under the configured output root. Do not read POTCAR bodies, WAVECAR, CHG/CHGCAR or LOCPOT, submit calculations or execute directory scripts. Questaal init preprocessing is disabled. Current acceptance belongs in `docs/P0_STATUS.md`; old wheels or fixture executions do not establish new scientific/host acceptance. Repository skill updates do not automatically alter installed global copies.

For combined electronic analysis, strict V2 export, Sumo plotting, and mandatory `visual_review` gate tracking on a trusted local shell, use `dftw workflow run <workspace_id> --task <task> --recipe electronic_bundle --include-sumo-plot ...` and clear the gate with `dftw workflow review` only after inspecting the rendered images.
