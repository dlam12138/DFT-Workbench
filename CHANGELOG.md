# Changelog

All notable changes to DFT Workbench are documented here. The project follows Semantic Versioning.

## [Unreleased]

## [0.5.2] - 2026-12-31

- Fix `vasp.read_neb` compatibility for VTST 4.2 `OUTCAR` logs (`FORCES: max atom, RMS` projection force summary and trailing version punctuation cleanup; malformed rows reset force values to `null`), and record live-cluster and public NOMAD archive acceptance closure for ADR 0032, ADR 0033, and ADR 0034.
- Update `comparison_evidence.py` / `energy_evidence.py` (`vasp-comparison-r1.10`) so `INCAR` `LREAL` requests `Auto`/`A`/`On`/`O` agree directionally with `vasprun.xml` `<parameters>` boolean `true` while keeping the `INCAR` value in `comparison_value`, and apply `effective_tolerance_eV = max(1e-5, 0.5 * printed_resolution_eV + 1e-8)` only for pairs involving 8-significant-digit scientific `OSZICAR` `E16.8` tokens (`OUTCAR` vs `vasprun.xml` stays strictly `1e-5 eV`).
- Add ADR 0035 `derived_inputs` `v1.1` (backward-compatible with `v1.0`; keeping 12 built-in plugins, 59 public tools, 24 default, 3 starter, and 37 wheel non-`.py` runtime resources): `calculation_type="freq"` finite-difference vibrations (`IBRION=5`, `NSW=1`, `NFREE=2|4`, `POTIM`, `ISYM=0`, all-frozen rejection, `freq_*` advisories), catalysis tags (`IVDW=10`, `LDIPOL`/`IDIPOL`/`DIPOL`, `MAGMOM` RLE bound to `atom_count`, `NUPDOWN`), and controlled `source_run_id` upstream fetched-run chaining (pure local verification, allowlisted staging, convergence gate, redacted `source_compute_run`, TOCTOU re-check).
- Use a well-formed empty `<modeling/>\n` placeholder for `vasprun.xml` in `tests/compute_jobs_fixtures.py` (`_complete_files`), eliminating `pymatgen` malformed-XML warnings across closed-loop compute and workflow test suites.

## [0.5.1] - 2026-12-25

- Add ADR 0031 Slurm site runtime adaptation in trusted local `compute.toml` (`mpi_launcher`, `env_setup_script`, `stack_limit`, `accounting_mode="scontrol_marker"` with atomic `dftw.exit` marker recovery and `scontrol` fallback), plus two fixes discovered during live Slurm closed-loop verification: allow `fetched -> fetched` self-loop in `workflows/policy.py` for linking multiple runs, and update `comparison_evidence.py` (`vasp-comparison-r1.9`) to accept omitted `INCAR` `LHFCALC` paired with bound XML `LHFCALC=false`.
- Add ADR 0032 catalysis static protocol v2 (`catalysis-static-pbe-v2` with `ISPIN=2`/`spin_audit`, `IVDW` in `{0, 10, 11, 12}`, dipole corrections, `ISMEAR`, and `ALGO`/`IALGO` checks), read-only `vasp.read_neb`, `catalysis.barrier` CI-NEB and unique-imaginary-mode saddle linkage, optional Truhlar low-frequency entropy floor (`low_frequency_cutoff_cm_inverse`) in `thermodynamics.harmonic`/`ideal_gas`, and `catalysis.free_energy` (12 built-in plugins / 59 public tools / 24 default / 3 starter).
- Add ADR 0033 trusted local Slurm cross-site reassignment (`dftw compute reassign`, zero new plugins/MCP tools/SSH scripts) covering schema `1.0`–`4.0`, fail-closed source-state guardrails, optional read-only `--check-site`/`--check-potcar` preflights, backward-compatible `ReassignmentLineage` and SQLite `reassignments` ledger table, and redacted read-only `reassigned_from`/`reassigned_to` projection in `compute_jobs.status`.
- Add ADR 0034 explicit multi-segment `XDATCAR` restart continuity linking (`trajectory-2`, seam classification, and controlled `deduplicate_overlap`) and intermediate-frame atom-exchange verification (`check_site_exchange` with 6-way verdict and `131,072` total pair-evaluation budget) on `structure_analysis.trajectory`. Physical time inference and diffusion-coefficient fitting remain explicitly excluded (`elapsed_time_fs=null`).

## [0.5.0] - 2026-12-23

