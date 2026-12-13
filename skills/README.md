# Research Skills

## Public skills

- vasp-research-workflow — general VASP workflow and evidence review, independently written from public references.
- vasp-sumo-plots — Sumo plotting and analysis operations; see [the Sumo guide](../docs/SUMO_AGENT_GUIDE.md).
- vasp-origin-tutorial-plots — optional Origin tutorial figures and editable OPJU workflow.

Each Skill has its own scope and instructions. Load the relevant SKILL.md explicitly or use the discovery procedure supported by your host. Source files in this repository do not prove that a host has discovered or activated a Skill.

## Manifest installer

On Windows, scripts/install-skills.ps1 lists public candidates and installs the manifest-backed vasp-research-workflow package:

```powershell
.\scripts\install-skills.ps1 -List
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -Target codex
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -Target dsh
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -TargetDir (Join-Path $env:TEMP "AgentSkills\vasp-research-workflow")
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -TargetDir (Join-Path $env:TEMP "AgentSkills\vasp-research-workflow") -Check
```

The installer copies only manifest-listed files and verifies their SHA-256 values. It refuses an existing destination by default. With -Force, it stages and checks the replacement and keeps the previous directory as a sibling backup. The plot Skills do not currently have installer manifests; load or install them using your host's supported method.

The [offline workflow cards](../knowledge/workflow_cards/README.md) are a separate checkout example. Run their evaluator locally to check citations. Installing a Skill leaves knowledge collections unchanged. Confirm the configured collection and version applicability before citing any passage.

See [Agent compatibility](../docs/AGENT_COMPATIBILITY.md), [delivery scope](../docs/DELIVERY.md) and [current validation](../docs/P0_STATUS.md).
