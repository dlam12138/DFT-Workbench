# OCR backend: local, offline, reproducible

The knowledge plugin extracts the native PDF text layer first. OCR is only used
for pages whose native text is missing or shorter than `ocr_min_native_chars`.
The engine is a fixed worker (`plugins/knowledge/ocr_worker.py`) that reads
rendered page images and loads models from a local package directory. It never
downloads models, never reads a URL and never executes input text.

This document describes the **legacy RapidOCR backend** used by the default
`pdf_backend = "native"` for PDFs (PyMuPDF/pypdf native text plus optional
RapidOCR). An optional PDF-only MinerU 4.2.3 backend is documented below and in
[KNOWLEDGE §7.2](../docs/KNOWLEDGE.md); it is selected only by an explicit
trusted `pdf_backend = "mineru"` configuration and never falls back to this
worker.

For a source checkout with no OCR environment, run `python -B knowledge/workflow_cards/evaluate.py` from the repository root. This example uses only local Markdown, has its own output directory and exercises neither PDF extraction nor OCR.

## Chosen backend

| Item | Value |
|---|---|
| Engine | `rapidocr-onnxruntime` 1.3.25 |
| Runtime | `onnxruntime` 1.31.1 (CPU) |
| Models | PP-OCRv4 detection + recognition, mobile classifier (bundled in the wheel) |
| Language scope | Chinese + English text lines |
| Python | 3.13.3 (the wheel metadata says `<3.13`; the pure-Python wheel was verified on 3.13.3 here) |
| Isolation | wheel files extracted to `DFT-Workbench/.ocr-site` (git-ignored); no global or plotting venv is modified |

Model and wheel hashes, including the engine/backend versions, are recorded in
`knowledge/catalog/ocr-model.json`. That file is part of the revision identity:
the full pipeline policy uses the verified actual engine/runtime/config/model identity, and revision identity also contains the document id, raw hash and final normalized text hash. Changed policy/text produces a new revision; published manifest/text/chunks are never rewritten.

## Reproduce the install

The install/verification scripts are repository content under
`knowledge/scripts/`; no git-ignored helper is required.

```powershell
cd <project>
python knowledge/scripts/install_ocr_site.py
# default target: <project>/.ocr-site ; staging: <project>/.tmp-ocr/wheels
# verifies every pinned wheel SHA256 and every model SHA256, and rejects
# absolute/drive/.. archive members before extraction
```

The script downloads only from `pypi.org` metadata and `files.pythonhosted.org`
artifacts, pins the nine wheels by filename + SHA256, and refuses archive members
that escape the target directory. It never installs into `.venv` or `.venv-sumo`
and never changes the global Python.

Record/refresh the manifest with the OCR interpreter:

```powershell
<ocr-python> -s knowledge/scripts/write_ocr_manifest.py --site .ocr-site
# or, if the local site is on PYTHONPATH:
<ocr-python> -s knowledge/scripts/write_ocr_manifest.py
```

Verify the installed engine/runtime/config/models against the manifest:

```powershell
& "<ocr-python>" -s knowledge/scripts/verify_ocr_site.py --site .ocr-site `
  --manifest knowledge/catalog/ocr-model.json
