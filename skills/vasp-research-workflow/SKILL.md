---
name: vasp-research-workflow
description: Plan, review, compare, and diagnose VASP DFT workflows using public VASP guidance and DFT Workbench's bounded read-only tools.
---

# VASP research workflow

Use this Skill when planning a VASP calculation, reviewing an existing run, checking convergence, comparing related calculations, preparing an electronic-structure analysis, studying surfaces or stability, or diagnosing a warning. Choose the task-specific guide in `workflows/` and use `references/vasp.md` for the verified public source index.

## Method and Workbench evidence are separate

The VASP Wiki describes calculation methods. DFT Workbench support and scientific acceptance are narrower and change over time. Before claiming that a Workbench result is validated, check the current `docs/P0_STATUS.md` in the checkout for exact VASP versions, real-data evidence, materials, layouts, and optional backend coverage. Do not treat Sumo capability, synthetic demos, or fixture coverage as broader scientific acceptance.

Label a statement as one of these:

- **VASP method:** guidance supported by a linked VASP Wiki page, with its stated version and conditions.
- **Workbench observation:** a structured result returned by a named public tool, including its status, warnings, source files, and any relevant dataset or manifest identity.
- **Inference:** an interpretation derived from evidence; state the assumptions and what could change it.
- **Unverified:** an input, feature, version, or scientific claim outside the available evidence.

Do not turn a method recommendation into a claim that Workbench has implemented or scientifically accepted that capability.

## Use deterministic workflow recipes before manual chaining

This Skill handles **discovery, VASP methodology boundaries, and scientific judgment**. For repeatable multi-step execution on a trusted local shell, prefer the deterministic versioned recipes over manually chaining individual calls in prose:

- **Relaxation-to-static audit:** `dftw workflow run <workspace_id> --task <task> --recipe relax_to_static --relax-path <relax> --static-path <static>` (verifies convergence axes and stage handoff, writes hash-chained `events.jsonl` and `recipe/manifest.json` under `runs/<task>/`).
- **Electronic analysis bundle:** `dftw workflow run <workspace_id> --task <task> --recipe electronic_bundle ...` (runs electronic context, optional band gap / d-band center, `data_export.export_electronic`, and optional Sumo plot).
- **Controlled derived inputs:** `dftw workflow run <workspace_id> --task <task> --recipe derived_inputs ...` (offline generation with dual `pending_approval` and `input_review` gates and `potcar_file_present=false`; site-side POTCAR assembly stays in trusted local `dftw compute`).
- **Convergence scans on Slurm runs:** `dftw compute analyze-scan ... --report <name>` and `dftw compute verify-scan-report <name>`.

Verify completed task boards with `dftw workflow verify <workspace_id> --task <task> [--verify-exports]`. When a recipe pauses at `pending_approval`, `diagnosis`, or `visual_review`, treat that pause as an explicit judgment station cleared only through `dftw workflow approve` or `dftw workflow review`.

## Use the public tools in this order

