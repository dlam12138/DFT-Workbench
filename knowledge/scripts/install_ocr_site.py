"""Install the fixed offline OCR wheel set into a local site directory.

The script is repository content (``knowledge/scripts``), uses only public PyPI
URLs, pins every wheel by SHA256, and rejects archive members that would escape
the target directory. It does not modify the project venv, a plotting venv, or
the global Python installation.

Usage:
    python knowledge/scripts/install_ocr_site.py [--target DIR] [--staging DIR]

Requirements: Windows x64 + CPython 3.13 for the pinned wheels. RapidOCR's wheel
metadata declares Python <3.13; this pinned build was verified on 3.13 here, but
that is a local compatibility note, not an upstream guarantee. The flag
``--allow-python-mismatch`` acknowledges that risk explicitly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

PACKAGES = [
    {
        "name": "rapidocr-onnxruntime",
        "version": "1.3.25",
        "filename": "rapidocr_onnxruntime-1.3.25-py3-none-any.whl",
        "sha256": "3d8e5416f5bf4ab6566009dfdf24175ff80be937f633578c93befb1b526ff587",
    },
    {
        "name": "onnxruntime",
        "version": "1.31.1",
        "filename": "onnxruntime-1.31.1-cp313-cp313-win_amd64.whl",
        "sha256": "0558f29d5f6ac09957390c9c5495931485ee8ae7f0ce781ccee86a0ae5c2348b",
    },
    {
        "name": "opencv-python-headless",
        "version": "5.0.0.93",
        "filename": "opencv_python_headless-5.0.0.93-cp37-abi3-win_amd64.whl",
        "sha256": "829717b6a95554f273e49e357cee3b3a2a26b6f4842fbc1bed2b45bdd8f87e0e",
    },
    {
        "name": "pyclipper",
        "version": "1.4.0",
        "filename": "pyclipper-1.4.0-cp313-cp313-win_amd64.whl",
        "sha256": "d4b2d7c41086f1927d14947c563dfc7beed2f6c0d9af13c42fe3dcdc20d35832",
    },
    {
        "name": "shapely",
        "version": "2.2.0",
        "filename": "shapely-2.2.0-cp313-cp313-win_amd64.whl",
        "sha256": "1eaa2cb64cdedaf65d6bc86f2819c9cd7d6d68f969aa3ebfdc93743ab581f437",
    },
    {
        "name": "pyyaml",
        "version": "6.0.3",
        "filename": "pyyaml-6.0.3-cp313-cp313-win_amd64.whl",
        "sha256": "79005a0d97d5ddabfeeea4cf676af11e647e41d81c9a7722a193022accdb6b7c",
    },
    {
        "name": "flatbuffers",
        "version": "25.12.19",
        "filename": "flatbuffers-25.12.19-py2.py3-none-any.whl",
        "sha256": "7634f50c427838bb021c2d66a3d1168e9d199b0607e6329399f04846d42e20b4",
    },
    {
        "name": "protobuf",
        "version": "7.36.2",
        "filename": "protobuf-7.36.2-cp310-abi3-win_amd64.whl",
        "sha256": "a300819d441e078a5608c0d3c709796bb548136058fda017ae51d425b44fd353",
    },
    {
        "name": "packaging",
        "version": "26.3",
        "filename": "packaging-26.3-py3-none-any.whl",
        "sha256": "d7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c",
    },
]

MODELS = [
    ("ch_PP-OCRv4_det_infer.onnx", "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9", 4745517),
    ("ch_PP-OCRv4_rec_infer.onnx", "48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b", 10857958),
    ("ch_ppocr_mobile_v2.0_cls_infer.onnx", "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c", 585532),
]


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_member(name: str) -> bool:
    if not name or "\x00" in name:
        return False
    if name.startswith(("/", "\\")) or "\\" in name or ":" in name:
        return False
    parts = PurePosixPath(name).parts
    return bool(parts) and ".." not in parts and not any(part in {"", "."} for part in parts)


def download(package: dict, staging: Path) -> Path:
    path = staging / package["filename"]
    if path.is_file() and sha256_file(path) == package["sha256"]:
        return path
    url = f"https://pypi.org/pypi/{package['name']}/{package['version']}/json"
    with urllib.request.urlopen(url, timeout=60) as response:
        meta = json.loads(response.read().decode("utf-8"))
    match = next(
        (item for item in meta.get("urls", []) if item.get("filename") == package["filename"]),
        None,
    )
    if match is None:
        raise SystemExit(f"Pinned wheel not published for {package['name']} {package['version']}")
    if not str(match["url"]).startswith("https://files.pythonhosted.org/"):
        raise SystemExit(f"Refusing non-PyPI download host for {package['name']}")
    temporary = path.with_suffix(".part")
    with urllib.request.urlopen(match["url"], timeout=300) as response, temporary.open("wb") as handle:
        shutil.copyfileobj(response, handle)
    digest = sha256_file(temporary)
    if digest != package["sha256"]:
        temporary.unlink(missing_ok=True)
        raise SystemExit(f"SHA256 mismatch for {package['filename']}: {digest}")
    temporary.replace(path)
    return path


def extract(wheel: Path, target: Path) -> None:
    target_resolved = target.resolve()
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            if not _safe_member(member.filename):
                raise SystemExit(f"Unsafe archive member rejected: {member.filename!r}")
            destination = (target / member.filename).resolve()
            if not destination.is_relative_to(target_resolved):
                raise SystemExit(f"Archive member escapes target: {member.filename!r}")
            if member.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, destination.open("wb") as output:
                shutil.copyfileobj(source, output)


def verify_models(target: Path) -> None:
    models_dir = target / "rapidocr_onnxruntime" / "models"
    if not models_dir.is_dir():
        raise SystemExit("rapidocr_onnxruntime models directory is missing after extraction")
    for name, expected, size in MODELS:
        path = models_dir / name
        if not path.is_file():
            raise SystemExit(f"Model missing: {name}")
        if path.stat().st_size != size or sha256_file(path) != expected:
            raise SystemExit(f"Model hash/size mismatch: {name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default=str(project_root() / ".ocr-site"))
    parser.add_argument("--staging", default=str(project_root() / ".tmp-ocr" / "wheels"))
    parser.add_argument("--allow-python-mismatch", action="store_true")
    args = parser.parse_args()

    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise SystemExit("The pinned OCR wheels are Windows x64 cp313 builds.")
    if sys.version_info[:2] != (3, 13) and not args.allow_python_mismatch:
        raise SystemExit(
            "These wheels are pinned for CPython 3.13; pass --allow-python-mismatch only after "
            "reviewing the compatibility risk."
        )
    target = Path(args.target).resolve()
    staging = Path(args.staging).resolve()
    staging.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    records = []
    for package in PACKAGES:
        wheel = download(package, staging)
        extract(wheel, target)
        records.append(
            {
                "name": package["name"],
                "version": package["version"],
                "filename": package["filename"],
                "sha256": package["sha256"],
            }
        )
        print(f"INSTALLED {package['name']}=={package['version']} {package['filename']}")
    verify_models(target)
    (staging / "wheels.json").write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"SITE {target}")
    print(f"WHEELS {len(records)} MODELS {len(MODELS)} verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
