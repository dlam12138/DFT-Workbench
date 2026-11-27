---
name: vasp-origin-tutorial-plots
description: Draw colored VASP DOS, element PDOS, bands, convergence and lattice-scan figures with the local DSH Origin Studio plugin, following a supplied plotting tutorial. Use for landscape standalone plots or tutorial portrait panels, shared Fermi references, high-symmetry guides, editable OPJU and verified exports. Phonons and projected-band bubbles require their own actual data.
---

# VASP tutorial figures in Origin

Use this skill when the user requests the tutorial's vertical DOS/band style, colored PDOS,
or a reproducible Origin workflow. It supports validated tabular data; it does not submit
VASP jobs or imply that a workflow instruction is an implemented electronic-structure parser.

## Plan from actual data

Read the supplied tutorial and inspect reference figures. Read the Origin plugin's current
`docs/tools.md` before constructing calls; older plugin versions may lack the declared controls.
Prepare a JSON plot plan following [references/plot-plan.md](references/plot-plan.md).
Use the actual KPOINTS endpoints and sampling distances, not another material's example labels.
Use existing validated CSV or mature parsers for task-specific extraction. Preserve raw files.
Never expose POTCAR body text or load WAVECAR/CHGCAR merely to draw a tabular figure.

For energy curves, choose one energy definition across comparable inputs and derive per-atom
values from the actual atom count. Distinguish the lowest sampled lattice point from a fitted
minimum. State convergence threshold, reference and tested range.

For DOS/PDOS and bands, establish whether the input energy is absolute or already shifted.
Use one documented reference for directly compared panels. An already shifted DOS may need
only the difference between its original reference and the chosen SCF reference, not a second
full Fermi subtraction. Do not confuse integrated DOS with DOS. Verify TDOS and PDOS have
the same grid, spin convention and normalization. Projection sums need not equal total DOS;
do not rescale them to force equality.

## Visual recipe

- Use blue/orange/green for independent convergence plots; use purple for TDOS, orange and
  blue for the two element projections, and a consistent purple or teal for ordinary bands.
  Colors identify quantities, not unverified physical classifications.
- Choose layout for the intended use. For standalone figures, prefer landscape pages around
  14 x 10.5 cm, with energy on X and DOS on Y. Use a vertical zero-energy guide. Band figures
  normally keep k-path on X and energy on Y and can use about 16 x 11 cm.
  When explicitly reproducing the supplied tutorial, use its 9 x 18 cm portrait panels, with DOS
  on X and energy on Y. A combined band/DOS panel shares the vertical energy scale.
  Portrait orientation is a layout choice, not a physical requirement. Keep energy windows and
  references consistent across related figures, commonly -4 to 4 eV when suitable.
- Add a dashed horizontal line at energy zero. Add dashed vertical guides at band-path
  boundaries, with actual high-symmetry labels; suppress numerical k ticks when labels replace
  them. Keep boxed axes with inward bottom/left ticks and no top/right ticks.
- Use a light gray total DOS and distinct colored element curves for PDOS. A translucent total
  fill is optional; prefer line-only when a horizontal fill baseline is unverified.
- Apply Arial or Times New Roman consistently and keep legends inside the panel. Inspect for
  clipped titles, guide labels colliding with tick labels and unintended connections.
- Band segments and different bands must not be joined by fake vertical lines. Keep source
  segment information. Do not infer exact band-edge accuracy from a sparse path.
- A phonon figure needs actual phonon frequency data and units (for example THz), with a small
  negative range if appropriate. A bubble band figure needs actual projection weights. Missing
  data are reported; ordinary electronic bands cannot substitute for either.

## Execute and verify

Prefer native `origin_*` tools when the agent exposes them. The sequence is environment check,
new isolated project, import and inspect each table, create/style/export, then save OPJU and
reopen it in an independently owned Origin process. The registered tools validate parameters
and guard file paths; do not add arbitrary Python/LabTalk execution endpoints.

When using an authorized standalone environment, the bundled runner drives the same fixed
plugin tools:

```powershell
node <skill>/scripts/render_origin.mjs --plan <plan.json> --output <NEW_DIRECTORY> --plugin-root <dsh-origin-studio> --python <origin-venv-python> --dry-run
node <skill>/scripts/render_origin.mjs --plan <plan.json> --output <NEW_DIRECTORY> --plugin-root <dsh-origin-studio> --python <origin-venv-python>
```

The output directory must not exist. The runner writes PNG, PDF, `VASP_tutorial.opju`, imported
snapshots and `origin-results.json`. It validates every import by read-back, exports at 600 dpi,
and requests independent project reopen verification. It never claims visual acceptance itself.

If native tools are absent, identify the active DSH Profile rather than assuming `desktop`.
A Lody session may use a separate `lody-acp` deployment. If a restricted Shell runner fails with
`spawn EPERM`, do not remove confinement or try alternate executors to bypass it. Report the
missing registration or blocked operation; prepare the validated plan for an authorized host.
Likewise, do not automatically change COM registration, Windows permissions or application
language to fix cold-start or rendering failures.

Open every final PNG and render every PDF page. Check axis orientation, units, energy zero,
curve colors, high-symmetry labels, reference lines, legend and clipping. Decode dimensions
and actual raster DPI. For the observed Origin text-overline bug, see the bounded, white-background workaround
in [references/overline-workaround.md](references/overline-workaround.md). It adds editable
white line masks only over identified text-rendering strokes; it does not fix the font engine.
Review every corrected figure and re-export after independently reopening the corrected OPJU.
Plain lines must retain zero symbol kind and size on reopen; otherwise latent symbols can appear.

## Deliver

Deliver PNG/PDF, editable OPJU, the plotting tables and source/derivation notes, plus the exact
plan and result log. State which checks ran and any remaining visual or data limitations.
Keep original calculation data unchanged, verify relevant source hashes, and use new output
paths for revisions. A successful current export is not proof of DSH host integration or of
compatibility with every VASP/Origin version.
