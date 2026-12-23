<div align="center">

<h1>DFT Workbench</h1>

<p>A local, plugin-based, agent-agnostic workbench for computational materials science.<br>
First engine: VASP.</p>

<p>
<img alt="Platform: Windows | Linux | macOS" src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-0078D4">
<img alt="Python: 3.13" src="https://img.shields.io/badge/Python-3.13-3776AB">
<img alt="VASP: 6.4.0–6.4.3 and 6.5.0" src="https://img.shields.io/badge/VASP-6.4.0%E2%80%936.4.3%20%2F%206.5.0-2E8B57">
<img alt="MCP SDK: 2.3.0" src="https://img.shields.io/badge/MCP%20SDK-2.3.0-6F42C1">
<img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-blue">
</p>

<p><strong>English</strong> · <a href="docs/README.zh-CN.md">简体中文</a></p>

<p>
<a href="#features">Features</a> ·
<a href="#architecture-overview">Architecture</a> ·
<a href="#quick-start">Quick Start</a> ·
<a href="#built-in-plugins">Plugins &amp; Tools</a> ·
<a href="#integrated-projects">Integrated Projects &amp; References</a> ·
<a href="#slurm-jobs">Slurm Jobs</a> ·
<a href="#documentation">Documentation</a> ·
<a href="#validation-scope">Validation Scope</a>
</p>

</div>

## Why DFT Workbench

DFT Workbench keeps scientific file access, command execution, and evidence boundaries explicit:

- **Repo-as-Workbench for Agents.** Clone the repository and open the folder with your coding Agent—deterministic parsing, typed schemas, and path guards live in code, while `AGENTS.md`, `skills/`, and local MCP/CLI tools let the Agent act as an adaptive research interface.
- **Raw calculations stay read-only.** VASP readers inspect registered calculation folders; derived files go under the configured output root.
- **One command bus serves three interfaces.** CLI, Python `Workbench`, and MCP stdio call the same `Runtime.call` implementation.
- **Scientific states stay distinct.** `converged`, `not_converged`, `not_applicable`, and `unknown` are not interchangeable.
- **Missing data stays missing.** Unavailable values remain `null` or absent; they are never coerced to zero.
- **Exports are checked.** CSV/JSON output is accompanied by a manifest and read-back verification; file verification does not establish scientific validity.
- **Cross-platform local host (Windows, Linux, macOS).** Unsupported operating systems fail early with `PLATFORM_UNSUPPORTED`. All three platforms use the local OpenSSH client to connect to remote POSIX/Bash Slurm sites ([ADR 0026](docs/adr/0026-cross-platform-local-host.md); verified locally and in public GitHub Actions CI across `windows-2025`, `ubuntu-24.04`, and `macos-15`).
- **Deterministic workflows & Policy Seam.** Trusted local `dftw workflow` chains repeatable `relax_to_static`, `electronic_bundle`, and controlled `derived_inputs` recipes with hash-chained event logs and explicit approval/review gates; optional `workflow_board` exposes a sanitized read-only MCP view.

> [!NOTE]
> The project is local-first and agent-agnostic. MCP is a local stdio interface; it does not expose a remote HTTP service.

## Features

- **Computational audit guardrails:** Read and compare bounded VASP records (plus standalone QE PWSCF outputs) through an explicitly registered workspace, with strict three-axis convergence checks and exact-version comparability gates (`6.4.0`–`6.4.3`, `6.5.0`).
- **Catalysis & MLIP data governance:** Page `OUTCAR` ionic frames via `vasp.read_ionic_frames`, filter and export Extended XYZ (`extxyz`) via `data_export.export_extxyz` with stress conversion (`-0.1 / 160.2176634`) and independent semantic readback, and replay catalysis edge cases with the zero-raw-data `examples/catalysis_audit/` case study.
- **Deterministic workflows & controlled derived inputs:** Orchestrate `relax_to_static`, `electronic_bundle`, and offline `derived_inputs` v1.0 recipes through trusted local `dftw workflow` with dual Policy Seam gates (`potcar_file_present=false`), optionally observe paused gates via read-only `workflow_board`, and assemble site-side `POTCAR` files over Slurm with `dftw compute check-potcar` / `prepare-derived` (schema `4.0`).
- **Analysis, plotting & cited knowledge:** Analyze DOS/PDOS, bands, sampled-path band gaps, and d-band centers (`electronic_structure`), export verified CSV/JSON tables (`data_export`), run fixed Sumo plotting/analysis operations (`sumo`), and search a local cited knowledge corpus with optional PDF/OCR workers (`knowledge`).

## Architecture Overview

