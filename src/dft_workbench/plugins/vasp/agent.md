# vasp plugin

Current status: P0 readers and Phase 3 PR 1 bounded native electronic readers are implemented. Higher-level electronic analysis and export are provided by the separate Phase 3 PR 2 `electronic_structure` and `data_export` plugins.

Implemented:

- Read OUTCAR, OSZICAR, vasprun.xml, INCAR, KPOINTS, POSCAR, and CONTCAR.
- Expose `vasp.scan_workspace`, `vasp.inspect_calculation`, `vasp.check_convergence`, `vasp.extract_series`, and `vasp.compare_calculations`.
- Expose `vasp.read_electronic_context`, `vasp.read_doscar`, `vasp.read_eigenval`, and `vasp.read_procar` as read-only commands with bounded pages and source identities.
- Expose `vasp.check_stage_handoff` to compare a relaxation `CONTCAR` with a static-stage `POSCAR`, assess the source convergence axes, and report per-setting evidence and conflicts. It accepts separate source/target workspace IDs and calculation-relative paths; `handoff_type` currently supports only `relax_to_static`.
- Keep OUTCAR/XML Fermi observations separate and report each token's `resolution_eV`; consistency checks account for printed rounding. Context also keeps INCAR requests separate from merged XML/OUTCAR reported parameters and lists execution-source conflicts.
- Keep all VASP-specific parsing inside this plugin.

Hard boundaries:

- Raw calculation directories are read-only.
- Never expose POTCAR body text to models or export directories; only TITEL/ENMAX metadata is read.
- Never infer convergence from "the job ended".
- `vasprun.xml` uses pymatgen; accepted real-file coverage is limited to the VASP 6.5.0 GaAs evidence in [P0 status](../../../../docs/P0_STATUS.md) in a source checkout. Other versions/materials remain unverified; do not infer broad coverage from parser availability.
- DOSCAR total/site DOS, EIGENVAL states, and PROCAR dimensionless weights are available only for the layouts and limits in [ADR 0015](../../../../docs/adr/0015-electronic-structure-phase3.md). Unsupported SOC, noncollinear, hybrid special, phase, f-channel, and unknown layouts fail with a fixed unsupported-layout reason.
- These VASP commands return source values and bounded context only. Higher-level DOS/band analysis, band gaps, d-band centers, and electronic export consume these public commands in separate plugins; they do not change this reader contract.
- Never access or hash POTCAR, WAVECAR, CHG, CHGCAR, or LOCPOT from the native electronic commands. Do not route through `inspect_calculation`, which has a distinct P0 file set and POTCAR metadata path.
- `vasp.check_stage_handoff` guards each file against its fixed allowlist (`CONTCAR`, `POSCAR`, `INCAR`, `KPOINTS`, `OUTCAR`, `OSZICAR`, `vasprun.xml`) in the respective registered workspace. It hashes only the handoff structures with bounded reads, never infers geometric equivalence from newline-normalized bytes, and never opens or hashes POTCAR, WAVECAR, CHG, CHGCAR, or LOCPOT.
- A missing required parser source must be reported as unavailable with the stable missing-source reason, never fabricated.
- For `extract_series` `scf_energy`/`ionic_energy`, permission denial while inspecting or reading an existing OSZICAR returns `FILE_UNREADABLE` with a Runtime event ID. A missing OSZICAR, one that disappears while opening, or a readable file with no records retains unknown/ionic fallback behavior; `inspect_calculation` can still return independent readable evidence.
- Version-gated behavior uses the single reviewed exact-version set `SUPPORTED_VASP_VERSIONS` in `comparison_policy.py`; it currently contains only `6.5.0`. Other versions are parsed but remain unsupported or unknown, and parsing never expands the reviewed set.

Comparison contract:

- `vasp.compare_calculations` defaults to descriptive `settings_audit`; scans require an explicit purpose and never execute ranking or modify inputs.
- INCAR requests and XML-reported parameters are retained as separate evidence. XML may be the comparison source where present, but any source disagreement remains a conflict.
- A missing selected energy never falls back to another energy definition. Public R1 `energy_ranking` remains unknown without execution-bound potential identity; geometry differences alone are not a ranking blocker.
- Known values are checked pairwise so an unknown first calculation cannot hide later conflicts or a non-transitive tolerance chain. Unknowns remain unknown; failed inputs remain in coverage and cannot be replaced by a readable subset.
- Conditional applicability is per input and requires an identity-bound OUTCAR version observation from a line-start run header (`vasp.` after optional ASCII space/tab); body references in documentation, copyright or compatibility text are not version evidence. Only a complete bounded numeric token exactly equal to 6.5.0 enters reviewed conditional rules. Multiple run headers are retained for conflicts; malformed headers and valid-plus-unrecognized headers remain unknown; do not infer versions or VASP defaults.
- LDAUTYPE 1/2/4 are the reviewed U methods. Active arrays require a full ordered structure-species to TITEL-element mapping; each child array is validated independently. Method 3 and other unreviewed values remain unknown; preserve ordered arrays and do not reduce U-J.
- Compare ISPIN only across inputs proven collinear. Keep noncollinear source evidence and the separate reviewed ISPIN=2/MAGMOM/LNONCOLLINEAR legality check.
- Keep all finite same-definition energy observations with file identity and step alignment. Never compare different definitions or unaligned final records; do not substitute E0 or pymatgen final_energy for a selected quantity.

Dependencies: `pymatgen` is the parser dependency for structure/input/XML readers.

