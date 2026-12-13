# ADR 0009: local cited research corpus (`knowledge` plugin)

- Date: 2026-11-10
- Status: accepted for the user-authorized local implementation
- Updated: 2026-11-13; 2026-11-25 adds the optional MinerU PDF backend. Later accepted revisions supersede earlier revision/OCR details. Extends ADR 0001–0005.
- Current acceptance is maintained only in [P0_STATUS](../P0_STATUS.md).

## Context

The Workbench needs a local, citable knowledge base for VASP preparation questions.
The public behavior in docs/KNOWLEDGE.md and this ADR fixes the product boundaries: Python,
SQLite/FTS5, immutable revisions, reviewed knowledge cards in the repository, private
snapshots under the ignored output root, and two read-only model tools. Source
maintenance must not be reachable from a model tool.

## Decision

1. **Files are the source of truth.** A curated catalog (`knowledge/catalog/sources.toml`)
   and vocabulary (`vocabulary.toml`) live in the repository. Raw snapshots,
   normalized `document.txt`/`chunks.jsonl`/`manifest.json`, SQLite, jobs and reports
   live under `security.output_root/knowledge` and are never committed.
2. **Revisions are immutable.** `revision_id = hash(document_id + raw content hash + full pipeline policy + final normalized text hash)` (content-addressed `rv_` id). Parser/chunker/tokenizer, PDF/OCR policy and verified actual model identity are included. Changed extraction creates a new revision; published manifest/text/chunks are never rewritten, including with `--force`. The original “parser upgrade under the same revision” rule is superseded.
3. **Chunk ids are content-addressed** (`ck_` + sha256(revision, ordinal, text)[:24]).
   A citation always names one revision, so later updates cannot move it. Older
   revisions remain in the generation and are readable by id; search only returns
   the revision marked `is_current`.
4. **Generation switching.** A rebuild writes `staging/<generation>/knowledge.sqlite`,
   verifies integrity, FTS coverage and counts, then moves the file and atomically
   replaces `active.json`. Published generation files are never renamed while a
   Windows reader may hold them open. A failed build is discarded and the previous
   pointer stays active.
5. **One writer.** All maintenance commands take an exclusive lock file; a second
   writer receives `KNOWLEDGE_INDEX_BUSY`. Builds use WAL during construction,
   checkpoint and switch to rollback journal before publication so multi-process
   readers can open the file read-only.
6. **Two model tools only.** `knowledge.search` and `knowledge.read` are declared
   once in `tools.toml`, are `read_only = true`, accept no path, SQL, URL, shell or
   code, and share their implementation with the CLI and Python API through
   `Runtime.call`. Fetch, import, rebuild, tombstone, verify and bench are local
   commands without tool declarations.
7. **Version applicability is explicit.** Each revision carries
   `verified | declared | unknown` plus the versions the source itself states.
   Unknown stays unknown; a target-version query returns unknown evidence with a
   warning and a `partial` envelope rather than pretending it applies.
8. **Bilingual strategy is versioned.** `cjk-seg-v1` segments CJK with reviewed
   vocabulary terms first and character bigrams afterwards. The same function
   builds the index and parses queries; the strategy version is stored in the
   revision manifest and in the generation metadata. ASCII identifiers use AND,
   CJK bigrams use OR, and a reviewed bilingual expansion pass is ranked just
   below equally good primary matches.
9. **PDF is optional and isolated.** Text extraction runs in a fixed worker with a
   locally configured interpreter (PyMuPDF or pypdf). A missing backend is
   `KNOWLEDGE_PDF_UNAVAILABLE`; scanned pages are reported as having no text layer
   and may use the implemented optional fixed offline OCR worker with locally verified models. Native text remains preferred; OCR passages carry extraction/warnings and cannot support formulas or parameter values. A model/manifest mismatch refuses OCR. See [OCR backend](../../knowledge/OCR_BACKEND.md).
10. **Stable error codes** are added to `core/errors.py`:
    `KNOWLEDGE_INDEX_UNAVAILABLE`, `KNOWLEDGE_INDEX_BUSY`,
    `KNOWLEDGE_REVISION_UNAVAILABLE`, `KNOWLEDGE_QUERY_INVALID`,
    `KNOWLEDGE_CATALOG_INVALID`, `KNOWLEDGE_FETCH_FAILED`,
    `KNOWLEDGE_PARSE_FAILED`, `KNOWLEDGE_SCHEMA_INVALID`,
    `KNOWLEDGE_PDF_UNAVAILABLE`.

## Consequences

- The tool surface stays small; adding a new retrieval capability requires a new
  ADR or a documented revision of this one.
- Normalized text and the database both contain a copy of the passages. The FTS
  table is contentless and stores only tokens, so one full copy of the body is
  avoided; the capacity report records the real amplification factor.
- Rebuilding is O(corpus) on the first pass and reuses unchanged revisions
  afterwards. A source whose bytes did not change but whose parser did is
  reprocessed into a new revision because the policy fingerprint changes (and the final text hash also participates).
