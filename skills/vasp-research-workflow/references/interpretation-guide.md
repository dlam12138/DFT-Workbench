# Interpretation guide: negative results and blind spots

Use this guide before reporting any positive scientific claim from a DFT Workbench review. It documents common false positives, negative results, and structural blind spots where a plausible number or clean exit code does not establish the claimed physics.

Check the current `docs/P0_STATUS.md` in a Workbench checkout for exact VASP versions, materials, and optional backend coverage.

## 1. Completed job is not scientific convergence

- **Signal:** A Slurm job ends `COMPLETED / 0:0`, or an `OUTCAR` timing trailer exists, while `vasp.check_convergence` returns `electronic = "not_converged"`, `ionic = "not_converged"`, or `unknown` (for example, `OUTCAR` and `vasprun.xml` disagree).
- **Reality:** Scheduler termination and file completeness only record that the executable exited. Reaching `NELM` or `NSW` without meeting `EDIFF` or `EDIFFG` leaves forces, stresses, and energies unreliable.
- **Rule:** Report all three axes separately (`electronic`, `ionic`, `completion`). Consult [Troubleshooting electronic convergence](https://vasp.at/wiki/index.php/Troubleshooting_electronic_convergence) and [Structure optimization](https://vasp.at/wiki/index.php/Structure_optimization) before proposing rerun changes. Do not coerce `unknown` or `not_converged` into `converged`.

## 2. Incomparable or mixed-version total energies

- **Signal:** Raw `TOTEN` values are available for two or more directories, or a calculation finishes cleanly with a different VASP minor release, `ENCUT`, k-point grid, smearing, or pseudopotential identity.
- **Reality:** Total energy differences cancel systematic errors only when composition, reference states, runtime version, and numerical settings are strictly matched.
- **Rule:** When `vasp.compare_calculations` reports `not_comparable` or `unknown`, refuse to rank total energies or compute reaction, defect, or adsorption energies from those directories. Keep mixed-version points separate and state the exact missing or conflicting evidence.

## 3. Sampled-path band gap versus full Brillouin zone and metallic paths

- **Signal:** `electronic_structure.band_gap` or `sumo.bandstats` returns a positive gap along a high-symmetry line-mode path, or a band crosses the Fermi reference on an independent path (`KPOINTS_OPT` or zero-weight hybrid path).
- **Reality:** Line-mode sampling does not exhaustively search the full three-dimensional Brillouin zone; off-path band extrema can shrink or close the gap. Conversely, a metallic or Fermi-crossing path has no insulating band gap.
- **Rule:** Preserve `scope = "sampled_path"` whenever reporting a path-derived gap or band edge. For metallic or conflicting Fermi-reference paths, keep the band gap `unknown` or report the metallic diagnostic rather than inventing a numerical gap.

## 4. Artifact verification is not scientific or visual acceptance

- **Signal:** `data_export.validate`, `sumo.validate`, or `dftw workflow verify` reports `verified = true` with matching SHA-256 hashes and zero readback error.
- **Reality:** File verification checks bytes, schema, and readback consistency only. A valid export can still carry `status = "partial"`, scientific warnings, or `visual_reviewed = false`.
- **Rule:** Separate `verified`, `status` (`ok` / `partial` / `unknown`), `scientific_status`, and `visual_reviewed`. Never claim a figure is publication-ready until its rendered image has been inspected and any `partial` or `unknown` warnings are resolved or explicitly disclosed.

## 5. Unscreened MLIP frames and static candidate barriers

- **Signal:** Multi-step ionic trajectories exist in `OUTCAR` or `vasprun.xml`, or `catalysis.barrier` returns a numerical energy difference across three static single-point calculations.
- **Reality:** Unconverged electronic steps, `NaN`/overflow forces, missing stress tensors, or mismatched species/settings poison MLIP training sets. Likewise, three static endpoints cannot verify a reaction path or prove a first-order saddle point.
- **Rule:** Export MLIP training datasets only through `data_export.export_extxyz` with explicit cleaning gates and always inspect `rejection_counts` and warnings. Treat `catalysis.barrier` strictly as a conditional static energy difference—never as a confirmed transition state without pathway (e.g., CI-NEB/Dimer) and unique-imaginary-frequency evidence.

## Pre-conclusion checklist

Before reporting a positive result, confirm all four items explicitly:

1. **Evidence grade:** label each statement as `VASP method`, `Workbench observation`, `Inference`, or `Unverified`.
2. **Convergence axes:** list `electronic`, `ionic`, and `completion` separately, preserving `not_applicable` and `unknown`.
3. **Comparability and version scope:** state exact VASP version evidence, energy reference, and `sampled_path` or `partial` limits.
4. **Artifact and visual status:** report `verified`, `status`, and `visual_reviewed` separately; do not treat uninspected plots or gated rejections as passed.