- Switch project license from `AGPL-3.0-only` (dual-licensed) to `MIT` (`LICENSE`, `pyproject.toml`, and bilingual README).
- Restore cross-platform local host support for Windows, Linux, and macOS (ADR 0026, superseding ADR 0014): add POSIX `default_home` (`XDG_CONFIG_HOME` / `~/Library/Application Support`), `PosixProcessGroup` containment with parent-lifetime guardian, `fcntl.flock` locks, Linux `renameat2(RENAME_NOREPLACE)` / macOS `renamex_np(RENAME_EXCL)` directory publication, POSIX directory `dir_fd` pinning, POSIX skill installer (`scripts/install-skills.sh`), multi-platform smoke lock, universal `py3-none-any` wheel packaging, and Linux/macOS CI workflow.
- Harden VASP `OUTCAR`/`OSZICAR`/`vasprun.xml` readers against overflow, `NaN`, and empty force blocks discovered in public catalysis archive stress audits, and add the zero-raw-data `examples/catalysis_audit/` case study and sanitized regression tests.
- Add ADR 0027 MLIP data-governance pipeline: read-only `vasp.read_ionic_frames` (Increment 1) and gated `data_export.export_extxyz` (`mlip.vasp_extxyz` / `extxyz-1.0`, Increment 2) with explicit cleaning gates, VASP stress conversion (`-0.1 / 160.2176634`), manifest-last no-replace publication, and independent `data_export.validate` semantic readback.
- Add ADR 0028 trusted local deterministic workflows (`src/dft_workbench/workflows/`, `dftw workflow`), starting with `relax_to_static` and `electronic_bundle`, `runs/<task>/` task board with hash-chained `events.jsonl`, unified Policy Seam approval/review gates, skill consolidation, and load-bearing governance audit (`docs/LOAD_BEARING_AUDIT.md`, `tests/test_governance_audit.py`).
- Add ADR 0029 controlled derived input generation and remote POTCAR assembly: offline `derived_inputs` v1.0 recipe with dual Policy Seam gates and semantic verifier keeping `potcar_file_present=false` (Increment 1), plus `compute.toml` `potcar_libraries`, read-only `dftw compute check-potcar`, `dftw compute prepare-derived`, site-side POTCAR assembly returning metadata and SHA-256 only, and `ComputePlan`/`ResultManifest` schema `4.0` (Increment 2).
- Add ADR 0030 optional read-only `workflow_board` plugin (disabled by default; 12 built-in plugins / 57 public tools / 23 default / 3 starter / 37 wheel runtime resources) exposing `workflow_board.list` and `workflow_board.status` with frozen MCP workspace snapshot enforcement, `pause_reasons`, hash-verified event tails, and strict redaction of human notes and absolute host paths.
- Expand public `vasp-research-workflow` skill to `0.3.0` with interpretation guardrails and negative-result examples (`references/interpretation-guide.md`), BibTeX citations (`references/citation.bib`), and license/credential boundaries (`references/licenses.md`).
- Harden macOS cold-start Sumo worker probe (`plugins/sumo/worker.py`, `operation_services.py`), gate optional PDF fixtures on `pymupdf` availability (`tests/pdf_fixtures.py`), and make `tests/test_derived_compute_batch.py` POSIX paths Windows-compatible.

## [0.4.0] - 2026-12-13

- Optimize runtime startup, streaming VASP/QE readers, electronic band-gap and site-order analysis, bilingual knowledge retrieval, and Sumo artifact staging and validation; decompose heavy plugin, CLI, and Slurm modules without changing public contracts.
- Pre-warm a single standby MCP worker per server and lazy-load only the invoked tool's plugin and declared dependencies inside each worker, preserving strict one-process-per-call Windows Job Object isolation.
- Decompose `vasp/comparison_policy.py`, `electronic_structure/services.py`, `sumo/operation_services.py`, and large compute/knowledge test suites, and register strict pytest `unit`, `subprocess`, and `external_backend` markers.
- Add an optional like-element assignment check to `structure_analysis.relaxation`. Preserve file-order displacements, constraints and existing page IDs by default. Withhold tied assignments.
- Reject repeated static states after like-atom permutations and translations. Recheck the entire input set before combining energies, including optional files and same-size edits.
- Add `--with-mcp` to the synthetic Si demo. Check the site distance and validate a structure export through a second local server with no registered source workspace.
- Add optional bounded P0 file fingerprints to `vasp.scan_workspace`. Respect the configured depth even when a larger value is requested. Report skipped file sets and limit duplicate groups to checked records.
- Improve bilingual knowledge search with complete vocabulary aliases, stronger matching for long Chinese questions and a warned fallback for English prose. Restart pagination with cursor version 4. Existing indexed revisions remain readable.
- Check every indexed knowledge passage, snapshot and normalized revision. Run FTS5 integrity checks on a temporary copy. The dedicated `knowledge verify` CLI exits 1 for a completed report with failed checks. Read-only index paths now support literal percent and hash characters.
- Add 12 original workflow cards and 66 bilingual retrieval cases with an offline evaluator for source checkouts.
  Each run verifies the pinned inputs and cited passages in its own workspace.
- Export ten scientific tables from structure, trajectory, Bader, vibration and PWSCF pages with `data_export.export_table`.
  Verify CSV and JSON values independently using the adjacent V2 manifest and preserve partial evidence.
- Reuse structure, trajectory and PWSCF results within a single call. Recheck source identity between pages.
- Protect registered archives marked only by ACF.dat or a supported PWSCF filename. Validate each V2 data file
  from the same bounded bytes used for its digest and enforce the configured size limit before publishing P0 files.
- Distinguish run masses from explicitly assumed potential defaults in OUTCAR vibration and gas thermochemistry results. Keep missing mass evidence blocking by default.
- Keep the workspace directory out of pymatgen's XML non-convergence warning while retaining electronic and ionic evidence.
- Add an independent, read-only Quantum ESPRESSO engine for existing PWSCF output.
  Inspect termination, SCF history, BFGS evidence, forces and stress with `qe.inspect_calculation`,
  `qe.read_scf` and `qe.read_forces`. Variable-cell checks take an explicit pressure target.
