"""Tests for the isolated MinerU PDF/OCR adapter and bounded policy identity."""

from __future__ import annotations

import ctypes
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from knowledge_fixtures import KnowledgeEnv, _data, _document, _manifest, knowledge_env

from dft_workbench import Workbench
from dft_workbench.core.errors import ErrorCode
from dft_workbench.plugins.knowledge.chunking import Block, chunk_blocks
from dft_workbench.plugins.knowledge.mineru_worker import ENGINE_CONFIG, REQUIRED_MODEL_PATHS

__all__ = ["knowledge_env"]

# ------------------------------------------------------- MinerU adapter
#
# The optional MinerU backend is exercised end to end through its fixed worker,
# but against a restricted fake site: only ``mineru.parser.parse`` and
# ``pypdfium2`` exist, and every distribution identity comes from synthetic
# dist-info. No upstream package, model asset or network access is required.

MINERU_FAKE_VERSIONS = {
    "mineru": "4.2.3",
    "pypdfium2": "5.15.2",
    "docvortex": "0.6.26",
    "onnxruntime-directml": "1.24.4",
    "onnxruntime": "1.24.4",
    "onnxruntime-gpu": "1.24.4",
    "numpy": "2.2.0",
    "pillow": "11.0.0",
}

_FAKE_MINERU_PARSER = '''
import json
from pathlib import Path


def _plan(path):
    data = Path(path).read_bytes()
    _, _, body = data.partition(b"\\n")
    return json.loads(body.decode("utf-8"))


class _Result:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self, skip_defaults=True):
        return self._payload


def _blocks(items):
    blocks = []
    for item in items:
        if isinstance(item, str):
            blocks.append({"type": "text", "content": [{"type": "text", "content": item}]})
        else:
            blocks.append(item)
    return blocks


def _indexes(page_range, count):
    if not page_range:
        return list(range(count))
    indexes = []
    for part in page_range.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            low, high = part.split("-", 1)
            indexes.extend(range(int(low) - 1, int(high)))
        else:
            indexes.append(int(part) - 1)
    return indexes


def parse(path, *, tier="standard", ocr_mode="auto", image_analysis=True,
          page_range="", source_context=None, vlm_config=None):
    plan = _plan(path)
    pages = plan["pages"]
    if tier == "flash" and ocr_mode == "txt":
        key = "native"
        if plan.get("native_error"):
            raise RuntimeError(plan["native_error"])
    elif tier == "basic" and ocr_mode == "ocr":
        key = "ocr"
        if plan.get("ocr_error"):
            raise RuntimeError(plan["ocr_error"])
    else:
        raise RuntimeError("unexpected tier")
    return _Result({
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "pages": [
            {"page_idx": index, "blocks": _blocks(pages[index].get(key, []))}
            for index in _indexes(page_range, len(pages))
        ],
    })
'''

_FAKE_PYPDFIUM2 = '''
import json
from pathlib import Path


def _plan(path):
    data = Path(path).read_bytes()
    _, _, body = data.partition(b"\\n")
    return json.loads(body.decode("utf-8"))


class PdfDocument:
    def __init__(self, path, password=None, autoclose=False):
        self._plan = _plan(path)
        self._closed = False

    def __len__(self):
        return len(self._plan["pages"])

    def get_page_size(self, index):
        sizes = self._plan.get("page_sizes") or [[612, 792]] * len(self._plan["pages"])
        return tuple(sizes[index])

    def close(self):
        self._closed = True
'''


def _fake_pdf(plan: dict) -> bytes:
    return b"%PDF-1.7\n" + json.dumps(plan, ensure_ascii=False).encode("utf-8")


def _mineru_fake_site(root: Path) -> Path:
    site = root / "site"
    (site / "mineru").mkdir(parents=True)
    (site / "mineru" / "__init__.py").write_text("__version__ = '4.2.3'\n", encoding="utf-8")
    (site / "mineru" / "parser.py").write_text(_FAKE_MINERU_PARSER, encoding="utf-8")
    (site / "pypdfium2").mkdir()
    (site / "pypdfium2" / "__init__.py").write_text(_FAKE_PYPDFIUM2, encoding="utf-8")
    for name, version in MINERU_FAKE_VERSIONS.items():
        dist_info = site / f"{name.replace('-', '_')}-{version}.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
            encoding="utf-8",
        )
    return site


