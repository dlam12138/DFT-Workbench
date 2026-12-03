# data_export plugin

Current status: CSV/JSON export with manifests and read-back verification is implemented for the
three P0 VASP series and the Phase 3 electronic-analysis datasets.

Implemented:

- `data_export.export`: export `ionic_energy`, `scf_energy`, or `force_summary` to CSV or JSON.
- `data_export.export_electronic`: export DOS, PDOS, sampled-path bands, or d-band-center summaries.
  It calls the optional `electronic_structure` plugin on demand; enable that plugin before exporting.
- Writes only under `security.output_root`; refuses to replace existing data or manifest targets.
- Keeps the CSV/JSON data schema at `1.0`; writes new strict manifest schema `2.0` with source-file
  hashes, columns, units, assumptions, warnings, operation identity, and staged readback facts.
- Stages both files exclusively, flushes/fsyncs/closes them, and reads numeric rows back before
  publishing. It then publishes data and manifest with same-volume hard-link no-replace; manifest
  publication is the commit point. This is a recoverable two-file sequence, not a pair-atomic write.
- `data_export.validate` accepts legacy V1 (including manifests without a version) as
  `legacy_untracked`. It applies the configured size limit to each declared data file and
  strictly rechecks V2 path/hash/size/column/row relationships.
- Electronic V2 manifests use fixed dataset columns and strict analysis metadata. The validator
  independently checks row coverage, selector/group/segment mappings, energy-reference shifts and
  d-band moment ratios without rereading or recomputing raw VASP data.
- Electronic output is bounded to 50,000 rows, 16 MiB per data file and 192 KiB per manifest,
  further limited by `security.max_file_size_bytes`.
- Before creating parent directories or staging, both export routes resolve their targets and check
  the ancestor chain for any raw VASP calculation in a registered workspace, including partial calculations
  marked by OSZICAR alone and directory aliases.
  Derived sibling directories under `security.output_root` remain valid destinations.
- `validate` opens a manifest once, checks the open file handle and global size limit, then reads
  into a bounded byte buffer. Large-manifest scanning and `json.loads` use that same buffer;
  duplicate keys are rejected at every object depth, and the top-level kind is found regardless of
  field order. File identity and size are rechecked around validation. Oversized electronic
  manifests are rejected before full JSON parsing; valid large legacy P0/V1/V2 manifests remain
  compatible.
- `data_export.validate`: validates a manifest and re-hashes declared output files.

Hard boundaries:

- Does not write to the original calculation directory.
- Never automatically removes final files or resumes/overwrites a failed publication. Inspect
  the fixed phase/state and relative recovery residuals; only identity- and content-matched staging
  objects can be cleaned automatically.
- Does not export arbitrary raw DOSCAR/PROCAR/EIGENVAL text; electronic exports contain only
  selected, typed analysis results. CHGCAR export is not implemented.
- Does not modify VASP input files.
- A failed read-back is a failure; it is never reported as a successful export.
- If `vasp.extract_series` returns `FILE_UNREADABLE` for an OSZICAR source, `data_export.export` propagates the error before publishing either final file.

Dependencies: requires `vasp`; `export_electronic` additionally requires the optional
`electronic_structure` plugin at call time, without adding it as a hard plugin dependency.
