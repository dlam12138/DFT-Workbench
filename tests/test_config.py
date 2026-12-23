from __future__ import annotations

import json
from pathlib import Path

import pytest

from dft_workbench.core import config as config_module
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.interfaces import cli


def test_defaults_and_persistence(dftw_home: Path) -> None:
    config = Config.load(home=dftw_home)
    assert config.config_path == (dftw_home / "config.toml").resolve()
    assert config.enabled_plugins == ("vasp", "data_export")
    assert config.security.output_root == (dftw_home / "output").resolve()
    config.set_enabled_plugins(["vasp"])
    reloaded = Config.load(home=dftw_home)
    assert reloaded.enabled_plugins == ("vasp",)
    assert reloaded.config_path.is_file()


def test_home_alone_keeps_the_environment_config_override(
    dftw_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    supplied = dftw_home.parent / "supplied.toml"
    supplied.write_text('[core]\nenabled_plugins = ["vasp"]\n', encoding="utf-8")
    monkeypatch.setenv("DFTW_CONFIG", str(supplied))
    assert Config.load(home=dftw_home).enabled_plugins == ("vasp",)
    local = Config.load(home=dftw_home, config_path=dftw_home / "config.toml")
    assert local.enabled_plugins == ("vasp", "data_export")


def test_config_rejects_bad_plugin_list(dftw_home: Path) -> None:
    dftw_home.mkdir(parents=True, exist_ok=True)
    (dftw_home / "config.toml").write_text('[core]\nenabled_plugins = "vasp"\n', encoding="utf-8")
    with pytest.raises(WorkbenchError) as caught:
        Config.load(home=dftw_home)
    assert caught.value.code == ErrorCode.CONFIG_INVALID


def test_config_resolves_relative_output(dftw_home: Path) -> None:
    dftw_home.mkdir(parents=True, exist_ok=True)
    (dftw_home / "config.toml").write_text('[security]\noutput_root = "results"\n', encoding="utf-8")
    config = Config.load(home=dftw_home)
    assert config.security.output_root == (dftw_home / "results").resolve()


def test_default_home_prefers_override_then_platform_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    override = tmp_path / "override"
    monkeypatch.setenv("DFTW_HOME", str(override))
    assert config_module.default_home() == override.resolve()

    monkeypatch.delenv("DFTW_HOME")
    appdata = tmp_path / "Roaming"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setattr(config_module.sys, "platform", "win32")
    assert config_module.default_home() == (appdata / "dft-workbench").resolve()

    fake_home = tmp_path / "home"
    monkeypatch.setattr(config_module.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(config_module.sys, "platform", "darwin")
    assert config_module.default_home() == (fake_home / "Library" / "Application Support" / "dft-workbench").resolve()

    xdg = tmp_path / "xdg-config"
    monkeypatch.setattr(config_module.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert config_module.default_home() == (xdg / "dft-workbench").resolve()

    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-xdg")
    assert config_module.default_home() == (fake_home / ".config" / "dft-workbench").resolve()

    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert config_module.default_home() == (fake_home / ".config" / "dft-workbench").resolve()


def test_supported_and_unsupported_platforms(monkeypatch: pytest.MonkeyPatch) -> None:
    for platform in ("win32", "linux", "darwin"):
        monkeypatch.setattr(config_module.sys, "platform", platform)
        assert config_module.running_on_supported_platform() is True
        config_module.require_supported_platform()

    monkeypatch.setattr(config_module.sys, "platform", "freebsd14")
    assert config_module.running_on_supported_platform() is False
    with pytest.raises(WorkbenchError) as caught:
        config_module.require_supported_platform()
    assert caught.value.code == ErrorCode.PLATFORM_UNSUPPORTED


def test_unsupported_host_is_rejected_before_home_creation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(config_module, "running_on_supported_platform", lambda: False)
    home = tmp_path / "missing-home"
    with pytest.raises(WorkbenchError) as caught:
        Config.load(home=home)
    assert caught.value.code == ErrorCode.PLATFORM_UNSUPPORTED
    assert not home.exists()

    config = Config(
        home=home,
        config_path=home / "config.toml",
        source=None,
        raw=config_module.default_config(),
    )
    with pytest.raises(WorkbenchError) as caught:
        Runtime(config)
    assert caught.value.code == ErrorCode.PLATFORM_UNSUPPORTED
    assert not home.exists()


@pytest.mark.parametrize("extra", [[], ["--json"]], ids=["plain", "json"])
def test_cli_platform_refusal_keeps_mcp_stdout_empty(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    monkeypatch.setattr(config_module, "running_on_supported_platform", lambda: False)
    home = tmp_path / "missing-home"
    assert cli.main(["--home", str(home), *extra, "mcp", "serve"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert config_module.PLATFORM_MESSAGE in captured.err
    assert not home.exists()


def test_cli_json_platform_refusal_outside_mcp_stays_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(config_module, "running_on_supported_platform", lambda: False)
    home = tmp_path / "missing-home"
    assert cli.main(["--home", str(home), "--json", "doctor"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error"]["code"] == ErrorCode.PLATFORM_UNSUPPORTED.value
    assert captured.err == ""
    assert not home.exists()
