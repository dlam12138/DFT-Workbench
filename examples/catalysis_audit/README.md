# Zero-raw-data catalysis stress audit case study

This example exercises DFT Workbench on catalysis-oriented VASP edge cases without storing any third-party raw VASP files in Git. It verifies parser guardrails, dirty-data withholding, XML fallback, and honest cross-version comparison refusal. It does **not** expand the audited VASP `6.4.0`–`6.5.0` comparison matrix or establish scientific acceptance for any catalyst.

## Modes

- `--mode synthetic` (default, fully offline): generates compact anonymized fixtures at runtime (`legacy-saa-spin`, `oxide-ldau-xml-only`, `mxene-650-clean`, `dirty-overflow-outcar`) and checks expected guardrails and hash preservation.
- `--mode nomad`: queries the public NOMAD API for selected CC-BY-4.0 entries listed in [`catalog.json`](catalog.json), downloads **only** allowlisted plain-text files (`INCAR`, `KPOINTS`, `POSCAR`, `CONTCAR`, `OSZICAR`, `OUTCAR`, `vasprun.xml`, `XDATCAR`) within `--max-file-mb` (default 64 MiB), marks them read-only, runs Workbench audits, and confirms every file SHA-256 is unchanged. `POTCAR*`, `WAVECAR`, `CHGCAR`, and `CHG` are never fetched.

## Run on Windows PowerShell

```powershell
$work = Join-Path $env:TEMP ("dftw-cat-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\catalysis_audit\run.py --mode synthetic --workdir $work --json

# Live NOMAD replay (requires network access)
$nomadWork = Join-Path $env:TEMP ("dftw-cat-nomad-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\catalysis_audit\run.py --mode nomad --entries ti3c2o2_vasp650 --workdir $nomadWork --json
```

## Run on Linux / macOS

```bash
work=$(mktemp -d "${TMPDIR:-/tmp}/dftw-cat-XXXXXX")
.venv/bin/python examples/catalysis_audit/run.py --mode synthetic --workdir "$work" --json

nomad_work=$(mktemp -d "${TMPDIR:-/tmp}/dftw-cat-nomad-XXXXXX")
.venv/bin/python examples/catalysis_audit/run.py --mode nomad --entries ti3c2o2_vasp650 --workdir "$nomad_work" --json
```

## Referenced CC-BY-4.0 NOMAD entries

| Slug | Entry ID | VASP header family | Audit focus |
|---|---|---|---|
| `ruo2_co2rr_ocho` | `--3hBedCnC_eq9u5WzE3DpxnLsO6` | `5.4.1` | BEEF-vdW (`GGA=BF`), legacy refusal, skips `CHG`/`CHGCAR`/`WAVECAR` |
| `ircu_saa_c_ontop` | `--8Ze7USzNhSR8vPkoWm8KCd_l-m` | `5.4.4.18Apr17-6-g9f103f2a35` | `ISPIN=2`, optB86b-vdW (`GGA=MK`), legacy refusal |
| `ti_mxene_oh_freq` | `--Sr55SvYaYpkJxD5fy3rAbc2LM4` | `5.4.4.18Apr17-6-g9f103f2a35` (NOMAD metadata: `5.4.4.18 Apr17`) | `IBRION=5` vibrations, `IVDW=11`, UTF-8 `INCAR` comments, no XML |
| `comno_oer_h2o_ldau` | `2RTMWEpusNcD4n_b4yhnBH1n3sox` | `6.2.1` | `ISPIN=2`, `LDA+U`, XML-only fallback with `XDATCAR` |
| `ti3c2o2_vasp650` | `QPR3mc_RBs7cHURZMSxz93-lGqvE` | `6.5.0` | Baseline inside audited `6.4.0`–`6.5.0` gate (`IVDW=12`) |

All outputs stay isolated inside `$workdir`; inherited `DFTW_HOME` and `DFTW_CONFIG` are ignored.
