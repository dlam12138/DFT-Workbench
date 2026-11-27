from __future__ import annotations

import json
from pathlib import Path

import dft_workbench.plugins as plugin_package
from dft_workbench.core.config import Config
from dft_workbench.core.runtime import Runtime


def write_plugin(
    root: Path,
    name: str,
    *,
    plugin_body: str,
    depends: list[str] | None = None,
    api_version: str = "1",
    tools_body: str = 'schema_version = "1.0"\n\n[tools]\n',
) -> None:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text("", encoding="utf-8")
    depends_text = json.dumps(depends or [])
    (directory / "plugin.toml").write_text(
        "\n".join(
            [
                'schema_version = "1.0"',
                f'name = "{name}"',
                'version = "0.1.0"',
                f'api_version = "{api_version}"',
                'kind = "engine"',
                'description = "test plugin"',
                f'entrypoint = "dft_workbench.plugins.{name}.plugin:register"',
                f"depends = {depends_text}",
                "optional_dependencies = []",
            ]
        ),
        encoding="utf-8",
    )
    (directory / "plugin.py").write_text(plugin_body, encoding="utf-8")
    (directory / "tools.toml").write_text(tools_body, encoding="utf-8")


def make_config(home: Path, enabled: list[str]) -> Config:
    config = Config.load(home=home)
    config.set_enabled_plugins(enabled)
    return config


def test_empty_plugin_loads(config: Config, tmp_path: Path, monkeypatch) -> None:
    plugin_root = tmp_path / "plugins"
    write_plugin(
        plugin_root,
        "empty_plug",
        plugin_body="def register(registry, context):\n    context.log('loaded')\n",
    )
    monkeypatch.setattr(plugin_package, "__path__", list(plugin_package.__path__) + [str(plugin_root)])
    config = make_config(tmp_path / "home", ["empty_plug"])
    runtime = Runtime(config, plugin_root=plugin_root)
    status = {item["name"]: item for item in runtime.plugin_statuses()}["empty_plug"]
    assert status["status"] == "loaded"
    assert status["commands"] == []


def test_missing_dependency_is_explicit(config: Config, tmp_path: Path, monkeypatch) -> None:
    plugin_root = tmp_path / "plugins"
    write_plugin(
        plugin_root,
        "dep_a",
        plugin_body="def register(registry, context):\n    pass\n",
        depends=["dep_b"],
    )
    write_plugin(plugin_root, "dep_b", plugin_body="def register(registry, context):\n    pass\n")
    monkeypatch.setattr(plugin_package, "__path__", list(plugin_package.__path__) + [str(plugin_root)])
    config = make_config(tmp_path / "home", ["dep_a"])
    runtime = Runtime(config, plugin_root=plugin_root)
    statuses = {item["name"]: item for item in runtime.plugin_statuses()}
    assert statuses["dep_a"]["status"] == "failed"
    assert statuses["dep_a"]["error_code"] == "PLUGIN_DEPENDENCY_MISSING"
    assert statuses["dep_b"]["status"] == "disabled"


def test_incompatible_plugin_api_is_rejected(config: Config, tmp_path: Path, monkeypatch) -> None:
    plugin_root = tmp_path / "plugins"
    write_plugin(plugin_root, "old_api", plugin_body="def register(registry, context):\n    pass\n", api_version="2")
    monkeypatch.setattr(plugin_package, "__path__", list(plugin_package.__path__) + [str(plugin_root)])
    config = make_config(tmp_path / "home", ["old_api"])
    runtime = Runtime(config, plugin_root=plugin_root)
    status = {item["name"]: item for item in runtime.plugin_statuses()}["old_api"]
    assert status["status"] == "failed"
    assert status["error_code"] == "PLUGIN_API_INCOMPATIBLE"


def test_failed_plugin_registration_is_rolled_back(config: Config, tmp_path: Path, monkeypatch) -> None:
    plugin_root = tmp_path / "plugins"
    write_plugin(
        plugin_root,
        "bad_init",
        plugin_body=(
            "def register(registry, context):\n"
            "    registry.command('bad_init.ping', lambda ctx, params: {'ok': True})\n"
            "    raise RuntimeError('boom')\n"
        ),
    )
    monkeypatch.setattr(plugin_package, "__path__", list(plugin_package.__path__) + [str(plugin_root)])
    config = make_config(tmp_path / "home", ["bad_init"])
    runtime = Runtime(config, plugin_root=plugin_root)
    status = {item["name"]: item for item in runtime.plugin_statuses()}["bad_init"]
    assert status["status"] == "failed"
    assert status["error_code"] == "PLUGIN_INIT_FAILED"
    assert all(command.name != "bad_init.ping" for command in runtime.registry.commands())
