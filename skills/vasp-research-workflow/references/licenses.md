# Licenses, external terms, and credential boundaries

This Skill is distributed under the repository's `MIT` license (`LICENSE`). Third-party engines, optional backends, documentation pages, and public datasets retain their own separate terms.

| Component | Relationship | Licensing and redistribution boundary |
|---|---|---|
| DFT Workbench and `vasp-research-workflow` | Core workbench and this public Skill | MIT License (see repository root `LICENSE`) |
| VASP, Slurm, Origin | External or site-installed software | Not bundled; separately licensed and configured by the user or cluster |
| pymatgen, Sumo, RapidOCR, MinerU | Optional Python or isolated local backends | Not bundled inside this Skill; retain their respective upstream licenses and model terms |
| VASP Wiki pages | Public method reference index (`references/vasp.md`) | Cite upstream pages and respect their terms; do not redistribute full copied manuals |
| Public calculation datasets (e.g., NOMAD / autoSKZCAM, CC BY 4.0) | External validation benchmarks | Retain dataset DOIs and attribution; never commit raw third-party VASP archives or `POTCAR` files |

## Offline and zero-leak credential boundaries

- **No automatic installs or network installers:** Do not run `curl | sh`, auto-install `uv`, install Python packages, or download models as part of executing this Skill. Diagnose missing optional backends with the zero-write `dftw setup check` command first, and ask for explicit user confirmation and target paths before installing software or editing persistent configuration files (`config.toml` or `compute.toml`).
- **No credential or `POTCAR` exposure:** Never read SSH private keys, API tokens, `.env` values, or `POTCAR` body text into agent context, tool outputs, or logs. Slurm SSH credentials stay strictly in trusted local `compute.toml` and `~/.ssh/` outside model access.
- **Presence-only checks for future optional keys:** If a user separately configures an optional read-only external data source that requires a local key, verify only whether the variable is configured without printing or capturing its value, and do not create or modify `~/.env` silently.
- **No prose license-marker bypasses:** Do not rely on creating workspace marker files as a substitute for Workbench's enforced runtime guards (`WorkspaceRegistry`, typed `tools.toml` schemas, and `dftw workflow` Policy Seam approvals).
