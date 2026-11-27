"""Write the reviewed OCR identity manifest from the installed local site.

Run with the OCR interpreter and the local site on ``PYTHONPATH`` (or pass
``--site``); the script imports the fixed worker by file path and records the
actual engine/runtime/config/model hashes plus the pinned wheel hashes.

Example:
    <ocr-python> -s knowledge/scripts/write_ocr_manifest.py --site .ocr-site
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import platform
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


def wheel_records(staging: Path) -> list[dict]:
    pinned = staging / "wheels.json"
    if pinned.is_file():
        return json.loads(pinned.read_text(encoding="utf-8"))
    sys.path.insert(0, str(SCRIPT_DIR))
    import install_ocr_site  # type: ignore[import-not-found]

    return [
        {
            "name": item["name"],
            "version": item["version"],
            "filename": item["filename"],
            "sha256": item["sha256"],
        }
        for item in install_ocr_site.PACKAGES
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", default=str(PROJECT_ROOT / ".ocr-site"))
    parser.add_argument("--out", default=str(PROJECT_ROOT / "knowledge" / "catalog" / "ocr-model.json"))
    parser.add_argument("--staging", default=str(PROJECT_ROOT / ".tmp-ocr" / "wheels"))
    args = parser.parse_args()

    site = Path(args.site).resolve()
    worker = load_worker(site)
    info = worker._engine_info()
    manifest = {
        "schema_version": "1.0",
        "recorded_at": __import__("datetime").date.today().isoformat(),
        "purpose": "Local offline OCR backend for scanned PDF pages in the knowledge corpus.",
        "engine": info["engine"],
        "engine_version": info["engine_version"],
        "backend": info["backend"],
        "backend_version": info["backend_version"],
        "models": info["models"],
        "config_sha256": info["config_sha256"],
        "wheels": wheel_records(Path(args.staging).resolve()),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "language_scope": "Chinese and English text lines; formulas, subscripts and symbols are not reliable.",
        "license_note": "RapidOCR is Apache-2.0; PP-OCR models are distributed with the wheel. Verify the upstream licence before redistribution.",
    }
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    print(f"WROTE {target}")
    print(f"ENGINE {manifest['engine']} {manifest['engine_version']} MODELS {len(manifest['models'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