```

The knowledge service runs the same actual-identity probe before admitting OCR;
the worker also re-compares the returned hashes against the probe identity, so a
manifest-only edit cannot admit a different engine/model.

The pinned onnxruntime/opencv wheels are Windows x64 CPython 3.13 builds. The
RapidOCR wheel metadata declares `Requires-Python <3.13`; this build was unpacked
and exercised on 3.13.3 here, but that is a local compatibility observation, not
an upstream guarantee. Python 3.13 support is therefore reported as **not
guaranteed**, and a wheel/transport failure is a real limitation rather than an
installation bug to hide. The installer requires `--allow-python-mismatch` to
proceed on any interpreter other than 3.13.

## Configuration

```toml
[plugins.knowledge]
# Absolute local paths are required at runtime; placeholders below are not.
pdf_python_executable = "<ocr-python>/Scripts/python.exe"
pdf_timeout_seconds = 120
ocr_enabled = true
ocr_python_executable = "<ocr-python>/Scripts/python.exe"
ocr_site_packages = "<project>/.ocr-site"
ocr_engine = "rapidocr"
ocr_model_manifest = "knowledge/catalog/ocr-model.json"   # workspace-relative
ocr_dpi = 200
ocr_min_native_chars = 40
ocr_max_pages = 12
ocr_timeout_seconds = 180
ocr_max_chars_per_page = 8000
ocr_max_render_pixels = 40000000
pdf_max_pages = 400
```

The model path is a manifest, not a URL. All limits are hard-clamped in the
workers (DPI 72–600, pages 1–20 000, render pixels 100 000–80 000 000, per-page
characters 100–100 000) and are part of the revision policy.

## Behaviour and limits

- Native text is preferred. A page with enough native text is never OCR'd.
- Pages below the threshold are rendered at `ocr_dpi` and OCR'd up to
  `ocr_max_pages` per document; further pages are reported as not indexed.
- Mixed PDFs keep both layers. Each page records `native`, `ocr`, `native+ocr`
  or `none` plus engine, version, confidence and the rendered image path.
- Rendered pages are kept under
  `output/knowledge/reports/ocr-pages/<document_id>/<content-policy-key>/` for
  review; the key is content + extraction policy, not a published revision id.
- OCR output is marked in every chunk (`extraction.method`); search and read add
  a warning that formulas, subscripts, signs and numbers may be misread. Only
  isolated symbol/noise lines are dropped: wrong formula fragments can remain in
  the body and must never be used as equation or parameter evidence.
- OCR text is never marked as official/verified evidence. The source version
  status and the OCR warning are independent fields.
- A missing/disabled backend or model yields `KNOWLEDGE_OCR_UNAVAILABLE`; a
  manifest/model mismatch yields `KNOWLEDGE_OCR_MODEL_MISMATCH`; a worker failure
  or timeout yields a warning while native text is still indexed. A fully scanned
  PDF without a working backend fails instead of producing an empty document.

## Alternative MinerU 4.2.3 backend (optional, PDF only)

The trusted local configuration may select `pdf_backend = "mineru"`. PDFs then
go through the fixed upstream `mineru.parser.parse` worker instead of
PyMuPDF/RapidOCR; every other format (and the default backend) keeps the legacy
identity. This branch does not use `ocr_worker.py` and never falls back to it.

```toml
[plugins.knowledge]
pdf_backend = "mineru"
pdf_python_executable = "<mineru-venv>/Scripts/python.exe"
mineru_site_packages = ""                              # optional isolated site dir
mineru_model_dir = "<absolute MinerU model.base_dir>"  # contains MinerU-4_models_onnx
mineru_model_manifest = "knowledge/catalog/mineru-model.json"
mineru_timeout_seconds = 600
ocr_enabled = true                                     # gates the MinerU OCR pass
ocr_min_native_chars = 40
ocr_max_pages = 12
ocr_max_chars_per_page = 8000
ocr_max_render_pixels = 40000000
pdf_max_pages = 400
```

The stack pins `mineru` 4.2.3 and `docvortex` 0.6.26 and uses `pypdfium2` and
`onnxruntime-directml` (imported as `onnxruntime`); PyMuPDF is not required.
The parent starts the fixed worker with `-I -B` in a private job directory, sends
one bounded JSON request on stdin, and reads one bounded private `result.json`.
All inherited `MINERU*` and proxy variables are removed; the worker writes its
own minimal `mineru-config.yaml` (`model.base_dir`) and sets `MINERU_CONFIG`
(4.2.3 does not read `MINERU_MODEL_BASE_DIR`). Local/ONNX/CPU/telemetry-off and
offline cache variables are fixed.

All allowed pages first use `tier="flash", ocr_mode="txt"` for native text.
Only pages below `ocr_min_native_chars` use one `tier="basic", ocr_mode="ocr"`
pass, subject to the page, pixel and character limits. DocVortex renders at
200 DPI with a 3500-pixel long-edge cap. Workbench conservatively estimates
pixels at 200 DPI before applying any long-edge cap. Status and revision
identity record 200 DPI, and `ocr_dpi` applies only to legacy RapidOCR. Original
zero-based `page_idx` values are validated and exposed as one-based pages; the
MinerU chunker never merges different physical pages, so `location.page` names
the page that supplied the text.

Model readiness is not a free-form manifest edit: the fixed 13 payload files
under `<mineru_model_dir>/MinerU-4_models_onnx` must match the sizes declared in
`.mineru_files.json` and their actual SHA256 values. Upstream caches
(`.cache`, `.locks`, `.derived/ocr-rec`) may be created or grow and are excluded
from the identity; the derived OCR graph is validated and atomically rebuilt by
upstream, so it is a cache, not a trusted model. Generate the engine manifest by
running the fixed worker probe against the real local model directory and
reviewing its Python/dependency versions and sorted model hashes; the adapter
never writes the manifest. Then check `knowledge status` before fetching.

A valid engine with missing/tampered models indexes native text only and reports
the partial state; an engine/Python/dependency mismatch or unavailable probe
refuses that PDF. Published revisions and current/history pointers are never
replaced by a failure. Full semantics, warnings and the manifest schema are in
[KNOWLEDGE §7.2](../docs/KNOWLEDGE.md) and the task contract.

## Verification evidence

- Earlier local verification used authorized scanned pages and checked the renders
  and extracted text. The reports and source pages are retained privately.
- `knowledge/scripts/verify_ocr_site.py` — recomputes actual engine/runtime/config/
  model hashes and exits non-zero on any mismatch.
- `tests/test_knowledge.py` — synthetic native/scan/mixed fixtures, page and
  character limits, missing/mismatched model, bad PDF, immutable revision ids,
  writer lock and withdrawn documents.

Current acceptance is recorded only in [P0_STATUS](../docs/P0_STATUS.md). The standalone core/MCP/starter delivery excludes OCR packages/models and private PDF assets; this optional backend requires explicit local installation/configuration and is outside clean-starter acceptance. See [DELIVERY](../docs/DELIVERY.md).
