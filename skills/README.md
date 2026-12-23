# Research Skills

## Public skills

- `vasp-research-workflow` — general VASP workflow and evidence review, independently written from public references, including negative-result interpretation guardrails (`references/interpretation-guide.md`), software/method BibTeX citations (`references/citation.bib`), and license/offline credential boundaries (`references/licenses.md`). Skills own discovery, methodology boundaries, and judgment stations; repeatable multi-step execution belongs in deterministic local recipes (`dftw workflow run/verify`, see [WORKFLOWS](../docs/WORKFLOWS.md) and [ADR 0028](../docs/adr/0028-engineered-workflows-and-policy-seam.md)).
- `vasp-sumo-plots` — Sumo plotting and analysis operations; see [the Sumo guide](../docs/SUMO_AGENT_GUIDE.md).
- `vasp-origin-tutorial-plots` — optional Origin tutorial figures and editable OPJU workflow.

Each Skill has its own scope and instructions. Load the relevant `SKILL.md` explicitly or use the discovery procedure supported by your host. Source files in this repository do not prove that a host has discovered or activated a Skill.

## Manifest installers

On Windows, Linux, or macOS, use the manifest-driven installers for `vasp-research-workflow`:

```powershell
# Windows (PowerShell)
.\scripts\install-skills.ps1 -List
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -Target codex
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -Target dsh
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -TargetDir (Join-Path $env:TEMP "AgentSkills\vasp-research-workflow")
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -TargetDir (Join-Path $env:TEMP "AgentSkills\vasp-research-workflow") -Check
```

```bash
# Linux / macOS (bash + python3)
./scripts/install-skills.sh --list
./scripts/install-skills.sh --skill vasp-research-workflow --target codex
./scripts/install-skills.sh --skill vasp-research-workflow --target dsh
./scripts/install-skills.sh --skill vasp-research-workflow --target-dir "$HOME/.agents/skills/vasp-research-workflow"
./scripts/install-skills.sh --skill vasp-research-workflow --target-dir "$HOME/.agents/skills/vasp-research-workflow" --check
```

Both installers copy only manifest-listed files and verify their SHA-256 values. They refuse an existing destination by default. With `-Force` / `--force`, they stage and check the replacement and keep the previous directory as a sibling backup. The plot Skills do not currently have installer manifests; load or install them using your host's supported method.

The [offline workflow cards](../knowledge/workflow_cards/README.md) are a separate checkout example. Run their evaluator locally to check citations. Installing a Skill leaves knowledge collections unchanged. Confirm the configured collection and version applicability before citing any passage.

See [Agent compatibility](../docs/AGENT_COMPATIBILITY.md), [delivery scope](../docs/DELIVERY.md) and [current validation](../docs/P0_STATUS.md).
