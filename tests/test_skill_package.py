from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = ROOT / "skills"
INSTALLER = ROOT / "scripts" / "install-skills.ps1"
SH_INSTALLER = ROOT / "scripts" / "install-skills.sh"
INSTALLABLE_SKILL = "vasp-research-workflow"
SKILLS = {
    "vasp-research-workflow": {
        "SKILL.md", "README.md", "references/vasp.md",
        "references/interpretation-guide.md", "references/citation.bib", "references/licenses.md",
        "templates/review.md",
        "workflows/relax-static.md", "workflows/convergence.md", "workflows/surfaces.md",
        "workflows/electronic.md", "workflows/stability.md", "workflows/troubleshooting.md",
        "manifest.json",
    },
    "vasp-sumo-plots": {"SKILL.md", "agents/openai.yaml"},
    "vasp-origin-tutorial-plots": {
        "SKILL.md", "agents/openai.yaml", "references/overline-workaround.md",
        "references/plot-plan.md", "scripts/clean_origin_overlines.py", "scripts/render_origin.mjs",
    },
}
SENSITIVE_PATTERNS = (
    re.compile(r"(?i)\bcoffee\b"),
    re.compile(r"(?i)MSTD"),
    re.compile(r"(?i)Users[\\/]111"),
    re.compile(r"(?i)DFT-Workbench-private"),
    re.compile(r"(?i)GaAs-train"),
    re.compile(r"(?i)local-training"),
    re.compile(r"(?i)local-conventions"),
    re.compile(r"(?i)\.dsh[\\/]workbench-home"),
    re.compile(r"(?i)\.\./output/"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"),
)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def test_public_skill_inventory_frontmatter_manifest_and_cleanliness() -> None:
    assert {path.name for path in SKILLS_ROOT.iterdir() if path.is_dir()} == set(SKILLS)
    assert (SKILLS_ROOT / "README.md").is_file()

    markdown_files = []
    for skill_id, expected_files in SKILLS.items():
        skill_root = SKILLS_ROOT / skill_id
        actual_files = {
            path.relative_to(skill_root).as_posix()
            for path in skill_root.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        assert actual_files == expected_files

        skill_text = (skill_root / "SKILL.md").read_text(encoding="utf-8")
        assert skill_text.startswith(f"---\nname: {skill_id}\n")
        frontmatter = skill_text.split("---", 2)[1]
        assert re.search(r"(?m)^description:\s*\S", frontmatter)
        markdown_files.extend(skill_root.rglob("*.md"))

        for relative in expected_files:
            if relative.endswith(".py"):
                script = skill_root / relative
                compile(script.read_text(encoding="utf-8"), str(script), "exec")

    workflow_root = SKILLS_ROOT / INSTALLABLE_SKILL
    manifest_path = workflow_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["package_id"] == INSTALLABLE_SKILL
    assert manifest["redistribution"] == "public"
    assert manifest["verified_at"] == "2026-11-27"

    declared_entries = manifest["files"]
    declared_paths = {entry["path"] for entry in declared_entries}
    actual_paths = {
        path.relative_to(workflow_root).as_posix()
        for path in workflow_root.rglob("*")
        if path.is_file()
    }
    assert declared_paths == actual_paths
    assert sum(entry["path"] == "manifest.json" for entry in declared_entries) == 1
    entries = {entry["path"]: entry for entry in declared_entries}
    assert entries["manifest.json"]["sha256"] is None
    for relative, entry in entries.items():
        assert entry["purpose"].strip()
        if relative == "manifest.json":
            continue
        payload = (workflow_root / relative).read_bytes()
        normalized_lf = payload.replace(b"\r\n", b"\n")
        normalized_crlf = normalized_lf.replace(b"\n", b"\r\n")
        assert entry["sha256"] == _sha256(normalized_lf)
        assert entry["sha256_crlf"] == _sha256(normalized_crlf)

    text_files = [
        path
        for skill_id in SKILLS
        for path in (SKILLS_ROOT / skill_id).rglob("*")
        if path.is_file()
    ]
    for path in text_files:
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for pattern in SENSITIVE_PATTERNS:
            assert not pattern.search(content), f"Sensitive text in {path.relative_to(ROOT)}"

    fence = chr(96) * 3
    fenced_code = re.compile(rf"(?ms)^{fence}[^\n]*\n.*?^{fence}[^\n]*$")
    link_pattern = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\n]+)\)")
    verified_source = (workflow_root / "references" / "vasp.md").read_text(encoding="utf-8")
    verified_urls = set(re.findall(r"\]\((https://[^)]+)\)", verified_source))
    # Pin the independently verified 2026-11-27 reference URLs.
    assert _sha256("\n".join(sorted(verified_urls)).encode("utf-8")) == (
        "1499095c733e5ece1c85c293b6f9872671fd1fbe8dea77e01d74a37a4edec6b6"
    )
    for markdown in markdown_files:
        text = fenced_code.sub("", markdown.read_text(encoding="utf-8"))
        for raw_target in link_pattern.findall(text):
            target = raw_target.strip().split(' "', 1)[0].strip("<>")
            parsed = urllib.parse.urlsplit(target)
            if parsed.scheme:
                assert parsed.scheme == "https"
                if markdown.is_relative_to(workflow_root):
                    assert target in verified_urls, f"Missing verified reference: {target}"
                continue
            if not parsed.path:
                continue
            resolved = (markdown.parent / urllib.parse.unquote(parsed.path)).resolve()
            assert resolved.is_file(), f"{markdown.relative_to(ROOT)} -> {target}"


