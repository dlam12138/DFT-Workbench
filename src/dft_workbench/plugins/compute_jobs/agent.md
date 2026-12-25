# compute_jobs

Offline Slurm planning and local status for a VASP job on a registered server.
This plugin is **disabled by default**; enable it explicitly with
`dftw plugins enable compute_jobs`.

## Tools

- `compute_jobs.profiles` — returns profile IDs, input-set aliases, and limits
  only. It never returns hosts, users, local key paths, or server directories.
- `compute_jobs.prepare` — accepts optional `result_set=basic|dos|band` (default
  `basic`) and generates `run.sh` and `plan.json` under
  `security.output_root/compute_jobs/plans/<run_id>/` and returns their relative
  `script_path` and `plan_path` for hand-off to the trusted local approval step.
  The fixed plan binds the ordered result-file list: `basic` contains the seven
  base files, `dos` appends `DOSCAR`, and `band` appends `EIGENVAL` and `PROCAR`
  after the base files. These sets use plan/result-manifest schema versions
  1.0, 2.0, and 3.0 respectively. The script is a fixed template with typed
  `#SBATCH` values, one `srun`, and no free-form command, environment, or argv.
  The call is fully offline.
- `compute_jobs.status` — reads the local plan and ledger only, including
  sanitized reassignment lineage (`reassigned_from` / `reassigned_to`, never
  private `reason` text or site paths). It never opens a network connection; run
  `dftw compute sync RUN_ID` in a trusted local shell to query the scheduler.

## Trusted local steps

Preparation does not grant execution. A user must review and approve the exact
plan and script on the local machine:

```text
dftw compute approve RUN_ID
dftw compute submit RUN_ID   # only after approval
dftw compute sync RUN_ID
dftw compute fetch RUN_ID    # only after a confirmed terminal state
dftw compute reassign SOURCE_RUN_ID --to-profile TARGET_PROFILE  # creates a new unapproved plan; never auto-cancels or auto-submits
```

Approval binds the script hash, plan hash, site configuration digest, and
resources. A consumed approval cannot be reused, and a lost submission reply is
kept as pending verification instead of being sent again.

Fetched files are selected from `INCAR`, `POSCAR`, `KPOINTS`, `CONTCAR`, `OUTCAR`,
`OSZICAR`, and `vasprun.xml`. `dos` adds `DOSCAR`; `band` adds `EIGENVAL` and
`PROCAR`. Each file is capped at 512 MiB and the configured per-job result limit
applies to their aggregate. Manifests preserve the requested file order and
separate confirmed missing files from files not checked after quota exhaustion.
Results live at `security.output_root/compute_jobs/results/<run_id>/` and can be
registered as a read-only workspace for the existing VASP readers. A finished
scheduler job is not proof of scientific convergence.
