# VASP calculation review and handoff

Use one copy of this template per calculation or explicitly comparable set. Cite either the user's original input/output file by relative path and relevant section, or a DFT Workbench structured result by command, workspace, calculation path, source identity, and dataset/manifest ID. Do not paste raw file dumps.

## 1. Question and scope

- Research question:
- Requested deliverable:
- VASP version reported by the calculation:
- Workbench acceptance boundary checked in `docs/P0_STATUS.md` (date / relevant row):
- Method guidance source(s) and version conditions:
- Scope limitations:

## 2. Evidence register

| Claim or observation | Evidence grade | Source / command and identity | Exact value or bounded summary | Limitation |
|---|---|---|---|---|
| | Direct source / Workbench structured result / derived analysis / inference | | | |

Record missing, conflicting, or unreadable sources explicitly. Distinguish input requests from execution-reported settings. Use the Workbench `source_files` and dataset identity when returned.

## 3. Calculation identity and settings

- Composition and structure identity:
- Calculation role (relaxation, static, DOS, band path, phonon, MD, other):
- Structure source and transition, if any:
- Functional and potential metadata available from permitted summaries:
- ENCUT and cutoff evidence:
- k-point scheme and actual mesh/path:
- Occupation / smearing settings:
- Spin, SOC, noncollinear, or hybrid settings:
- Other parameters that affect the research question:
- Differences between requested and execution-reported values:

## 4. Convergence axes

Report each axis separately. Allowed states are `converged`, `not_converged`, `not_applicable`, and `unknown`.

| Axis | State | Evidence and threshold | Warnings / conflicts |
|---|---|---|---|
| Electronic SCF | | | |
| Ionic / structural | | | |
| Job completion | | | |
| Target quantity / scientific adequacy | | | |

A completed job is not proof of scientific convergence. For a static SCF, ionic convergence may be `not_applicable`. Missing evidence stays `unknown`.

## 5. Comparability and reference states

- Compared calculations and intended purpose:
- Composition / stoichiometry relationship:
- Common energy definition and reference:
- Settings established as common:
- Settings intentionally changed:
- Known conflicts, unknowns, or unbound potential identity:
- Comparability conclusion and its evidence:

Do not rank total energies when the relevant composition and settings are not comparable. Keep distinct energy definitions, structures, coverages, and chemical reference states separate.

## 6. Results and artifacts

- Main result with units:
- Analysis tool and parameters:
- Energy reference, sampling scope, projection definition, or other interpretation basis:
- Export path relative to the configured output root:
- Manifest path and `verified` result, if exported:
- Plot artifact and operation-specific validation, if produced:

Separate numerical/file verification from scientific interpretation and visual acceptance.

## 7. Warnings, uncertainty, and next steps

- Warnings preserved verbatim only when safe and useful; otherwise give a bounded classification:
- Source conflicts:
- Unverified assumptions or unsupported features:
- Sensitivity tests still needed:
- Recommended next read-only check or user-authorized calculation:

## 8. Summary for the researcher

State what the evidence supports, what it does not establish, the confidence/evidence grade, and the next decision. Label method guidance, Workbench observation, inference, and unverified items distinctly.
