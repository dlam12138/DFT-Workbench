from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.runtime import Runtime


@pytest.fixture(autouse=True)
def _isolate_config_path(monkeypatch: pytest.MonkeyPatch) -> None:
    # An explicit home alone does not override a configuration file in the environment.
    monkeypatch.delenv("DFTW_CONFIG", raising=False)


@pytest.fixture
def dftw_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("DFTW_HOME", str(home))
    return home


@pytest.fixture
def config(dftw_home: Path) -> Config:
    return Config.load(home=dftw_home)


@pytest.fixture
def runtime(config: Config) -> Runtime:
    return Runtime(config)


@pytest.fixture
def cli_command() -> list[str]:
    return [sys.executable, "-m", "dft_workbench"]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if not (
            item.get_closest_marker("subprocess")
            or item.get_closest_marker("external_backend")
        ):
            item.add_marker(pytest.mark.unit)