def _mineru_models(root: Path, *, corrupt: bool = False) -> tuple[Path, list[dict]]:
    repo = root / "MinerU-4_models_onnx"
    declared: dict[str, int] = {}
    models: list[dict] = []
    for index, relative in enumerate(REQUIRED_MODEL_PATHS):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = f"fake-mineru-model-{index:02d}\n".encode()
        path.write_bytes(payload)
        declared[relative] = len(payload)
        models.append(
            {
                "name": f"MinerU-4_models_onnx/{relative}",
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
        )
    (repo / ".mineru_files.json").write_text(
        json.dumps({"version": 1, "files": declared}, sort_keys=True), encoding="utf-8"
    )
    # Normal upstream cache growth outside the payload must not break readiness.
    (repo / ".cache" / "huggingface").mkdir(parents=True)
    (repo / ".cache" / "huggingface" / "blob").write_text("cache", encoding="utf-8")
    (root / ".locks").mkdir()
    (root / ".derived" / "ocr-rec").mkdir(parents=True)
    (root / ".derived" / "ocr-rec" / "cache.bin").write_bytes(b"derived")
    if corrupt:
        first = repo / REQUIRED_MODEL_PATHS[0]
        first.write_bytes(first.read_bytes() + b"tampered")
    models.sort(key=lambda item: item["name"])
    return root, models


def _mineru_manifest(models: list[dict], **overrides) -> dict:
    manifest = {
        "schema_version": "1.0",
        "engine": "mineru",
        "engine_version": "4.2.3",
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "dependencies": dict(MINERU_FAKE_VERSIONS),
        "config": dict(ENGINE_CONFIG),
        "models": models,
    }
    manifest.update(overrides)
    return manifest


def _mineru_workspace(
    tmp_path: Path,
    plan: dict,
    *,
    options: dict | None = None,
    corrupt_models: bool = False,
    manifest_overrides: dict | None = None,
) -> tuple[KnowledgeEnv, Workbench]:
    env = KnowledgeEnv(tmp_path / "mineru-env")
    site = _mineru_fake_site(tmp_path / "mineru-site")
    models, model_list = _mineru_models(tmp_path / "mineru-models", corrupt=corrupt_models)
    manifest = _mineru_manifest(model_list, **(manifest_overrides or {}))
    catalog = env.workspace / "catalog"
    catalog.mkdir(parents=True, exist_ok=True)
    (catalog / "mineru-model.json").write_text(json.dumps(manifest), encoding="utf-8")
    (env.docs / "paper.pdf").write_bytes(_fake_pdf(plan))
    env.configure(
        _document("doc-paper", "Paper", "docs/paper.pdf"),
        {
            "pdf_backend": "mineru",
            "pdf_python_executable": sys.executable,
            "mineru_site_packages": str(site),
            "mineru_model_dir": str(models),
            "mineru_model_manifest": "catalog/mineru-model.json",
            "ocr_enabled": True,
            "ocr_min_native_chars": 40,
            "ocr_max_pages": 12,
            "ocr_max_chars_per_page": 8000,
            "ocr_max_render_pixels": 40_000_000,
            "ocr_dpi": 200,
            "mineru_timeout_seconds": 120,
            **(options or {}),
        },
    )
    return env, Workbench.from_config(home=env.home)


def _two_page_plan() -> dict:
    page_one = (
        "ALPHAPAGEONE native text covers convergence checks, the plane-wave cutoff energy, "
        "and the smearing method used for the total energy series. "
    ) * 5
    return {
        "pages": [
            {"native": [page_one], "ocr": []},
            {
                "native": ["SHORTNATIVETWO"],
                "ocr": [
                    "BETAPAGETWO optical character recognition recovered this scanned sentence "
                    "about the silicon band gap and the total energy of the cell."
                ],
            },
        ],
        "page_sizes": [[612, 792], [612, 792]],
    }


def _short_scan_plan() -> dict:
    return {
        "pages": [
            {"native": [], "ocr": ["BETAPAGETWO scanned text recovered only by OCR."]},
        ],
        "page_sizes": [[612, 792]],
    }


def _fetch_document(payload: dict, document_id: str = "doc-paper") -> dict:
    return {item["document_id"]: item for item in payload["data"]["documents"]}[document_id]


def _normalized_dir(env: KnowledgeEnv, document_id: str, revision_id: str) -> Path:
    return env.output / "knowledge" / "normalized" / document_id / revision_id


def test_page_bound_chunking_keeps_short_second_page_separate() -> None:
    blocks = [
        Block(kind="paragraph", text="A" * 1300, page=1),
        Block(kind="paragraph", text="SHORT PAGE TWO", page=2),
    ]
    _, legacy = chunk_blocks(blocks)
    assert len(legacy) == 1
    assert legacy[0].page == 1
    assert "SHORT PAGE TWO" in legacy[0].text
    _, bounded = chunk_blocks(blocks, page_boundaries=True)
    assert len(bounded) == 2
    assert [chunk.page for chunk in bounded] == [1, 2]
    assert "SHORT PAGE TWO" in bounded[1].text


@pytest.mark.subprocess
def test_mineru_two_page_native_and_ocr_keeps_page_numbers(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    result = _fetch_document(payload)
    assert result["status"] == "parsed", result
    manifest = _manifest(env, "doc-paper")
    assert manifest["extraction"]["backend"] == "mineru"
    pages = manifest["extraction"]["pages"]
    assert [page["page"] for page in pages] == [1, 2]
    assert [page["method"] for page in pages] == ["native", "native+ocr"]
    assert manifest["extraction"]["mineru"]["tier_native"] == "flash"
    assert manifest["extraction"]["mineru"]["ocr_mode_native"] == "txt"
    assert manifest["extraction"]["mineru"]["tier_ocr"] == "basic"
    assert manifest["extraction"]["mineru"]["ocr_mode_ocr"] == "ocr"
    assert manifest["extraction"]["mineru"]["ocr_ok"] is True
    pipeline = manifest["pipeline"]
    assert pipeline["policy"] == "mineru-1.0.0"
    assert pipeline["mineru"]["chunker"] == "page-bound-1.0.0"
    assert pipeline["mineru"]["page_boundaries"] is True
    assert pipeline["mineru"]["identity_status"] == "verified"
    assert pipeline["mineru"]["model_status"] == "verified"
    assert len(pipeline["mineru"]["models"]) == len(REQUIRED_MODEL_PATHS)
    assert pipeline["ocr_identity_status"] == "disabled"  # no legacy OCR on this branch
    assert _data(workbench.call("knowledge.verify"))["ok"]

    directory = _normalized_dir(env, "doc-paper", manifest["revision_id"])
    document_text = (directory / "document.txt").read_text(encoding="utf-8")
    assert "ALPHAPAGEONE" in document_text
    assert "BETAPAGETWO" in document_text
    chunks = [
        json.loads(line)
        for line in (directory / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    page_two = [chunk for chunk in chunks if "BETAPAGETWO" in chunk["text"]]
    assert page_two and all(chunk["page"] == 2 for chunk in page_two)
    assert all("BETAPAGETWO" not in chunk["text"] for chunk in chunks if chunk["page"] != 2)

    search = _data(workbench.call("knowledge.search", query="BETAPAGETWO"))
    hit = next(item for item in search["hits"] if item["document_id"] == "doc-paper")
    assert hit["location"]["page"] == 2
    read = _data(
        workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    )
    assert read["location"]["page"] == 2
    assert "BETAPAGETWO" in read["text"]
    assert "ALPHAPAGEONE" not in read["text"]

    shared = _data(workbench.call("knowledge.search", query="total energy", limit=20))
    shared_hits = [hit for hit in shared["hits"] if hit["document_id"] == "doc-paper"]
    assert [hit["location"]["page"] for hit in sorted(shared_hits, key=lambda item: item["location"]["page"])] == [1, 2]
    by_page = {hit["location"]["page"]: hit for hit in shared_hits}
    assert set(by_page) == {1, 2}
    for page, marker in ((1, "ALPHAPAGEONE"), (2, "BETAPAGETWO")):
        hit = by_page[page]
        hit_has_ocr_warning = any("contains OCR text" in warning for warning in hit["warnings"])
        assert hit_has_ocr_warning is (page == 2)
        read = _data(
            workbench.call(
                "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
            )
        )
        assert read["location"]["page"] == page
        assert marker in read["text"]
        assert read["citation"]["document_id"] == "doc-paper"
        assert read["citation"]["revision_id"] == manifest["revision_id"]
        assert read["citation"]["content_sha256"] == manifest["content_sha256"]
        read_has_ocr_warning = any("contains OCR text" in warning for warning in read["warnings"])
        assert read_has_ocr_warning is (page == 2)
    assert any("OCR misreads formulas" in warning for warning in manifest["warnings"])


@pytest.mark.subprocess
def test_mineru_status_reports_identity_and_limits(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    data = _data(workbench.call("knowledge.status"))
    backend = data["pdf_backend"]
    assert backend["backend"] == "mineru"
    mineru = backend["mineru"]
    assert mineru["enabled"] is True
    assert mineru["status"] == "verified"
    assert mineru["model_status"] == "verified"
    assert mineru["ocr_effective"] is True
    assert mineru["engine_version"] == "4.2.3"
    assert mineru["dependencies"]["mineru"] == "4.2.3"
    assert mineru["models"] == len(REQUIRED_MODEL_PATHS)
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    assert fetch["status"] == "ok", fetch
    manifest = _manifest(env, "doc-paper")
    assert mineru["model_bytes"] == sum(item["bytes"] for item in manifest["pipeline"]["mineru"]["models"])
    assert mineru["limits"]["pdf_max_pages"] == 400
    assert backend["ocr"]["engine"] == "mineru"
    assert backend["ocr"]["identity_status"] == "verified"


@pytest.mark.subprocess
@pytest.mark.parametrize(
    "manifest_overrides",
    [{"engine_version": "4.2.2"}, {"dependencies": MINERU_FAKE_VERSIONS | {"docvortex": "0.6.25"}}],
)
def test_mineru_engine_manifest_mismatch_disables_backend(tmp_path: Path, manifest_overrides: dict) -> None:
    _, workbench = _mineru_workspace(tmp_path, _two_page_plan(), manifest_overrides=manifest_overrides)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "KNOWLEDGE_PDF_UNAVAILABLE"
    assert "4.2.2" not in json.dumps(payload)
    status = _data(workbench.call("knowledge.status"))
    assert status["pdf_backend"]["mineru"]["status"] == "unavailable"
    assert status["pdf_backend"]["mineru"]["enabled"] is True


@pytest.mark.subprocess
def test_mineru_model_tamper_keeps_native_text_and_flags_ocr(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _two_page_plan(), corrupt_models=True)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    result = _fetch_document(payload)
    assert result["status"] == "parsed", result
    manifest = _manifest(env, "doc-paper")
    assert manifest["pipeline"]["mineru"]["model_status"] == "model_mismatch"
    assert manifest["extraction"]["pages"][1]["method"] == "native"
    assert "OCR was not available" in manifest["extraction"]["pages"][1]["reason"]
    assert any("do not match" in warning for warning in manifest["warnings"])
    text = (_normalized_dir(env, "doc-paper", manifest["revision_id"]) / "document.txt").read_text(
        encoding="utf-8"
    )
    assert "ALPHAPAGEONE" in text
    assert "BETAPAGETWO" not in text


@pytest.mark.subprocess
def test_mineru_model_tamper_never_falls_back_to_legacy_ocr(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _short_scan_plan(), corrupt_models=True)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "KNOWLEDGE_OCR_MODEL_MISMATCH"
    assert "BETAPAGETWO" not in json.dumps(payload)


@pytest.mark.subprocess
@pytest.mark.parametrize("with_native", [False, True], ids=["scanned", "mixed"])
@pytest.mark.parametrize(
    ("change", "error_code", "ocr_error"),
    [
        ("remove_directory", ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE, "model_missing"),
        ("remove_file", ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE, "model_missing"),
        ("tamper_file", ErrorCode.KNOWLEDGE_OCR_MODEL_MISMATCH, "model_mismatch"),
    ],
)
def test_mineru_model_changes_after_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_native: bool,
    change: str,
    error_code: ErrorCode,
    ocr_error: str,
) -> None:
    from dft_workbench.plugins.knowledge import build

    plan = _two_page_plan() if with_native else _short_scan_plan()
    if with_native:
        plan["pages"][1]["native"] = []
    env, workbench = _mineru_workspace(tmp_path, plan)
    parse = build.parse_pdf_mineru

    def change_models_then_parse(path, **kwargs):
        assert kwargs["identity"]["status"] == "verified"
        assert kwargs["identity"]["ocr_effective"] is True
        model_dir = Path(kwargs["options"]["mineru_model_dir"])
        model = model_dir / "MinerU-4_models_onnx" / REQUIRED_MODEL_PATHS[0]
        if change == "remove_directory":
            model_dir.rename(model_dir.with_name("removed-models"))
        elif change == "remove_file":
            model.unlink()
        else:
            model.write_bytes(b"x" * model.stat().st_size)
        return parse(path, **kwargs)

    monkeypatch.setattr(build, "parse_pdf_mineru", change_models_then_parse)
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(fetch)
    if not with_native:
        assert result["status"] == "failed"
        assert result["error_code"] == error_code
        assert not list((env.output / "knowledge" / "normalized").rglob("manifest.json"))
        return

    assert result["status"] == "parsed", fetch
    manifest = _manifest(env, "doc-paper")
    extraction = manifest["extraction"]
    assert [page["method"] for page in extraction["pages"]] == ["native", "none"]
    assert extraction["mineru"]["ocr_error"] == ocr_error
    assert extraction["mineru"]["ocr_attempted"] is False
    assert any("native text was preserved" in warning for warning in manifest["warnings"])
    text = (_normalized_dir(env, "doc-paper", manifest["revision_id"]) / "document.txt").read_text("utf-8")
    assert "ALPHAPAGEONE" in text
    assert "BETAPAGETWO" not in text


@pytest.mark.subprocess
@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object APIs are Windows-only.")
@pytest.mark.parametrize("failure", ["CreateJobObjectW", "SetInformationJobObject"])
def test_mineru_job_setup_failure_is_unavailable_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    from dft_workbench.plugins.knowledge import mineru

    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    api = Mock()
    api.CreateJobObjectW.return_value = 123
    api.SetInformationJobObject.return_value = 1
    getattr(api, failure).return_value = 0
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=api))
    popen = Mock(side_effect=AssertionError("worker started without process containment"))
    monkeypatch.setattr(mineru.subprocess, "Popen", popen)

    status = _data(workbench.call("knowledge.status"))["pdf_backend"]["mineru"]
    assert status["status"] == "unavailable"
    assert status["error"] == "MinerU identity probe failed"
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(fetch)["error_code"] == ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE
    assert getattr(api, failure).call_count == 2
    if failure == "SetInformationJobObject":
        assert api.CloseHandle.call_count == 2
    else:
        api.SetInformationJobObject.assert_not_called()
        api.CloseHandle.assert_not_called()
    popen.assert_not_called()
    assert not list((env.output / "knowledge" / "staging" / "mineru").glob("job-*"))
    assert capsys.readouterr() == ("", "")


@pytest.mark.subprocess
def test_mineru_fixed_render_dpi_controls_admission_and_revision(tmp_path: Path) -> None:
    plan = {
        "pages": _short_scan_plan()["pages"] * 2,
        "page_sizes": [[360, 360], [360, 361]],
    }
    revisions = []
    for legacy_dpi in (72, 600):
        env, workbench = _mineru_workspace(
            tmp_path / str(legacy_dpi),
            plan,
            options={"ocr_dpi": legacy_dpi, "ocr_max_render_pixels": 1_000_000},
        )
        status = _data(workbench.call("knowledge.status"))["pdf_backend"]
        assert status["ocr"]["limits"]["dpi"] == 200
        assert status["mineru"]["limits"]["ocr_dpi"] == 200
        fetch = workbench.call("knowledge.fetch").to_jsonable()
        assert fetch["status"] == "ok", fetch
        manifest = _manifest(env, "doc-paper")
        assert manifest["pipeline"]["ocr_dpi"] == 200
        assert manifest["pipeline"]["mineru"]["limits"]["ocr_dpi"] == 200
        revisions.append((manifest["pipeline"]["fingerprint"], manifest["revision_id"]))
        first, second = manifest["extraction"]["pages"]
        assert first["method"] == "ocr"
        assert second["method"] == "none"
        assert second["reason"] == "page exceeds the OCR pixel limit"
    assert revisions[0] == revisions[1]


@pytest.mark.subprocess
def test_mineru_limits_are_visible_and_bounded(tmp_path: Path) -> None:
    page_env, page_workbench = _mineru_workspace(
        tmp_path / "page-limit", _two_page_plan(), options={"pdf_max_pages": 1}
    )
    payload = page_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(page_env, "doc-paper")
    assert [page["page"] for page in manifest["extraction"]["pages"]] == [1]
    assert manifest["extraction"]["mineru"]["page_count"] == 2
    assert any("Page limit reached" in warning for warning in manifest["warnings"])

    plan = {
        "pages": [
            {"native": ["ALPHAPAGESCANNED long native text for the first page only." * 2], "ocr": []},
            {"native": [], "ocr": ["BETAPAGETWO scanned text for the second page."]},
        ],
        "page_sizes": [[612, 792], [612, 792]],
    }
    ocr_env, ocr_workbench = _mineru_workspace(
        tmp_path / "ocr-page-limit", plan, options={"ocr_max_pages": 0}
    )
    payload = ocr_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(ocr_env, "doc-paper")
    assert manifest["extraction"]["pages"][1]["method"] == "none"
    assert "OCR page limit" in manifest["extraction"]["pages"][1]["reason"]
    assert any("OCR page limit" in warning for warning in manifest["warnings"])

    pixel_env, pixel_workbench = _mineru_workspace(
        tmp_path / "pixel-limit", plan, options={"ocr_max_render_pixels": 100_000}
    )
    payload = pixel_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(pixel_env, "doc-paper")
    assert "pixel limit" in manifest["extraction"]["pages"][1]["reason"]

    char_plan = {
        "pages": [{"native": ["ALPHACHARLIMIT " + "word " * 200], "ocr": []}],
        "page_sizes": [[612, 792]],
    }
    char_env, char_workbench = _mineru_workspace(
        tmp_path / "char-limit", char_plan, options={"ocr_max_chars_per_page": 100}
    )
    payload = char_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(char_env, "doc-paper")
    assert manifest["extraction"]["pages"][0]["truncated"] is True
    text = (_normalized_dir(char_env, "doc-paper", manifest["revision_id"]) / "document.txt").read_text(
        encoding="utf-8"
    )
    assert len(text) <= 100


@pytest.mark.subprocess
def test_mineru_errors_do_not_leak_upstream_exceptions(tmp_path: Path) -> None:
    secret = "SECRET_UPSTREAM_PATH_C:/private/model.onnx"
    env, workbench = _mineru_workspace(tmp_path / "native-error", _two_page_plan() | {"native_error": secret})
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "KNOWLEDGE_PARSE_FAILED"
    assert secret not in json.dumps(payload)
    assert "Traceback" not in json.dumps(payload)

    ocr_plan = _two_page_plan()
    ocr_plan["ocr_error"] = secret
    ocr_plan["pages"][1]["native"] = []
    ocr_env, ocr_workbench = _mineru_workspace(tmp_path / "ocr-error", ocr_plan)
    payload = ocr_workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    manifest = _manifest(ocr_env, "doc-paper")
    assert manifest["extraction"]["pages"][1]["method"] == "none"
    assert manifest["extraction"]["mineru"]["ocr_error"] == "parse_failed"
    assert any("OCR pass failed" in warning for warning in manifest["warnings"])
    assert secret not in json.dumps(manifest)
    assert secret not in json.dumps(payload)


def test_mineru_does_not_change_legacy_non_pdf_status(tmp_path: Path) -> None:
    env = KnowledgeEnv(tmp_path / "native-status")
    path = env.write_doc("note.md", "# Note\n\nENCUT text for status.\n")
    env.configure(_document("doc-note", "Note", path), {"pdf_backend": "native"})
    workbench = Workbench.from_config(home=env.home)
    data = _data(workbench.call("knowledge.status"))
    assert data["pdf_backend"]["backend"] == "native"
    assert data["pdf_backend"]["mineru"]["enabled"] is False
    assert data["pdf_backend"]["mineru"]["status"] == "disabled"


def test_pipeline_change_creates_new_revision_without_rewriting_history(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("id.md", "# ENCUT\n\nENCUT convergence text for identity.\n")
    documents = _document("doc-id", "Identity", path, parameters=("ENCUT",))
    knowledge_env.configure(documents, {"ocr_enabled": False})
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch", force=True).status.value == "ok"
    first = _manifest(knowledge_env, "doc-id")
    first_hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    first_text = _data(
        workbench.call("knowledge.read", collection_id=first_hit["collection_id"], chunk_id=first_hit["chunk_id"])
    )["text"]

    # Changing a pipeline input (here: enabling OCR) must create a new revision,
    # not rewrite the text behind the existing chunk id.
    knowledge_env.configure(documents, {"ocr_enabled": True, "ocr_engine": "rapidocr"})
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch", document_ids=["doc-id"], force=True).status.value == "ok"
    manifests = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (knowledge_env.output / "knowledge" / "normalized" / "doc-id").glob("*/manifest.json")
    ]
    assert len(manifests) == 2
    second = next(item for item in manifests if item["revision_id"] != first["revision_id"])
    assert second["revision_id"] != first["revision_id"]
    assert second["content_sha256"] == first["content_sha256"]
    historical = _data(
        workbench.call("knowledge.read", collection_id=first_hit["collection_id"], chunk_id=first_hit["chunk_id"])
    )
    assert historical["stale"] is True
    assert historical["text"] == first_text
    assert historical["revision_id"] == first["revision_id"]


def test_mineru_backend_keeps_non_pdf_policy_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Selecting MinerU must not move Markdown/text revision identities.

    The legacy policy fingerprint includes the verified OCR identity. A service
    configured for MinerU must lazily resolve that same identity for every
    non-MinerU document instead of recording a synthetic "disabled" value, and
    it must never start the MinerU probe for them.
    """

    def build_env(root: Path, options: dict) -> tuple[KnowledgeEnv, Workbench]:
        env = KnowledgeEnv(root)
        path = env.write_doc("notes.md", "# ENCUT\n\nENCUT convergence notes for identity.\n")
        env.configure(_document("doc-notes", "Notes", path), options)
        return env, Workbench.from_config(home=env.home)

    shared = {"ocr_enabled": True, "ocr_engine": "rapidocr"}
    native_env, native_workbench = build_env(tmp_path / "native", dict(shared))
    mineru_env, mineru_workbench = build_env(
        tmp_path / "mineru",
        {**shared, "pdf_backend": "mineru", "mineru_model_dir": str(tmp_path / "missing-models")},
    )

    import dft_workbench.plugins.knowledge.services as knowledge_services

    def _unexpected(*args, **kwargs):
        raise AssertionError("a non-PDF document must not probe MinerU")

    monkeypatch.setattr(knowledge_services, "load_mineru_identity", _unexpected)

    native_payload = native_workbench.call("knowledge.fetch").to_jsonable()
    mineru_payload = mineru_workbench.call("knowledge.fetch").to_jsonable()
    assert native_payload["status"] == "ok", native_payload
    assert mineru_payload["status"] == "ok", mineru_payload
    native_manifest = _manifest(native_env, "doc-notes")
    mineru_manifest = _manifest(mineru_env, "doc-notes")
    assert mineru_manifest["revision_id"] == native_manifest["revision_id"]
    assert native_manifest["pipeline"] == native_manifest["pipeline"]
    assert native_manifest["pipeline"]["ocr_identity_status"] == "unavailable"
    assert native_manifest["pipeline"]["ocr_identity_sha"] == "unavailable"


@pytest.mark.subprocess
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group containment failure test.")
def test_mineru_posix_containment_setup_failure_reaps_worker_and_cleans_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dft_workbench.core.process import PosixProcessGroup
    from dft_workbench.plugins.knowledge import mineru

    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    spawned: list[object] = []
    real_popen = mineru.subprocess.Popen

    def track_popen(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    def fail_assign(self, _pid: int) -> None:
        raise OSError("guardian unavailable")

    monkeypatch.setattr(mineru.subprocess, "Popen", track_popen)
    monkeypatch.setattr(PosixProcessGroup, "assign", fail_assign)

    status = _data(workbench.call("knowledge.status"))["pdf_backend"]["mineru"]
    assert status["status"] == "unavailable"
    assert status["error"] == "MinerU identity probe failed"
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(fetch)["error_code"] == ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE
    assert len(spawned) == 2
    assert all(proc.poll() is not None for proc in spawned)
    assert not list((env.output / "knowledge" / "staging" / "mineru").glob("job-*"))
    assert capsys.readouterr() == ("", "")
