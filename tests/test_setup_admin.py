from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import tomli_w

from dft_workbench import setup_admin
from dft_workbench.core.config import Config, default_config
from dft_workbench.core.errors import WorkbenchError
from dft_workbench.setup_admin import configure_sumo_backend, run_setup_check
from dft_workbench.starter import initialize_starter


@pytest.fixture(autouse=True)
def _clear_config_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFTW_CONFIG", raising=False)


def _write_main_config(
    home: Path,
    *,
    enabled: tuple[str, ...] = (),
    sumo: dict[str, Any] | None = None,
    request_timeout: int = 120,
) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    raw = default_config()
    raw["core"]["enabled_plugins"] = list(enabled)
    raw["mcp"]["request_timeout_seconds"] = request_timeout
    if sumo is not None:
        raw["plugins"]["sumo"] = sumo
    path = home / "config.toml"
    path.write_text(tomli_w.dumps(raw), encoding="utf-8")
    return path


def _profile(
    known_hosts: Path,
    *,
    host: str = "cluster.example.test",
    port: int = 22,
    identity_file: Path | None = None,
) -> dict[str, Any]:
    result = {
        "host": host,
        "port": port,
        "user": "researcher",
        "known_hosts": str(known_hosts),
        "remote_run_root": "/scratch/researcher/dftw",
        "partition": "compute",
        "vasp_executable": "/opt/vasp/6.5/bin/vasp-std",
    }
    if identity_file is not None:
        result["identity_file"] = str(identity_file)
    return result


def _write_compute_config(home: Path, profiles: dict[str, dict[str, Any]]) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "compute.toml"
    path.write_text(
        tomli_w.dumps({"schema_version": "1.0", "profiles": profiles}),
        encoding="utf-8",
    )
    return path


