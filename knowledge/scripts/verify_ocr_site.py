"""Verify the installed OCR engine, runtime, config and model hashes.

Exits 0 only when every recorded identity field matches the manifest, including
each model name, size and SHA256. This is the check the knowledge service uses
before admitting OCR; run it locally after any install or upgrade.

Example:
    <ocr-python> -s knowledge/scripts/verify_ocr_site.py --site .ocr-site \
        --manifest knowledge/catalog/ocr-model.json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]


def load_worker(site: Path):
    if site.is_dir() and str(site) not in sys.path:
        sys.path.insert(0, str(site))
    worker_path = PROJECT_ROOT / "src" / "dft_workbench" / "plugins" / "knowledge" / "ocr_worker.py"
    spec = importlib.util.spec_from_file_location("knowledge_ocr_worker", worker_path)
    if spec is None or spec.loader is None:
        raise SystemExit("ocr_worker.py not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def identity_matches(actual: dict, expected: dict) -> tuple[bool, list[str]]:
    problems: list[str] = []
    for key in ("engine", "engine_version", "backend", "backend_version", "config_sha256"):
        if str(actual.get(key, "")) != str(expected.get(key, "")):
            problems.append(f"{key}: installed={actual.get(key)!r} manifest={expected.get(key)!r}")
    actual_models = {
        str(item.get("name")): (str(item.get("sha256")), int(item.get("bytes", 0) or 0))
        for item in actual.get("models", [])
        if isinstance(item, dict)
    }
    expected_models = {
        str(item.get("name")): (str(item.get("sha256")), int(item.get("bytes", 0) or 0))
        for item in expected.get("models", [])
        if isinstance(item, dict)
    }
    if actual_models != expected_models:
        problems.append("model set/hash/size differs")
    return not problems, problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", default=str(PROJECT_ROOT / ".ocr-site"))
    parser.add_argument("--manifest", default=str(PROJECT_ROOT / "knowledge" / "catalog" / "ocr-model.json"))
    args = parser.parse_args()
    site = Path(args.site).resolve()
    manifest_path = Path(args.manifest)
    if not manifest_path.is_file():
        print(json.dumps({"ok": False, "error": f"manifest not found: {manifest_path}"}, ensure_ascii=True))
        return 1
    expected = json.loads(manifest_path.read_text(encoding="utf-8"))
    worker = load_worker(site)
    try:
        actual = worker._engine_info()
    except Exception as exc:  # noqa: BLE001 - reported as an identity failure
        print(json.dumps({"ok": False, "error": f"probe failed: {type(exc).__name__}"}, ensure_ascii=True))
        return 1
    ok, problems = identity_matches(actual, expected)
    print(
        json.dumps(
            {
                "ok": ok,
                "engine": actual.get("engine"),
                "engine_version": actual.get("engine_version"),
                "backend_version": actual.get("backend_version"),
                "models": [item.get("name") for item in actual.get("models", [])],
                "problems": problems,
            },
            ensure_ascii=True,
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