- Read existing Bader ACF.dat tables with `vasp.read_bader` and compare them to a declared structure with `structure_analysis.bader_sites`. Leave charge transfer unspecified.
- Page saved XDATCAR frames with `vasp.read_xdatcar` and follow displacements or a site pair with `structure_analysis.trajectory`. Isolate page results from upstream cached metadata and rows.
- Inspect complete OUTCAR frequency tables with `vasp.read_vibrations`. Add optional `thermodynamics` for harmonic and isolated ideal-gas corrections with explicit mode exclusions, temperature and pressure.
- Audit neutral static VASP terms without opening POTCAR. The optional `catalysis` plugin checks chemical balance before reporting conditional adsorption energies, surface reaction energies or candidate barrier heights.
- Disable directory discovery and INCAR substitution when reading malformed numeric vectors in P0 vasprun.xml parameters.
- Read a selected POSCAR or CONTCAR with `vasp.read_structure`. Add optional `structure_analysis` for periodic distances, radial coordination and relaxation constraints. Numeric tool bounds now accept finite fractions.
- Stop assigning placeholder elements to unlabeled POSCAR and CONTCAR files. Use XML structures only when available and keep unidentified elements out of site analysis.
- Isolate the public Si demo, host acceptance inputs and test settings from a shell's `DFTW_CONFIG` override.
- Support site-only Slurm preflight before registering input sets.
- Use reported ionic settings to identify static runs with default `NSW=0` or `IBRION=-1`. Return unknown ionic convergence when conflicting execution settings leave the stage unresolved.
- Report complete legacy VASP `5.4.4` build tokens as version evidence with `unsupported` comparison status.
- Draw typed Sumo band and DOS panels side by side on a shared energy axis, with DOS density units on its own panel. Check Hamiltonian settings from pymatgen parameter mappings, including the effective VASP cutoff reported as `ENMAX`.
- Align the synthetic silicon demo's expected Sumo warnings with the Hamiltonian evidence in its XML.
- Read all three OUTCAR cell spin-magnetization components for SOC and noncollinear runs in the VASP spinor basis. Preserve the scalar field for single-value records.
- Verify archived SOC cell magnetization and standard HSE06 spin-resolved total DOS. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Page OUTCAR site spin moments in the VASP spinor basis and include the reported spin-axis Euler angles. Verify the result on a rotated-axis NiO SOC archive.
- Validate the zero-weight path and matching KPOINTS before plotting or fitting VASP hybrid bands. Verify a split HSE06 band path and spin-resolved element/orbital PDOS with real archives. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Preserve complete legacy VASP build tokens in typed Sumo version checks. Identify spin-summed spinor projections in Sumo warnings and verify the GeO SOC orbital band plot against its source XML. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Read signed VASP orbital projections through `vasp.read_electronic_context(view="spinor_projections")`. Each page preserves the printed values and spinor basis, with the executed `SAXIS` and XML identity. [Field contract](docs/DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)
- Validate the adjacent labeled `KPOINTS_OPT` path and use its separate VASP eigenvalues for Sumo band plots and band statistics. Verify silicon examples from VASP `6.3.2` and `6.4.1`. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Plot `KPOINTS_OPT` orbital weights from validated VASP 6.5.0 and newer XML, verify repeated endpoints and individual scatter points, and report a dedicated bandstats diagnostic for metallic paths. Verify both spin channels of an archived HSE06 calculation. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Verify the independent `KPOINTS_OPT` iteration thresholds in two archived HSE06 runs and reproduce the bilayer band gap and four directional effective-mass fits. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Recover band statistics for a verified independent VASP path when its occupied bands agree with the regular mesh and the path Fermi observation separates them. Verify the o-B14 mesh and path gaps and the local in-plane bilayer mass tensor. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)
- Recognize the OUTCAR kinetic-energy correction added to `EATOM` as routine output. Verify four metallic paths of bulk o-B14 on VASP 6.4.3. [Sample coverage](docs/P0_STATUS.md#v040-收口与公开归档复验)

## [0.3.1] - 2026-12-07

- Split the VASP inspection evidence, export formatting and manifest checks, knowledge benchmarks, Sumo worker adapters, and workspace layout into focused modules.
- Block energy comparisons when OUTCAR and XML disagree about the VASP version. Base OUTCAR convergence on the latest run and final iteration, report conflicting convergence sources, and return fixed diagnostic messages.
- Protect registered calculation directories on both export routes and apply the configured file-size limit when reading legacy export targets.
- Verify Slurm archives against the frozen plan and local ledger. Recover complete temporary submit receipts and retry transient Slurm accounting failures during `compute watch`.
- Apply current knowledge classifications at search time and reflect version uncertainty without altering historical citations. Restart paginated searches after catalog or withdrawal changes.
- Allow up to 1,024 rows per DOS page within the existing byte budget, and avoid constructing unused PDOS rows during full input validation.
- Fix LF checkout line endings for reproducible distribution builds.
- Retain the Windows x64 wheel and source archive by CI run attempt after verifying their manifest paths, sizes and hashes and completing both clean installation paths.
- Read electronic context from larger `vasprun.xml` files with separate limits for recognized electronic array rows and other elements. Verify the full VASP `6.4.0` IrPS₄ archive, including convergence, DOS, Ir d PDOS, d-band centers and CSV/JSON readback. [Sample coverage](docs/P0_STATUS.md#v031-真实归档验收)

## [0.3.0] - 2026-12-03

- Support the exact VASP releases `6.4.0` through `6.4.3` in addition to `6.5.0`. Keep unresolved version evidence unknown, and block mixed-version energy comparisons, convergence scans and shared Fermi references. See [P0_STATUS](docs/P0_STATUS.md) for sample coverage.
- Add source-repository VASP cards for `5.4.4`, `6.3.0`–`6.3.2`, `6.4.2`, `6.4.3` and `6.5.0`, plus topical cards covering spin, SOC, HSE06, DFT+U, dispersion, surfaces, phonons and AIMD.
- Add `convergence.analyze` for ENCUT, unshifted Γ meshes and uniform lattice scans. It checks cross-directory comparability before calculating energy differences or a local quadratic lattice fit.
- Add foreground `compute watch` for up to 20 approved Slurm jobs, with queue reasons, terminal-state checking, optional verified retrieval and retries after interrupted transfers.
- Add `compute analyze-scan` for verified local job archives, with `--watch` to follow the jobs and retrieve the results first.
- Add `compute analyze-scan --report NAME` to save convergence points, the full analysis, and the verified archive identities in one directory.
- Add `compute verify-scan-report NAME` to check a saved scan report offline, with `--verify-inputs` for local archive verification.
- Add `compute list-scan-reports` to find saved report names and summaries in the local output root.
- Read scalar OUTCAR magnetization, repeated collinear PROCAR dimension headers and line-mode KPOINTS labels in the layouts found in the archived slab calculations. Sumo verifies duplicate one-point branches against the endpoints of the matching spin band.
- Verify archived VASP `6.4.2` MnS spin DOS, Mn d-band centers and magnetization, `6.4.3` Ti₃C₂ and Ti₃C₂O₂ total DOS, and `6.4.1` Ni–TCNQ projected bands. The sample-by-sample convergence, export and plot results are in [P0_STATUS](docs/P0_STATUS.md#v030-收口验收).

## [0.2.0] - 2026-11-28

### Version

- Set the package and Runtime version to `0.2.0`; retain plugin versions and data-export V2 metadata versions for manifest compatibility.

### 2026-11-27 v0.2 workflow & onboarding increment

- Add three-zone user workspaces, zero-write setup diagnostics and Sumo configuration guidance, plus manifest-validated collection of Slurm and Sumo outputs (ADR 0016).
- Add an independently written public VASP research Skill and a manifest-driven installer with explicit cross-agent loading guidance.
- Extend Slurm retrieval with `result_set="band"` (schema 3.0; EIGENVAL and PROCAR), and add the bounded `vasp.check_stage_handoff` evidence check.
- Add a synthetic Si VASP 6.5.0-format public demo and bilingual showcase/workflow documentation; these fixtures are not real VASP calculations or scientific acceptance.
- At the time of this increment, new-site and real band-run acceptance, clean delivery rebuild, and visual review remained pending.

### Slurm DOS result retrieval

- Allow `compute_jobs.prepare` to request `result_set="dos"`, adding DOSCAR to the approved fetch list for electronic export. Existing jobs and default requests retain their seven-file result sets.

### 2026-11-27 VASP OSZICAR ACL read failure

- Return `FILE_UNREADABLE` with a Runtime event ID when permission denies inspecting or reading an existing OSZICAR for SCF or ionic energy; preserve missing/disappearing-file semantics, other read-error behavior, ionic fallbacks, and independent `inspect_calculation` data. `data_export.export` propagates the error without publishing outputs.

### 2026-11-26 Phase 3 PR 2 electronic analysis and export

- Add the optional `electronic_structure` plugin with bounded DOS/PDOS, reciprocal line-mode bands, sampled-path band-gap classification, and piecewise-linear d-band-center moments over VASP's public native-reader commands.
- Add `data_export.export_electronic` for four typed datasets, strict V2 analysis metadata, bounded no-replace publication, disk readback, and independent semantic validation. The analysis plugin is an on-demand call dependency, not a data_export hard dependency.
- Add wheel/sdist resource entries and an isolated installed-package smoke for the optional analysis plugin; preserve the starter's eight resources and three tools.
- Accept ADR 0015 for the PR 1 reader and PR 2 analysis/export boundaries. Verification and real GaAs coverage are recorded in [P0_STATUS](docs/P0_STATUS.md); no other material, VASP version, or full-zone band-edge acceptance is implied.

### 2026-11-26 Phase 3 PR 2 review fixes

- Require confirmed self-consistent ICHARG evidence for SCF Fermi references, validate per-spin band occupancy counts against the current Fermi partition, and gate derived band gaps/d-band centers on electronic convergence and MD applicability.
- Use the EIGENVAL `[0,1]` occupancy convention for every channel and report majority-policy occupancy counts with ISMEAR/SIGMA evidence.
- Block electronic exports into any raw VASP calculation directory in the workspace, including aliases, and reject oversized electronic manifests before full JSON parsing while preserving legacy manifest validation.
- Record regression and real GaAs revalidation in the Phase 3 PR 2 coder fix report and [P0_STATUS](docs/P0_STATUS.md).

### 2026-11-26 Phase 3 PR 2 review v2 fixes

- Protect incomplete raw VASP directories identified by any supported calculation filename, including OSZICAR-only directories, while allowing derived siblings.
- Stream-scan oversized manifests without relying on field order, reject duplicate JSON keys, and preserve valid large legacy V1/V2 validation.
- Bound per-k band-gap diagnostics and enforce the 192 KiB scalar response budget; harden concurrent output collision handling on Windows.
- Record the v2 regression, race, and private GaAs results in [P0_STATUS](docs/P0_STATUS.md).

### 2026-11-26 Phase 3 PR 2 review v3 fix

- Bind manifest size checks, large-manifest scanning, duplicate-key validation, and JSON decoding to one bounded byte snapshot; fail closed if the path identity or size changes during validation.
- Record the TOCTOU and growing-file regressions in [P0_STATUS](docs/P0_STATUS.md).

### 2026-11-25 Phase 3 PR 1 native VASP electronic readers

- Add read-only `vasp.read_electronic_context`, `vasp.read_doscar`, `vasp.read_eigenval`, and `vasp.read_procar` commands with bounded streaming validation, source identities, and complete-row pagination.
- Add Runtime-call-scoped, per-owner temporary storage for sparse reader indexes. Native readers use fixed file allowlists and never inspect or hash POTCAR/WAVECAR/CHG/CHGCAR/LOCPOT.
- Validate electronic convergence using the final OUTCAR EDIFF/NELM event, reconcile INCAR and execution evidence with numeric-file spin layout, and keep kpath metadata on cached continuation pages.
- Require OUTCAR/vasprun.xml execution ISPIN for numerical row views; summaries keep INCAR requests, execution evidence, and observed file layout distinct.
- Record the native-reader boundary in [ADR 0015](docs/adr/0015-electronic-structure-phase3.md). Raw-reader checks do not imply scientific acceptance.

### 2026-11-25 VASP 6.5.0 and local MinerU

- Use one exact-version set for VASP run evidence and comparison. The current target is `6.5.0`. The H and H₂ workflow demonstration covers local input examples, simulated Slurm job stages, convergence readback and manifest-verified export.
- Add optional MinerU 4.2.3 PDF ingestion through a dedicated Windows Python process with local CPU OCR. Index native and OCR text under the existing revision and citation contract with one-based page locations. See [knowledge setup](docs/KNOWLEDGE.md) and [validation scope](docs/P0_STATUS.md).

### 2026-11-25 Windows-only local host

- Restrict the local workbench host to native Windows. CLI, Python API and MCP stdio check the platform before reading configuration, creating a home or starting workers and return the stable `PLATFORM_UNSUPPORTED` error; MCP entry failures keep stdout empty even with top-level `--json`, while ordinary `--json` commands still emit a JSON error. See [ADR 0014](docs/adr/0014-windows-host-only.md).
- Remove unused local POSIX fallbacks: the MCP worker parent-liveness pipe/watcher, `start_new_session`/`killpg`, the `fcntl` branch of the compute-settings lock, Linux default home selection, the per-file/manifest-last fallback for Windows compute-result publication, and `scripts/install-skills.sh`. Windows Job Objects, `msvcrt` locking with revision checks, and same-volume `os.rename` no-replace publication remain.
- Use `DFTW_HOME`, then `%APPDATA%\dft-workbench`, then `Path.home()/AppData/Roaming/dft-workbench` as default home; a missing `APPDATA` does not fall back to `~/.config`.
- Add the `Operating System :: Microsoft :: Windows` classifier and a fixed-Hatchling wheel build hook that tags standard release wheels with the build interpreter's Windows platform (for example `py3-none-win_amd64`). Non-Windows standard builds fail early, editable installs remain available for Windows development, and the locked delivery script asserts CPython 3.13 on Windows x64. At that point, product SemVer remained `0.1.0`.
- Preserve remote POSIX/Bash Slurm scripts, LF line endings, remote paths and OpenSSH behavior; archive/manifest POSIX-style syntax, strict V2 per-file no-replace export, starter no-replace commit and all path/platform guards are unchanged.

### 2026-11-25 P0 delivery candidate and Slurm scope

- Record the F01–F05 P0 remediation in product documentation: finite parameter and declaration validation, fixed-field audit with safe MCP/worker diagnostics, benchmark metric 2.0 with explicit denominators and run identity, purpose-aware comparison evidence, and `manifest-last-no-replace-v1` data-export publication with V1 read compatibility. The five acceptance summaries and their boundaries now live in [P0_STATUS](docs/P0_STATUS.md); the publication decision is [ADR 0012](docs/adr/0012-data-export-publication.md).
- Fix OUTCAR version evidence to read only line-start run headers, so documentation, copyright and compatibility references in the body no longer produce false `unrecognized` or conflicting versions. All 30 private GaAs VASP 6.5.0 OUTCARs now report only `6.5.0`; malformed or byte-glued headers and CR-only multi-header files remain fail-closed.
- Record the existing optional Slurm workflow in the then-unreleased line: desktop `dftw compute settings`, read-only `dftw compute check`, per-job approval, SSH submission/query/retrieval, and local job state. Live acceptance at the time covered one VASP static SCF job on a single Slurm site; current evidence and limits are summarized in [P0_STATUS](docs/P0_STATUS.md) and [COMPUTE_JOBS](docs/COMPUTE_JOBS.md).
- At that point, product SemVer remained `0.1.0`, with each artifact identified by its actual Git commit and build hash. Package, scientific, host-UI and visual acceptance remain tracked by their separate records.

### 2026-11-14 Agent-Native documentation

- Add explicit path/task reading rules, eight scoped module development guides under `docs/agents/`, a public API index, contributing and repeatable read-only documentation/architecture checks.
- Add Agent/Skill discovery evidence and limits, a checkout-only Claude import pointer, an ADR index and ADR 0011 explaining the layout within the existing package resource allowlist.
- Extend architecture/dependency flows and document the existing logging/output-race limits; align the knowledge unavailable-revision status and stale VASP validation wording with current code/evidence.
- Preserve existing runtime/API/build behavior, historical ADRs and acceptance identities. The dated documentation report records actual checks; no new release, scientific scope, installed-skill synchronization or host/LLM acceptance is implied.

### 2026-11-13 Sumo public-operation adapter

- Repair snapshot electronic compatibility/reference checks, element-local atom wildcard expansion, strict selector/color parsing, compressed/expanded budgets and operation-specific independent artifact readback. Retain source-series coordinates and rendered projection attributes without claiming projection physics acceptance.
- Support optical numeric/null/auto/guarded-XML gaps, per-mode limits and multiple image formats; fix public spin mapping, CASTEP combined DOS companions/selectors, and explicitly disable Questaal rdfile preprocessing.

- Add `sumo.capabilities` and fixed typed tools for the installed Sumo 3.0.0 `bandplot`, `dosplot`, `phonon_bandplot`, `optplot`, `bandstats` and `kgen` Python APIs. Parameter coverage is reported from the backend signatures; `bandstats.temperature` remains excluded because upstream does not implement it, and `kgen.make_folders` is fixed off to prevent copying calculation files.
- Guard explicit and exact-name companion inputs with WorkspaceRegistry, immutable per-run snapshots, source identity/hash checks and isolated workers. Add schema 2.0 operation manifests with file hashes, numeric readback, backend versions and separate scientific/visual status.
- Add safe YAML/JSON/HDF5 checks, bounded plot output, phonopy 4.10 public-method compatibility, VASP/CASTEP/Questaal format dispatch, and code-specific kgen readback.
- Keep legacy `sumo.plot` / `sumo.validate`; route spin-polarized, SOC, noncollinear and hybrid legacy inputs through the typed operation APIs with an explicit shared reference and interpretation warnings.
- Add focused service tests and update the Sumo workflow, security model, Agent guidance and operation ADR. Fixture and self-check evidence covered the adapter; independent scientific, visual, tester and reviewer acceptance remained separate.

### 2026-11-13 consistency and delivery increment

- Document current-state acceptance once in [P0_STATUS](docs/P0_STATUS.md); retain previous mixed status/test records under `docs/history/` and separate historical designs from implemented contracts.
- Document immutable knowledge identity (document/raw hash/full policy/final text hash), latest-success current state, fail-closed withdrawal/restore, immutable historical citations and dual applicability filtering.
- Add a local starter protocol and [reproducible delivery guide](docs/DELIVERY.md): self-owned cards/vocabulary only, fresh empty home, explicit package resource allowlist, fixed build dependencies, reproducibility and source-external install gates. The frozen candidate passed independent reproducibility, archive/resource audit and two source-external core/MCP/starter install paths; exact results and limitations are maintained in the status matrix.
- Record the starter filesystem requirement (same-volume hard-link no-replace publication; NTFS tested) and safe recovery boundary for partial writes or foreign changes. Runtime assets use an explicit 13-file allowlist alongside the eight starter inputs.
- Keep final artifact identity and validation in an external release manifest and completion record; candidate evidence did not certify the documentation-updated final package, and no final artifact hash was embedded in bundled docs.
- Preserve the accepted stage 2 Windows MCP/installed-host evidence and its direct-call, cancellation, reconnection and scientific limitations. No commit, publication, production corpus migration, global configuration or installed-skill synchronization is implied.

### 2026-11-08–10 increments (previously unreleased)

The following dated development/validation records describe their original runs. Current acceptance is maintained in P0_STATUS; earlier corpus or test counts are not refreshed here.

### Added

- Knowledge corpus expansion: 81 registered sources (74 fetched/parsed, 7 link-only), including 29 additional VASP Wiki parameter pages, 3 method/topic pages, 5 software documentation pages (Sumo, pymatgen/Phonopy, atomate2) and a corrected GaAs report. 726 current passages; 0 fetch/parse failures; one document withdrawn with a tombstone.
- Offline OCR for scanned PDF pages: fixed RapidOCR/ONNX worker with locally installed models, native-text-first policy, per-page method/confidence/engine/image metadata, bounded pages/DPI/time/text, explicit `KNOWLEDGE_OCR_UNAVAILABLE`/warnings, and OCR warnings in search/read. Model and wheel hashes are recorded and included in the revision identity.
- Revision identity now covers parser/chunker/tokenizer/OCR policy and model manifest (`pipeline_fingerprint`); parser or model upgrades create new revisions instead of rewriting existing chunk ids. Old revisions remain readable with `stale=true`.
- Catalog entries can be withdrawn (`withdrawn`, `withdrawn_reason`, `superseded_by`); `gaas-sumo-evaluation` is withdrawn and `gaas-sumo-reviewed` is the current evidence.
- Evaluation set expanded to 121 annotated queries (109 answerable, 12 no-answer) with strict `recall_at_5_answerable`, `mrr_answerable`, `no_answer_accuracy`, `hit_rate` and `forbidden_hits` (withdrawn-document leak check).
- 47 knowledge tests covering OCR fixtures (native, mixed, scanned, Chinese scan), blank/timeout/missing-manifest cases, page/character/pixel limits, missing/mismatched models, bad PDFs, immutable revision ids, writer lock ownership/recovery and withdrawn documents.

### Changed

- `knowledge.fetch`, `knowledge.tombstone` and `knowledge.rebuild` now share one re-entrant writer lock, so state writes and generation publishing are covered by the same single-writer guarantee.
- Search adds a parameter-anchored OR fallback for long natural-language queries and keeps vocabulary expansions on every page; no-answer questions without a VASP tag are not relaxed.

### Fixed

- Published normalized revisions are now strictly immutable: `revision_id` includes the full extraction policy (page/character/pixel/DPI limits) and the final normalized text hash; `--force` re-reads the source but never overwrites an existing revision, and an id collision with different text is refused.
- OCR model admission now verifies actual engine/runtime/config/model hashes from the installed site against the manifest, both in the service probe and again in the worker; a manifest-only edit or missing/different model yields `KNOWLEDGE_OCR_MODEL_MISMATCH`/`KNOWLEDGE_OCR_UNAVAILABLE` instead of silently using a different model.
- `pypdf` fallback now honours `max_pages` and `max_chars_per_page`; page/DPI/pixel/character limits are hard-clamped consistently in both PDF backends.
- The maintenance lock is re-entrant only in the owning thread, is never stolen by age, and exposes explicit `knowledge unlock --reason --older-than` recovery. Cross-thread and second-process contention are tested.
- Benchmark metric renamed to `hit_at_5_answerable` (the annotation lists alternative supporting documents, not an exhaustive relevant set); the old name remains only as a clearly deprecated alias, and no-answer accuracy stays separate.
- Install/verification scripts moved into `knowledge/scripts/` with pinned wheel/model SHA256, PyPI-only downloads and archive-escape rejection; no git-ignored helper or machine-specific absolute path is required.
- Documentation now separates 81 registered / 74 parsed (including one withdrawn) / 73 currently searchable documents, and no longer claims OCR filters formulas: only isolated symbol lines are dropped, while misread formula fragments remain in the body and must not be used as equation or parameter evidence.
- Withdrawn catalog documents no longer leak into search results or get replaced by similar passages on read.

- Optional built-in `knowledge` plugin: reviewed source catalog and six Chinese topic cards in `knowledge/`, immutable revisions with normalized `document.txt`/`chunks.jsonl`, SQLite/FTS5 retrieval, parameter exact matching, version applicability (`verified`/`declared`/`unknown`), generation publishing through `active.json`, single-writer lock, tombstone/restore, snapshot/chunk verification, and a bilingual evaluation/benchmark command.
- Model tools `knowledge.search` and `knowledge.read` (read-only, bounded, no URL/SQL/shell/code parameters), served through the same command bus as CLI and Python API. Maintenance (`fetch`, `rebuild`, `tombstone`, `verify`, `bench`, `status`, `sources`) is local CLI only.
- `docs/KNOWLEDGE.md`, ADR 0009, `knowledge/catalog/{sources,vocabulary}.toml`, six topic cards, a desensitised GaAs 6.5.0 case summary, 41 annotated queries, and `references/knowledge-routing.md` in the research skill.
- Stable knowledge error codes: `KNOWLEDGE_INDEX_UNAVAILABLE`, `KNOWLEDGE_INDEX_BUSY`, `KNOWLEDGE_REVISION_UNAVAILABLE`, `KNOWLEDGE_QUERY_INVALID`, `KNOWLEDGE_CATALOG_INVALID`, `KNOWLEDGE_FETCH_FAILED`, `KNOWLEDGE_PARSE_FAILED`, `KNOWLEDGE_SCHEMA_INVALID`, `KNOWLEDGE_PDF_UNAVAILABLE`.
- `doctor` now checks FTS5 availability and reports the published knowledge generation.
- Real corpus: 43 registered documents (36 fetched/parsed, 7 link-only), 501 current passages, 41 annotated queries; Recall@5 1.000, MRR 0.862, no-answer 4/4 on that small set.

- Optional built-in `sumo.plot` / `sumo.validate`: isolated Sumo 3.0.0 electronic-structure figures from VASP XML, shared CLI/Python/MCP schemas, PNG/PDF/SVG, CSV/manifest/readback, fixed worker timeout and guarded snapshots; no Origin dependency.
- `docs/SUMO_WORKFLOW.md`, ADR 0008, local `scripts/configure_sumo.py`, and reusable `vasp-sumo-plots` skill. Real acceptance covers five GaAs VASP 6.5.0 figure types, shared SCF reference, folded-cell warnings and source hashes; unsupported spin/SOC/hybrid/phonon/projected-band cases remain outside scope.

- `data_export.export`: CSV/JSON export for `ionic_energy`, `scf_energy`, and `force_summary` with dataset manifest and read-back value verification.
- `data_export.validate`: manifest validation and output-file SHA256 re-checking.
- `docs/P0_STATUS.md`: implementation-versus-validation progress matrix.
- File-level path and size guards for every VASP P0 file read, including POTCAR metadata.
- Plugin-scope enforcement preventing a plugin from registering another plugin's commands or tools.
- `vasp.scan_workspace` now reports per-file sizes alongside presence/missing hints.
- `tests/test_potcar_metadata.py` and an `inspect_calculation` integration case: indented TITEL/ENMAX, concatenated species, stable unreadable shape, and body non-disclosure regressions.
- `test_vasp_scan_workspace_is_identical_through_all_three_entries`: full-result CLI/Python/MCP parity check.
- `tests/test_private_gaas_data.py`: opt-in local GaAs VASP 6.5.0 regression suite (skipped unless `DFTW_PRIVATE_GAAS_ROOT` is set) with 36 tests covering representative three-interface calls, SCF/force exports, invalid/missing paths, manifests, and source hashes; validation scripts separately deep-check all 30 complete calculations.

### Changed

- CLI now treats `unknown` as a valid scientific result (exit code 0) instead of a business error.
- `vasprun.xml` convergence flags are used as fallback evidence when OUTCAR is missing.
- MCP server instructions now describe the actual P0 capabilities.
- `vasp.compare_calculations` now flags KPOINTS mesh/shift, unit-cell-volume, ISIF/IBRION/ICHARG, and electronic/ionic/job-completion status differences in addition to composition, atom count, ENCUT, and smearing.
- `IBRION=-1` static runs are reported as `ionic=not_applicable` even when `NSW>0`; POSCAR/CONTCAR and force-block positions are used as no-motion evidence, and normal completion is explicitly distinguished from scientific convergence.
- `data_export.validate` verifies output size/SHA256 even when the manifest status is `partial`; scientific warnings no longer make a hash-valid export unverifiable.
- Status and validation documents record the 2026-11-09 extension: 30/30 real calculations, 30/30 convergence checks, 210 source hashes, 14 real scf/force exports, 76 passed / 2 skipped without private data, and 112 passed / 1 skipped with private data.
- `test_skill_package.py` compiles the diagnostic script in memory instead of writing `__pycache__`.

### Fixed

- VASP file readers no longer bypass workspace symlink and max-file-size checks.
- Command audit records derive the error code from returned failure envelopes.
- POTCAR `TITEL`/`ENMAX` metadata is now found when VASP indents those lines;
  unreadable POTCARs keep a stable `max_enmax: null` shape, and the research
  skill's quick-inspection script uses the same matching logic.
- OUTCAR runs that report `WARNING: stress and forces are not correct` now return
  null force/stress values, surface the reason in force-summary warnings, and do
  not emit a force-summary series, instead of presenting invalid numbers.

## [0.1.0] - 2026-11-08

### Added

- Phase 0 project skeleton and Python package.
- Unified command registry with plugin ownership enforcement.
- Built-in plugin manifests and strict `tools.toml` declarations.
- Workspace registry and path-containment guard.
- CLI, Python API, and MCP stdio interface over one command bus.
- Stable result envelope, error codes, and provenance models.
- P0 VASP readers: OUTCAR, OSZICAR, vasprun.xml, INCAR, KPOINTS, POSCAR, CONTCAR.
- P0 tools: scan, inspect, convergence evidence, series extraction, and comparison.
- Phase 0 ADRs, review report, validation plan, and acceptance tests.

### Validation

- 2026-11-09 local GaAs data: VASP 6.5.0, 30/30 complete calculations deep-checked,
  30/30 convergence checks matched, 210 P0 files unchanged before/after reads,
  14 real scf/force exports verified; full suite 76 passed / 2 skipped
  (no private data) and 112 passed / 1 skipped (private data enabled).
- Current DSH plain pytest reproduces a `tmp_path` permission failure; the
  compatibility launcher is validation-only and is not a sandbox security acceptance.

### 2026-11-09 自用范围调整

- 按用户确认以 VASP 6.5 为当前目标，实际验证版本为 6.5.0；其他版本兼容延期，不再作为当前验收门槛。
- 当前优先现有 GaAs 数据覆盖、真实序列导出与实际接口使用验收；不扩大已验证能力声明。