def _checks(result: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {item["id"]: item for item in result["checks"]}


def _fake_ssh_result(monkeypatch: pytest.MonkeyPatch, returncode: int = 0) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append({"argv": argv, **kwargs})
        return SimpleNamespace(returncode=returncode, stdout=b"hidden stdout", stderr=b"hidden stderr")

    monkeypatch.setattr("dft_workbench.setup_admin.subprocess.run", fake_run)
    return calls


def test_bad_main_toml_returns_fixed_schema_and_exit_two(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("[broken", encoding="utf-8")

    result = run_setup_check(home=home)

    assert result["schema_version"] == "1.0"
    assert result["exit_code"] == 2
    assert result["ok"] is False
    assert result["checks"] == [
        {
            "id": "setup.config",
            "component": "sumo",
            "status": "error",
            "reason": "main_config_invalid",
            "action": "repair_main_config",
        }
    ]


def test_platform_refusal_happens_before_home_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "unsupported-host"

    def unsupported() -> None:
        raise WorkbenchError("PLATFORM_UNSUPPORTED", "fixed platform message")

    monkeypatch.setattr("dft_workbench.setup_admin.require_supported_platform", unsupported)
    result = run_setup_check(home=home)

    assert result["exit_code"] == 2
    assert _checks(result)["setup.platform"]["reason"] == "platform_unsupported"
    assert not home.exists()


def test_missing_compute_config_is_reported_without_creating_it(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = run_setup_check(home=home, component="compute")

    assert result["exit_code"] == 1
    assert _checks(result)["compute.config"]["reason"] == "compute_config_missing"
    assert not home.exists()


def test_invalid_compute_field_is_reported_without_raw_validation_text(tmp_path: Path) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "known_hosts"
    _write_compute_config(home, {"site": {**_profile(hosts), "port": 70000}})

    result = run_setup_check(home=home, component="compute")

    assert result["exit_code"] == 1
    assert _checks(result)["compute.config"]["reason"] == "compute_config_invalid"
    assert "70000" not in json.dumps(result)


def test_bad_compute_toml_is_reported_without_raw_parser_text(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "compute.toml").write_text("[profiles.site\nhost = 'broken'", encoding="utf-8")

    result = run_setup_check(home=home, component="compute")

    assert result["exit_code"] == 1
    assert _checks(result)["compute.config"]["reason"] == "compute_config_invalid"
    assert "broken" not in json.dumps(result)


def test_unknown_profile_id_is_not_echoed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _write_compute_config(home, {})

    result = run_setup_check(home=home, component="compute", profile_id="unknown-profile-canary")

    assert result["exit_code"] == 2
    assert _checks(result)["compute.profile"]["reason"] == "profile_not_found"
    assert "unknown-profile-canary" not in json.dumps(result)


def test_missing_known_hosts_file_is_detected_before_keygen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    missing = tmp_path / "missing-known-hosts"
    _write_compute_config(home, {"site": _profile(missing)})
    calls = _fake_ssh_result(monkeypatch)

    result = run_setup_check(home=home, component="compute")

    assert _checks(result)["compute.profile.1.known_hosts"]["reason"] == "known_hosts_unavailable"
    assert calls == []


def test_known_hosts_missing_entry_warns_and_nondefault_port_uses_bracket_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "ssh data" / "known_hosts"
    hosts.parent.mkdir()
    hosts.write_text("", encoding="utf-8")
    _write_compute_config(home, {"site": _profile(hosts, host="cluster.example.test", port=2222)})
    calls = _fake_ssh_result(monkeypatch, returncode=1)

    result = run_setup_check(home=home, component="compute")

    check = _checks(result)["compute.profile.1.known_hosts"]
    assert check["status"] == "warn"
    assert check["reason"] == "known_host_record_missing"
    assert calls[0]["argv"] == ["ssh-keygen", "-F", "[cluster.example.test]:2222", "-f", str(hosts)]
    assert calls[0]["shell"] is False
    assert calls[0]["timeout"] <= 10
    assert calls[0]["stdout"] == -3
    assert calls[0]["stderr"] == -3


def test_known_hosts_hit_reports_only_fixed_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "known_hosts"
    hosts.write_text("cluster.example.test ssh-ed25519 key-data\n", encoding="utf-8")
    _write_compute_config(home, {"site": _profile(hosts)})
    _fake_ssh_result(monkeypatch, returncode=0)

    result = run_setup_check(home=home, component="compute")

    check = _checks(result)["compute.profile.1.known_hosts"]
    assert check["status"] == "ok"
    assert check["reason"] == "known_host_record_found"
    assert "cluster.example.test" not in json.dumps(result)


def test_compute_setup_warns_only_for_profiles_without_input_sets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "known_hosts"
    hosts.touch()
    path = _write_compute_config(
        home,
        {
            "empty": _profile(hosts),
            "ready": {**_profile(hosts), "input_sets": {"static": "/scratch/researcher/static"}},
        },
    )
    original = path.read_bytes()
    calls = _fake_ssh_result(monkeypatch)

    all_sites = run_setup_check(home=home, component="compute")
    assert all_sites["exit_code"] == 1
    checks = _checks(all_sites)
    assert checks["compute.profile.1.input_sets"] == {
        "id": "compute.profile.1.input_sets",
        "component": "compute",
        "status": "warn",
        "reason": "no_input_sets_configured",
        "action": "register_input_set",
    }
    assert "compute.profile.2.input_sets" not in checks

    ready = run_setup_check(home=home, component="compute", profile_id="ready")
    assert ready["exit_code"] == 0 and ready["ok"] is True
    assert path.read_bytes() == original
    assert list(home.iterdir()) == [path]
    assert [call["argv"][0] for call in calls] == ["ssh-keygen"] * 3


def test_missing_ssh_keygen_is_reported_without_exception_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "known_hosts"
    hosts.write_text("", encoding="utf-8")
    _write_compute_config(home, {"site": _profile(hosts)})

    def missing_tool(*_args: Any, **_kwargs: Any) -> None:
        raise FileNotFoundError("ssh-keygen-canary-path")

    monkeypatch.setattr("dft_workbench.setup_admin.subprocess.run", missing_tool)
    result = run_setup_check(home=home, component="compute")

    assert _checks(result)["compute.profile.1.known_hosts"]["reason"] == "ssh_keygen_unavailable"
    assert "ssh-keygen-canary-path" not in json.dumps(result)


def test_missing_and_link_like_identity_files_are_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "known_hosts"
    hosts.write_text("", encoding="utf-8")
    missing = tmp_path / "missing-key"
    _write_compute_config(home, {"site": _profile(hosts, identity_file=missing)})
    _fake_ssh_result(monkeypatch)

    missing_result = run_setup_check(home=home, component="compute")
    assert _checks(missing_result)["compute.profile.1.identity_file"]["reason"] == "identity_file_unavailable"

    linked = tmp_path / "linked-key"
    linked.write_text("private key material", encoding="utf-8")
    _write_compute_config(home, {"site": _profile(hosts, identity_file=linked)})
    original_link_check = setup_admin._is_link_like

    def mark_link_like(path: Path) -> bool:
        return path == linked or original_link_check(path)

    monkeypatch.setattr(setup_admin, "_is_link_like", mark_link_like)

    linked_result = run_setup_check(home=home, component="compute")
    assert _checks(linked_result)["compute.profile.1.identity_file"]["reason"] == "identity_file_linked"


def test_sumo_unconfigured_is_optional_only_for_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _write_main_config(home)
    hosts = tmp_path / "known_hosts"
    hosts.write_text("", encoding="utf-8")
    _write_compute_config(
        home, {"site": {**_profile(hosts), "input_sets": {"static": "/scratch/researcher/static"}}}
    )
    _fake_ssh_result(monkeypatch, returncode=0)

    all_result = run_setup_check(home=home, component="all")
    explicit_result = run_setup_check(home=home, component="sumo")

    assert all(item["status"] == "skipped" for item in all_result["checks"] if item["component"] == "sumo")
    assert all_result["exit_code"] == 0
    assert _checks(explicit_result)["sumo.python_executable"]["status"] == "error"
    assert explicit_result["exit_code"] == 1


def test_missing_sumo_interpreter_is_reported(tmp_path: Path) -> None:
    home = tmp_path / "home"
    _write_main_config(
        home,
        enabled=("sumo",),
        sumo={"python_executable": str(tmp_path / "missing-python.exe")},
    )

    result = run_setup_check(home=home, component="sumo")

    checks = _checks(result)
    assert checks["sumo.python_executable"]["reason"] == "python_file_unavailable"
    assert checks["sumo.capabilities"]["status"] == "skipped"


@pytest.mark.parametrize(("backend_available", "expected_status"), [(True, "ok"), (False, "error")])
def test_sumo_capabilities_probe_uses_isolated_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend_available: bool,
    expected_status: str,
) -> None:
    home = tmp_path / "configured-home"
    _write_main_config(
        home,
        enabled=("sumo",),
        sumo={"python_executable": sys.executable, "timeout_seconds": 90},
    )
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeRuntime:
        def __init__(self, config: Any) -> None:
            assert config.home != home.resolve()
            assert config.config_path.parent != home.resolve()
            assert config.enabled_plugins == ("sumo",)

        def call(self, name: str, params: dict[str, Any]) -> SimpleNamespace:
            calls.append((name, params))
            return SimpleNamespace(
                status="partial" if not backend_available else "ok",
                data={"backend_available": backend_available},
            )

    monkeypatch.setattr("dft_workbench.setup_admin.Runtime", FakeRuntime)
    result = run_setup_check(home=home, component="sumo")

    assert _checks(result)["sumo.capabilities"]["status"] == expected_status
    assert calls == [("sumo.capabilities", {})]


def test_sumo_timeout_relationship_is_reported_as_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    _write_main_config(
        home,
        enabled=("sumo",),
        sumo={"python_executable": sys.executable, "timeout_seconds": 120},
        request_timeout=120,
    )
    monkeypatch.setattr("dft_workbench.setup_admin._probe_sumo_capabilities", lambda *_args, **_kwargs: True)

    result = run_setup_check(home=home, component="sumo")

    assert _checks(result)["sumo.timeout"]["status"] == "warn"
    assert _checks(result)["sumo.timeout"]["reason"] == "timeout_not_below_request_timeout"
    assert result["exit_code"] == 1


def test_configure_sumo_saves_and_reloads_verified_settings(tmp_path: Path) -> None:
    home = tmp_path / "home"
    isolated: list[Path] = []

    expected_python = (
        str(Path(sys.executable).resolve())
        if sys.platform == "win32"
        else str(Path(sys.executable).parent.resolve() / Path(sys.executable).name)
    )

    def runner(config: Any) -> bool:
        isolated.append(config.home)
        assert config.home != home.resolve()
        assert config.plugin_options("sumo")["python_executable"] == expected_python
        return True

    summary = configure_sumo_backend(
        python_executable=Path(sys.executable),
        home=home,
        timeout_seconds=90,
        runner=runner,
    )
    saved = Config.load(home=home)

    assert summary == {
        "ok": True,
        "saved": True,
        "component": "sumo",
        "probe_status": "ok",
        "timeout_seconds": 90,
    }
    assert isolated and all(path != home.resolve() for path in isolated)
    assert "sumo" in saved.enabled_plugins
    assert saved.plugin_options("sumo") == {
        "python_executable": expected_python,
        "timeout_seconds": 90,
    }


def test_configure_sumo_rejects_failed_probe_without_writing(tmp_path: Path) -> None:
    home = tmp_path / "home"

    with pytest.raises(WorkbenchError, match="configured Sumo backend is unavailable"):
        configure_sumo_backend(python_executable=sys.executable, home=home, runner=lambda _config: False)

    assert not home.exists()


def test_configure_sumo_sanitizes_probe_exception_text(tmp_path: Path) -> None:
    canary = "probe-exception-secret-canary"

    def fail(_config: Any) -> bool:
        raise RuntimeError(canary)

    with pytest.raises(WorkbenchError) as captured:
        configure_sumo_backend(python_executable=sys.executable, home=tmp_path / "home", runner=fail)

    assert canary not in str(captured.value)


@pytest.mark.parametrize("initially_exists", [False, True])
def test_empty_home_check_is_zero_write_then_starter_init_succeeds(
    tmp_path: Path, initially_exists: bool
) -> None:
    home = tmp_path / "cold-start"
    if initially_exists:
        home.mkdir()

    result = run_setup_check(home=home, config_path=home / "config.toml")

    assert result["schema_version"] == "1.0"
    if initially_exists:
        assert list(home.iterdir()) == []
    else:
        assert not home.exists()
    initialized = initialize_starter(home)
    assert initialized["ok"] is True
    assert (home / "config.toml").is_file()


def test_sensitive_values_and_child_output_never_enter_result_or_streams(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    hosts = tmp_path / "local-path-secret-canary-known_hosts"
    hosts.write_text("secret-host.example.test ssh-ed25519 known-host-key-secret-canary\n", encoding="utf-8")
    identity = tmp_path / "local-path-secret-canary-id_ed25519"
    identity.write_text("private-key-body-secret-canary", encoding="utf-8")
    _write_compute_config(
        home,
        {
            "profile-secret-canary": _profile(
                hosts,
                host="secret-host.example.test",
                identity_file=identity,
            )
            | {"user": "secret_user_canary"}
        },
    )

    def fake_run(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=0,
            stdout=b"child-output-secret-canary",
            stderr=b"known-host-key-secret-canary",
        )

    monkeypatch.setattr("dft_workbench.setup_admin.subprocess.run", fake_run)
    result = run_setup_check(home=home, component="compute")
    serialized = json.dumps(result)
    streams = capsys.readouterr()

    for canary in {
        "secret-host.example.test",
        "secret_user_canary",
        "local-path-secret-canary",
        "private-key-body-secret-canary",
        "child-output-secret-canary",
        "known-host-key-secret-canary",
        "profile-secret-canary",
    }:
        assert canary not in serialized
        assert canary not in streams.out
        assert canary not in streams.err


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX venv bin/python is commonly a symlink leaf.")
def test_posix_configure_sumo_accepts_symlink_leaf_and_rejects_linked_parent(tmp_path: Path) -> None:
    real_target = tmp_path / "real_python"
    real_target.write_text("#!/bin/sh\n", encoding="utf-8")
    real_target.chmod(0o755)

    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    leaf_link = venv_bin / "python"
    os.symlink(real_target, leaf_link)

    resolved, status = setup_admin._valid_interpreter(str(leaf_link))
    assert status == "ok"
    assert resolved == venv_bin.resolve() / "python"

    home = tmp_path / "home"
    configure_sumo_backend(python_executable=leaf_link, home=home, runner=lambda _cfg: True)
    saved = Config.load(home=home)
    assert saved.plugin_options("sumo")["python_executable"] == str(venv_bin.resolve() / "python")

    linked_parent_root = tmp_path / "real_bin"
    linked_parent_root.mkdir()
    real_in_dir = linked_parent_root / "python"
    real_in_dir.write_text("#!/bin/sh\n", encoding="utf-8")
    real_in_dir.chmod(0o755)
    linked_bin = tmp_path / "linked_bin"
    os.symlink(linked_parent_root, linked_bin)
    resolved_bad, bad_status = setup_admin._valid_interpreter(str(linked_bin / "python"))
    assert resolved_bad is None
    assert bad_status == "linked"