def _powershell() -> str:
    if os.name != "nt":
        pytest.skip("the installer is Windows-only")
    executable = shutil.which("pwsh") or shutil.which("powershell")
    if executable is None:
        pytest.skip("PowerShell is unavailable")
    return executable


def _run_installer(
    executable: str,
    source_root: Path,
    target_dir: Path | None,
    *arguments: str,
) -> subprocess.CompletedProcess[str]:
    command = [
        executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(INSTALLER), "-ProjectRoot", str(source_root),
    ]
    if target_dir is not None:
        command.extend(["-TargetDir", str(target_dir)])
    command.extend(arguments)
    return subprocess.run(
        command, capture_output=True, text=True, errors="replace", check=False, timeout=30,
    )


def _copy_workflow_package(tmp_path: Path) -> tuple[Path, Path]:
    source_root = tmp_path / "source"
    package_copy = source_root / "skills" / INSTALLABLE_SKILL
    package_copy.parent.mkdir(parents=True)
    shutil.copytree(SKILLS_ROOT / INSTALLABLE_SKILL, package_copy)
    return source_root, package_copy


def _manifest_paths(skill_dir: Path) -> set[str]:
    manifest = json.loads((skill_dir / "manifest.json").read_text(encoding="utf-8"))
    return {entry["path"] for entry in manifest["files"]}


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.subprocess
def test_manifest_installer_list_check_isolation_repeat_and_force(tmp_path: Path) -> None:
    executable = _powershell()
    source_root, package_copy = _copy_workflow_package(tmp_path)
    target_dir = tmp_path / "host" / "skills" / INSTALLABLE_SKILL
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "secret.sentinel"
    sentinel.write_text("MUST_NOT_LEAK", encoding="utf-8")
    (package_copy / "unlisted.sentinel").write_text("MUST_NOT_LEAK", encoding="utf-8")
    (package_copy / "debug-extra.py").write_text("raise RuntimeError('MUST_NOT_LEAK')\n", encoding="utf-8")

    listed = _run_installer(executable, source_root, None, "-List")
    assert listed.returncode == 0, listed.stderr
    for skill_id in SKILLS:
        assert skill_id in listed.stdout
    assert INSTALLABLE_SKILL in listed.stdout and "registered" in listed.stdout
    assert not (source_root / ".agents").exists()
    assert not target_dir.exists()
    assert not target_dir.parent.exists()

    dsh_home = tmp_path / "dsh-home"
    dsh_list = _run_installer(
        executable, source_root, None, "-List", "-Dsh", "-DshHome", str(dsh_home),
    )
    assert dsh_list.returncode == 0, dsh_list.stderr
    assert str(dsh_home / "skills" / INSTALLABLE_SKILL) in dsh_list.stdout
    assert not dsh_home.exists()

    installed = _run_installer(executable, source_root, target_dir)
    assert installed.returncode == 0, installed.stderr
    expected_paths = _manifest_paths(package_copy)
    installed_tree = _tree_bytes(target_dir)
    assert set(installed_tree) == expected_paths
    assert all(b"MUST_NOT_LEAK" not in data for data in installed_tree.values())
    assert "unlisted.sentinel" not in installed_tree
    assert "debug-extra.py" not in installed_tree
    assert sentinel.read_text(encoding="utf-8") == "MUST_NOT_LEAK"

    checked = _run_installer(executable, source_root, target_dir, "-Check")
    assert checked.returncode == 0, checked.stderr
    original_tree = _tree_bytes(target_dir)
    duplicate = _run_installer(executable, source_root, target_dir)
    assert duplicate.returncode != 0
    assert _tree_bytes(target_dir) == original_tree

    (target_dir / "SKILL.md").write_text("tampered\n", encoding="utf-8")
    (target_dir / "user-note.txt").write_text("preserve previous directory", encoding="utf-8")
    failed_check = _run_installer(executable, source_root, target_dir, "-Check")
    assert failed_check.returncode != 0
    assert (target_dir / "SKILL.md").read_text(encoding="utf-8") == "tampered\n"

    crlf_content = b"Updated package note.\r\nSecond line.\r\n"
    (package_copy / "README.md").write_bytes(crlf_content)
    manifest_path = package_copy / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        if entry["path"] == "README.md":
            entry["sha256"] = _sha256(crlf_content.replace(b"\r\n", b"\n"))
            entry["sha256_crlf"] = _sha256(crlf_content)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    forced = _run_installer(executable, source_root, target_dir, "-Force")
    assert forced.returncode == 0, forced.stderr
    assert (target_dir / "README.md").read_bytes() == crlf_content
    assert (target_dir / "SKILL.md").read_text(encoding="utf-8").startswith(
        "---\nname: vasp-research-workflow\n"
    )
    assert _run_installer(executable, source_root, target_dir, "-Check").returncode == 0

    backups = list(target_dir.parent.glob(f".{INSTALLABLE_SKILL}.backup-*"))
    assert len(backups) == 1
    assert (backups[0] / "SKILL.md").read_text(encoding="utf-8") == "tampered\n"
    assert (backups[0] / "user-note.txt").read_text(encoding="utf-8") == "preserve previous directory"

    installed_after_force = _tree_bytes(target_dir)
    (package_copy / "README.md").write_bytes(b"unverified source mutation\n")
    rejected_force = _run_installer(executable, source_root, target_dir, "-Force")
    assert rejected_force.returncode != 0
    assert _tree_bytes(target_dir) == installed_after_force
    assert sentinel.read_text(encoding="utf-8") == "MUST_NOT_LEAK"


