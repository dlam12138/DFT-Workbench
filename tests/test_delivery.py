from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from dft_workbench.core.runtime import WORKBENCH_VERSION
from dft_workbench.starter import RESOURCE_PATHS

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_delivery", ROOT / "scripts/build_delivery.py")
assert SPEC and SPEC.loader
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)

EXPECTED_SDIST_EXCLUDES = {
    "/docs/history",
    "/docs/historical",
    "/docs/internal",
    "/docs/private",
    "/docs/research",
    "/knowledge/cases",
    "/knowledge/evaluation",
    "/knowledge/evaluations",
    "/knowledge/private",
    "/knowledge/sources",
    "/skills/dft-vasp-research-workflow",
}


def test_pwscf_smoke_dispatch_on_source_tree(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("smoke_delivery", ROOT / "scripts/smoke_delivery.py")
    assert spec and spec.loader
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    smoke.smoke_pwscf(tmp_path)


def test_wheel_resources_and_public_sdist_allowlist() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    targets = project["tool"]["hatch"]["build"]["targets"]
    mapping = targets["wheel"]["force-include"]
    sdist = targets["sdist"]

    assert project["project"]["version"] == "0.5.1"
    assert WORKBENCH_VERSION == project["project"]["version"]
    assert project["project"]["license"] == "MIT"
    assert len(BUILD.RUNTIME_FILES) == 37
    assert len(RESOURCE_PATHS) == 8
    assert len(mapping) == 45
    assert mapping == {
        **{f"knowledge/{name}": f"dft_workbench/_starter_resources/{name}" for name in RESOURCE_PATHS},
        **{f"src/dft_workbench/{name}": f"dft_workbench/{name}" for name in BUILD.RUNTIME_FILES},
    }
    assert all(
        f"plugins/{plugin}/{name}" in BUILD.RUNTIME_FILES
        for plugin in ("electronic_structure", "convergence", "structure_analysis", "catalysis", "thermodynamics", "qe", "workflow_board")
        for name in ("plugin.toml", "tools.toml", "agent.md")
    )

    expected_skill_includes = {
        "/skills/README.md",
        "/skills/vasp-research-workflow",
        "/skills/vasp-origin-tutorial-plots",
        "/skills/vasp-sumo-plots",
    }
    actual_skill_includes = {
        item for item in sdist["include"] if item == "/skills" or item.startswith("/skills/")
    }
    assert actual_skill_includes == expected_skill_includes
    assert "/examples/si650" in sdist["include"]
    assert "/examples/catalysis_audit" in sdist["include"]
    assert set(sdist["exclude"]) == EXPECTED_SDIST_EXCLUDES

    snapshot = BUILD.snapshot_inputs(ROOT)
    assert all(f"knowledge/{name}" in snapshot for name in RESOURCE_PATHS)
    assert "knowledge/catalog/sources.toml" not in snapshot
    assert {
        "examples/si650/README.md",
        "examples/si650/case.json",
        "examples/si650/expected.json",
        "examples/si650/run.py",
        "examples/catalysis_audit/README.md",
        "examples/catalysis_audit/catalog.json",
        "examples/catalysis_audit/run.py",
    } <= snapshot.keys()
    assert "scripts/install-skills.ps1" in snapshot
    assert "scripts/install-skills.sh" in snapshot
    assert "LICENSE" in snapshot
    assert "PROJECT_SPEC.md" in snapshot

    public_skill = "skills/vasp-research-workflow/"
    manifest_path = f"{public_skill}manifest.json"
    assert manifest_path in snapshot
    manifest = json.loads(snapshot[manifest_path])
    declared = {entry["path"] for entry in manifest["files"]}
    assert "manifest.json" in declared
    assert {f"{public_skill}{path}" for path in declared} <= snapshot.keys()
    assert {
        "skills/vasp-sumo-plots/SKILL.md",
        "skills/vasp-sumo-plots/agents/openai.yaml",
        "skills/vasp-origin-tutorial-plots/SKILL.md",
        "skills/vasp-origin-tutorial-plots/agents/openai.yaml",
    } <= snapshot.keys()
    assert not any(name.startswith("skills/dft-vasp-research-workflow/") for name in snapshot)
    assert not any(name.startswith("docs/research/") for name in snapshot)
    assert not any(
        name.startswith(("docs/history/", "docs/historical/", "docs/internal/", "docs/private/"))
        for name in snapshot
    )
    assert project["project"]["optional-dependencies"]["mcp"] == ["mcp==2.3.0"]
    assert "mcp==2.3.0" in project["project"]["optional-dependencies"]["all"]
    BUILD.audit_entries(snapshot, "sdist")


@pytest.mark.parametrize(
    "name,content",
    [
        ("knowledge/catalog/sources.toml", b"private catalog"),
        ("knowledge/private.pdf", b"private paper"),
        ("knowledge/catalog/ocr-model.onnx", b"model"),
        ("src/dft_workbench/POTCAR", b"raw"),
        ("src/dft_workbench/unexpected.toml", b"private config"),
        ("output/runtime.db", b"runtime"),
        ("skills/dft-vasp-research-workflow/SKILL.md", b"excluded skill"),
        ("skills/unapproved-skill/SKILL.md", b"unapproved skill"),
        ("docs/history/old-review.md", b"historical notes"),
        ("docs/historical/old-review.md", b"historical notes"),
        ("docs/internal/acceptance-notes.md", b"internal notes"),
        ("docs/private/notes.md", b"private notes"),
        ("docs/research/plan.md", b"research notes"),
        ("knowledge/cases/example.md", b"case evidence"),
        ("knowledge/evaluation/queries.toml", b"evaluation data"),
        ("knowledge/evaluations/queries.toml", b"evaluation data"),
        ("knowledge/private/catalog.toml", b"private catalog"),
        ("knowledge/sources/private-source.toml", b"private source"),
        ("../escape.py", b"escape"),
        ("src/dft_workbench/key.py", b"-----BEGIN " + b"PRIVATE KEY-----"),
    ],
)
def test_inventory_rejects_excluded_or_unallowlisted_payloads(name: str, content: bytes) -> None:
    with pytest.raises(AssertionError):
        BUILD.audit_entries({name: content}, "sdist")


@pytest.mark.parametrize("name", sorted(BUILD.PRIVATE_NAMES))
def test_examples_reject_raw_vasp_filenames(name: str) -> None:
    with pytest.raises(AssertionError):
        BUILD.audit_entries({f"examples/si650/{name.upper()}": b"raw VASP payload"}, "sdist")
    with pytest.raises(AssertionError):
        BUILD.audit_entries({f"examples/catalysis_audit/{name.upper()}": b"raw VASP payload"}, "sdist")


@pytest.mark.parametrize("suffix", sorted(BUILD.PRIVATE_SUFFIXES))
def test_examples_reject_private_payload_suffixes(suffix: str) -> None:
    with pytest.raises(AssertionError):
        BUILD.audit_entries({f"examples/si650/private{suffix}": b"private payload"}, "sdist")


def test_cross_platform_packaging_and_entry_contract() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    classifiers = project["project"]["classifiers"]
    assert "Operating System :: Microsoft :: Windows" in classifiers
    assert "Operating System :: POSIX :: Linux" in classifiers
    assert "Operating System :: MacOS" in classifiers
    assert project["tool"]["hatch"]["build"]["hooks"]["custom"]["path"] == "scripts/hatch_build.py"

    hook_path = ROOT / "scripts" / "hatch_build.py"
    hook = hook_path.read_text(encoding="utf-8")
    compile(hook, str(hook_path), "exec")
    assert "SUPPORTED_PLATFORMS" in hook
    for platform in ("win32", "linux", "darwin"):
        assert f'"{platform}"' in hook
    assert 'build_data["tag"]' not in hook and "build_data['tag']" not in hook

    build_script = (ROOT / "scripts" / "build_delivery.py").read_text(encoding="utf-8")
    for platform in ("win32", "linux", "darwin"):
        assert f'"{platform}"' in build_script
    assert (ROOT / "scripts" / "install-skills.ps1").is_file()
    assert (ROOT / "scripts" / "install-skills.sh").is_file()
    assert (ROOT / "scripts" / "dev.ps1").is_file()

    snapshot = BUILD.snapshot_inputs(ROOT)
    assert "scripts/hatch_build.py" in snapshot
    assert "scripts/install-skills.ps1" in snapshot
    assert "scripts/install-skills.sh" in snapshot


def test_child_environment_omits_python_paths_and_credentials(monkeypatch) -> None:
    secret_names = {
        "PYTHONPATH", "PYTHONHOME", "DFTW_HOME", "DFTW_CONFIG",
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN",
    }
    for key in secret_names:
        monkeypatch.setenv(key, "must-not-propagate")
    environment = BUILD.clean_environment()
    assert not set(environment) & secret_names
    assert environment["PIP_NO_INDEX"] == "1"
    assert environment["SOURCE_DATE_EPOCH"] == "1794528000"