```mermaid
flowchart LR
    subgraph Interfaces["Interfaces"]
        CLI["CLI: dftw"]
        Python["Python API: Workbench"]
        MCP["MCP stdio"]
        Worker["Bounded MCP worker"]
        MCP --> Worker
    end

    subgraph Core["Core Runtime and Guards"]
        Runtime["Runtime.call"]
        Registry["Command Registry"]
        Schema["tools.toml Schema"]
        Workspace["WorkspaceRegistry"]
        Output["Output and Provenance"]
        Runtime --> Registry
        Runtime --> Schema
        Runtime --> Workspace
        Runtime --> Output
    end

    CLI --> Runtime
    Python --> Runtime
    Worker --> Runtime

    subgraph Plugins["Built-in Plugins"]
        VASP["vasp"]
        Analysis["electronic_structure"]
        Export["data_export"]
        Sumo["sumo"]
        Knowledge["knowledge"]
        Jobs["compute_jobs"]
    end

    Registry --> VASP
    Registry --> Analysis
    Registry --> Export
    Registry --> Sumo
    Registry --> Knowledge
    Registry --> Jobs
```

The core validates declared tool inputs and routes calls. Plugins own their scientific or domain logic; cross-plugin calls use public Runtime commands.

## Built-in Plugins

| Component | Default status | What it provides |
|---|---|---|
| Core | Always loaded | Runtime, configuration, workspace registry, shared result envelopes, path guards, provenance, CLI/Python/MCP interfaces, and `core.echo`. |
| `vasp` | Enabled by default | Bounded P0 readers, workspace scan, calculation inspection, convergence evidence, series extraction, comparison, stage-handoff checks, `read_ionic_frames` (`OUTCAR` per-step audit), and native DOSCAR/EIGENVAL/PROCAR/electronic-context readers. |
| `data_export` | Enabled by default | Verified CSV/JSON for VASP series, electronic analyses, ten scientific tables, and gated Extended XYZ (`extxyz`) export for MLIP curation. |
| `electronic_structure` | Optional | DOS/PDOS, bands, sampled-path band gaps, and d-band centers, derived through VASP public commands. |
| `thermodynamics` | Optional | Inspect [reported OUTCAR vibrations](docs/CLI.md#振动与热力学) and calculate harmonic or molecular ideal-gas corrections at a specified temperature. |
| `catalysis` | Optional | Check [adsorption, balanced surface reactions and candidate barriers](docs/CLI.md#静态能量与催化分析) for neutral static PBE calculations. |
| `qe` | Optional | [Inspect Quantum ESPRESSO PWSCF output](docs/CLI.md#quantum-espresso), page SCF cycles, iterations and forces, and check final pressure against an explicit target. Works without the VASP plugin. |
| `structure_analysis` | Optional | Measure [site distances, coordination and displacements](docs/CLI.md#结构分析), check direct-coordinate constraints against CONTCAR, review possible same-element reordering with `check_site_order`, [track saved XDATCAR frames](docs/CLI.md#轨迹检查), and [check Bader integrals against site positions](docs/CLI.md#bader-积分). |
| `convergence` | Optional | Compare energy across existing ENCUT, regular Γ mesh, and uniform lattice scans. |
| `sumo` | Optional | Sumo 3.0.0 capability discovery, six typed operations, and compatible `sumo.plot` / `sumo.validate` tools. |
| `knowledge` | Optional | Cited local retrieval through `knowledge.search` and `knowledge.read`; maintenance commands remain trusted local operations. |
| `compute_jobs` | Optional | Offline Slurm plan and script preparation, including basic, DOS, and band result sets (plus schema `4.0` derived-input batch submission via `dftw compute prepare-derived`); SSH checks and job lifecycle actions use the local `dftw compute` interface. |
| `workflow_board` | Optional | Sanitized, read-only projection of `runs/<task>/` workflow task boards, pause gates, and optional hash-verified event tails (`workflow_board.list`, `workflow_board.status`) under frozen MCP workspace snapshots ([ADR 0030](docs/adr/0030-readonly-mcp-workflow-board.md)). |

With the default `vasp` and `data_export` plugins, the model tool catalog has **23 tools**. Enabling all twelve built-in plugins exposes **57 tools**. The standalone starter exposes three tools, `core.echo`, `knowledge.search`, and `knowledge.read`.

> [!IMPORTANT]
> A completed job is not proof of scientific convergence. File integrity, parsed status, scientific applicability, and visual review are separate evidence.

## Visual Showcase

![Agent convergence check on synthetic Si](docs/assets/demo/agent-convergence.png)
*Synthetic Si in VASP 6.5.0 file format. Illustrative output only; this is not a real calculation or scientific acceptance.*

![Band and DOS views for synthetic Si](docs/assets/demo/band-dos.png)
*Synthetic Si in VASP 6.5.0 file format. Illustrative output only; this is not a real calculation or scientific acceptance.*

![Workbench compute settings window](docs/assets/demo/compute-settings.png)
*Example-cluster placeholder values in an isolated temporary settings window; this is not a live site setup or acceptance, and the paths are illustrative.*

## Workflow Highlights

### 5-Minute Public Demo (`examples/si650`)

Run the self-contained synthetic Si workflow from the repository root. It demonstrates convergence, electronic analysis, exports, and read-back checks using generated fixtures; it is not a VASP run or evidence of scientific acceptance.

```powershell
# Windows PowerShell
$work = Join-Path $env:TEMP ("dftw-si650-" + [guid]::NewGuid().ToString("N"))
.\.venv\Scripts\python.exe .\examples\si650\run.py --workdir $work --json
```

```bash
# Linux / macOS
work=$(mktemp -d "${TMPDIR:-/tmp}/dftw-si650-XXXXXX")
.venv/bin/python examples/si650/run.py --workdir "$work" --json
```

Add `--with-mcp` in an environment with the MCP extra to export the Si coordinates through one local server
and [verify the handoff](examples/si650/README.md#check-an-mcp-handoff) through a second server with no registered workspace.

See the [demo instructions](examples/si650/README.md) and [expected results](examples/si650/expected.json).

### Zero-Raw-Data Catalysis Stress Audit (`examples/catalysis_audit`)

Exercise dirty-`OUTCAR` withholding, XML-only fallback, and cross-version refusal offline (`--mode synthetic`) or against public CC-BY-4.0 NOMAD archives (`--mode nomad`) without committing raw VASP files:

```bash
work=$(mktemp -d "${TMPDIR:-/tmp}/dftw-cat-XXXXXX")
.venv/bin/python examples/catalysis_audit/run.py --mode synthetic --workdir "$work" --json
```

See [examples/catalysis_audit/README.md](examples/catalysis_audit/README.md).

### Gated MLIP `extxyz` Curation

Inspect `OUTCAR` ionic steps and export filtered Extended XYZ datasets with explicit energy definitions, VASP `in kB` → `eV/Å³` stress conversion, and independent semantic manifest verification:

```bash
dftw --json call vasp.read_ionic_frames --params '{"workspace_id":"project","calculation_path":"md-run","limit":16}'
dftw --json call data_export.export_extxyz --params '{"workspace_id":"project","calculation_path":"md-run","max_force_ev_per_a":1.0}'
dftw --json call data_export.validate --params '{"manifest_path":"exports/project/md-run/ionic_frames.extxyz.manifest.json"}'
```

### Deterministic Workflows, Derived Inputs & Read-Only Observation

Use trusted local `dftw workflow` for versioned `relax_to_static`, `electronic_bundle`, and dual-gated offline `derived_inputs` recipes (`potcar_file_present=false`), then verify site-side `POTCAR` aliases and submit schema `4.0` batches through `dftw compute`:

```bash
dftw --json workflow prepare project --task gaas-encut --recipe derived_inputs --source-path gaas --calc-type static --scan-mode encut --encut-values 400,500,600 --kmesh 4x4x4 --potcar-alias Ga=Ga_d --potcar-alias As=As
dftw --json workflow approve project --task gaas-encut --spec-sha256 <SPEC_SHA256> --reason "Reviewed scan settings"
dftw --json workflow run project --task gaas-encut
dftw --json workflow verify project --task gaas-encut
dftw --json compute check-potcar SITE_ID LIB_ID --alias Ga_d --alias As
```

Optionally enable `workflow_board` (`dftw plugins enable workflow_board`) for sanitized read-only `workflow_board.list` and `workflow_board.status` MCP queries. See [WORKFLOWS](docs/WORKFLOWS.md) and [ADR 0030](docs/adr/0030-readonly-mcp-workflow-board.md).

### Isolated 3-Zone User Workspace

Keep source calculations in an inbox outside `security.output_root`; Workbench places `runs` and `deliverables` below the output root.

```powershell
dftw workspace init --id catalyst --name "Catalyst project" --inbox-root "D:\DFT\inbox"
dftw workspace paths catalyst
dftw workspace collect catalyst --task review --run-id RUN_ID
```

### One-Command Setup Check

```powershell
dftw setup check
dftw setup check --component compute --profile SITE_ID
dftw setup check --component sumo
dftw setup sumo --python-executable "D:\sumo-env\Scripts\python.exe" --output-root "D:\DFT\output"
```

`setup check` is a zero-write local diagnostic for a missing or empty home and can run before `starter init`.

### Stage Handoff Check

Compare relaxation `CONTCAR` with the next static calculation's `POSCAR`, along with convergence and parameter evidence:

```powershell
dftw --json call vasp.check_stage_handoff --params '{"source_workspace_id":"project","source_calculation_path":"relax","target_workspace_id":"project","target_calculation_path":"static"}'
```

Matching bytes do not establish geometric equivalence.

### Slurm `band` Retrieval

`compute_jobs.prepare` accepts `result_set="band"` to request the seven basic result files plus `EIGENVAL` and `PROCAR` (schema 3.0). The fixed set remains subject to per-file and site transfer limits.

```powershell
dftw --json call compute_jobs.prepare --params '{"profile_id":"SITE_ID","input_set_id":"INPUT_SET","memory_mib_per_node":8192,"walltime_min":30,"result_set":"band"}'
```

### Public Research Skill

The independently written [VASP research workflow Skill](skills/vasp-research-workflow/README.md) (`0.3.0`, including negative-result interpretation guardrails, BibTeX citations, and license boundaries) is based on public VASP Wiki material. Use the manifest-driven installer (`scripts/install-skills.ps1` with `-List`/`-Check`/`-TargetDir` on Windows, or `scripts/install-skills.sh` with `--list`/`--check`/`--target-dir` on Linux/macOS), then explicitly ask the target Agent to load the Skill; installing files does not update an active session.

## Quick Start

### Open with Your Agent (Repo-as-Workbench)

You do not need to memorize every CLI flag to use DFT Workbench. Clone the repository and open the folder directly in your preferred coding Agent (such as OpenAI Codex, Claude Code, DSH, or Cursor):

```powershell
git clone https://github.com/dlam12138/DFT-Workbench.git
cd DFT-Workbench
```

Once opened in the project directory, three layers work together for the Agent:

1. **Instructions & truth boundary:** [AGENTS.md](AGENTS.md) (and `CLAUDE.md`) routes the Agent to module rules, contracts, and the verified scope in [docs/P0_STATUS.md](docs/P0_STATUS.md).
2. **Typed, guarded execution:** `dftw mcp serve`, `dftw --json call`, and Python `Workbench` expose the same bounded tools so the Agent inspects read-only inputs and verifies derived outputs.
3. **Reusable domain workflows:** [skills/](skills/README.md) and the local `knowledge` corpus provide plotting workflows and cited reference cards.

Paste a starter prompt like this after opening the folder:

```text
Read AGENTS.md and docs/P0_STATUS.md first. Help me set up the Python 3.13
environment (.[vasp,mcp,dev]), show me the local command to register my VASP directory
as a read-only workspace, then inspect calc-001 for electronic/ionic convergence and
export its ionic_energy series to CSV with manifest verification.
```

> [!TIP]
> Repository instruction files are not assumed to auto-load in every host—explicitly asking your Agent to read `AGENTS.md` works across any client (see [Agent compatibility](docs/AGENT_COMPATIBILITY.md)). Workspace registration (`dftw workspace add`) and Slurm job approval (`dftw compute approve`) remain trusted local user actions.

### Standalone Wheel & Local Starter

Build and install a wheel by following the [delivery guide](docs/DELIVERY.md). Initialize a starter only in a fresh, empty or nonexistent home. Do not run `doctor` or another command that creates files there before `starter init`. If `DFTW_CONFIG` is set in the current PowerShell session, remove it before initialization.

```powershell
# Use the dftw executable from the clean wheel installation.
dftw --home E:\dftw-starter-new starter init
dftw --home E:\dftw-starter-new knowledge fetch
dftw --home E:\dftw-starter-new knowledge search "ENCUT" --limit 3
```

The starter exports six self-owned knowledge cards and local catalog resources, registers the `starter` workspace, and enables only `knowledge`. Its fetch reads those local cards without network access. Applicability remains unknown; private GaAs data, third-party snapshots, OCR assets, and a Sumo environment are not included.

### Developer Quick Start (Python 3.13: Windows / Linux / macOS)

```powershell
# Windows PowerShell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[vasp,mcp,dev]"

dftw doctor
dftw plugins list
dftw workspace add --name project --path "E:\path\to\vasp-project"
dftw --json call vasp.scan_workspace --params '{"workspace_id":"project"}'
dftw --json call vasp.inspect_calculation --params '{"workspace_id":"project","calculation_path":"calc-001"}'
dftw --json call data_export.export --params '{"workspace_id":"project","calculation_path":"calc-001","series_name":"ionic_energy","format":"csv"}'
```

```bash
# Linux / macOS
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[vasp,mcp,dev]"
```

To check a quiet archive for duplicate P0 file sets, add `"fingerprint":"p0_sha256"` to the scan parameters.
Review skipped directories, missing files and truncation before interpreting [matching hashes](docs/DATA_SCHEMA.md#归档指纹).

The local host requires CPython 3.13 on Windows, Linux, or macOS. Use a fresh diagnostic home for first-run checks if you do not want to touch an existing configuration.

### Optional Backends & Where They Live

You do **not** need to download optional backends or models into the repository folder. DFT Workbench never auto-installs packages or downloads models at runtime; each optional tier lives in its own clean location and is bound through local user configuration (`%APPDATA%\dft-workbench\config.toml` on Windows, `~/Library/Application Support/dft-workbench/config.toml` on macOS, `~/.config/dft-workbench/config.toml` or `$XDG_CONFIG_HOME` on Linux, or `--home` / `DFTW_HOME`):

| Tier | Backends | How to install & bind | Where it lives |
|---|---|---|---|
| **Python extras** | `pymatgen` (`[vasp]`), `mcp` (`[mcp]`), `dev` | `pip install "dft-workbench[vasp,mcp]"` or `pip install -e ".[vasp,mcp,dev]"` | Your active Python 3.13 virtual environment |
| **Isolated local backends** | `Sumo 3.0.0`, `RapidOCR` + ONNX models, `MinerU` | Install in any separate local venv/folder (or use `knowledge/scripts/install_ocr_site.py`), then bind via `dftw setup sumo --python-executable ...` or `[plugins.knowledge]` in `config.toml` | Any local directory outside tracked repo paths (`.venv-sumo` / `.ocr-site` are only git-ignored dev conventions) |
| **External / site software** | `VASP`, `Slurm`, `Origin` (optional OPJU) | Independently installed/licensed; configure Slurm via `dftw compute settings` or `dftw compute init` | External host / cluster or separate licensed desktop app |

Run the zero-write check `dftw setup check` at any time to see what is configured or missing. If you open this repository with a coding Agent, it follows [AGENTS.md](AGENTS.md) to diagnose with `dftw setup check` first, guide placement outside tracked paths, and ask for your confirmation before installing packages or editing persistent configuration. See [SUMO_WORKFLOW](docs/SUMO_WORKFLOW.md), [OCR_BACKEND](knowledge/OCR_BACKEND.md), [KNOWLEDGE](docs/KNOWLEDGE.md), and [COMPUTE_JOBS](docs/COMPUTE_JOBS.md) for per-backend setup details.

### Electronic Structure Analysis

Enable the optional analysis plugin, then call its tools through the shared command bus. `data_export.export_electronic` is exposed by `data_export` and calls the analysis plugin on demand.

```powershell
dftw plugins enable electronic_structure
dftw --json call electronic_structure.dos --params '{"workspace_id":"project","calculation_path":"calc-001","energy_reference":"calculation_fermi","limit":64}'
dftw --json call electronic_structure.band_gap --params '{"workspace_id":"project","calculation_path":"calc-001"}'
dftw --json call data_export.export_electronic --params '{"workspace_id":"project","calculation_path":"calc-001","dataset":"pdos","elements":["Ga"],"orbitals":["d"],"format":"csv"}'
```

Native VASP readers expose bounded DOSCAR, EIGENVAL, PROCAR, and electronic-context records. The separate analysis plugin derives DOS/PDOS, bands, sampled-path band edges, and d-band centers. Layout and scientific coverage remain bounded by [P0_STATUS](docs/P0_STATUS.md).

<a id="slurm-jobs"></a>
### Export a scientific table

With a registered workspace and a readable CONTCAR, the default plugins can export site coordinates.
Use a fresh output name and keep the adjacent manifest with the data.

```powershell
dftw --json call data_export.export_table --params '{"workspace_id":"project","calculation_path":"relax","dataset":"structure","source":"CONTCAR","format":"csv","output_path":"tables/final.csv"}'
dftw --json call data_export.validate --params '{"manifest_path":"tables/final.csv.manifest.json"}'
```

Check both `data.verified` and `data.status`. A verified file may still carry partial scientific evidence.
[Choose a table and its options](docs/API.md#科学数据表导出). Optional providers are required only for the selected analysis or engine.

### VASP Jobs on Slurm

On a desktop, `dftw compute settings` opens the site form. In a headless session, `dftw compute init` creates a configuration template. Run `dftw compute check PROFILE` to check a saved site before registering an input set. When the inputs are ready, enable the optional `compute_jobs` plugin, replace `PROFILE` and `INPUT_SET` with your configured aliases, then check the site and input set, prepare a plan, review and approve the individual run, and use the local CLI for its lifecycle:

```powershell
dftw plugins enable compute_jobs
dftw compute check PROFILE INPUT_SET
dftw --json call compute_jobs.prepare --params '{"profile_id":"PROFILE","input_set_id":"INPUT_SET","memory_mib_per_node":2048,"walltime_min":30}'
dftw compute approve RUN_ID
dftw compute submit RUN_ID
dftw compute watch RUN_ID --fetch
```

`compute_jobs.prepare` creates a reviewable plan and script under the derived output root. The local `watch --fetch` command follows the approved run and retrieves verified files when the scheduler reports a terminal state. The `sync` and `fetch` commands are also available separately. [Slurm job guide](docs/COMPUTE_JOBS.md)

Use `compute analyze-scan` with the Workbench run IDs to verify archives and analyze a convergence scan. Add `--watch` to follow submitted Slurm jobs and fetch their results in the same command. Add `--report NAME` to save the points CSV, full analysis JSON, and verification manifest. [Analyze a scan](docs/COMPUTE_JOBS.md#按作业号分析收敛扫描)

Run `dftw compute list-scan-reports` to find saved report names. Use `dftw compute verify-scan-report NAME` to check a report offline. Add `--verify-inputs` to match its recorded inputs against the local job archives. [Find a scan report](docs/COMPUTE_JOBS.md#查找扫描报告) · [Verify a scan report](docs/COMPUTE_JOBS.md#校验扫描报告)

### Sumo Plotting & Operations

Install and configure the optional Sumo backend, then use `sumo.capabilities` to inspect installed API coverage and supported inputs. Select a fixed typed operation: `sumo.bandplot`, `sumo.dosplot`, `sumo.phonon_bandplot`, `sumo.optplot`, `sumo.bandstats`, or `sumo.kgen`. The compatible `sumo.plot` and `sumo.validate` tools remain available. The six operations accept declared typed parameters; they do not expose arbitrary CLI flags or `kwargs`.

### Knowledge Corpus, PDF, OCR & MinerU

Use `knowledge.search` and `knowledge.read` for bounded, cited retrieval. Trusted local maintenance commands handle catalog fetch, local-file ingestion, index rebuild, withdrawal, verification, and evaluation. There is no separate `knowledge.import` command.

From a checkout, run `python -B knowledge/workflow_cards/evaluate.py` to try [12 workflow cards and 66 labelled or exploratory questions](knowledge/workflow_cards/README.md) without connecting to a service. Each run builds a separate local index, checks every citation and reports misses by language. The example is independent of the installed starter.

The default PDF path and optional offline RapidOCR backend remain available. MinerU 4.2.3 is an optional local PDF worker for native text extraction and scanned-page OCR. OCR citations preserve page locations and require checking the source PDF; OCR prose cannot establish parameter values. See the [knowledge guide](docs/KNOWLEDGE.md) and [OCR backend guide](knowledge/OCR_BACKEND.md).

### Three-Interface Parity

All three interfaces reach the same command implementation:

```powershell
dftw --json call core.echo --params '{"message":"parity"}'
```

```python
from dft_workbench import Workbench

with Workbench.from_config() as workbench:
    print(workbench.call("core.echo", message="parity").to_jsonable())
```

```text
dftw mcp serve
# MCP clients discover core_echo through tools/list and invoke it with tools/call.
```

MCP tool names replace dots with underscores, for example `core.echo` becomes `core_echo`. MCP calls execute through bounded workers using a connection-start configuration snapshot.

## Workspace & Security Model

Register a source directory as a trusted local-user action:

```powershell
dftw workspace add --name catalyst-project --path "D:\DFT\project"
dftw workspace list
```

Tools receive a `workspace_id` and a relative path, not an arbitrary model-supplied absolute path. The resolved path and each file are revalidated on every read. Traversal, absolute paths, links, oversized files, and paths outside the registered root are rejected. Raw VASP calculation directories remain read-only.

Model-visible results never expose POTCAR body text or raw tracebacks. Results contain bounded, declared records; the existing knowledge search/read contract can return bounded normalized passages with citations, and passage text is excluded from logs.

<a id="integrated-projects"></a>
## Integrated Projects & References

### Integrated Backends, Libraries & Protocols

| Project | Integration and role | Packaging boundary |
|---|---|---|
| [pymatgen](https://github.com/materialsproject/pymatgen) | Version range `>=2026.1,<2027`; optional `vasp` extra for VASP XML, structure, and input parsing with `Vasprun`, `Poscar`, `Incar`, and `Kpoints`. | Optional Python dependency; not part of the core install. |
| [Sumo](https://github.com/SMTG-Bham/sumo) | `sumo==3.0.0` powers the optional isolated plugin for electronic and phonon bands, DOS/PDOS, optical response, band statistics, and k-point path generation. Sumo's upstream APIs also handle supported [Phonopy](https://github.com/phonopy/phonopy) phonon inputs and [SeeK-path](https://github.com/materialscloud-org/seekpath) high-symmetry paths. | Optional backend in a fixed worker environment; API support is discovered with `sumo.capabilities`. |
| [Model Context Protocol Python SDK](https://github.com/modelcontextprotocol/python-sdk) | Pinned as `mcp==2.3.0` for the local stdio tool server and bounded worker lifecycle. | Optional `mcp` extra; the verified SDK range is this pinned version. |
| [Pydantic](https://github.com/pydantic/pydantic) | Pydantic v2 strict models validate versioned, typed data contracts; declared range is `>=2.10,<3`. | Core dependency. |
| [tomli-w](https://github.com/hukkin/tomli-w) | Writes TOML configuration; declared range is `>=1.0,<2`. | Core dependency. |
| [Hatchling](https://github.com/pypa/hatch) | `hatchling==1.27.0` is part of the pinned build toolchain for reproducible cross-platform packaging (`py3-none-any`). | Build-system dependency, not a runtime dependency. |
| [SQLite FTS5](https://www.sqlite.org/fts5.html) | Local full-text indexing and bilingual retrieval for the `knowledge` plugin. | Uses SQLite through Python; no remote search service is required. |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) / [pypdf](https://github.com/py-pdf/pypdf) | Optional native PDF text extraction providers for the `knowledge` plugin. | Separately provisioned local worker dependencies; not installed by the base package. |
| [RapidOCR](https://github.com/RapidAI/RapidOCR) + [ONNX Runtime](https://github.com/microsoft/onnxruntime) | Optional offline CPU OCR backend; the documented local environment pins `rapidocr-onnxruntime==1.3.25` and `onnxruntime==1.31.1`. | Isolated local site and model assets; not included in the project wheel. |
| [MinerU](https://github.com/opendatalab/MinerU) | Optional PDF-only worker, pinned at `4.2.3`, for native extraction and local OCR of scanned pages. | Separate local environment and verified model files; not bundled. |
| [Slurm](https://slurm.schedmd.com/) + [OpenSSH](https://www.openssh.com/) | The optional `compute_jobs` plugin prepares plans; trusted local commands use key-based SSH for remote Slurm checks and approved jobs using `sbatch`, `squeue`, `sacct`, `srun`, and `sinfo`. | Slurm and remote VASP are site-provided; the OpenSSH client (`ssh` / `ssh-keygen`) must be available on the local host. |

### External Software & Agent Hosts

These applications and hosts are installed separately; none is distributed in the DFT Workbench wheel.

| Software or host | Relationship to DFT Workbench | Distribution and evidence boundary |
|---|---|---|
| [VASP](https://www.vasp.at/) | Primary DFT engine for read-only parsing, electronic analysis, and generated Slurm scripts. | Running VASP requires its own license and executable. |
| [Origin / OriginPro](https://www.originlab.com/) | Optional external desktop target for editable `.opju` workflows through the `vasp-origin-tutorial-plots` skill. | Not a runtime dependency or part of the wheel. |
| [OpenAI Codex](https://openai.com/codex/), [DSH](https://www.npmjs.com/package/%40deepseek-ai/dsh) (`@deepseek-ai/dsh`), and [Claude Code](https://code.claude.com/docs/en/memory) | External Agent hosts; the project is agent-agnostic and documents MCP and instruction-file compatibility. | Host discovery and acceptance differ. See [Agent compatibility](docs/AGENT_COMPATIBILITY.md) and [P0 status](docs/P0_STATUS.md) for the exact evidence. |

### Referenced Scientific & Ecosystem Projects

These public projects are scientific or architectural references, not DFT Workbench runtime dependencies:

| Project | Reference area |
|---|---|
| [VASP Wiki](https://www.vasp.at/wiki/) | Primary reference for VASP inputs, tags, convergence, and workflows. |
| [ASE](https://gitlab.com/ase/ase) | Atomistic structures and computational materials workflows. |
| [custodian](https://github.com/materialsproject/custodian) | Error handling and job-management boundaries in computational workflows. |
| [AiiDA](https://github.com/aiidateam/aiida-core) and [aiida-vasp](https://github.com/aiida-vasp/aiida-vasp) | Provenance-aware workflow and VASP integration design. |
| [atomate2](https://github.com/materialsproject/atomate2) | Typed workflow data and computational materials workflows. |
| [pyiron](https://github.com/pyiron/pyiron_base) | Workflow organization and computational materials project structure. |

## Documentation

### Start Here

| Guide | Purpose |
|---|---|
| [Project instructions](AGENTS.md) | Task routing, engineering boundaries, and required reading |
| [简体中文 README](docs/README.zh-CN.md) | Chinese project overview and navigation |
| [Contributing & validation](docs/CONTRIBUTING.md) | Development workflow and read-only documentation checks |
| [CLI reference](docs/CLI.md) | Local commands, options, and exit codes |
| [Public API](docs/API.md) | CLI, Python, MCP, tool schemas, and call contracts |
| [MCP integration](docs/MCP.md) | stdio setup, tool catalog, limits, and lifecycle |
| [Delivery & starter](docs/DELIVERY.md) | Reproducible builds, standalone installation, and offline starter |

### Workflows

| Guide | Purpose |
|---|---|
| [Slurm jobs](docs/COMPUTE_JOBS.md) | Desktop setup, headless configuration, review, submission, and retrieval |
| [Deterministic workflows](docs/WORKFLOWS.md) | Versioned recipes, task board, Policy Seam, `derived_inputs`, and read-only `workflow_board` |
| [Catalysis audit example](examples/catalysis_audit/README.md) | Zero-raw-data offline and NOMAD CC-BY-4.0 stress replay |
| [Sumo workflow](docs/SUMO_WORKFLOW.md) | Setup and fixed plotting/analysis operations |
| [Sumo agent guide](docs/SUMO_AGENT_GUIDE.md) | Choosing operations and reading their outputs |
| [Knowledge corpus](docs/KNOWLEDGE.md) | Sources, revisions, citations, retrieval, and maintenance |
| [PDF and OCR backend](knowledge/OCR_BACKEND.md) | Optional local PDF extraction and OCR setup |
| [Research skills](skills/README.md) | Repository skills and installation boundaries |

### Contracts & Validation

| Guide | Purpose |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Runtime layers, dependencies, and data flows |
| [Plugins](docs/PLUGINS.md) | Built-in plugin contracts and extension boundaries |
| [Data schema](docs/DATA_SCHEMA.md) | Shared models, fields, and scientific states |
| [Security](docs/SECURITY.md) | Workspace, output, process, and logging boundaries |
| [Validation plan](docs/VALIDATION.md) | Evidence types and verification methods |
| [Current status](docs/P0_STATUS.md) | Authoritative implementation and validation matrix |
| [Agent compatibility](docs/AGENT_COMPATIBILITY.md) | Instruction discovery and host-specific limits |
| [ADR index](docs/adr/README.md) | Architecture decisions and their status |
| [Load-bearing audit](docs/LOAD_BEARING_AUDIT.md) | Three-tier governance gates, prose byte budgets, and review checklist |

### History & Planning

| Guide | Purpose |
|---|---|
| [Development tasks](docs/DEVELOPMENT_TASKS.md) | Dated implementation task book |
| [Project specification](PROJECT_SPEC.md) | Product design history and original scope |
| [Changelog](CHANGELOG.md) | Unreleased and versioned changes |

## Validation Scope

Workbench recognizes VASP **6.4.0–6.4.3 and 6.5.0** with exact version evidence. Cross-directory energy comparison requires matching versions. See the verification matrix for the real calculations and settings tested. [P0_STATUS](docs/P0_STATUS.md)

Parquet export, raw CHGCAR readers, and multi-restart MD dynamics (physical time, diffusion, and RDF) are **not implemented**. Native readers do not read POTCAR body text, WAVECAR, CHG, or CHGCAR. Adapter fixtures and implementation presence do not by themselves establish scientific acceptance.

README and documentation files are source-distribution (`sdist`) build inputs; they are not runtime wheel documentation. A documentation change therefore changes the sdist input and does not claim a new built or installed release.

> [!TIP]
> For a claim about a supported backend, host, dataset, or VASP setting, check the dated evidence and boundary in `docs/P0_STATUS.md`.

## License

Copyright © 2026 `dlam12138`.

DFT Workbench is released under the [MIT License](LICENSE).

External software and optional backends (such as VASP, Origin, Sumo, MinerU, and OCR models) are not bundled and remain governed by their own respective licenses.