@pytest.mark.subprocess
def test_manifest_installer_rejects_path_traversal_without_leaking_sentinel(tmp_path: Path) -> None:
    executable = _powershell()
    source_root, package_copy = _copy_workflow_package(tmp_path)
    target_dir = tmp_path / "host" / INSTALLABLE_SKILL
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "payload.txt"
    secret.write_text("MUST_NOT_LEAK", encoding="utf-8")

    manifest_path = package_copy / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"].append(
        {
            "path": "../outside/payload.txt",
            "purpose": "temporary traversal sentinel",
            "sha256": _sha256(secret.read_bytes()),
            "sha256_crlf": _sha256(secret.read_bytes()),
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    result = _run_installer(executable, source_root, target_dir)
    assert result.returncode != 0
    assert not target_dir.exists()
    assert secret.read_text(encoding="utf-8") == "MUST_NOT_LEAK"


def _bash() -> str:
    if os.name == "nt":
        pytest.skip("install-skills.sh targets POSIX hosts.")
    executable = shutil.which("bash")
    if executable is None:
        pytest.skip("bash is unavailable")
    return executable


def _run_sh_installer(
    executable: str,
    source_root: Path,
    target_dir: Path | None,
    *arguments: str,
) -> subprocess.CompletedProcess[str]:
    command = [executable, str(SH_INSTALLER), "--project-root", str(source_root)]
    if target_dir is not None:
        command.extend(["--target-dir", str(target_dir)])
    command.extend(arguments)
    env = {"PATH": os.environ.get("PATH", ""), "PYTHON": sys.executable, "HOME": str(source_root)}
    return subprocess.run(command, capture_output=True, text=True, errors="replace", check=False, env=env, timeout=30)


@pytest.mark.subprocess
def test_posix_shell_installer_list_check_isolation_and_force(tmp_path: Path) -> None:
    executable = _bash()
    source_root, package_copy = _copy_workflow_package(tmp_path)
    target_dir = tmp_path / "host" / "skills" / INSTALLABLE_SKILL
    source_overlap = _run_sh_installer(executable, source_root, package_copy, "--force")
    assert source_overlap.returncode != 0
    assert (package_copy / "SKILL.md").is_file()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.sentinel").write_text("MUST_NOT_LEAK", encoding="utf-8")

    (package_copy / "private-note.sentinel").write_text("MUST_NOT_LEAK", encoding="utf-8")
    (package_copy / "debug-extra.py").write_text("raise RuntimeError('MUST_NOT_LEAK')\n", encoding="utf-8")
    os.symlink(outside, package_copy / "unlisted-link", target_is_directory=True)

    listed = _run_sh_installer(executable, source_root, target_dir, "--list")
    assert listed.returncode == 0, listed.stderr
    assert INSTALLABLE_SKILL in listed.stdout
    assert str(target_dir) in listed.stdout
    assert not target_dir.exists()

    codex_list = _run_sh_installer(executable, source_root, None, "--list", "--codex")
    assert codex_list.returncode == 0, codex_list.stderr
    assert str(source_root / ".agents" / "skills" / INSTALLABLE_SKILL) in codex_list.stdout
    assert not (source_root / ".agents").exists()

    dsh_home = tmp_path / "dsh-home"
    dsh_list = _run_sh_installer(executable, source_root, None, "--list", "--dsh", "--dsh-home", str(dsh_home))
    assert dsh_list.returncode == 0, dsh_list.stderr
    assert str(dsh_home / "skills" / INSTALLABLE_SKILL) in dsh_list.stdout
    assert not dsh_home.exists()

    installed = _run_sh_installer(executable, source_root, target_dir)
    assert installed.returncode == 0, installed.stderr
    expected = _manifest_paths(package_copy)
    actual = {path.relative_to(target_dir).as_posix() for path in target_dir.rglob("*") if path.is_file()}
    assert actual == expected
    assert not (target_dir / "private-note.sentinel").exists()
    assert not (target_dir / "unlisted-link").exists()

    assert _run_sh_installer(executable, source_root, target_dir, "--check").returncode == 0
    original_skill_hash = _sha256((target_dir / "SKILL.md").read_bytes())

    (target_dir / "SKILL.md").write_text("tampered\n", encoding="utf-8")
    assert _run_sh_installer(executable, source_root, target_dir, "--check").returncode != 0
    assert _run_sh_installer(executable, source_root, target_dir).returncode != 0

    (target_dir / "user-note.txt").write_text("preserve previous directory", encoding="utf-8")
    source_readme = package_copy / "README.md"
    source_readme.write_text("updated in isolated source copy\n", encoding="utf-8")
    assert _run_sh_installer(executable, source_root, target_dir, "--force").returncode != 0
    assert (target_dir / "user-note.txt").read_text(encoding="utf-8") == "preserve previous directory"

    manifest_path = package_copy / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        if entry["path"] == "README.md":
            normalized = source_readme.read_bytes().replace(b"\r\n", b"\n")
            entry["sha256"] = _sha256(normalized)
            entry["sha256_crlf"] = _sha256(normalized.replace(b"\n", b"\r\n"))
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    forced = _run_sh_installer(executable, source_root, target_dir, "--force")
    assert forced.returncode == 0, forced.stderr
    assert (target_dir / "README.md").read_text(encoding="utf-8") == "updated in isolated source copy\n"
    assert _sha256((target_dir / "SKILL.md").read_bytes()) == original_skill_hash
    assert _run_sh_installer(executable, source_root, target_dir, "--check").returncode == 0
    backups = list(target_dir.parent.glob(f".{INSTALLABLE_SKILL}.backup-*"))
    assert len(backups) == 1
    assert (backups[0] / "user-note.txt").read_text(encoding="utf-8") == "preserve previous directory"


@pytest.mark.subprocess
def test_posix_shell_installer_rejects_escape_and_listed_symlink(tmp_path: Path) -> None:
    executable = _bash()
    source_root, package_copy = _copy_workflow_package(tmp_path)
    target_dir = tmp_path / "host" / INSTALLABLE_SKILL
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "payload.txt"
    secret.write_text("MUST_NOT_LEAK", encoding="utf-8")

    manifest_path = package_copy / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"].append(
        {
            "path": "../outside/payload.txt",
            "purpose": "temporary path traversal sentinel",
            "sha256": _sha256(secret.read_bytes()),
            "sha256_crlf": _sha256(secret.read_bytes().replace(b"\n", b"\r\n")),
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    assert _run_sh_installer(executable, source_root, target_dir).returncode != 0
    assert not target_dir.exists()

    manifest["files"] = [entry for entry in manifest["files"] if entry["path"] != "../outside/payload.txt"]
    os.symlink(outside, package_copy / "listed-link", target_is_directory=True)
    manifest["files"].append(
        {
            "path": "listed-link/payload.txt",
            "purpose": "temporary linked-path rejection sentinel",
            "sha256": _sha256(secret.read_bytes()),
            "sha256_crlf": _sha256(secret.read_bytes().replace(b"\n", b"\r\n")),
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    assert _run_sh_installer(executable, source_root, target_dir).returncode != 0
    assert not target_dir.exists()
    assert secret.read_text(encoding="utf-8") == "MUST_NOT_LEAK"