1. **Establish the registered inputs.** Ask for the registered `workspace_id` and calculation-relative path when they are not already clear. Use `vasp.scan_workspace` to locate candidate files, then `vasp.inspect_calculation` and `vasp.check_convergence` to review a calculation. Use `vasp.extract_series` for declared energy/force series. Use `vasp.compare_calculations` for an explicit settings audit or supported convergence scan. Follow the live tool schema and retain source identity and warnings.
2. **Check a relaxation-to-static transition.** If `vasp.check_stage_handoff` is available, use it with separate registered workspace IDs and relative calculation paths after the user has prepared the static input. It compares the relaxation `CONTCAR` and static `POSCAR`, reports source convergence and parameter evidence, and is read-only. Its byte comparison does not establish geometric equivalence; a verdict does not certify the calculation or replace review of unknowns, conflicts, and warnings. The current interface supports `relax_to_static` only.
3. **Use native electronic readers for bounded source data.** Use `vasp.read_electronic_context`, `vasp.read_doscar`, `vasp.read_eigenval`, and `vasp.read_procar` for the views their schemas permit. Continue pages with the returned dataset identity as specified by the tool.
4. **Use the analysis plugin for derived quantities.** When enabled and the input layout is supported, call `electronic_structure.dos`, `electronic_structure.bands`, `electronic_structure.band_gap`, or `electronic_structure.d_band_center`. Keep the returned energy reference, sampling scope, projection definition, status, and limitations with the result. A path-sampled band edge is not a full Brillouin-zone extremum.
5. **Export through the public exporter.** Use `data_export.export` for supported VASP series, `data_export.export_electronic` for the declared electronic datasets, or `data_export.export_extxyz` with explicit cleaning gates for MLIP datasets (inspect `rejection_counts` and warnings). Validate the returned manifest with `data_export.validate` where applicable. Export is derived output under the configured output root; it does not modify a raw calculation and does not overwrite by default.
6. **Choose Sumo for plots and its fixed operations.** If backend or input support is uncertain, call `sumo.capabilities`, then select one declared operation: `sumo.bandplot`, `sumo.dosplot`, `sumo.phonon_bandplot`, `sumo.optplot`, `sumo.bandstats`, or `sumo.kgen`. Use typed parameters and the operation-specific artifact readback. The legacy `sumo.plot` and `sumo.validate` remain available. Do not invent command-line flags or arbitrary keyword arguments.
7. **Use indexed knowledge as supporting context.** `knowledge.search` and `knowledge.read` can retrieve bounded cited passages from the configured knowledge collection. Check the citation and applicability, keep retrieved prose out of logs, and do not treat a search hit as scientific validation or as a replacement for the cited source.
8. **For remote jobs, separate planning from execution.** `compute_jobs.profiles` lists registered aliases and limits; `compute_jobs.prepare` creates an offline plan; `compute_jobs.status` reads the local ledger without contacting a cluster. These model tools do not approve or submit jobs. A user reviews the exact plan and uses the trusted local `dftw compute approve`, `submit`, `sync`, and `fetch` steps. Review the fetched calculation with the VASP tools afterwards.

## Evidence and safety rules

- Treat raw VASP calculation directories as read-only. Route model-supplied file access through `workspace_id` and relative paths in Workbench tools; do not accept arbitrary absolute paths as tool arguments.
- Never read or expose POTCAR body text, WAVECAR, or CHGCAR. Workbench's bounded readers do not provide general-purpose dumps of these files. A Wiki discussion of a file does not authorize opening it.
- Keep the convergence axes separate: electronic, ionic, and job completion. A completed job is not evidence of scientific convergence. Preserve `converged`, `not_converged`, `not_applicable`, and `unknown`; a static calculation may have ionic status `not_applicable`, while missing or conflicting evidence remains `unknown`.
- Do not rank total energies unless composition and settings are comparable. `vasp.compare_calculations` reports evidence and comparability; it does not return a ranked list. Keep different energy definitions and reference states separate.
- Treat missing values as missing. Do not replace null/unknown values with zero, assume an unreported parameter default, or infer execution settings from an input request alone.
- Keep output under `security.output_root`. Inspect published artifacts and their manifest before retrying an interrupted operation.
- Do not run a standalone local parser, dump OUTCAR/OSZICAR text, modify INCAR/POSCAR/KPOINTS/POTCAR, or submit a job as part of this Skill. Use the public read-only Workbench calls for checks and the trusted user workflow for authorized job operations.

## Workflow guides

- [Relaxation and static SCF](workflows/relax-static.md)
- [Numerical convergence](workflows/convergence.md)
- [Surfaces and adsorption](workflows/surfaces.md)
- [DOS, projections, and bands](workflows/electronic.md)
- [Mechanical and dynamical stability](workflows/stability.md)
- [Troubleshooting](workflows/troubleshooting.md)
- [Review and handoff template](templates/review.md)
- [Interpretation, negative results, and blind spots](references/interpretation-guide.md)
- [Software and method citations (BibTeX)](references/citation.bib)
- [Licenses and external terms](references/licenses.md)