- A single machine, a single writer and a local disk are assumed. Shared network
  storage, remote embedding and multi-user access remain out of scope.

## 2026-11-13 consistency clarification

`state/current.json` separates latest successful observation from immutable first fetched_at; A→B→A selects A. Legacy first-ingest baselines use the published active index, and failed-ingest orphans cannot become searchable or historical fallback evidence.

Current catalog plus persistent tombstones deny reads in real time, including historical fallback. Withdrawal persists deny before rebuild; restoration publishes the candidate while still denied and only then releases deny. Failures keep access denied.

Citations, source identity and applicability are read from immutable revision manifests. Current management attributes are exposed separately as `catalog_metadata`. Target-version filtering excludes a passage if either current catalog or immutable revision explicitly conflicts; unknown is never upgraded by the other side.

The optional self-owned six-card starter is a local delivery subset, not a redistribution of this full corpus. Resource/license/install boundaries are in [DELIVERY](../DELIVERY.md). Historical licensing and local-only restrictions remain in force.

## 2026-11-25 optional MinerU 4.2.3 PDF backend

A trusted local configuration may set `pdf_backend = "mineru"` for PDFs only. The default `native` backend, every non-PDF format and all published revisions keep their existing parser/policy/revision identities; only an explicitly selected PDF enters the MinerU policy, so MinerU engine/model changes cannot churn Markdown or other legacy revisions. Non-PDF documents resolve the original legacy OCR identity lazily and share it with the unchanged fingerprint, including when `ocr_enabled = true`.

The MinerU policy uses the fixed upstream `mineru.parser.parse` in an isolated interpreter and fixed worker, not a self-written analysis/OCR engine. It first reads native text with `tier="flash", ocr_mode="txt"` and then runs one `tier="basic", ocr_mode="ocr"` pass only for pages below `ocr_min_native_chars`, under page, OCR-page, character, pixel and time bounds. OCR admission estimates
pixels at the fixed 200 DPI used by DocVortex 0.6.26 before its 3500-pixel
long-edge cap, yielding a conservative bound. The legacy `ocr_dpi` option applies
to RapidOCR. Original zero-based `page_idx` is preserved as one-based pages, and chunker mode `page-bound-1.0.0` prevents cross-page accumulation and trailing short-block merging, so `location.page` names the actual source page. The legacy chunker and policy fingerprint are unchanged.

Model readiness is pinned by the fixed 13-file `.mineru_files.json` payload under `<mineru_model_dir>/MinerU-4_models_onnx`; sizes and actual SHA256 must match the probe-generated, human-reviewed manifest (`mineru-model.json`). Upstream caches (`.cache`, `.locks`, `.derived/ocr-rec`) may be created or grow but are excluded from identity; the derived OCR graph is validated and atomically rebuilt by upstream and is not a trusted input. The adapter never writes the manifest. Environment is an allowlist: inherited `MINERU*`, proxies and remote keys are removed, telemetry is disabled, and the worker writes its own minimal `mineru-config.yaml` with `MINERU_CONFIG` (4.2.3 does not read `MINERU_MODEL_BASE_DIR`).

A valid engine with missing/tampered models indexes native text only with an explicit partial state; an engine/Python/dependency mismatch or unavailable probe refuses that PDF. Model readiness is checked again before OCR. A model that disappears or changes after the probe produces the corresponding stable OCR error for a fully scanned PDF. Mixed PDFs keep native text and record the parse-time failure. There is no fallback to the legacy RapidOCR worker. Failure never publishes a revision or replaces `current`/`active`; historical citations stay readable. No model tool, remote service or WebUI is added.

## 2026-12-12 verification of published generations

The original maintenance implementation reopened the published SQLite file for the FTS5 integrity INSERT. It sampled endpoints and skipped revisions whose normalized text could no longer be found. An offline index clone can still answer queries after its source files disappear.

The verifier now backs up the published file through a read-only SQLite handle. Integrity checks use a private staging database. It checks the generation identity, row coverage, every indexed revision and every paired passage. Missing material or a content mismatch produces a negative report, with bounded identifiers and fixed descriptions. The dedicated local CLI returns 1 for such a report. Verification aborts if it observes a generation change. The operation does not republish a generation or change access decisions.

Current policy and MinerU use content-addressed raw snapshots and recomputable revision ids. Older revision-named directories retain their original ids. The verifier checks their available manifests, content and chunk relationships without migrating them. Catalog overlays can legitimately differ from historical citation metadata. Verification provides local consistency evidence only. It cannot authenticate a set of files replaced together or recover unindexed material.

## 2026-12-12 bilingual retrieval

Keep the existing tokenizer and stored identifiers. Rank long Chinese questions using distinct multi-character evidence and reviewed terms. Each expanded alias requires all its tokens within a passage before limiting FTS candidates. Only after the regular searches return no candidates, allow limited English question matching with an explicit warning, preserving identifiers and negative qualifiers. Apply the existing source, withdrawal, applicability and duplicate guards. Cursor version 4 binds the case-sensitive identification of required terms. Existing cursors must restart at page one.
