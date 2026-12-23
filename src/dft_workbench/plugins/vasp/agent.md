# vasp plugin

Current status: P0 readers and Phase 3 PR 1 bounded native electronic readers are implemented. Higher-level electronic analysis and export are provided by the separate Phase 3 PR 2 `electronic_structure` and `data_export` plugins.

Implemented:

- Read OUTCAR, OSZICAR, vasprun.xml, INCAR, KPOINTS, POSCAR, and CONTCAR.
- Use `vasp.scan_workspace` for metadata. Set `fingerprint="p0_sha256"` only for byte comparisons of existing P0 files with nonempty run output. Check `truncated`, `p0_complete` and each `p0_fingerprint.status`. Narrow `relative_path` if the scan or 512 MiB budget is exhausted. A match does not establish convergence, comparability or safe deletion.
- Expose `vasp.scan_workspace`, `vasp.inspect_calculation`, `vasp.check_convergence`, `vasp.extract_series`, and `vasp.compare_calculations`.
- Expose `vasp.read_electronic_context`, `vasp.read_doscar`, `vasp.read_eigenval`, and `vasp.read_procar` as read-only commands with bounded pages and source identities.
- Expose `vasp.check_stage_handoff` to compare a relaxation `CONTCAR` with a static-stage `POSCAR`, assess the source convergence axes, and report per-setting evidence and conflicts. It accepts separate source/target workspace IDs and calculation-relative paths; `handoff_type` currently supports only `relax_to_static`.
- Keep OUTCAR/XML Fermi observations separate and report each token's `resolution_eV`; consistency checks account for printed rounding. Context also keeps INCAR requests separate from merged XML/OUTCAR reported parameters and lists execution-source conflicts.
- Read the latest OUTCAR iteration's scalar cell magnetization or three components in the VASP spinor basis.
- Page the latest complete OUTCAR x/y/z site tables with `vasp.read_electronic_context(view="site_magnetization")`. Each ion row reports its printed `tot` components in the VASP spinor basis. The page includes the reported Euler angles when available.
- Page standard noncollinear `LORBIT=11` XML data with `vasp.read_electronic_context(view="spinor_projections")`. Each orbital has four raw values in `component_order`, with the executed `saxis` and `projection_basis` on each page. Read `summary` separately for convergence. [Data contract](../../../../docs/DATA_SCHEMA.md#51-原生电子结构读取结果phase-3-pr-1)
- Read repeated dimension headers between complete collinear PROCAR spin sequences and line-mode KPOINTS endpoint labels.
- Use `vasp.read_vibrations` for one OUTCAR normal-mode table. Check `mass_evidence.source` and mode scope before using [thermodynamics](../thermodynamics/agent.md). Preserve imaginary labels, zero energies, incomplete runs and diagnostics. Frequency magnitude alone cannot identify rigid motion or a saddle point. Keep `assume_default_masses` off unless unmodified potential masses have been verified independently.
- Use `vasp.audit_static_terms` for two to eight explicitly labeled periodic or isolated neutral PBE single points. The audit excludes POTCAR and compares shared potential metadata by element. It does not establish chemical balance. Use [catalysis](../catalysis/agent.md) to check the specified reaction. Reject repeated states even if same-element sites were permuted or the cell was translated. An incomplete identity search blocks the combination. Never bypass unknown or conflicting evidence.
- Use `vasp.read_bader` for an existing seven-column ACF.dat. Check `charge_balance` and vacuum terms before interpreting integrals. Units and density type are unspecified. Do not assume an electron reference or assign net charges.
- Use `vasp.read_xdatcar` for numbered Direct configurations. Frame indices count saved frames. Inspect the printed numbers and cell of each frame. One row holds at most 128 selected sites, so check `blocks_per_frame` and `site_offset` when joining pages. The source must be complete, including any unselected tail.
- Use `vasp.read_ionic_frames` to audit single-run OUTCAR ionic steps (energies, raw VASP `in kB` stress, lattice, electronic convergence, magnetization, and explicit `dirty_reasons`) without touching POTCAR, WAVECAR, CHGCAR, or CHG. Set `include_sites=true` to page 128-site Cartesian positions and forces. Do not infer MLIP training readiness or convert stress sign conventions implicitly; curated `extxyz` export belongs to ADR 0027 Increment 2.
- Use `vasp.read_structure` for a single explicit POSCAR or CONTCAR. It requires a single scale factor and reliable element labels. Site numbers start at one. Selective dynamics flags refer to direct coordinates. A null mask means no declaration in the source. Continue with `next_offset` and `expected_id=dataset_id`.
- Keep all VASP-specific parsing inside this plugin.

Hard boundaries:

- Raw calculation directories are read-only.
- Check the source of each structure. Without reliable element labels in POSCAR or CONTCAR, inspection can use a structure from `vasprun.xml`. The electronic summary keeps POSCAR geometry with a null formula and a warning. The `sites` view requires explicit POSCAR labels. Do not assign elements from the title or from a parser's placeholder names.
- Never expose POTCAR body text to models or export directories; only TITEL/ENMAX metadata is read.
- Never infer convergence from "the job ended".
- Read the convergence and timing evidence from the latest OUTCAR run. When OUTCAR and XML disagree on an axis, report `unknown` for that axis. Use the fixed OUTCAR warning messages to describe diagnostics. A complete kinetic-energy correction line for `EATOM` is routine VASP output.
- `vasprun.xml` uses pymatgen for P0 reading. See [P0 status](../../../../docs/P0_STATUS.md) in a source checkout for the accepted real-calculation coverage.
- Convergence uses the latest OUTCAR execution report and available XML parameters to determine ionic applicability. It considers the INCAR request when neither output reports ionic settings. Electronic context has its own source allowlist. The P0 check can additionally use the OSZICAR step count.
- Native electronic readers stream and hash the full `vasprun.xml` for execution evidence. Recognized electronic array rows count toward a separate limit. [XML array limits](../../../../docs/adr/0015-electronic-structure-phase3.md#电子数组限额)
- DOSCAR total/site DOS, EIGENVAL states, and PROCAR dimensionless weights are available only for the layouts and limits in [ADR 0015](../../../../docs/adr/0015-electronic-structure-phase3.md). Unsupported SOC, noncollinear, hybrid special, phase, f-channel, and unknown layouts fail with a fixed unsupported-layout reason.
- These VASP commands return source values and bounded context only. Higher-level DOS/band analysis, band gaps, d-band centers, and electronic export consume these public commands in separate plugins; they do not change this reader contract.
- Never access or hash POTCAR, WAVECAR, CHG, CHGCAR, or LOCPOT from the native electronic commands. Do not route through `inspect_calculation`, which has a distinct P0 file set and POTCAR metadata path.
- `vasp.check_stage_handoff` guards each file against its fixed allowlist (`CONTCAR`, `POSCAR`, `INCAR`, `KPOINTS`, `OUTCAR`, `OSZICAR`, `vasprun.xml`) in the respective registered workspace. It hashes only the handoff structures with bounded reads, never infers geometric equivalence from newline-normalized bytes, and never opens or hashes POTCAR, WAVECAR, CHG, CHGCAR, or LOCPOT.
- A missing required parser source must be reported as unavailable with the stable missing-source reason, never fabricated.
- For `extract_series` `scf_energy`/`ionic_energy`, permission denial while inspecting or reading an existing OSZICAR returns `FILE_UNREADABLE` with a Runtime event ID. A missing OSZICAR, one that disappears while opening, or a readable file with no records retains unknown/ionic fallback behavior; `inspect_calculation` can still return independent readable evidence.
- Version-gated behavior uses `SUPPORTED_VASP_VERSIONS` in `comparison_policy.py`. It admits `6.4.0` through `6.4.3` and `6.5.0` by exact token. Legacy `5.4.4.18Apr17` builds are recorded in full with `unsupported` status. An OUTCAR/XML version conflict within one calculation yields `version.source_conflict`. Pairs with different source-bound versions yield `version.mismatch`. Both block comparison.

Comparison contract:

- `vasp.compare_calculations` defaults to descriptive `settings_audit`; scans require an explicit purpose and never execute ranking or modify inputs.
- `kmesh_convergence` accepts subdivisions declared in an unshifted regular Γ `KPOINTS` mesh, with the fixed-structure and static calculation gates. For sampled energy differences and threshold assessment, use the optional [convergence plugin](../convergence/agent.md).
- Fixed Γ and Monkhorst-Pack mesh comparisons use the shift declared in `KPOINTS`. A shift that cannot be verified leaves the signature unknown.
- INCAR requests and XML-reported parameters are retained as separate evidence. XML may be the comparison source where present, but any source disagreement remains a conflict.
- `present` records whether a field occurs in the parsed source. Verify source identity and parse status before using an omitted field to assess applicability. The R1 policy recognizes `Accurate` and `Accura` as the same `PREC` value and applies the version-bound inactive-setting rules in the [API](../../../../docs/API.md#vasp-purpose-aware-comparison).
- A missing POTCAR can yield weak potential metadata from complete OUTCAR headers bound to the source hash and ordered structure species. The `energy_ranking` execution-identity requirement still applies.
- A missing selected energy never falls back to another energy definition. Public R1 `energy_ranking` remains unknown without execution-bound potential identity; geometry differences alone are not a ranking blocker.
- Known values are checked pairwise so an unknown first calculation cannot hide later conflicts or a non-transitive tolerance chain. Unknowns remain unknown; failed inputs remain in coverage and cannot be replaced by a readable subset.
- Conditional applicability requires an identity-bound OUTCAR version from a line-start run header (`vasp.` after optional ASCII space/tab) that contains a complete reviewed token. Multiple versions conflict, and malformed headers keep the evidence unknown. Electronic context additionally reads safe version tokens from the top-level XML generator and reports source disagreement. The noncollinear abort rule for `ISPIN=2` with `MAGMOM` applies to `6.5.0`.
- LDAUTYPE 1/2/4 are the reviewed U methods. Active arrays require a full ordered structure-species to TITEL-element mapping; each child array is validated independently. Method 3 and other unreviewed values remain unknown; preserve ordered arrays and do not reduce U-J.
- Compare ISPIN only across inputs proven collinear. Keep noncollinear source evidence and the separate reviewed ISPIN=2/MAGMOM/LNONCOLLINEAR legality check.
- Keep all finite same-definition energy observations with file identity and step alignment. Read `alignment.selected_record_matches_final` alongside the alignment status to tell whether the selected value is backed by its source's final record. When OUTCAR sections can be identified from headers or repeated energy-label groups, this requires an observation in the last section. Never compare different definitions or unaligned final records; do not substitute E0 or pymatgen final_energy for a selected quantity.
- Complete OUTCAR ionic summaries provide a physical step sequence for alignment with OSZICAR and XML. The original record ordinal remains available for identifying the source observation.

Dependencies: `pymatgen` is the parser dependency for structure/input/XML readers.

