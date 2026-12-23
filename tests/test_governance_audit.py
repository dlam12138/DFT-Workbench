"""Automated load-bearing governance audit checks (ADR 0028 Tier 2 guardrails)."""

from __future__ import annotations

import ast
import re
import tomllib
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

_ROOT_AGENTS_MAX_BYTES = 24 * 1024
_MODULE_AGENTS_MAX_BYTES = 8 * 1024


def test_agents_prose_byte_budgets() -> None:
    root_agents = ROOT / "AGENTS.md"
    assert root_agents.is_file()
    root_size = len(root_agents.read_bytes())
    assert root_size <= _ROOT_AGENTS_MAX_BYTES, f"AGENTS.md exceeds 24 KiB: {root_size} bytes"

    module_guides = sorted((ROOT / "docs" / "agents").glob("*/AGENTS.md"))
    assert module_guides, "Expected module AGENTS guides under docs/agents/"
    for guide in module_guides:
        size = len(guide.read_bytes())
        assert size <= _MODULE_AGENTS_MAX_BYTES, f"{guide.relative_to(ROOT)} exceeds 8 KiB: {size} bytes"


def test_agents_module_table_matches_docs_agents_bidirectional() -> None:
    agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    linked = set(re.findall(r"\(docs/agents/([a-z0-9_]+)/AGENTS\.md\)", agents_text))
    actual = {path.parent.name for path in (ROOT / "docs" / "agents").glob("*/AGENTS.md")}
    assert linked == actual, f"AGENTS.md table mismatch: linked={sorted(linked)}, actual={sorted(actual)}"


def test_static_plugin_import_isolation_including_workflows() -> None:
    violations: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        parts = path.relative_to(SRC).with_suffix("").parts
        if len(parts) < 2 or parts[0] != "dft_workbench":
            continue
        package = ".".join(parts[:-1])
        layer = parts[1]
        owner = parts[2] if len(parts) > 2 and layer == "plugins" else None
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = resolve_name("." * node.level + (node.module or ""), package)
                else:
                    base = node.module or ""
                targets = [base, *(f"{base}.{alias.name}" for alias in node.names if base)]
            for target in targets:
                if not target.startswith("dft_workbench.plugins."):
                    continue
                dependency = target.split(".")[2]
                if layer in {"core", "interfaces", "workflows"} or (owner is not None and owner != dependency):
                    violations.append(f"{path.relative_to(ROOT)} -> {target}")
    assert not violations, "Forbidden static plugin imports:\n" + "\n".join(violations)


def test_version_and_api_required_parameter_parity() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime_tree = ast.parse((SRC / "dft_workbench" / "core" / "runtime.py").read_text(encoding="utf-8"))
    version = next(
        node.value.value
        for node in runtime_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "WORKBENCH_VERSION" for target in node.targets)
    )
    assert version == project["project"]["version"]

    api_text = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    schema_paths = [
        SRC / "dft_workbench" / "core" / "tools.toml",
        *sorted((SRC / "dft_workbench" / "plugins").glob("*/tools.toml")),
    ]
    mismatches: list[str] = []
    for schema in schema_paths:
        for name, tool in tomllib.loads(schema.read_text(encoding="utf-8"))["tools"].items():
            row = next((line for line in api_text.splitlines() if line.startswith(f"| `{name}` |")), "")
            required = ", ".join(tool.get("required", [])) or "无"
            if not row or row.split("|")[2].strip() != required:
                mismatches.append(f"{name}: expected={required!r}, row={row!r}")
    assert not mismatches, "docs/API.md required parameter mismatches:\n" + "\n".join(mismatches)
