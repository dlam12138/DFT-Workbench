"""Offline reproducible build and genuinely isolated installed-package smoke.

Run on CPython 3.13 (Windows, Linux, or macOS) with an official-PyPI wheelhouse
matching both hash locks. All subprocesses run outside the checkout. No
environment is reused, no archive is rewritten, and temporary environments are
retained for inspection.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
import venv
import zipfile
from pathlib import Path, PurePosixPath

SOURCE_DATE_EPOCH = "1794528000"  # 2026-11-13T00:00:00Z; fixed build input, never archive rewriting.
STARTER_FILES = {
    "topics/bands.md", "topics/convergence.md", "topics/dos.md", "topics/relaxation.md",
    "topics/static-scf.md", "topics/troubleshooting.md", "catalog/vocabulary.toml", "catalog/starter.toml",
}
KNOWLEDGE_FILES = {
    *("knowledge/" + name for name in STARTER_FILES),
    "knowledge/catalog/ocr-model.json", "knowledge/OCR_BACKEND.md",
    "knowledge/scripts/install_ocr_site.py", "knowledge/scripts/verify_ocr_site.py",
    "knowledge/scripts/write_ocr_manifest.py",
}
RUNTIME_FILES = {
    "core/tools.toml",
    *(
        f"plugins/{plugin}/{name}"
        for plugin in ("vasp", "data_export", "electronic_structure", "convergence", "structure_analysis", "catalysis", "thermodynamics", "qe", "sumo", "knowledge", "compute_jobs", "workflow_board")
        for name in ("plugin.toml", "tools.toml", "agent.md")
    ),
}
RETAINED_SKILLS = {"vasp-research-workflow", "vasp-origin-tutorial-plots", "vasp-sumo-plots"}
EXCLUDED_SDIST_PREFIXES = {
    "docs/research",
    "knowledge/cases",
    "knowledge/evaluation",
    "knowledge/evaluations",
    "knowledge/private",
    "knowledge/sources",
    "skills/dft-vasp-research-workflow",
}
EXCLUDED_SDIST_DIRECTORY_NAMES = {"history", "historical", "internal", "private"}
PRIVATE_SUFFIXES = {".pdf", ".docx", ".sqlite", ".sqlite3", ".db", ".onnx", ".pkl", ".pth", ".pyc"}
PRIVATE_NAMES = {"potcar", "wavecar", "chgcar", "chg", "outcar", "oszicar", "eigenval", "doscar", "procar"}


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def audit_entries(entries: dict[str, bytes], kind: str) -> list[dict]:
    """Audit every archive member; only explicit public resource inputs pass."""
    inventory = []
    seen_resources = set()
    for name, content in sorted(entries.items()):
        path = PurePosixPath(name)
        assert not path.is_absolute() and ".." not in path.parts, f"Unsafe archive path: {name}"
        if kind == "sdist":
            lowered = name.lower()
            assert not _is_excluded(lowered, EXCLUDED_SDIST_PREFIXES), f"Excluded sdist path: {name}"
            assert not any(
                part.lower() in EXCLUDED_SDIST_DIRECTORY_NAMES for part in path.parts
            ), f"Excluded sdist directory: {name}"
            if name.startswith("skills/"):
                assert name == "skills/README.md" or any(
                    name.startswith(f"skills/{skill}/") for skill in RETAINED_SKILLS
                ), f"Unapproved Skill resource: {name}"
        assert path.suffix.lower() not in PRIVATE_SUFFIXES, f"Private/binary payload: {name}"
        assert path.name.lower() not in PRIVATE_NAMES, f"Raw VASP payload: {name}"
        assert not name.endswith("/references/local-conventions.md"), f"Private training derivative: {name}"
        assert not any(part.lower() in {"output", ".git", ".venv", "__pycache__", ".ocr-site"} for part in path.parts), name
        if name.startswith("knowledge/"):
            assert name in KNOWLEDGE_FILES, f"Knowledge file not allowlisted: {name}"
        if name.startswith("src/dft_workbench/") and path.suffix not in {".py", ".pyi"}:
            assert name.removeprefix("src/dft_workbench/") in RUNTIME_FILES, f"Runtime resource not allowlisted: {name}"
        if "/_starter_resources/" in name:
            relative = name.split("/_starter_resources/", 1)[1]
            assert relative in STARTER_FILES, f"Starter resource not allowlisted: {name}"
            seen_resources.add(relative)
        if kind == "wheel":
            assert name.startswith("dft_workbench/") or ".dist-info/" in name, name
            if name.startswith("dft_workbench/") and path.suffix not in {".py", ".pyi"} and "/_starter_resources/" not in name:
                assert name.removeprefix("dft_workbench/") in RUNTIME_FILES, f"Runtime resource not allowlisted: {name}"
        elif kind == "sdist":
            assert path.parts[0] in {"src", "tests", "docs", "skills", "scripts", "knowledge", "examples"} or name in {
                "README.md", "LICENSE", "AGENTS.md", "CHANGELOG.md", "PROJECT_SPEC.md", "pyproject.toml", "PKG-INFO",
                "requirements-build.lock", "requirements-smoke.lock",
            }, name
        # Detect actual credential material, without mistaking documented env names for secrets.
        assert not re.search(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{30,}|\bsk-[A-Za-z0-9]{32,}", content), name
        inventory.append({"path": name, "bytes": len(content), "sha256": digest(content)})
    if kind == "wheel":
        assert seen_resources == STARTER_FILES, (seen_resources, STARTER_FILES)
        assert {"dft_workbench/" + name for name in RUNTIME_FILES} <= entries.keys()
        assert not any(name.startswith("knowledge/") for name in entries)
    if kind == "sdist":
        assert {"knowledge/" + name for name in STARTER_FILES} <= entries.keys()
        assert "PROJECT_SPEC.md" in entries
        assert "LICENSE" in entries
        assert "skills/README.md" in entries
        assert {f"skills/{skill}/SKILL.md" for skill in RETAINED_SKILLS} <= entries.keys()
        plot_skills = {"vasp-origin-tutorial-plots", "vasp-sumo-plots"}
        assert {f"skills/{skill}/agents/openai.yaml" for skill in plot_skills} <= entries.keys()
        public_manifest_path = "skills/vasp-research-workflow/manifest.json"
        assert public_manifest_path in entries
        manifest = json.loads(entries[public_manifest_path].decode("utf-8"))
        declared = manifest.get("files")
        assert isinstance(declared, list) and declared
        declared_paths = {item["path"] for item in declared if isinstance(item, dict) and isinstance(item.get("path"), str)}
        assert len(declared_paths) == len(declared)
        assert "manifest.json" in declared_paths
        assert {f"skills/vasp-research-workflow/{path}" for path in declared_paths} <= entries.keys()
        assert "knowledge/scripts/install_ocr_site.py" in entries
        assert "knowledge/catalog/ocr-model.json" in entries
    return inventory


def archive_entries(path: Path) -> dict[str, bytes]:
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as archive:
            assert len(archive.namelist()) == len(set(archive.namelist()))
            return {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    with tarfile.open(path, "r:gz") as archive:
        members = [member for member in archive.getmembers() if member.isfile()]
        assert all(not member.issym() and not member.islnk() for member in archive.getmembers())
        assert len(members) == len({member.name for member in members})
        result = {}
        for member in members:
            stream = archive.extractfile(member)
            assert stream
            result[member.name.split("/", 1)[1]] = stream.read()
        return result


def clean_environment() -> dict[str, str]:
    """Do not inherit Python path/config or service credentials into build/smoke."""
    if sys.platform == "win32":
        allowed = {
            "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PATH", "PATHEXT",
            "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        }
        environment = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    else:
        allowed = {
            "PATH", "HOME", "TMPDIR", "TEMP", "TMP", "LANG", "LC_ALL", "LC_CTYPE",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
        }
        environment = {key: value for key, value in os.environ.items() if key in allowed}
    environment.update({
        "SOURCE_DATE_EPOCH": SOURCE_DATE_EPOCH, "PYTHONUTF8": "1", "PIP_NO_INDEX": "1",
        "PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    })
    return environment


def _is_excluded(relative_name: str, excluded: set[str]) -> bool:
    return any(
        relative_name == item or relative_name.startswith(item.rstrip("/") + "/")
        for item in excluded
    )


def snapshot_inputs(repo: Path) -> dict[str, bytes]:
    settings = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    included = settings["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    excluded = {item.lstrip("/") for item in settings["tool"]["hatch"]["build"]["targets"]["sdist"].get("exclude", [])}
    result = {}
    for relative in included:
        source = repo / relative.lstrip("/")
        assert source.exists(), f"Missing declared sdist input: {relative}"
        candidates = sorted(source.rglob("*")) if source.is_dir() else [source]
        for candidate in candidates:
            if candidate.is_dir() or "__pycache__" in candidate.parts or candidate.suffix == ".pyc":
                continue
            assert not candidate.is_symlink() and not getattr(candidate, "is_junction", lambda: False)()
            relative_name = candidate.relative_to(repo).as_posix()
            if not _is_excluded(relative_name, excluded):
                result[relative_name] = candidate.read_bytes()
    audit_entries(result, "sdist")
    return result


def write_snapshot(destination: Path, inputs: dict[str, bytes]) -> None:
    destination.mkdir()
    for relative, content in inputs.items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert sys.version_info[:2] == (3, 13), "Use CPython 3.13"
    assert sys.platform in {"win32", "linux", "darwin"}, (
        f"Unsupported build host platform: {sys.platform}"
    )
    repo = Path(__file__).resolve().parents[1]
    wheelhouse = args.wheelhouse.resolve()
    output = args.output.resolve()
    assert wheelhouse.is_dir()
    assert not output.exists() or not any(output.iterdir()), "Use a new/empty evidence output directory"
    output.mkdir(parents=True, exist_ok=True)
    environment = clean_environment()
    temporary = Path(tempfile.mkdtemp(prefix="dftw-delivery-"))
    assert not temporary.is_relative_to(repo)
    inputs = snapshot_inputs(repo)  # Read once: both builds receive exactly the same frozen bytes.
    dependencies = [{"filename": path.name, "bytes": path.stat().st_size, "sha256": digest(path.read_bytes())}
                    for path in sorted(wheelhouse.glob("*.whl"))]
    (output / "wheelhouse-manifest.json").write_text(json.dumps({
        "initial_index": "https://pypi.org/simple", "artifacts": dependencies,
        "verification": "Each installed wheel is verified against the --require-hashes locks; builds use --no-index.",
    }, indent=2), encoding="utf-8")
    (output / "source-inventory.json").write_text(json.dumps(audit_entries(inputs, "sdist"), indent=2), encoding="utf-8")
    command_log = output / "commands.jsonl"

    def run(command: list[str], *, cwd: Path = temporary) -> subprocess.CompletedProcess:
        completed = subprocess.run(command, cwd=cwd, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=300)
        with command_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": command, "cwd": str(cwd), "returncode": completed.returncode,
                                     "stdout": completed.stdout, "stderr": completed.stderr}) + "\n")
        assert completed.returncode == 0, f"Command failed; inspect {command_log}: {command}"
        return completed

    def make_environment(name: str, *, build: bool, smoke: bool) -> Path:
        target = temporary / name
        venv.EnvBuilder(with_pip=True, system_site_packages=False, symlinks=(os.name != "nt")).create(target)
        python = target / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        for lock, needed in (("requirements-build.lock", build), ("requirements-smoke.lock", smoke)):
            if needed:
                run([str(python), "-I", "-m", "pip", "install", "--no-index", "--find-links", str(wheelhouse),
                     "--require-hashes", "-r", str(temporary / "source-a" / lock)])
        return python

    for label in ("a", "b"):
        write_snapshot(temporary / f"source-{label}", inputs)
    build_python = make_environment("build-venv", build=True, smoke=False)
    freeze = run([str(build_python), "-I", "-m", "pip", "freeze", "--all"]).stdout
    (output / "build-freeze.txt").write_text(freeze, encoding="utf-8")
    artifacts = {}
    inventories = {}
    for label in ("a", "b"):
        sdist_dir = output / f"sdist-{label}"
        run([str(build_python), "-I", "-m", "build", "--sdist", "--no-isolation", "--outdir", str(sdist_dir), str(temporary / f"source-{label}")])
        sdist = next(sdist_dir.glob("*.tar.gz"))
        members = archive_entries(sdist)
        inventories[f"sdist-{label}"] = audit_entries(members, "sdist")
        extracted = temporary / f"extracted-{label}"
        write_snapshot(extracted, members)
        wheel_dir = output / f"wheel-{label}"
        run([str(build_python), "-I", "-m", "build", "--wheel", "--no-isolation", "--outdir", str(wheel_dir), str(extracted)])
        wheel = next(wheel_dir.glob("*.whl"))
        inventories[f"wheel-{label}"] = audit_entries(archive_entries(wheel), "wheel")
        artifacts[f"sdist-{label}"] = sdist
        artifacts[f"wheel-{label}"] = wheel
    direct_dir = output / "wheel-source"
    run([str(build_python), "-I", "-m", "build", "--wheel", "--no-isolation", "--outdir", str(direct_dir), str(temporary / "source-a")])
    direct_wheel = next(direct_dir.glob("*.whl"))
    artifacts["wheel-source"] = direct_wheel
    inventories["wheel-source"] = audit_entries(archive_entries(direct_wheel), "wheel")
    hashes = {key: digest(path.read_bytes()) for key, path in artifacts.items()}
    assert hashes["sdist-a"] == hashes["sdist-b"], hashes
    assert hashes["wheel-a"] == hashes["wheel-b"] == hashes["wheel-source"], hashes
    (output / "inventory.json").write_text(json.dumps(inventories, indent=2), encoding="utf-8")
    smoke_script = temporary / "smoke_delivery.py"
    smoke_script.write_bytes(inputs["scripts/smoke_delivery.py"])
    for label in ("a", "b"):
        python = make_environment(f"installed-{label}", build=False, smoke=True)
        # a installs the direct-source wheel; b installs the independently rebuilt sdist-b wheel.
        install_artifact = artifacts["wheel-source" if label == "a" else "wheel-b"]
        run([str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps", str(install_artifact)])
        run([str(python), "-I", str(smoke_script), "--home", str(temporary / f"starter-{label}"),
             "--repo", str(repo), "--report", str(output / f"smoke-{label}.json")])
        (output / f"installed-{label}-freeze.txt").write_text(run([str(python), "-I", "-m", "pip", "freeze", "--all"]).stdout, encoding="utf-8")
    manifest = {
        "ok": True, "python": sys.version, "platform": sys.platform, "platform_tag": sysconfig.get_platform(),
        "source_date_epoch": SOURCE_DATE_EPOCH,
        "temporary_root": str(temporary), "source_file_count": len(inputs),
        "source_fingerprint": digest(json.dumps({name: digest(content) for name, content in sorted(inputs.items())}, sort_keys=True).encode()),
        "artifacts": {key: {"path": str(path.relative_to(output)), "sha256": hashes[key], "bytes": path.stat().st_size} for key, path in artifacts.items()},
        "build_lock_sha256": digest(inputs["requirements-build.lock"]), "smoke_lock_sha256": digest(inputs["requirements-smoke.lock"]),
        "reproducible": {"two_independent_sdists": True, "two_sdist_wheels_and_direct_source_wheel": True},
        "offline": True, "archive_rewriting": False, "clean_smokes": ["smoke-a.json", "smoke-b.json"],
        "scope": f"{sys.platform} ({sysconfig.get_platform()}) CPython 3.13 core + MCP + local starter; VASP/Sumo/OCR optional environments excluded.",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
