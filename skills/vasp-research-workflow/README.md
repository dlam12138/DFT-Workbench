# VASP research workflow

This is an independently written, cross-agent Skill for planning and reviewing VASP calculations. Its scientific method notes and official links are derived only from public VASP Wiki pages opened and checked on **2026-11-27**; the index is in [references/vasp.md](references/vasp.md).

The Skill distinguishes VASP's published methods from DFT Workbench's implemented and accepted scope. Current reviewed VASP versions, real-data evidence, materials, layouts, and optional backend coverage are maintained in `docs/P0_STATUS.md` in a Workbench checkout. Read the current status before describing any Workbench result as validated.

This package also includes:

- [references/interpretation-guide.md](references/interpretation-guide.md) — negative results, blind spots, and pre-conclusion guardrails.
- [references/citation.bib](references/citation.bib) — BibTeX citations for core software and methods.
- [references/licenses.md](references/licenses.md) — license separation, offline boundaries, and zero-leak credential rules.

## Install with the Workbench installer

Run these commands from the DFT Workbench checkout:

```powershell
# Windows (PowerShell)
.\scripts\install-skills.ps1 -List
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -Target codex
.\scripts\install-skills.ps1 -Skill vasp-research-workflow -Target dsh
```

```bash
# Linux / macOS (bash + python3)
./scripts/install-skills.sh --list
./scripts/install-skills.sh --skill vasp-research-workflow --target codex
./scripts/install-skills.sh --skill vasp-research-workflow --target dsh
```

`-TargetDir <PATH>` (`--target-dir <PATH>`) selects one exact destination directory, including the Skill directory itself. `-Check` (`--check`) verifies that directory without writing: the files must exactly match the manifest and their SHA-256 hashes must match. A normal install refuses an existing destination. `-Force` (`--force`) stages and verifies a replacement, then keeps the prior directory in a sibling backup.

The installer requires a public `manifest.json` and copies only its listed paths. `-List` (`--list`) does not create directories or install files. A repository Skill is not registered for installation merely because it has a `SKILL.md`.

## Load explicitly in an agent host

Host discovery varies by product, version, project configuration, and session. After installation, explicitly invoke the Skill or tell the agent to read its `SKILL.md` and the relevant workflow before using it.

- **Codex:** the installer targets `.agents/skills/vasp-research-workflow` under the project root. Ask Codex to use `vasp-research-workflow`; if it is not discovered, provide the installed `SKILL.md` path and ask it to read the file.
- **DSH:** the installer targets `$DSH_HOME/skills/vasp-research-workflow` (or the default DSH home). Explicitly ask the agent to load that `SKILL.md`; do not infer automatic discovery from a successful copy.
- **Claude Code (local terminal):** place the directory at `<project>/.claude/skills/vasp-research-workflow/` or `%USERPROFILE%/.claude/skills/vasp-research-workflow/`. Invoke `/vasp-research-workflow` at the prompt, or ask Claude to use the Skill by name. With an added directory, make its root contain `.claude/skills/vasp-research-workflow/` and pass that root with Claude Code's `--add-dir` option. Local folders do not carry over to Cowork or cloud sessions; enable the Skill for the account or include it in the project checkout for those sessions.
- **Other agents or directories:** copy the complete package to a directory the host can read, then explicitly provide the `SKILL.md` path. The package uses standard Markdown and a `name`/`description` frontmatter, not a host-specific loader.

This package is self-contained and does not load additional repository files during use.
