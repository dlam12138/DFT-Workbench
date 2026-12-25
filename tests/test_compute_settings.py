"""Exercise editor persistence and the native form without a real SSH site."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dft_workbench.compute_admin import config as compute_config
from dft_workbench.compute_admin import service as compute_service
from dft_workbench.compute_admin.config import (
    ComputeConfig,
    ComputeProfile,
    load_compute_config,
    load_compute_config_snapshot,
    save_compute_config,
)
from dft_workbench.compute_admin.service import ComputeService
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.interfaces import cli


def _profile_values(home: Path) -> dict[str, str]:
    return {
        "host": "cluster.example.test",
        "user": "researcher",
        "known_hosts": str(home / "known_hosts"),
        "remote_run_root": "/scratch/researcher/jobs",
        "partition": "compute",
        "vasp_executable": "/opt/vasp/bin/vasp_std",
    }


def test_save_preserves_existing_profiles_and_rejects_stale_edits(tmp_path: Path) -> None:
    home = tmp_path / "home"
    first = ComputeProfile.model_validate({**_profile_values(home), "max_mpi_ranks": 144, "account": "project"})
    config = ComputeConfig(profiles={"first": first})
    initial = save_compute_config(home, config, expected_revision=None)
    opened = load_compute_config_snapshot(home)
    assert initial == opened
    second = ComputeProfile.model_validate({**_profile_values(home), "port": 2222, "input_sets": {"static": "/inputs"}})
    changed = ComputeConfig(profiles={**opened.config.profiles, "second": second})
    updated = save_compute_config(home, changed, expected_revision=opened.revision)
    assert load_compute_config(home).profiles == {"first": first, "second": second}
    assert updated.revision != opened.revision
    with pytest.raises(WorkbenchError) as exc:
        save_compute_config(home, config, expected_revision=opened.revision)
    assert exc.value.code == ErrorCode.OUTPUT_EXISTS
    assert load_compute_config_snapshot(home) == updated


def test_competing_first_saves_publish_one_configuration(tmp_path: Path) -> None:
    config = ComputeConfig(profiles={"site": ComputeProfile.model_validate(_profile_values(tmp_path))})

    def save() -> ErrorCode | None:
        try:
            save_compute_config(tmp_path, config, expected_revision=None)
        except WorkbenchError as exc:
            return exc.code
        return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(save) for _ in range(2)]
    results = [future.result() for future in futures]
    assert results.count(None) == 1
    assert next(result for result in results if result is not None) in {
        ErrorCode.OUTPUT_EXISTS,
        ErrorCode.CONFIG_WRITE_FAILED,
    }
    assert load_compute_config(tmp_path) == config


def test_failed_publish_keeps_previous_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = ComputeProfile.model_validate(_profile_values(tmp_path))
    initial = save_compute_config(tmp_path, ComputeConfig(profiles={"site": profile}), expected_revision=None)

    def fail_replace(_source: Path, _destination: Path) -> None:
        raise OSError("replace interrupted")

    monkeypatch.setattr(compute_config.os, "replace", fail_replace)
    with pytest.raises(WorkbenchError) as exc:
        save_compute_config(tmp_path, ComputeConfig(), expected_revision=initial.revision)
    assert exc.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert load_compute_config_snapshot(tmp_path) == initial
    assert list(tmp_path.glob(".compute-*.tmp")) == []


@pytest.mark.parametrize("input_id", [None, "static"])
def test_check_rejects_changed_config_before_creating_an_adapter(tmp_path: Path, input_id: str | None) -> None:
    values = {**_profile_values(tmp_path), "input_sets": {"static": "/inputs"}}
    config = ComputeConfig(profiles={"site": ComputeProfile.model_validate(values)})
    snapshot = save_compute_config(tmp_path, config, expected_revision=None)
    path = tmp_path / "compute.toml"
    path.write_bytes(path.read_bytes() + b"\n# changed outside the editor\n")

    def unexpected_adapter(_profile: ComputeProfile):
        pytest.fail("Stale editor must not start an SSH adapter")

    service = ComputeService(
        Config.load(home=tmp_path, config_path=tmp_path / "config.toml"),
        adapter_factory=unexpected_adapter,
    )
    with pytest.raises(WorkbenchError) as exc:
        service.check("site", input_id, expected_revision=snapshot.revision)
    assert exc.value.code == ErrorCode.OUTPUT_EXISTS


@pytest.fixture(scope="module")
def tk_root():
    # Reinitializing Tcl/Tk between cases can fail on Windows even with a desktop.
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk could not initialize in this environment.")
    try:
        root.withdraw()
        yield root
    finally:
        root.destroy()


@pytest.mark.parametrize(
    ("input_ids", "selected", "expected_input"),
    [((), None, None), (("static",), None, "static"), (("static", "relax"), "relax", "relax")],
)
def test_native_form_creates_edits_and_checks_a_saved_station(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tk_root,
    input_ids: tuple[str, ...],
    selected: str | None,
    expected_input: str | None,
) -> None:
    from tkinter import Toplevel

    from dft_workbench.interfaces import compute_settings

    # Keep widgets, bindings and the saved profile private to each case.
    root = Toplevel(tk_root)
    try:
        root.withdraw()
        app = compute_settings._ComputeSettings(root, Config.load(home=tmp_path, config_path=tmp_path / "config.toml"))
        path = tmp_path / "compute.toml"
        assert not path.exists()
        app.save_button.invoke()
        assert "别名" in app.status.cget("text")
        assert not path.exists()

        for key, value in {**_profile_values(tmp_path), "profile_id": "site"}.items():
            app.variables[key].set(value)
        known_hosts = tmp_path / "known_hosts"
        known_hosts.touch()
        monkeypatch.setattr(compute_settings.filedialog, "askopenfilename", lambda **_: str(known_hosts))
        app._browse("known_hosts")
        inputs = {name: f"/inputs/{name}" for name in input_ids}
        for name, path_value in inputs.items():
            app.inputs.insert("", "end", iid=name, values=(name, path_value))
        app.save_button.invoke()
        assert app.profile_id == "site"
        assert load_compute_config(tmp_path).profiles["site"].input_sets == inputs

        app.variables["port"].set("2222")
        app.check_button.invoke()
        assert "请先保存" in app.status.cget("text")
        app.save_button.invoke()
        assert load_compute_config(tmp_path).profiles["site"].port == 2222
        app._reload()
        assert app.variables["port"].get() == "2222"

        calls = []
        reports = []

        def adapter_factory(profile: ComputeProfile):
            assert profile.port == 2222

            def check(input_dir: str | None, executable: str, partition: str) -> dict[str, str]:
                calls.append((input_dir, executable, partition))
                return {"queue_query": "ok", "accounting_query": "failed"}

            return SimpleNamespace(check=check)

        monkeypatch.setattr(compute_service, "default_adapter_factory", adapter_factory)
        monkeypatch.setattr(compute_settings.messagebox, "showwarning", lambda _title, text, **_: reports.append(text))
        if selected is not None:
            app.inputs.selection_set(selected)
        app.check_button.invoke()
        scope = expected_input or "仅站点"
        assert scope in app.status.cget("text")
        deadline = monotonic() + 5
        while app.poll_id is not None and monotonic() < deadline:
            root.update()
            sleep(0.01)
        assert app.poll_id is None
        assert calls == [(inputs.get(expected_input) if expected_input else None, "/opt/vasp/bin/vasp_std", "compute")]
        (report,) = reports
        assert f"site / {scope} · 1/2 项通过" in report and "未通过" in report
        assert not (tmp_path / "compute_jobs").exists()
    finally:
        root.destroy()


def test_unmodified_save_detects_external_edit_without_overwriting(tmp_path: Path) -> None:
    pytest.importorskip("tkinter")
    from dft_workbench.interfaces import compute_settings

    home = tmp_path / "home"
    profile = ComputeProfile.model_validate(_profile_values(home))
    opened = save_compute_config(home, ComputeConfig(profiles={"site": profile}), expected_revision=None)

    app = object.__new__(compute_settings._ComputeSettings)
    app.config = Config.load(home=home, config_path=home / "config.toml")
    app.snapshot = opened
    app.profile_id = None
    values: dict[str, str] = {}
    app.variables = {}
    for name in ("profile_id", *ComputeProfile.model_fields):
        variable = Mock()
        variable.get.side_effect = lambda name=name: values.get(name, "")
        variable.set.side_effect = lambda value, name=name: values.__setitem__(name, value)
        app.variables[name] = variable
    app.entries = {name: (Mock(), None, name) for name in app.variables}
    app.inputs = Mock()
    app.inputs.get_children.return_value = ()
    app.profile_picker = Mock()
    app.status = Mock()
    app._show_profile("site")
    assert app.variables["port"].get() == "22"

    # Another window changes the same site while this form stays untouched.
    changed = ComputeProfile.model_validate({**_profile_values(home), "port": 2222})
    save_compute_config(home, ComputeConfig(profiles={"site": changed}), expected_revision=opened.revision)
    path = home / "compute.toml"
    external = path.read_bytes()

    app._save()
    status = app.status.configure.call_args.kwargs
    assert "重新载入" in status["text"]
    assert "已保存" not in status["text"]
    assert status["foreground"] == compute_settings._ERROR
    assert path.read_bytes() == external
    assert load_compute_config(home).profiles["site"].port == 2222

    app._reload()
    assert app.variables["port"].get() == "2222"
    assert app._draft() == app.original

    # An unmodified save against the current revision still writes nothing.
    path.write_bytes(path.read_bytes() + b"\n# keep this comment\n")
    app._reload()
    unchanged = path.read_bytes()
    app._save()
    assert path.read_bytes() == unchanged
    app.status.configure.assert_called_with(text="当前站点的修改已保存。", foreground=compute_settings._MUTED)

    path.write_text("not = [valid\n", encoding="utf-8")
    app._save()
    status = app.status.configure.call_args.kwargs
    assert "无法读取" in status["text"]
    assert "已保存" not in status["text"]


def test_cli_settings_uses_selected_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("tkinter")
    from dft_workbench.interfaces import compute_settings

    opened = []
    monkeypatch.setattr(compute_settings, "open_compute_settings", lambda config: opened.append(config.home))
    assert cli.main(["--home", str(tmp_path), "--config", str(tmp_path / "config.toml"), "compute", "settings"]) == 0
    assert opened == [tmp_path]


@pytest.mark.parametrize("stack_value,expected_stack", [("102400", 102400), ("unlimited", "unlimited")])
def test_native_form_saves_and_reloads_runtime_adaptation(
    tmp_path: Path,
    tk_root,
    stack_value: str,
    expected_stack: int | str,
) -> None:
    from tkinter import Toplevel

    from dft_workbench.interfaces import compute_settings

    root = Toplevel(tk_root)
    try:
        root.withdraw()
        app = compute_settings._ComputeSettings(root, Config.load(home=tmp_path, config_path=tmp_path / "config.toml"))
        for key, value in {**_profile_values(tmp_path), "profile_id": "site"}.items():
            app.variables[key].set(value)
        app.variables["mpi_launcher"].set("mpirun")
        app.variables["env_setup_script"].set("/opt/intel/oneapi/setvars.sh")
        app.variables["stack_limit"].set(stack_value)
        app.variables["accounting_mode"].set("scontrol_marker")
        app.save_button.invoke()
        saved = load_compute_config(tmp_path).profiles["site"]
        assert saved.mpi_launcher == "mpirun"
        assert saved.env_setup_script == "/opt/intel/oneapi/setvars.sh"
        assert saved.stack_limit == expected_stack
        assert saved.accounting_mode == "scontrol_marker"

        app._reload()
        assert app.variables["mpi_launcher"].get() == "mpirun"
        assert app.variables["env_setup_script"].get() == "/opt/intel/oneapi/setvars.sh"
        assert app.variables["stack_limit"].get() == stack_value
        assert app.variables["accounting_mode"].get() == "scontrol_marker"

        # Invalid stack_limit and env_setup_script report field errors without overwriting saved config.
        app.variables["stack_limit"].set("bad")
        app.save_button.invoke()
        assert "unlimited" in app.status.cget("text")
        assert load_compute_config(tmp_path).profiles["site"].stack_limit == expected_stack

        app.variables["stack_limit"].set(stack_value)
        app.variables["env_setup_script"].set("relative/setvars.sh")
        app.save_button.invoke()
        assert "绝对路径" in app.status.cget("text")
        assert load_compute_config(tmp_path).profiles["site"].env_setup_script == "/opt/intel/oneapi/setvars.sh"

        # Reverting dropdowns back to defaults persists cleanly.
        app.variables["env_setup_script"].set("")
        app.variables["stack_limit"].set("")
        app.variables["mpi_launcher"].set("srun")
        app.variables["accounting_mode"].set("sacct")
        app.save_button.invoke()
        reverted = load_compute_config(tmp_path).profiles["site"]
        assert reverted.mpi_launcher == "srun"
        assert reverted.env_setup_script is None
        assert reverted.stack_limit is None
        assert reverted.accounting_mode == "sacct"
    finally:
        root.destroy()
