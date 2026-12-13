# ADR 0010: fixed Sumo 3 public operations

- Date: 2026-11-13
- Status: accepted adapter design; frozen v3 source-level engineering acceptance is complete; scientific acceptance remains limited to P0_STATUS scope

## Context

The original `sumo.plot` adapter serves a validated VASP 6.5.0 GaAs workflow, but its
custom plotting/readback code assumes a single spin channel and does not expose phonons,
optical response, band statistics or k-point generation. Treating that local evidence
boundary as a rejection rule for every other input would hide installed Sumo 3.0.0
capabilities and force material-specific tool additions.

The model needs to select an operation from data type and intent while retaining strict
file/path, execution and output boundaries. The installed Sumo/Pymatgen/Phonopy versions
are optional scientific dependencies and must not enter the core environment by default.

## Decision

Expose six fixed commands through the existing Runtime and one `tools.toml` schema:

| Workbench command | Installed public Python function |
|---|---|
| `sumo.bandplot` | `sumo.cli.bandplot.bandplot` |
| `sumo.dosplot` | `sumo.cli.dosplot.dosplot` |
| `sumo.phonon_bandplot` | `sumo.cli.phonon_bandplot.phonon_bandplot` |
| `sumo.optplot` | `sumo.cli.optplot.optplot` |
| `sumo.bandstats` | `sumo.cli.bandstats.bandstats` |
| `sumo.kgen` | `sumo.cli.kgen.kgen` |

Add `sumo.capabilities` to report installed function signatures, adapter/API
availability, parameter disposition, code/input matrix and local evidence limits.
Capability discovery does not read user files or make scientific claims. The six
operation services use explicit parameter-to-API maps. Selectors, colors, paths,
matrices, styles and typed combinations are converted by fixed allowlisted adapters.
Future or unknown fields are not implicitly passed as kwargs.

Continue to expose `sumo.plot` and `sumo.validate`. The legacy renderer keeps the
accepted common-reference VASP path. When its preflight identifies spin-polarized,
SOC, noncollinear or hybrid inputs, it routes the request into the fixed typed Sumo
operations after shared structure, Hamiltonian and energy-reference checks. The
schema 1.0 wrapper preserves the old validation path and references schema 2.0
component manifests. It carries explicit display and scientific-status warnings.

## Operation and parameter boundaries

- **bandplot:** VASP, CASTEP and Questaal bands; VASP projections and split XML with
  matching KPOINTS; VASP/CASTEP band+DOS. CASTEP/Questaal projected bands and
  Questaal band+DOS are rejected because the installed public branch does not support
  them. Stacked spin projections remain available with a capability warning because
  Sumo 3.0.0 contains an upstream spin-handling TODO.
  For VASP SOC and noncollinear bands, a single backend `up` channel carries
  spin-summed orbital projections. The result warns about that channel label.
- **dosplot:** VASP, CASTEP and Questaal total/selected DOS using exact code-specific
  companions. Missing CASTEP `.pdos_bin` cannot satisfy a PDOS request. The adapter
  does not claim VASP-style Fermi shifting for Questaal.
- **phonon_bandplot:** Phonopy force inputs, safe precomputed `band.yaml`, safe JSON
  overlay and CASTEP `.phonon`. VASP structure/force sidecars, BORN and mesh inputs
  are collected explicitly. Computed DOS is limited to supported force-data inputs;
  phonopy 4.10.0 uses a small adapter built from public Phonopy methods.
- **optplot:** VASP and Questaal optical readers; all six upstream modes,
  per-input labels/gaps, averaging/trace, units, colors and bounded display settings.
- **bandstats:** VASP line-mode inputs; gap and effective-mass data with parabolic
  and nonparabolic options. `temperature` is excluded and reported
  `upstream_unimplemented`; metallic inputs retain the upstream failure behavior.
- **kgen:** VASP, CASTEP and Questaal structures; supported symmetry/path methods,
  custom path and labels, split control, hybrid VASP IBZKPT and CASTEP phonon path.
  Upstream `make_folders` is fixed to false to prevent source calculation-file copies.

On 2026-12-03, the VASP hybrid band preflight for `bandplot` and `bandstats` was
extended to verify the ordered zero-weight suffix and its matching explicit reciprocal
KPOINTS. This confirms that the installed reader selects path points from each original
XML.

