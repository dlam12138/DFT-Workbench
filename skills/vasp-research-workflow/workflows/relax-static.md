# Relaxation and static SCF

**Source and scope.** Method notes below are based on the public VASP Wiki pages linked here, checked 2026-11-27 for a VASP 6.5.0 workflow. They describe VASP methods; they do not establish that every setup has been accepted by DFT Workbench. Check the current `docs/P0_STATUS.md` before making a Workbench validation claim. See the [reference index](../references/vasp.md).

## Review the relaxation

1. Use registered workspace paths with `vasp.inspect_calculation` and `vasp.check_convergence`. Review structure, requested and execution-reported parameters, energies, force/stress evidence, source identities, and warnings. The `electronic`, `ionic`, and job-completion axes are separate; do not infer convergence from a terminal job state.
2. Confirm the optimized degrees of freedom match the question. `IBRION=2` is a general starting point for an imperfect initial structure; `IBRION=1` can be faster near a local minimum and is more sensitive to the starting structure, force noise, and step size. `ISIF=2` allows ionic motion at fixed cell shape and volume; `ISIF=3` also relaxes shape and volume. Choose explicitly for the intended model. [Structure optimization](https://vasp.at/wiki/index.php/Structure_optimization) · [IBRION](https://vasp.at/wiki/index.php/IBRION) · [ISIF](https://vasp.at/wiki/index.php/ISIF)
3. Check `NSW` and the actual stopping evidence. If the step limit was reached, determine whether the final ionic step met the requested criterion. `EDIFF` controls electronic iterations; `EDIFFG<0` uses a force-norm threshold in eV/Å, while positive `EDIFFG` uses an energy-change criterion. `EDIFFG=0` stops according to `NSW`, and it does not define an MD stopping condition. [NSW](https://vasp.at/wiki/index.php/NSW) · [EDIFF](https://vasp.at/wiki/index.php/EDIFF) · [EDIFFG](https://vasp.at/wiki/index.php/EDIFFG)
4. For precision work, compare the actual target quantity against cutoff, k-point, FFT/projection, and smearing changes. The Wiki gives `EDIFF=10⁻⁶ eV` as a possible starting point for accurate calculations, not a universal guarantee. `PREC=Accurate` can provide denser grids; explicit `ENCUT` convergence remains necessary. [PREC](https://vasp.at/wiki/index.php/PREC) · [ENCUT](https://vasp.at/wiki/index.php/ENCUT) · [KPOINTS](https://vasp.at/wiki/index.php/KPOINTS) · [ISMEAR](https://vasp.at/wiki/index.php/ISMEAR) · [SIGMA](https://vasp.at/wiki/index.php/SIGMA)
5. For variable-cell results, review residual stress and test the cell/energy response at higher cutoff. Pulay stress can affect volume optimization. If a higher-precision static check shows residual forces or stress above the target, the Wiki recommends continuing relaxation at that precision. [Pulay stress](https://vasp.at/wiki/index.php/Pulay_stress) · [Volume relaxation](https://vasp.at/wiki/index.php/Volume_relaxation)

## Review the static handoff

- A typical static SCF uses the final relaxed `CONTCAR` as the static input structure, with `NSW=0` and `IBRION=-1`; retain the same physical model and verify the actual restart behavior. [CONTCAR](https://vasp.at/wiki/index.php/CONTCAR) · [NSW](https://vasp.at/wiki/index.php/NSW) · [IBRION](https://vasp.at/wiki/index.php/IBRION)
- The restart tags depend on which files exist and whether the cell, cutoff, or k mesh changed. Review the VASP restart guidance for `ISTART`, `ICHARG`, `LWAVE`, and `LCHARG`; do not assume an input request proves that a restart file was read. [ISTART](https://vasp.at/wiki/index.php/ISTART) · [ICHARG](https://vasp.at/wiki/index.php/ICHARG) · [LWAVE](https://vasp.at/wiki/index.php/LWAVE) · [LCHARG](https://vasp.at/wiki/index.php/LCHARG) · [Restart and output files cheat sheet](https://vasp.at/wiki/index.php/Restart_and_output_files_cheat_sheet)
- If available, `vasp.check_stage_handoff` provides bounded read-only evidence for a relaxation `CONTCAR` to static `POSCAR` transition. Review its convergence, parameter checks, warnings, and conflicts. Equal bytes are not proof of geometric equivalence, and the command does not perform or certify the calculation.
- Recheck the static calculation with `vasp.inspect_calculation` and `vasp.check_convergence`. A static calculation can have ionic status `not_applicable`; missing evidence remains `unknown`.

If precise energies and forces are both required for a metal, the Wiki advises checking tetrahedron static energies separately from forces obtained with a suitable smearing setup. [Smearing technique](https://vasp.at/wiki/index.php/Smearing_technique)

## Deterministic recipe for an existing pair

When auditing an existing relaxation-to-static pair on a trusted local shell, prefer the versioned recipe over manual chaining:

```text
dftw workflow run <workspace_id> --task <task> --recipe relax_to_static --relax-path <relax> --static-path <static>
dftw workflow verify <workspace_id> --task <task>
dftw workflow review <workspace_id> --task <task> --gate diagnosis --decision approved_with_caveats --note "<evidence summary>"
```

Use `--require-approval` with `dftw workflow prepare` and `dftw workflow approve` when an explicit pre-execution gate is needed. A `pending_review` pause marks missing, non-converged, or handoff-review findings that still require judgment.
