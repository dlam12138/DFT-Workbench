# Synthetic Si 6.5.0 public demo

This is a fully synthetic, two-atom primitive-cell silicon example. Its generated input files follow the VASP 6.5.0 format, use `ISPIN=1`, and contain no SOC, hybrid-functional settings, or POTCAR body. The example demonstrates Workbench parsing, convergence records, electronic-structure analysis, exports, and readback validation. It is not a VASP run and does not establish scientific acceptance for silicon or for VASP results.

## Run on Windows PowerShell

From the repository root, create a fresh work directory and run the base workflow:

```powershell
$work = Join-Path $env:TEMP ("dftw-si650-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\si650\run.py --workdir $work --json
```

The script writes generated, read-only VASP fixtures to `$work\inbox`, the Workbench home to `$work\home`, and derived exports to `$work\output`. The demo always uses the configuration under its own home, even when the shell sets `DFTW_HOME` or `DFTW_CONFIG`. The inbox is registered as a read-only workspace and kept outside the configured output root. The script verifies that the `si-static/POSCAR` bytes match `si-relax/CONTCAR` and that input-file SHA-256 hashes remain unchanged.

To also run Sumo's band plot with a total DOS panel, use an environment containing Sumo and pymatgen:

```powershell
$sumoWork = Join-Path $env:TEMP ("dftw-si650-sumo-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\si650\run.py --workdir $sumoWork --with-sumo --sumo-python .\.venv-sumo\Scripts\python.exe --json
```

The optional path creates a PNG and validates its Sumo manifest and numerical readback. Sumo's numeric checks do not replace visual review or scientific validation.

## Check an MCP handoff

With the project's `mcp` extra available in the same Python environment, use a fresh work directory.

```powershell
$mcpWork = Join-Path (Get-Location) ("output/si-mcp-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\si650\run.py --workdir $mcpWork --with-mcp --json
```

The SDK starts two local stdio servers in sequence. The first checks P0 fingerprints for both stages,
computes the minimum-image distance between sites 1 and 2 in the relaxed CONTCAR, and exports their coordinates.
The second uses a separate home with no registered workspace. It checks that access to `si650` is denied,
then verifies the CSV and its manifest through `data_export.validate`. No desktop app or remote host is needed.

Look for `mcp.distance_A` near 2.351259, two rows, `reader_source_denied=true` and `verified=true`.
The files are `output/demo/si-relax/structure.csv` and `structure.csv.manifest.json` under the new work directory.
If the SDK is missing, omit `--with-mcp` to run the base demo. The flag also works with `--with-sumo`.
Use a fresh directory after any interrupted run and inspect existing outputs before retrying.

## Expected results

- `si-relax`: electronic, ionic, and completed states are `converged`; ionic energy has 2 rows and ends at −10.2 eV, while the SCF series has 4 rows and ends at −10.2 eV.
- `si-static`: electronic and completed states are `converged`; ionic convergence is `not_applicable`. Its ionic series has 1 row and its SCF series has 2 rows; both end at −10.25 eV.
- The synthetic DOS has 5 points, uses the calculation Fermi level at 0 eV, and peaks at 2 eV with 1.5 states/eV. The sampled path has an indirect 1.1 eV gap, a 1.4 eV minimum direct gap, VBM −0.5 eV, and CBM 0.6 eV.
- Energy CSV/JSON and DOS CSV exports are read back from disk and checked with `data_export.validate`; each must report `verified=true`.
- The JSON summary records deterministic assertions, warnings, input hashes, and basic-workflow timing. Its documented dynamic fields include runtime, run identifiers, timestamps, and temporary-directory details.

The complete declaration and fixed values are in [`case.json`](case.json) and [`expected.json`](expected.json). All raw-format fixtures are created at runtime; no raw VASP files are stored in this example directory.
