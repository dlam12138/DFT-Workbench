from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path

import pytest

from dft_workbench.starter import RESOURCE_PATHS

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_delivery", ROOT / "scripts/build_delivery.py")
assert SPEC and SPEC.loader
BUILD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUILD)


def test_wheel_resource_mapping_and_sdist_inputs_share_one_allowlist() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    targets = project["tool"]["hatch"]["build"]["targets"]
    mapping = targets["wheel"]["force-include"]
    sdist_include = set(targets["sdist"]["include"])
    expected_skill_includes = {
        "/skills/README.md",
        "/skills/vasp-origin-tutorial-plots",
        "/skills/vasp-sumo-plots",
    }
    assert {
        item for item in sdist_include if item == "/skills" or item.startswith("/skills/")
    } == expected_skill_includes
    required_excludes = {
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
        "/scripts/install-skills.ps1",
        "/scripts/install-skills.sh",
        "/skills/dft-vasp-research-workflow",
    }
    assert required_excludes <= set(targets["sdist"]["exclude"])
    assert len(BUILD.RUNTIME_FILES) == 19
    assert len(mapping) == len(RESOURCE_PATHS) + 19
    assert all(
        f"plugins/electronic_structure/{name}" in BUILD.RUNTIME_FILES
        for name in ("plugin.toml", "tools.toml", "agent.md")
    )
    assert mapping == {
        **{f"knowledge/{name}": f"dft_workbench/_starter_resources/{name}" for name in RESOURCE_PATHS},
        **{f"src/dft_workbench/{name}": f"dft_workbench/{name}" for name in BUILD.RUNTIME_FILES},
    }
    snapshot = BUILD.snapshot_inputs(ROOT)
    assert all(f"knowledge/{name}" in snapshot for name in RESOURCE_PATHS)
    assert "knowledge/catalog/sources.toml" not in snapshot
    assert "LICENSE" in snapshot
    assert project["project"]["license"] == "AGPL-3.0-only"
    assert "skills/README.md" in snapshot
    assert not any(name.startswith("skills/dft-vasp-research-workflow/") for name in snapshot)
    assert {f"skills/{skill}/SKILL.md" for skill in BUILD.RETAINED_SKILLS} <= snapshot.keys()
    assert "scripts/install-skills.ps1" not in snapshot
    assert "scripts/install-skills.sh" not in snapshot
    assert not any(name.startswith("docs/research/") for name in snapshot)
    assert not any(name.startswith(("docs/internal/", "docs/history/", "docs/historical/", "docs/private/")) for name in snapshot)
    assert "PROJECT_SPEC.md" in snapshot
    assert "knowledge/scripts/install_ocr_site.py" in snapshot
    assert "knowledge/catalog/ocr-model.json" in snapshot
    assert "knowledge/OCR_BACKEND.md" in snapshot
    assert "LICENSE" in {item["path"] for item in BUILD.audit_entries(snapshot, "sdist")}
    assert project["project"]["optional-dependencies"]["mcp"] == ["mcp==2.3.0"]
    assert "mcp==2.3.0" in project["project"]["optional-dependencies"]["all"]


@pytest.mark.parametrize("name,content", [
    ("knowledge/catalog/sources.toml", b"private catalog"),
    ("knowledge/private.pdf", b"private paper"),
    ("knowledge/catalog/ocr-model.onnx", b"model"),
    ("src/dft_workbench/POTCAR", b"raw"),
    ("src/dft_workbench/unexpected.toml", b"private config"),
    ("output/runtime.db", b"runtime"),
    ("skills/dft-vasp-research-workflow/references/local-conventions.md", b"private derivative"),
    ("skills/unapproved-skill/SKILL.md", b"unapproved skill"),
    ("docs/internal/acceptance-notes.md", b"internal notes"),
    ("docs/history/old-review.md", b"historical notes"),
    ("knowledge/sources/private-source.toml", b"private source"),
    ("knowledge/cases/example.md", b"case evidence"),
    ("knowledge/evaluation/queries.toml", b"evaluation data"),
    ("scripts/install-skills.ps1", b"installer"),
    ("scripts/install-skills.sh", b"installer"),
    ("../escape.py", b"escape"),
    ("src/dft_workbench/key.py", b"-----BEGIN " + b"PRIVATE KEY-----"),
])
def test_inventory_rejects_private_or_unallowlisted_payloads(name: str, content: bytes) -> None:
    with pytest.raises(AssertionError):
        BUILD.audit_entries({name: content}, "sdist")


def test_windows_only_packaging_and_entry_contract() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "Operating System :: Microsoft :: Windows" in project["project"]["classifiers"]
    assert project["tool"]["hatch"]["build"]["hooks"]["custom"]["path"] == "scripts/hatch_build.py"
    hook_path = ROOT / "scripts" / "hatch_build.py"
    hook = hook_path.read_text(encoding="utf-8")
    compile(hook, str(hook_path), "exec")
    assert "sys.platform != \"win32\"" in hook
    assert "build_data[\"tag\"]" in hook or "build_data['tag']" in hook
    build_script = (ROOT / "scripts" / "build_delivery.py").read_text(encoding="utf-8")
    assert 'sys.platform == "win32"' in build_script
    assert 'sysconfig.get_platform() == "win-amd64"' in build_script
    assert not (ROOT / "scripts" / "install-skills.ps1").exists()
    assert (ROOT / "scripts" / "dev.ps1").is_file()
    assert not (ROOT / "scripts" / "install-skills.sh").exists()
    snapshot = BUILD.snapshot_inputs(ROOT)
    assert "scripts/hatch_build.py" in snapshot
    assert "scripts/install-skills.ps1" not in snapshot
    assert "scripts/install-skills.sh" not in snapshot


def test_child_environment_omits_python_paths_and_credentials(monkeypatch) -> None:
    for key in ("PYTHONPATH", "PYTHONHOME", "DFTW_HOME", "DFTW_CONFIG", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN"):
        monkeypatch.setenv(key, "must-not-propagate")
    environment = BUILD.clean_environment()
    assert not set(environment) & {"PYTHONPATH", "PYTHONHOME", "DFTW_HOME", "DFTW_CONFIG", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "HF_TOKEN"}
    assert environment["PIP_NO_INDEX"] == "1"
    assert environment["SOURCE_DATE_EPOCH"] == "1794528000"
