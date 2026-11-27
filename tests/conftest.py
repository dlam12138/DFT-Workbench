from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.runtime import Runtime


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
