# compute_jobs

Offline Slurm planning and local status for a VASP job on a registered server.
This plugin is **disabled by default**; enable it explicitly with
`dftw plugins enable compute_jobs`.

## Tools

- `compute_jobs.profiles` — returns profile IDs, input-set aliases, and limits
  only. It never returns hosts, users, local key paths, or server directories.
- `compute_jobs.prepare` — accepts optional `result_set=basic|dos` (default
  `basic`) and generates `run.sh` and `plan.json` under
  `security.output_root/compute_jobs/plans/<run_id>/` and returns their relative
  `script_path` and `plan_path` for hand-off to the trusted local approval step.
  The fixed plan binds the ordered result-file list; `dos` appends `DOSCAR`
  after the seven basic result files. The script is a fixed template with typed
  `#SBATCH` values, one `srun`, and no free-form command, environment, or argv.
  The call is fully offline.
- `compute_jobs.status` — reads the local plan and ledger only. It never opens a
  network connection; run `dftw compute sync RUN_ID` in a trusted local shell to
  query the scheduler.

## Trusted local steps

Preparation does not grant execution. A user must review and approve the exact
plan and script on the local machine:

```text
dftw compute approve RUN_ID
dftw compute submit RUN_ID   # only after approval
dftw compute sync RUN_ID
dftw compute fetch RUN_ID    # only after a confirmed terminal state
```

Approval binds the script hash, plan hash, site configuration digest, and
resources. A consumed approval cannot be reused, and a lost submission reply is
kept as pending verification instead of being sent again.

Fetched files are limited to `INCAR`, `POSCAR`, `KPOINTS`, `CONTCAR`, `OUTCAR`,
`OSZICAR`, and `vasprun.xml`; plans using `result_set=dos` also fetch `DOSCAR`.
All files use a bounded total size and SHA-256 read-back.
Results live at `security.output_root/compute_jobs/results/<run_id>/` and can be
registered as a read-only workspace for the existing VASP readers. A finished
scheduler job is not proof of scientific convergence.
