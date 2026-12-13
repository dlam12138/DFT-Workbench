# knowledge plugin — agent notes

## Responsibility

Answer “what does this VASP tag do / how do these stages connect / is this still
true for the target version / what did we verify locally” with **cited passages**
from the locally maintained corpus. The corpus is curated by a human through the
catalog; the plugin never crawls the web in response to a model query.

## Tools

| Tool | Use |
|---|---|
| `knowledge.search` | Bounded retrieval. Pass `query` plus optional `collection_id`, `topic`, `source_type`, `target_version`, `limit`, `cursor`. |
| `knowledge.read` | Read one `chunk_id` with citation and location. Read before quoting. |

Maintenance commands (`knowledge.fetch`, `rebuild`, `tombstone`, `verify`, `bench`,
`status`, `sources`) are not exposed as model tools.

Local maintainers can run `dftw --json knowledge verify`. A completed report with `data.ok=false` exits 1. Keep the report and check the affected revisions before relying on citations. The command does not repair files, restore withdrawn content or establish scientific validity.

## What this plugin cannot do

- It cannot fetch a URL given by a model, run SQL/shell/Python, or accept a path.
- It cannot prove a scientific conclusion; it returns evidence and provenance.
- It does not read POTCAR body, WAVECAR, CHG/CHGCAR, or the original VASP inputs.
- It does not perform OCR in the model path. A local maintenance worker can OCR pages
  without a text layer when a backend and models are configured. OCR text is flagged in
  every passage and formulas, subscripts, signs and numbers remain unreliable.
- OCR is never a reason to treat a passage as official or verified evidence.
- Treat pages with `unknown` version applicability as background for the requested `target_version`.

`source_type` filters by the current catalog entry. For a versioned search, use
`effective_version_status` to assess applicability today and `applies_to` to cite
the historical revision. Start a new search if its catalog or withdrawal state
invalidates the pagination cursor.

## How to report failures

| Code | Meaning for the answer |
|---|---|
| `KNOWLEDGE_INDEX_UNAVAILABLE` | No index published. Tell the user the corpus is not built; do not answer from memory as if retrieved. |
| `KNOWLEDGE_QUERY_INVALID` | Query, collection or cursor is invalid; ask for a simpler query or repeat the search. |
| `KNOWLEDGE_REVISION_UNAVAILABLE` | The passage was withdrawn or never existed. Do not substitute a “similar” passage. |
| `KNOWLEDGE_INDEX_BUSY` | Another local maintenance process is writing; retry later. |
| `KNOWLEDGE_SCHEMA_INVALID` | Index damaged; the local rebuild command must run. |
| `KNOWLEDGE_OCR_UNAVAILABLE` | A scanned document needs OCR but the local backend/model is missing or disabled. Report the page as not indexed; do not invent its text. |
| `KNOWLEDGE_OCR_MODEL_MISMATCH` | The installed OCR engine/model hashes do not match the registered manifest; OCR is not admitted. Report it as an environment problem, not as document content. |
| `KNOWLEDGE_INDEX_BUSY` | Another writer holds the maintenance lock. Do not retry in a loop; a stale lock needs an explicit local `knowledge unlock` with a reason. |

`status=partial` with a version warning is a valid answer that says “the version
question is open”. `ok` with `hits=[]` is a valid “the corpus does not cover this”.

If `match_mode` is `term_coverage`, the passage may omit conditions from the question. Review the cited text and confirm important identifiers and qualifiers before using it. Start a new search if a cursor from an older ranking policy is rejected.

## Citation discipline

Cite `document_id`, `revision_id`, `chunk_id`, URL/local path and page (PDF).
Keep official, local-convention/case and hypothesis labels separate. If a hit has
`stale=true`, say it is historical or search again.