The typed band operations also accept separate XML eigenvalues with a matching
adjacent `KPOINTS_OPT`. The worker checks the labeled reciprocal line path and its
eigenvalues before the installed reader selects them. The upstream Fermi reference
comes from the regular dataset. For a projection request the XML must report VASP
6.5.0 or later and contain the independent site-and-orbital projection table with
matching dimensions and finite, nonnegative weights. VASP 6.5.0 fixed the prior
XML projection writer. [VASP changelog](https://vasp.at/wiki/Changelog#6.5.0)
The checks and public diagnostics are documented in the [Sumo agent guide](../SUMO_AGENT_GUIDE.md).

For `bandstats` on one independent path, the primary Fermi level can cross a band
even when the path has a sampled gap at the same electronic filling. When both
datasets provide a consistent per-spin band partition, the executed electron
count agrees, and the path DOS Fermi value separates the bands, the adapter uses
that value for the path analysis. It passes the validated band structure to
Sumo's public branch and effective-mass helpers and records both Fermi
observations in the result.

All other upstream signature parameters are direct, structured-safe, adapter-aliased
or server-managed, as enumerated dynamically in `sumo.capabilities` and frozen in the
coder report's parameter-coverage matrix. Server-managed `prefix`, `directory` and
`plt` are never supplied by the model. The phonon `dos`/JSON-output parameters map to
fixed modes and server-selected filenames. CLI-only temperature behavior is not
invented.

## Execution and evidence

Resolve each explicit input and exact optional companion through WorkspaceRegistry;
record identity and hashes before/after each snapshot and worker run. Copy an allowlist
of files into a new isolated `.inputs` run, and execute the fixed worker with the
configured optional interpreter, bounded timeout and run directory as cwd. Do not
read POTCAR bodies, WAVECAR, CHG/CHGCAR or LOCPOT. Do not pass original calculation
directories to parsers that search for POTCAR. Reject path-based Matplotlib styles,
arbitrary code/CLI/kwargs, unsafe YAML/MSON, external HDF5 references, oversized or
nonfinite data, and calculation-file copying from kgen.

Operation manifests use schema 2.0 and carry backend versions, units, API mapping,
source and output hashes, completeness, numeric readback, scientific status and visual
review state. `verified` means file integrity, not scientific validity. Figures remain
`visual_reviewed=false` until a separate image inspection; statistics and kgen use a
null visual state. `sumo.validate` validates both legacy and operation manifest kinds
without re-running scientific functions.

## Consequences

- Agent tool choice follows input format and requested observable instead of a material
  allowlist. A new material or spin mode does not need a new command.
- The optional environment remains isolated; no dependency installation or config
  mutation is performed by a tool call.
- Fixture executions demonstrate that selected adapters and output checks execute;
  they do not constitute independent scientific, visual, host or security acceptance.
- Sumo and Phonopy version drift may alter signatures or numerics. Capability discovery
  exposes backend state, but only the pinned installed versions in the current report
  were checked. Independent tester/reviewer work remains a separate gate.

## Rejected alternatives

- **One generic `sumo.run(options)` tool:** rejected because arbitrary options weaken
  schema validation and allow unreviewed upstream behavior.
- **One tool per material/spin/plot variation:** rejected because intent and bounded
  parameters already express those differences.
- **Extend the core schema for arbitrary recursive objects:** unnecessary; structured
  selectors and finite flat arrays cover these APIs without a core contract change.
- **Reimplement Sumo plotting/statistics or phonon algorithms:** rejected because the
  adapter should call the installed public functions and preserve their scientific
  semantics.
- **Label upstream support as accepted science:** rejected because fixture execution,
  numerical serialization and scientific correctness are separate evidence.

## 2026-11-13 review-driven refinements

Schema 2 operation validation now requires family-specific images and scientific artist/analysis/k-point artifacts and re-parses their finite numeric structures. Electronic figures include source-coordinate series with the actual reference and are compared again on validation. Saved boolean claims are not evidence. Renderer RGBA/sizes/channels are retained; this readback does not certify physical projection weights. Decorations cannot satisfy plot readback.

Band/DOS combinations, split bands and bandstats compare snapshot structures, Hamiltonian/spin and convergence evidence. Known conflicts fail; missing evidence stays unknown. This gate does not restrict multi-material optical or phonon comparisons. Input budgets count compressed and expanded totals and enforce copying limits.

The fixed safe adapters also address installed public API behavior: explicit DOS zero overrides its otherwise conflicting default shift; CASTEP band+DOS uses paired upstream readers/plotters to preserve DOS companions/atoms/total_only; Questaal kgen uses the upstream path/writer with QuestaalInit(preprocessor=False), since the public default can auto-execute rdfile. Unsupported preprocessing is rejected. All algorithms remain in Sumo/Pymatgen/Phonopy; no installed package is patched.

The flat schema uses numeric band_gap_values or mixed band_gaps selectors (decimal/null/auto/guarded XML), per-mode decimal/null/auto axis arrays and a bounded image_formats list. Core schema is unchanged. Current-request local_evidence is unvalidated; actual executed combinations belong to the external evidence matrix. No old wheel, frozen delivery or host evidence is reused as proof of this increment.


## Current acceptance

The accepted implementation and scientific scope are maintained in [P0_STATUS](../P0_STATUS.md). This decision records the fixed operation boundary and artifact checks; it does not imply general scientific or host acceptance.
