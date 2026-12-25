"""Offline tests for trusted compute CLI parsing and entry points."""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import tomli_w
from compute_jobs_fixtures import (
    RUN_ID,
    FakeAdapter,
    TtyStdin,
    _approve,
    _block_remote_network,
    _complete_files,
    _make_environment,
    _prepare,
    _service,
    _terminal_run,
    _write_workbench_config,
)

from dft_workbench.compute_admin import paths as paths_module
from dft_workbench.compute_admin import scan_report as scan_report_module
from dft_workbench.compute_admin import service as service_module
from dft_workbench.compute_admin.ledger import LEDGER_FILENAME
from dft_workbench.compute_admin.paths import (
    COMPUTE_DIR,
    PLANS_DIR,
    RESULTS_DIR,
    SCAN_REPORTS_DIR,
    STAGING_DIR,
)
from dft_workbench.compute_admin.plans import RESULT_FILES, sha256_bytes
from dft_workbench.compute_admin.service import ComputeService
from dft_workbench.compute_admin.slurm import QueueObservation
from dft_workbench.core.config import Config
from dft_workbench.core.errors import INVALID_ERROR_CODES, ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.interfaces import cli

__all__ = ["_block_remote_network"]

# ---------------------------------------------------------------------------
# CLI parsing and trusted entry points
# ---------------------------------------------------------------------------


def test_cli_parses_every_compute_verb() -> None:
    parser = cli._build_parser()
    cases = {
        "init": cli._cmd_compute_init,
        "settings": cli._cmd_compute_settings,
        "reassign": cli._cmd_compute_reassign,
        "approve": cli._cmd_compute_approve,
        "submit": cli._cmd_compute_submit,
        "sync": cli._cmd_compute_sync,
        "watch": cli._cmd_compute_watch,
        "fetch": cli._cmd_compute_fetch,
    }
    for verb, handler in cases.items():
        if verb in {"init", "settings"}:
            argv = ["compute", verb]
        elif verb == "reassign":
            argv = ["compute", verb, RUN_ID, "--to-profile", "site_b"]
        else:
            argv = ["compute", verb, RUN_ID]
        args = parser.parse_args(argv)
        assert args.func is handler
        if verb == "watch":
            assert args.run_ids == [RUN_ID]
        elif verb == "reassign":
            assert args.source_run_id == RUN_ID
            assert args.target_profile_id == "site_b"
        elif verb not in {"init", "settings"}:
            assert args.run_id == RUN_ID


def _scan_cli(home: Path, *run_ids: str, scan_type: str = "encut", tolerance: str = "1") -> list[str]:
    return [
        "--home", str(home), "--config", str(home / "config.toml"), "--json",
        "compute", "analyze-scan", *run_ids,
        "--scan-type", scan_type, "--energy-tolerance-mev-per-atom", tolerance,
        "--energy-quantity", "energy_sigma_to_zero_eV",
    ]


@pytest.fixture
def published_scan(tmp_path: Path) -> tuple[Config, Path, Path, str]:
    config, home, output = _make_environment(tmp_path, enabled=("vasp", "convergence"))
    second_id = "1" * 32
    for run_id in (RUN_ID, second_id):
        fake = FakeAdapter(files={"OUTCAR": b" vasp.6.5.0\n ENCUT = 400 eV\n NIONS = 2\n"})
        _, service = _terminal_run(config, fake, run_id=run_id)
        assert service.fetch(run_id)["status"] == "partial"
    return config, home, output, second_id


def _reject_scan_ssh(_profile: Any) -> FakeAdapter:
    raise AssertionError("archive scan must not construct an SSH adapter")


def test_cli_analyze_scan_reads_only_published_files_in_request_order(
    published_scan: tuple[Config, Path, Path, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, home, output, second_id = published_scan
    other_workspace = tmp_path / "other-workspace"
    other_workspace.mkdir()
    WorkspaceRegistry(config).add(name="Existing workspace", path=other_workspace, workspace_id="compute-results")
    archive = output / COMPUTE_DIR / RESULTS_DIR
    extra = archive / RUN_ID / "INCAR"
    extra.write_text("ENCUT = 999\n", encoding="utf-8")
    original_files = [home / name for name in ("config.toml", "compute.toml", "workspaces.toml", LEDGER_FILENAME)]
    original_files.extend(path for path in archive.glob("*/*") if path.is_file())
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in original_files}
    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)

    assert cli.main(_scan_cli(home, second_id, RUN_ID)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "convergence.analyze"
    assert payload["status"] == "unknown"
    assert payload["data"]["energy_quantity"] == "energy_sigma_to_zero_eV"
    assert [point["calculation_path"] for point in payload["data"]["scan_points"]] == [second_id, RUN_ID]
    assert payload["data"]["assessment"]["outcome"] == "not_assessed"
    assert all(point["scan_value"] != 999 for point in payload["data"]["scan_points"])
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in original_files} == before
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())
    assert not (output / COMPUTE_DIR / SCAN_REPORTS_DIR).exists()


def test_cli_analyze_scan_report_binds_staged_files_and_keeps_unknown_points(
    published_scan: tuple[Config, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, home, output, second_id = published_scan
    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)
    argv = _scan_cli(home, second_id, RUN_ID)
    assert cli.main(argv) == 0
    baseline = json.loads(capsys.readouterr().out)
    assert cli.main([*argv, "--report", "scan-a"]) == 0
    assert json.loads(capsys.readouterr().out) == baseline

    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan-a"
    assert {path.name for path in directory.iterdir()} == {"points.csv", "analysis.json", "manifest.json"}
    assert json.loads((directory / "analysis.json").read_bytes()) == baseline
    manifest = json.loads((directory / "manifest.json").read_bytes())
    assert manifest["schema_version"] == "1.0"
    assert manifest["analysis_status"] == baseline["status"] == "unknown"
    assert manifest["request"] == {
        "scan_type": "encut", "energy_quantity": "energy_sigma_to_zero_eV",
        "energy_tolerance_mev_per_atom": 1, "fit_lattice": False,
    }
    assert [run["run_id"] for run in manifest["runs"]] == [second_id, RUN_ID]
    for run in manifest["runs"]:
        archive = json.loads((output / run["manifest_relative_path"]).read_bytes())
        assert run["files"] == archive["files"]
        for key in ("job_id", "cluster", "profile_id", "plan_sha256", "config_digest", "slurm_state", "exit_code"):
            assert run[key] == archive[key]
    assert {item["name"] for item in manifest["files"]} == {"points.csv", "analysis.json"}
    for item in manifest["files"]:
        content = (directory / item["name"]).read_bytes()
        assert (item["size_bytes"], item["sha256"]) == (len(content), sha256_bytes(content))
    with (directory / "points.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["run_id"] for row in rows] == [second_id, RUN_ID]
    for index, (row, run) in enumerate(zip(rows, manifest["runs"], strict=True), start=1):
        assert row["job_id"] == run["job_id"]
        assert row["requested_index"] == str(index)
        assert row["energy_quantity"] == "energy_sigma_to_zero_eV"
        assert row["energy_eV"] == row["delta_meV_per_atom"] == row["kmesh_x"] == ""
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())

    text_argv = [arg for arg in argv if arg != "--json"]
    assert cli.main([*text_argv, "--report", "scan-b"]) == 0
    assert "Scan report: compute_jobs/scan_reports/scan-b" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "existing", "error"),
    [
        ("../outside", None, ErrorCode.PATH_INVALID),
        ("con", None, ErrorCode.PATH_INVALID),
        ("scan", "file", ErrorCode.OUTPUT_EXISTS),
        ("scan", "directory", ErrorCode.OUTPUT_EXISTS),
        ("scan", "invalid_parent", ErrorCode.PATH_INVALID),
        ("scan", "linked_parent", ErrorCode.PATH_SYMLINK_DENIED),
        ("scan", "linked_destination", ErrorCode.PATH_SYMLINK_DENIED),
    ],
)
def test_cli_report_destination_is_checked_before_watch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    existing: str | None,
    error: ErrorCode,
) -> None:
    _, home, output = _make_environment(tmp_path, enabled=("vasp", "convergence"))
    reports = output / COMPUTE_DIR / SCAN_REPORTS_DIR
    destination = reports / "scan"
    if existing == "file":
        reports.mkdir(parents=True)
        destination.write_text("keep", encoding="utf-8")
    elif existing == "directory":
        destination.mkdir(parents=True)
    elif existing == "invalid_parent":
        reports.parent.mkdir(parents=True)
        reports.write_text("keep", encoding="utf-8")
    elif existing in {"linked_parent", "linked_destination"}:
        linked = reports if existing == "linked_parent" else destination
        monkeypatch.setattr(paths_module, "is_link_like", lambda path: path == linked)
    monkeypatch.setattr(ComputeService, "watch_many", lambda *_args, **_kwargs: pytest.fail("Invalid report was watched."))
    assert cli.main([*_scan_cli(home, RUN_ID, "1" * 32), "--watch", "--report", name]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == error
    assert not (output / COMPUTE_DIR / STAGING_DIR).exists()


@pytest.mark.parametrize("collision", [False, True])
def test_cli_report_publish_failure_preserves_archives_and_cleans_staging(
    published_scan: tuple[Config, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    collision: bool,
) -> None:
    _, home, output, second_id = published_scan
    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)
    rename = scan_report_module.rename_directory_no_replace
    destination = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"

    def fail_publish(source: Path, target: Path) -> None:
        assert target == destination
        assert {path.name for path in source.iterdir()} == {"points.csv", "analysis.json", "manifest.json"}
        if collision:
            target.mkdir()
            (target / "winner.txt").write_text("keep", encoding="utf-8")
            rename(source, target)
            return
        raise OSError("simulated report publication failure")

    monkeypatch.setattr(scan_report_module, "rename_directory_no_replace", fail_publish)
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--watch", "--report", "scan"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["analysis"] is None
    assert payload["watch"]["outcome"] == "terminal"
    assert all(run["result"]["status"] == "partial" for run in payload["watch"]["runs"])
    assert payload["error"]["code"] == (ErrorCode.OUTPUT_EXISTS if collision else ErrorCode.CONFIG_WRITE_FAILED)
    if collision:
        assert [path.name for path in destination.iterdir()] == ["winner.txt"]
        assert (destination / "winner.txt").read_text(encoding="utf-8") == "keep"
    else:
        assert not destination.exists()
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())


@pytest.mark.parametrize(
    ("run_ids", "scan_type", "tolerance"),
    [
        ([RUN_ID], "encut", "1"),
        ([f"{index:032x}" for index in range(21)], "encut", "1"),
        ([RUN_ID, RUN_ID], "encut", "1"),
        ([RUN_ID, "../invalid"], "encut", "1"),
        ([RUN_ID, "1" * 32], "unknown", "1"),
        ([RUN_ID, "1" * 32], "encut", "nan"),
    ],
)
@pytest.mark.parametrize("watch", [False, True])
def test_cli_analyze_scan_validates_request_before_reading_archives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    run_ids: list[str],
    scan_type: str,
    tolerance: str,
    watch: bool,
) -> None:
    _, home, _ = _make_environment(tmp_path, enabled=("vasp", "convergence"))
    monkeypatch.setattr(ComputeService, "watch_many", lambda *_args, **_kwargs: pytest.fail("Invalid scan was watched."))
    argv = _scan_cli(home, *run_ids, scan_type=scan_type, tolerance=tolerance)
    if watch:
        argv.append("--watch")
    assert cli.main(argv) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == ErrorCode.ARGUMENT_INVALID


@pytest.mark.parametrize(
    ("enabled", "options", "error_code"),
    [
        (("vasp",), ["--watch"], ErrorCode.PLUGIN_DISABLED),
        (("vasp", "convergence"), ["--watch", "--fit-lattice"], ErrorCode.ARGUMENT_INVALID),
        (("vasp", "convergence"), ["--watch", "--interval-seconds", "59"], ErrorCode.ARGUMENT_INVALID),
        (("vasp", "convergence"), ["--timeout-minutes", "1"], ErrorCode.ARGUMENT_INVALID),
    ],
)
def test_cli_analyze_scan_rejects_invalid_watch_options_before_ssh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    enabled: tuple[str, ...],
    options: list[str],
    error_code: ErrorCode,
) -> None:
    config, home, _ = _make_environment(tmp_path, enabled=enabled)
    second_id = "1" * 32
    fake = FakeAdapter()
    service = _service(config, fake)
    for run_id in (RUN_ID, second_id):
        _prepare(config, run_id=run_id)
        _approve(service, run_id)
        service.submit(run_id)
    monkeypatch.setattr(ComputeService, "sync", lambda *_args: pytest.fail("Invalid scan was queried."))
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), *options]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == error_code


def test_cli_analyze_scan_watch_analyzes_verified_results_in_request_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, home, output = _make_environment(tmp_path, enabled=("vasp", "convergence"))
    second_id = "1" * 32
    fake = FakeAdapter(files={"OUTCAR": b" vasp.6.5.0\n ENCUT = 400 eV\n NIONS = 2\n"})
    service = _service(config, fake)
    for job_id, run_id in enumerate((RUN_ID, second_id), start=1):
        fake.submit_receipt = {"job_id": str(job_id), "cluster": None}
        _prepare(config, run_id=run_id)
        _approve(service, run_id)
        service.submit(run_id)
    eligible = datetime(2026, 12, 1, tzinfo=UTC)
    sleeps: list[float] = []

    def status(run_id: str, _receipt: dict[str, Any]) -> dict[str, Any]:
        if run_id == second_id and not sleeps:
            return {
                "state": "queued", "slurm_state": "PENDING", "exit_code": None,
                "queue": QueueObservation("Priority", eligible, eligible, None),
            }
        return {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}

    monkeypatch.setattr(fake, "status", status)
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    monkeypatch.setattr(service_module, "utc_now", lambda: (eligible + timedelta(hours=2)).isoformat())
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)

    argv = _scan_cli(home, second_id, RUN_ID)
    assert cli.main([*argv, "--watch", "--interval-seconds", "60", "--timeout-minutes", "5", "--report", "live"]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["error"] is None
    assert result["watch"]["outcome"] == "terminal"
    second, first = result["watch"]["runs"]
    assert [second["run_id"], first["run_id"]] == [second_id, RUN_ID]
    assert second["reminders"][0]["action"] == "check_queue"
    assert first["reminders"] == []
    assert f"{second_id}: Queue reminder:" in captured.err
    assert sleeps == [60]
    assert len(fake.submit_calls) == 2
    for run in (second, first):
        assert run["error"] is None
        assert run["result"]["files"] == service.verify_published_result(run["run_id"])["files"]
    assert [point["calculation_path"] for point in result["analysis"]["data"]["scan_points"]] == [second_id, RUN_ID]
    report = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "live"
    assert json.loads((report / "analysis.json").read_bytes()) == result["analysis"]
    assert not (home / "workspaces.toml").exists()
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())

    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)
    assert cli.main(argv) == 0
    assert result["analysis"] == json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("blocked_by", "batch_outcome"),
    [("watch_window", "timeout"), ("job_failed", "terminal"), ("fetch_failed", "error"), ("archive_changed", "terminal")],
)
def test_cli_analyze_scan_watch_preserves_run_summaries_without_partial_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    blocked_by: str, batch_outcome: str,
) -> None:
    config, home, output = _make_environment(tmp_path, enabled=("vasp", "convergence"))
    second_id = "1" * 32
    fake = FakeAdapter(files=_complete_files())
    service = _service(config, fake)
    for job_id, run_id in enumerate((RUN_ID, second_id), start=1):
        fake.submit_receipt = {"job_id": str(job_id), "cluster": None}
        _prepare(config, run_id=run_id)
        _approve(service, run_id)
        service.submit(run_id)

    def status(run_id: str, _receipt: dict[str, Any]) -> dict[str, Any]:
        if run_id == second_id and blocked_by == "watch_window":
            return {"state": "running", "slurm_state": "RUNNING", "exit_code": None}
        if run_id == second_id and blocked_by == "job_failed":
            return {"state": "failed", "slurm_state": "TIMEOUT", "exit_code": "0:0"}
        return {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}

    fetch = fake.fetch

    def transfer(run_id: str, name: str, limit: int) -> bytes | None:
        if run_id == second_id and blocked_by == "fetch_failed":
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Test result transfer failure.")
        return fetch(run_id, name, limit)

    if blocked_by == "archive_changed":
        watch_many = ComputeService.watch_many

        def watch_then_change(service: ComputeService, *args: Any, **kwargs: Any) -> dict[str, Any]:
            result = watch_many(service, *args, **kwargs)
            (output / COMPUTE_DIR / RESULTS_DIR / second_id / "OUTCAR").write_bytes(b"changed\n")
            return result

        monkeypatch.setattr(ComputeService, "watch_many", watch_then_change)

    sleeps: list[float] = []
    monkeypatch.setattr(fake, "status", status)
    monkeypatch.setattr(fake, "fetch", transfer)
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)
    monkeypatch.setattr(Runtime, "call", lambda *_args: pytest.fail("Incomplete scan was analyzed."))

    argv = _scan_cli(home, RUN_ID, second_id)
    assert cli.main([*argv, "--watch", "--interval-seconds", "60", "--timeout-minutes", "1", "--report", "scan"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["analysis"] is None
    assert payload["watch"]["outcome"] == batch_outcome
    first, second = payload["watch"]["runs"]
    assert [first["run_id"], second["run_id"]] == [RUN_ID, second_id]
    assert first["result"]["status"] == "complete"
    assert second["outcome"] == batch_outcome
    if blocked_by == "watch_window":
        assert second["observation"]["state"] == "running"
        assert second["result"] is None and payload["error"] is None
    elif blocked_by == "fetch_failed":
        assert second["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID
        assert second["result"] is None and payload["error"] is None
    else:
        assert second["result"]["slurm_state"] == ("TIMEOUT" if blocked_by == "job_failed" else "COMPLETED")
        assert payload["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID
        assert payload["error"]["details"]["run_id"] == second_id
    assert len(fake.submit_calls) == 2
    assert not (output / COMPUTE_DIR / SCAN_REPORTS_DIR).exists()
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())


@pytest.mark.parametrize("failure", ["missing", "tampered_file", "mismatched_exit", "changed_during_staging", "failed_job"])
def test_cli_analyze_scan_rejects_unverified_run_without_analyzing_a_subset(
    published_scan: tuple[Config, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    config, home, output, second_id = published_scan
    result_dir = output / COMPUTE_DIR / RESULTS_DIR / second_id
    outcar = result_dir / "OUTCAR"
    manifest_path = result_dir / "manifest.json"
    if failure == "missing":
        manifest_path.unlink()
    elif failure == "tampered_file":
        outcar.write_bytes(b"changed\n")
    elif failure == "mismatched_exit":
        manifest = json.loads(manifest_path.read_bytes())
        manifest["exit_code"] = "1:0"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif failure == "changed_during_staging":
        original_verifier = ComputeService.verify_published_result

        def verify_then_change(service: ComputeService, run_id: str) -> dict[str, Any]:
            summary = original_verifier(service, run_id)
            if run_id == second_id:
                outcar.write_bytes(b"X" * outcar.stat().st_size)
            return summary

        monkeypatch.setattr(ComputeService, "verify_published_result", verify_then_change)
    else:
        second_id = "2" * 32
        _prepare(config, run_id=second_id)
        fake = FakeAdapter(
            files={"OUTCAR": b" vasp.6.5.0\n"},
            status_value={"state": "failed", "slurm_state": "TIMEOUT", "exit_code": "0:0"},
        )
        service = _service(config, fake)
        _approve(service, second_id)
        service.submit(second_id)
        service.sync(second_id)
        service.fetch(second_id)

    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)
    assert cli.main(_scan_cli(home, RUN_ID, second_id)) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert payload["error"]["details"]["run_id"] == second_id
    assert not (home / "workspaces.toml").exists()
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())


@pytest.mark.parametrize("watch", [False, True])
def test_cli_analyze_scan_checks_allowed_roots_before_verifying_each_archive(
    published_scan: tuple[Config, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    watch: bool,
) -> None:
    _, home, output, second_id = published_scan
    allowed = output / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    (home / "config.toml").write_text(tomli_w.dumps({
        "core": {"enabled_plugins": ["vasp", "convergence"]},
        "security": {"output_root": str(output), "allowed_roots": [str(allowed)]},
    }), encoding="utf-8")
    original = ComputeService.verify_published_result

    def verify_allowed_result(service: ComputeService, run_id: str) -> dict[str, Any]:
        assert run_id == RUN_ID
        return original(service, run_id)

    monkeypatch.setattr(ComputeService, "verify_published_result", verify_allowed_result)
    monkeypatch.setattr(ComputeService, "watch_many", lambda *_args, **_kwargs: pytest.fail("Disallowed scan was watched."))
    argv = _scan_cli(home, RUN_ID, second_id)
    if watch:
        argv.append("--watch")
    assert cli.main(argv) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == ErrorCode.PATH_OUTSIDE_WORKSPACE
    assert payload["error"]["details"]["run_id"] == second_id
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())


def test_cli_analyze_scan_identifies_run_on_staging_io_failure(
    published_scan: tuple[Config, Path, Path, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dft_workbench.compute_admin import scan as scan_module

    _, home, output, second_id = published_scan
    original = scan_module._copy_verified

    def copy_until_error(source: Path, destination: Path, *, size: int, sha256: str) -> None:
        if destination.parent.name == second_id:
            raise OSError("temporary file write failed")
        original(source, destination, size=size, sha256=sha256)

    monkeypatch.setattr(scan_module, "_copy_verified", copy_until_error)
    assert cli.main(_scan_cli(home, RUN_ID, second_id)) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == ErrorCode.CONFIG_WRITE_FAILED
    assert payload["error"]["details"]["run_id"] == second_id
    assert not list((output / COMPUTE_DIR / STAGING_DIR).iterdir())


def test_cli_sync_reports_pending_queue_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    fake = FakeAdapter(status_value={
        "state": "queued",
        "slurm_state": "PENDING",
        "exit_code": None,
        "queue": QueueObservation(
            reason="Priority",
            submitted_at=datetime(2026, 11, 30, 6, tzinfo=UTC),
            eligible_at=datetime(2026, 11, 30, 7, tzinfo=UTC),
            estimated_start_at=datetime(2026, 12, 2, 8, tzinfo=UTC),
        ),
    })
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)
    monkeypatch.setattr(service_module, "utc_now", lambda: "2026-12-01T08:30:00+00:00")

    argv = ["--home", str(home), "compute", "sync", RUN_ID]
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    assert "queued (PENDING)" in captured.out
    assert "Queue reason: Priority" in captured.out
    assert "Time since submission: 1 day, 2:30:00" in captured.out
    assert "Time since eligible: 1 day, 1:30:00" in captured.out
    assert "Estimated start (Slurm): 2026-12-02T08:00:00+00:00" in captured.out
    assert captured.err == ""

    assert cli.main(["--json", *argv]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["observed_at"] == "2026-12-01T08:30:00+00:00"
    assert result["queue"] == {
        "reason": "Priority",
        "submitted_at": "2026-11-30T06:00:00+00:00",
        "eligible_at": "2026-11-30T07:00:00+00:00",
        "estimated_start_at": "2026-12-02T08:00:00+00:00",
        "wait_seconds": 95400,
        "eligible_wait_seconds": 91800,
    }
    assert captured.err == ""
    local_status = Runtime(config).call("compute_jobs.status", {"run_id": RUN_ID}).data
    assert local_status["state"] == "queued" and "queue" not in local_status
    with pytest.raises(WorkbenchError, match="confirmed terminal job state"):
        service.fetch(RUN_ID)
    assert fake.fetch_calls == []

    fake.status_value = {"state": "running", "slurm_state": "RUNNING", "exit_code": None}
    assert "queue" not in service.sync(RUN_ID)


def test_cli_watch_reminds_and_fetches_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    eligible = datetime(2026, 12, 1, tzinfo=UTC)
    fake = FakeAdapter(
        files=_complete_files(),
        status_value={
            "state": "queued",
            "slurm_state": "PENDING",
            "exit_code": None,
            "queue": QueueObservation("Priority", eligible, eligible, None),
        },
    )
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        assert fake.fetch_calls == []
        if len(sleeps) == 5:
            fake.status_value = {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}

    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleep))
    monkeypatch.setattr(
        service_module, "utc_now", lambda: (eligible + timedelta(hours=2, seconds=sum(sleeps))).isoformat()
    )
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)

    argv = ["--home", str(home), "compute", "watch", RUN_ID, "--fetch"]
    assert cli.main(["--json", *argv, "--interval-seconds", "21600", "--timeout-minutes", "2000"]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["outcome"] == "terminal"
    assert result["observation"]["state"] == "completed"
    assert [item["action"] for item in result["reminders"]] == ["check_queue", "review_queue"]
    assert [item["eligible_wait_seconds"] for item in result["reminders"]] == [7200, 93600]
    assert captured.err.count("Queue reminder:") == 2
    assert [name for name, _limit in fake.fetch_calls] == list(RESULT_FILES)
    verified = service.verify_published_result(RUN_ID)
    assert result["result"]["manifest_path"] == verified["manifest_relative_path"]
    assert result["result"]["files"] == verified["files"]
    assert len(fake.status_calls) == 6 and len(fake.submit_calls) == 1

    assert cli.main(argv) == 0
    assert "Results:" in capsys.readouterr().out
    assert len(fake.fetch_calls) == len(RESULT_FILES) and len(fake.status_calls) == 6


def test_watch_stops_at_deadline_without_fetching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, _output_root = _make_environment(tmp_path)
    fake = FakeAdapter(status_value={"state": "unknown", "slurm_state": None, "exit_code": None})
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    sleeps: list[float] = []
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    result = service.watch(RUN_ID, interval_seconds=300, timeout_minutes=1, fetch_results=True)
    assert result["outcome"] == "timeout"
    assert result["observation"]["state"] == "unknown"
    assert result["reminders"] == [] and result["result"] is None
    assert sleeps == [60]
    assert len(fake.status_calls) == 1 and fake.fetch_calls == []


def test_watch_rejects_fast_polls_and_unsubmitted_jobs(tmp_path: Path) -> None:
    config, _home, _output_root = _make_environment(tmp_path)
    fake = FakeAdapter()
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    with pytest.raises(WorkbenchError, match="at least 60 seconds"):
        service.watch(RUN_ID, interval_seconds=10, timeout_minutes=1)
    with pytest.raises(WorkbenchError, match="1 to 10080 minutes"):
        service.watch(RUN_ID, interval_seconds=60, timeout_minutes=0)
    with pytest.raises(WorkbenchError, match="has not been submitted"):
        service.watch(RUN_ID, interval_seconds=60, timeout_minutes=1, fetch_results=True)
    assert fake.status_calls == fake.recover_calls == fake.fetch_calls == fake.submit_calls == []


@pytest.mark.parametrize(
    ("error_code", "recover", "timeout_minutes", "retry_count"),
    [
        (ErrorCode.COMPUTE_SSH_FAILED, True, 5, 2),
        (ErrorCode.COMPUTE_SSH_FAILED, False, 5, 2),
        (ErrorCode.COMPUTE_SSH_FAILED, False, 1, 0),
        (ErrorCode.COMPUTE_STATUS_UNAVAILABLE, True, 5, 2),
        (ErrorCode.COMPUTE_STATUS_UNAVAILABLE, False, 5, 2),
        (ErrorCode.COMPUTE_STATUS_UNAVAILABLE, False, 1, 0),
        (ErrorCode.COMPUTE_RESULT_INVALID, False, 5, 0),
    ],
)
def test_watch_bounds_query_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_code: ErrorCode,
    recover: bool,
    timeout_minutes: int,
    retry_count: int,
) -> None:
    config, _home, _output_root = _make_environment(tmp_path)
    fake = FakeAdapter(status_error=WorkbenchError(error_code, "Test query failure."))
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    sleeps: list[float] = []
    retries: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if recover and len(sleeps) == retry_count:
            fake.status_error = None
            fake.status_value = {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}

    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleep))
    watch_options = {
        "interval_seconds": 60,
        "timeout_minutes": timeout_minutes,
        "on_retry": lambda: retries.append(sum(sleeps)),
    }
    if recover:
        result = service.watch(RUN_ID, **watch_options)
        assert result["observation"]["state"] == "completed" and result["result"] is None
    else:
        with pytest.raises(WorkbenchError) as error:
            service.watch(RUN_ID, **watch_options, fetch_results=True)
        assert error.value.code == error_code
        assert service.ledger.get_job(RUN_ID).state == "submitted"
    assert sleeps == [60] * retry_count
    assert retries == [60 * i for i in range(retry_count)]
    assert len(fake.status_calls) == retry_count + 1 and len(fake.submit_calls) == 1
    assert fake.fetch_calls == []


def test_cli_watch_retries_interrupted_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(
        files=_complete_files(),
        status_value={"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"},
    )
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    fetch = fake.fetch
    sleeps: list[float] = []

    def interrupted_fetch(run_id: str, name: str, limit: int) -> bytes | None:
        if name == RESULT_FILES[1] and not sleeps:
            fake.fetch_error = WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "Test transfer interruption.")
        return fetch(run_id, name, limit)

    def sleep(seconds: float) -> None:
        assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())
        assert not (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID).exists()
        sleeps.append(seconds)
        fake.fetch_error = None

    monkeypatch.setattr(fake, "fetch", interrupted_fetch)
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleep))
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)

    argv = [
        "--home", str(home), "--json", "compute", "watch", RUN_ID, "--fetch",
        "--interval-seconds", "60", "--timeout-minutes", "5",
    ]
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["outcome"] == "terminal" and result["observation"]["state"] == "completed"
    assert result["result"]["status"] == "complete"
    assert result["result"]["files"] == service.verify_published_result(RUN_ID)["files"]
    assert captured.err == "SSH result transfer failed. Retrying at the next scheduled interval.\n"
    assert sleeps == [60]
    assert [name for name, _limit in fake.fetch_calls] == [*RESULT_FILES[:2], *RESULT_FILES]
    assert len(fake.status_calls) == len(fake.submit_calls) == 1

    assert cli.main(argv) == 0
    repeated = capsys.readouterr()
    assert json.loads(repeated.out) == result
    assert repeated.err == ""
    assert sleeps == [60]
    assert len(fake.fetch_calls) == 2 + len(RESULT_FILES)
    assert len(fake.status_calls) == len(fake.submit_calls) == 1


@pytest.mark.parametrize(
    ("error_code", "timeout_minutes", "retry_count"),
    [
        (ErrorCode.COMPUTE_SSH_FAILED, 5, 2),
        (ErrorCode.COMPUTE_SSH_FAILED, 1, 0),
        (ErrorCode.COMPUTE_RESULT_INVALID, 5, 0),
    ],
)
def test_watch_bounds_fetch_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: ErrorCode, timeout_minutes: int, retry_count: int
) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(
        status_value={"state": "failed", "slurm_state": "TIMEOUT", "exit_code": "0:0"},
        fetch_error=WorkbenchError(error_code, "Test result transfer failure."),
    )
    service = _service(config, fake)
    _prepare(config, run_id=RUN_ID)
    _approve(service, RUN_ID)
    service.submit(RUN_ID)
    sleeps: list[float] = []
    fetch_retries: list[float] = []
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))

    with pytest.raises(WorkbenchError) as error:
        service.watch(
            RUN_ID,
            interval_seconds=60,
            timeout_minutes=timeout_minutes,
            fetch_results=True,
            on_fetch_retry=lambda: fetch_retries.append(sum(sleeps)),
        )
    assert error.value.code == error_code
    assert sleeps == [60] * retry_count
    assert fetch_retries == [60 * i for i in range(retry_count)]
    assert len(fake.fetch_calls) == retry_count + 1
    assert len(fake.status_calls) == len(fake.submit_calls) == 1
    assert service.ledger.get_job(RUN_ID).state == "failed"
    assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())
    assert not (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID).exists()


def test_cli_watch_many_retries_one_job_while_another_is_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    other = "f" * 32
    fake = FakeAdapter(
        files=_complete_files(),
        status_value={"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"},
    )
    service = _service(config, fake)
    for job_id, run_id in enumerate((RUN_ID, other), start=1):
        fake.submit_receipt = {"job_id": str(job_id), "cluster": None}
        _prepare(config, run_id=run_id)
        _approve(service, run_id)
        service.submit(run_id)

    sleeps: list[float] = []
    queries: list[tuple[str, float]] = []
    transfers: list[tuple[str, float, str]] = []
    status = fake.status
    fetch = fake.fetch

    def query(run_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        queries.append((run_id, sum(sleeps)))
        if run_id == RUN_ID and not sleeps:
            raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "Test query failure.")
        return status(run_id, receipt)

    def transfer(run_id: str, name: str, limit: int) -> bytes | None:
        transfers.append((run_id, sum(sleeps), name))
        if run_id == RUN_ID and sleeps == [60] and name == RESULT_FILES[1]:
            raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "Test transfer failure.")
        return fetch(run_id, name, limit)

    monkeypatch.setattr(fake, "status", query)
    monkeypatch.setattr(fake, "fetch", transfer)
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)

    argv = [
        "--home", str(home), "--json", "compute", "watch", RUN_ID, other,
        "--fetch", "--interval-seconds", "60", "--timeout-minutes", "5",
    ]
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    assert summary["outcome"] == "terminal"
    assert [run["run_id"] for run in summary["runs"]] == [RUN_ID, other]
    for run in summary["runs"]:
        assert run["outcome"] == "terminal" and run["error"] is None
        assert run["result"]["files"] == service.verify_published_result(run["run_id"])["files"]
    assert captured.err.splitlines() == [
        f"{RUN_ID}: Slurm status query failed. Retrying at the next scheduled interval.",
        f"{RUN_ID}: SSH result transfer failed. Retrying at the next scheduled interval.",
    ]
    assert sleeps == [60, 60]
    assert queries == [(RUN_ID, 0), (other, 0), (RUN_ID, 60)]
    assert transfers == [
        *((other, 0, name) for name in RESULT_FILES),
        *((RUN_ID, 60, name) for name in RESULT_FILES[:2]),
        *((RUN_ID, 120, name) for name in RESULT_FILES),
    ]
    assert len(fake.submit_calls) == 2

    assert cli.main(argv) == 0
    repeated = capsys.readouterr()
    assert repeated.err == ""
    assert [run["result"] for run in json.loads(repeated.out)["runs"]] == [
        run["result"] for run in summary["runs"]
    ]
    assert len(queries) == 3 and len(transfers) == 2 * len(RESULT_FILES) + 2


def test_cli_watch_many_keeps_other_results_after_an_integrity_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, home, output_root = _make_environment(tmp_path)
    other = "f" * 32
    eligible = datetime(2026, 12, 1, tzinfo=UTC)
    fake = FakeAdapter(files=_complete_files())
    service = _service(config, fake)
    for job_id, run_id in enumerate((RUN_ID, other), start=1):
        fake.submit_receipt = {"job_id": str(job_id), "cluster": None}
        _prepare(config, run_id=run_id)
        _approve(service, run_id)
        service.submit(run_id)
    sleeps: list[float] = []
    fetch = fake.fetch

    def status(_run_id: str, _receipt: dict[str, Any]) -> dict[str, Any]:
        if sleeps:
            return {"state": "completed", "slurm_state": "COMPLETED", "exit_code": "0:0"}
        return {
            "state": "queued", "slurm_state": "PENDING", "exit_code": None,
            "queue": QueueObservation("Priority", eligible, eligible, None),
        }

    def transfer(run_id: str, name: str, limit: int) -> bytes | None:
        if run_id == RUN_ID:
            raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Test result integrity failure.")
        return fetch(run_id, name, limit)

    monkeypatch.setattr(fake, "status", status)
    monkeypatch.setattr(fake, "fetch", transfer)
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: sum(sleeps), sleep=sleeps.append))
    monkeypatch.setattr(
        service_module, "utc_now", lambda: (eligible + timedelta(hours=2, seconds=sum(sleeps))).isoformat()
    )
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)

    argv = ["--home", str(home), "compute", "watch", RUN_ID, other, "--fetch", "--interval-seconds", "60"]
    assert cli.main(["--json", *argv]) == 2
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    failed, completed = summary["runs"]
    assert summary["outcome"] == failed["outcome"] == "error"
    assert failed["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert failed["observation"]["state"] == "completed" and failed["result"] is None
    assert completed["outcome"] == "terminal" and completed["result"]["status"] == "complete"
    assert [run["reminders"][0]["action"] for run in summary["runs"]] == ["check_queue", "check_queue"]
    assert [line.split(":")[0] for line in captured.err.splitlines()] == [RUN_ID, other]
    assert sleeps == [60]
    assert not (output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID).exists()
    assert not any((output_root / COMPUTE_DIR / STAGING_DIR).iterdir())

    assert cli.main(argv) == 2
    captured = capsys.readouterr()
    assert f"{RUN_ID}: COMPUTE_RESULT_INVALID:" in captured.err
    assert "Results:" in captured.out


def test_watch_many_reports_unobserved_run_after_shared_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _home, _output_root = _make_environment(tmp_path)
    other = "f" * 32
    fake = FakeAdapter()
    service = _service(config, fake)
    for run_id in (RUN_ID, other):
        _prepare(config, run_id=run_id)
        _approve(service, run_id)
        service.submit(run_id)
    elapsed = 0
    status = fake.status

    def slow_status(run_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        nonlocal elapsed
        elapsed += 60
        return status(run_id, receipt)

    sleeps: list[float] = []
    monkeypatch.setattr(fake, "status", slow_status)
    monkeypatch.setattr(service_module, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleeps.append))

    summary = service.watch_many(
        (RUN_ID, other), interval_seconds=60, timeout_minutes=1, fetch_results=True
    )
    observed, unobserved = summary["runs"]
    assert summary["outcome"] == observed["outcome"] == unobserved["outcome"] == "timeout"
    assert observed["observation"]["state"] == "running"
    assert unobserved["observation"] is None and unobserved["error"] is None
    assert [call["run_id"] for call in fake.status_calls] == [RUN_ID]
    assert not fake.fetch_calls and not sleeps


@pytest.mark.parametrize(
    ("run_ids", "message"),
    [
        ((RUN_ID, RUN_ID), "must be distinct"),
        ((RUN_ID, "../invalid"), "lowercase hexadecimal"),
        (tuple(f"{index:032x}" for index in range(21)), "Provide 2 to 20"),
    ],
)
def test_watch_many_validates_entire_group_before_any_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_ids: tuple[str, ...], message: str
) -> None:
    config, _home, _output_root = _make_environment(tmp_path)
    service = ComputeService(config)
    monkeypatch.setattr(service, "sync", lambda _: pytest.fail("Invalid batch must not be queried."))
    with pytest.raises(WorkbenchError, match=message) as error:
        service.watch_many(run_ids, interval_seconds=60, timeout_minutes=5)
    assert error.value.code == ErrorCode.ARGUMENT_INVALID


def test_cli_fetch_prints_missing_and_unfetched_separately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _config, home, _output_root = _make_environment(tmp_path)

    class StubComputeService:
        def __init__(self, _config: Config) -> None:
            pass

        def fetch(self, run_id: str) -> dict[str, Any]:
            assert run_id == RUN_ID
            return {
                "result_path": f"{COMPUTE_DIR}/{RESULTS_DIR}/{RUN_ID}",
                "status": "partial",
                "files": [{"name": "INCAR", "size_bytes": 4, "sha256": "a" * 64}],
                "missing_files": ["OUTCAR"],
                "unfetched_files": ["POSCAR", "KPOINTS"],
            }

    monkeypatch.setattr(service_module, "ComputeService", StubComputeService)

    code = cli.main(["--home", str(home), "compute", "fetch", RUN_ID])
    captured = capsys.readouterr()
    assert code == 0
    assert "INCAR" in captured.out
    assert "missing: OUTCAR" in captured.err
    assert "unfetched: POSCAR (not checked: result quota exhausted)" in captured.err
    assert "unfetched: KPOINTS (not checked: result quota exhausted)" in captured.err
    assert "missing: POSCAR" not in captured.err
    assert "missing: KPOINTS" not in captured.err
    assert "unfetched" not in captured.out

    code = cli.main(["--home", str(home), "--json", "compute", "fetch", RUN_ID])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["missing_files"] == ["OUTCAR"]
    assert payload["unfetched_files"] == ["POSCAR", "KPOINTS"]
    assert captured.err == ""


def test_cli_compute_init_creates_the_template(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    code = cli.main(["--home", str(home), "--json", "compute", "init"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert Path(payload["path"]) == home / "compute.toml"
    assert (home / "compute.toml").is_file()

    code = cli.main(["--home", str(home), "--json", "compute", "init"])
    assert code == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.OUTPUT_EXISTS


@pytest.mark.parametrize("input_set_id", [None, "static"])
@pytest.mark.parametrize(
    ("as_json", "outcome", "expected_exit"), [(True, "ok", 0), (True, "failed", 1), (False, "failed", 1)]
)
def test_cli_compute_check_uses_registered_site_without_creating_a_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
    outcome: str,
    expected_exit: int,
    input_set_id: str | None,
) -> None:
    overrides = {"input_sets": {}} if input_set_id is None else None
    _config, home, output_root = _make_environment(tmp_path, enabled=(), profile_overrides=overrides)
    fake = FakeAdapter()
    fake.check_outcomes["accounting_query"] = outcome
    monkeypatch.setattr(service_module, "default_adapter_factory", lambda profile: fake)
    argv = ["--home", str(home)]
    if as_json:
        argv.append("--json")

    inputs = [input_set_id] if input_set_id is not None else []
    assert cli.main([*argv, "compute", "check", "site", *inputs]) == expected_exit

    captured = capsys.readouterr()
    assert captured.err == ""
    if as_json:
        assert json.loads(captured.out) == {
            "ok": expected_exit == 0, "profile_id": "site", "input_set_id": input_set_id, "checks": fake.check_outcomes
        }
    else:
        scope = input_set_id or "site checks only"
        assert captured.out.splitlines() == [f"Slurm site site / {scope}", "  accounting_query: failed"]
    input_path = "/scratch/researcher/inputs/static" if input_set_id is not None else None
    assert fake.check_calls == [(input_path, "/opt/vasp/6.5/bin/vasp_std", "compute")]
    assert not (home / LEDGER_FILENAME).exists()
    assert not (output_root / COMPUTE_DIR).exists()


def test_cli_compute_check_unknown_alias_and_ssh_error_are_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _config, home, _root = _make_environment(tmp_path)
    argv = ["--home", str(home), "--json", "compute", "check"]

    def unavailable(profile: Any) -> FakeAdapter:
        raise WorkbenchError(ErrorCode.COMPUTE_SSH_FAILED, "private SSH error")

    monkeypatch.setattr(service_module, "default_adapter_factory", unavailable)
    assert cli.main([*argv, "site", "missing"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.ARGUMENT_INVALID

    assert cli.main([*argv, "site", "static"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error"] == {
        "code": ErrorCode.COMPUTE_SSH_FAILED,
        "message": "Could not check the configured Slurm site over SSH.",
    }
    assert captured.err == ""


def test_cli_approve_requires_the_typed_run_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, home, output_root = _make_environment(tmp_path)
    artifact = _prepare(config, run_id=RUN_ID)
    monkeypatch.setattr(sys, "stdin", TtyStdin(f"{RUN_ID}\n"))
    code = cli.main(["--home", str(home), "--json", "compute", "approve", RUN_ID])
    captured = capsys.readouterr()
    assert code == 0
    assert RUN_ID in captured.err
    assert artifact.script_sha256 in captured.err
    assert "result_files: " + ", ".join(RESULT_FILES) in captured.err
    payload = json.loads(captured.out)
    assert payload["run_id"] == RUN_ID
    ledger = ComputeService(config).ledger
    assert ledger.get_approval(RUN_ID) is not None

    second = _prepare(config, run_id="b" * 32)
    monkeypatch.setattr(sys, "stdin", TtyStdin("wrong\n"))
    code = cli.main(["--home", str(home), "--json", "compute", "approve", second.run_id])
    captured = capsys.readouterr()
    assert code == 2
    assert json.loads(captured.out)["error"]["code"] == ErrorCode.ARGUMENT_INVALID
    assert ComputeService(config).ledger.get_approval(second.run_id) is None
    assert (output_root / COMPUTE_DIR / PLANS_DIR / second.run_id / "run.sh").is_file()
    assert home.is_dir()


def test_cli_approve_refuses_a_piped_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config, home, _output_root = _make_environment(tmp_path)
    _prepare(config, run_id=RUN_ID)
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{RUN_ID}\n"))
    code = cli.main(["--home", str(home), "--json", "compute", "approve", RUN_ID])
    captured = capsys.readouterr()
    assert code == 2
    assert json.loads(captured.out)["error"]["code"] == ErrorCode.ARGUMENT_INVALID
    assert ComputeService(config).ledger.get_approval(RUN_ID) is None
    assert "run.sh" not in captured.err


def test_cli_compute_errors_do_not_start_a_transport(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _write_workbench_config(home, tmp_path / "output", ("compute_jobs",))
    for verb in ("submit", "sync", "fetch"):
        code = cli.main(["--home", str(home), "--json", "compute", verb, RUN_ID])
        assert code == 2
        error = json.loads(capsys.readouterr().out)["error"]
        assert error["code"] == ErrorCode.COMPUTE_JOB_NOT_FOUND


def test_new_error_codes_have_the_expected_public_shape() -> None:
    for code in (
        ErrorCode.COMPUTE_JOB_NOT_FOUND,
        ErrorCode.COMPUTE_APPROVAL_REQUIRED,
        ErrorCode.COMPUTE_PLAN_CHANGED,
        ErrorCode.COMPUTE_SSH_FAILED,
        ErrorCode.COMPUTE_RESULT_INVALID,
    ):
        assert code.value.startswith("COMPUTE_")
    for code in (
        ErrorCode.COMPUTE_JOB_NOT_FOUND,
        ErrorCode.COMPUTE_APPROVAL_REQUIRED,
        ErrorCode.COMPUTE_PLAN_CHANGED,
    ):
        assert code in INVALID_ERROR_CODES
    for code in (ErrorCode.COMPUTE_SSH_FAILED, ErrorCode.COMPUTE_RESULT_INVALID):
        assert code not in INVALID_ERROR_CODES


def test_verify_scan_report_success_and_tamper(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in directory.iterdir()}
    argv = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"ok": True, "report_path": "compute_jobs/scan_reports/scan", "schema_version": "1.0",
                      "analysis_status": "unknown", "run_count": 2, "input_archives": "not_checked"}
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in directory.iterdir()} == before
    (directory / "points.csv").write_bytes(before["points.csv"][0] + b"x")
    assert cli.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


def test_verify_scan_report_missing_home_and_invalid_name(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "missing"
    prefix = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report"]
    assert cli.main([*prefix, "con"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.PATH_INVALID
    assert cli.main([*prefix, "missing"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.FILE_UNREADABLE
    assert not home.exists()


@pytest.mark.parametrize("legacy", ["empty_points", "null_data"])
def test_verify_scan_report_legacy_unknown(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str], legacy: str,
) -> None:
    from dft_workbench.compute_admin.scan_report import _points_csv

    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "legacy"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "legacy"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    analysis = json.loads((directory / "analysis.json").read_bytes())
    if legacy == "empty_points":
        analysis["data"]["scan_points"] = []
        analysis["data"]["assessment"]["reason"] = "comparison_result_invalid"
    else:
        analysis["data"] = None
        analysis["errors"] = [{"code": "TEST", "message": "unavailable", "details": {}}]
    content = {"analysis.json": json.dumps(analysis).encode(),
               "points.csv": _points_csv(analysis, manifest["runs"], manifest["request"])}
    for record in manifest["files"]:
        data = content[record["name"]]
        (directory / record["name"]).write_bytes(data)
        record.update(size_bytes=len(data), sha256=sha256_bytes(data))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    argv = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "legacy"]
    assert cli.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["analysis_status"] == "unknown"


def test_verify_scan_report_rejects_link_and_read_budget(
    published_scan: tuple[Config, Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    argv = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    with monkeypatch.context() as patch:
        patch.setattr(paths_module, "is_link_like", lambda path: path == directory / "manifest.json")
        assert cli.main(argv) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.PATH_SYMLINK_DENIED
    (directory / "manifest.json").write_bytes(b" " * 65537)
    assert cli.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.FILE_TOO_LARGE


def test_verify_scan_report_rehashed_csv_mismatch(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    csv_path = directory / "points.csv"
    changed = csv_path.read_bytes().replace(RUN_ID.encode(), b"2" * 32)
    csv_path.write_bytes(changed)
    record = next(item for item in manifest["files"] if item["name"] == "points.csv")
    record.update(size_bytes=len(changed), sha256=sha256_bytes(changed))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    argv = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize("case", ["huge_tolerance", "bool_tolerance", "scalar_mesh", "bool_mesh", "string_mesh"])
def test_verify_scan_report_rejects_invalid_numeric_fields(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    analysis = json.loads((directory / "analysis.json").read_bytes())
    if case == "huge_tolerance":
        manifest["request"]["energy_tolerance_mev_per_atom"] = 10 ** 400
    else:
        if case == "bool_tolerance":
            analysis["data"]["assessment"]["energy_tolerance_meV_per_atom"] = True
        else:
            manifest["request"]["scan_type"] = analysis["data"]["scan_type"] = "kmesh"
            analysis["data"]["scan_points"][0]["scan_value"] = {
                "scalar_mesh": 1, "bool_mesh": [1, True, 1], "string_mesh": [1, "2", 1],
            }[case]
        content = json.dumps(analysis).encode()
        (directory / "analysis.json").write_bytes(content)
        record = next(item for item in manifest["files"] if item["name"] == "analysis.json")
        record.update(size_bytes=len(content), sha256=sha256_bytes(content))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    argv = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


def test_verify_scan_report_detects_changed_file_identity(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from dft_workbench.compute_admin import scan_report

    _, home, _, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    original = scan_report.os.fstat

    def changed_identity(fd: int) -> Any:
        value = original(fd)
        return SimpleNamespace(st_mode=value.st_mode, st_dev=value.st_dev, st_ino=value.st_ino + 1,
                               st_size=value.st_size, st_mtime_ns=value.st_mtime_ns)

    monkeypatch.setattr(scan_report.os, "fstat", changed_identity)
    argv = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize("case", [
    "candidate", "reference", "sorted", "fit_samples", "fit_minimum", "source_hash", "source_path",
    "source_shape", "missing_data", "unit", "deep", "convergence", "energy_bool",
])
def test_verify_scan_report_rehashed_semantic_errors(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    from dft_workbench.compute_admin.scan_report import _points_csv

    _, home, output, second_id = published_scan
    lattice = case.startswith("fit_")
    argv = _scan_cli(home, RUN_ID, second_id, scan_type="lattice" if lattice else "encut")
    if lattice:
        argv.append("--fit-lattice")
    assert cli.main([*argv, "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    analysis = json.loads((directory / "analysis.json").read_bytes())
    data = analysis["data"]
    if case in ("candidate", "reference"):
        data["assessment"][case + "_input_index"] = 99
    elif case == "sorted":
        data["assessment"]["sorted_input_indices"] = [1, 99]
    elif case == "fit_samples":
        data["lattice_fit"]["sample_input_indices"] = [1, 99]
    elif case == "fit_minimum":
        data["lattice_fit"]["sampled_minimum_input_index"] = 99
    elif case.startswith("source_"):
        data["scan_points"][0]["scan_source"] = {
            "source_hash": {"role": "INCAR", "path": None, "sha256": "f" * 64},
            "source_path": {"role": "INCAR", "path": "wrong/INCAR", "sha256": None},
            "source_shape": {"role": "INCAR"},
        }[case]
    elif case == "missing_data":
        del data["coverage"]
    elif case == "unit":
        data["scan_points"][0]["scan_unit"] = "wrong"
    elif case == "deep":
        value: Any = 0
        for _ in range(40):
            value = [value]
        data["scan_points"][0]["scan_unit"] = value
    elif case == "convergence":
        data["scan_points"][0]["convergence"]["electronic"] = "yes"
    else:
        data["scan_points"][0]["energy_eV"] = True
    contents = {"analysis.json": json.dumps(analysis).encode(),
                "points.csv": _points_csv(analysis, manifest["runs"], manifest["request"])}
    for record in manifest["files"]:
        content = contents[record["name"]]
        (directory / record["name"]).write_bytes(content)
        record.update(size_bytes=len(content), sha256=sha256_bytes(content))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    verify = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(verify) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


def test_verify_scan_report_partial_source_without_evidence(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    analysis = json.loads((directory / "analysis.json").read_bytes())
    analysis["data"]["scan_points"][0]["scan_source"] = {"role": "INCAR", "path": None, "sha256": None}
    content = json.dumps(analysis).encode()
    (directory / "analysis.json").write_bytes(content)
    record = next(item for item in manifest["files"] if item["name"] == "analysis.json")
    record.update(size_bytes=len(content), sha256=sha256_bytes(content))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    verify = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(verify) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_verify_scan_report_short_circuits_invalid_error_list(monkeypatch: pytest.MonkeyPatch) -> None:
    from dft_workbench.compute_admin import scan_report

    calls = []

    class ErrorValidator:
        @staticmethod
        def model_validate(value: Any) -> None:
            calls.append(value)
            raise ValueError("invalid")

    monkeypatch.setattr(scan_report, "ToolError", ErrorValidator)
    payload = {"schema_version": "1.0", "command": "convergence.analyze", "status": "unknown",
               "data": None, "warnings": [], "errors": [None] * 20000, "provenance": None}
    with pytest.raises(WorkbenchError) as error:
        scan_report._analysis(payload, {}, {}, [])
    assert error.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert len(calls) == 1


def test_verify_scan_report_json_wide_and_deep() -> None:
    from dft_workbench.compute_admin.scan_report import _parse_json

    assert len(_parse_json(b"[" + b"0," * 49999 + b"0]", "analysis.json")) == 50000
    with pytest.raises(WorkbenchError) as error:
        _parse_json(b"[" * 34 + b"0" + b"]" * 34, "analysis.json")
    assert error.value.code == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize("case", ["wrong_coverage", "missing_source"])
def test_verify_scan_report_rejects_decision_without_coverage_or_source(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    analysis = json.loads((directory / "analysis.json").read_bytes())
    data = analysis["data"]
    data["assessment"]["outcome"] = "condition_met"
    data["coverage"] = {"requested_count": 2, "readable_count": 2, "failed_count": 0,
                        "all_inputs_read": True, "analysis_scope": "full_request"}
    if case == "wrong_coverage":
        data["coverage"]["requested_count"] = 999
    else:
        for point in data["scan_points"]:
            point["read_status"] = "read"
        data["scan_points"][0]["scan_source"] = None
    content = json.dumps(analysis).encode()
    (directory / "analysis.json").write_bytes(content)
    record = next(item for item in manifest["files"] if item["name"] == "analysis.json")
    record.update(size_bytes=len(content), sha256=sha256_bytes(content))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    verify = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(verify) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert ("coverage" if case == "wrong_coverage" else "source") in error["message"]


@pytest.mark.parametrize("case", [
    "outcome", "reference", "samples", "order", "center", "volume", "scale", "residual",
])
def test_verify_scan_report_accepted_lattice_fit_consistency(case: str) -> None:
    from dft_workbench.compute_admin.scan_report import _check_assessment

    request = {"scan_type": "lattice", "fit_lattice": True, "energy_quantity": "free_energy_TOTEN_eV",
               "energy_tolerance_mev_per_atom": 1}
    assessment = {"outcome": "sampled_minimum_bracketed", "reason": "test", "sorted_input_indices": [1, 2, 3, 4, 5],
                  "reference_input_index": 3, "candidate_input_index": 3, "evidence_count": 5,
                  "energy_span_meV_per_atom": 0, "energy_tolerance_meV_per_atom": 1}
    fit = {"status": "accepted", "reason": "test", "method": "five_point_local_quadratic",
           "scope": "five neighboring samples within the submitted lattice scan", "energy_quantity": "free_energy_TOTEN_eV",
           "energy_basis": "eV/atom", "sample_input_indices": [1, 2, 3, 4, 5], "sampled_minimum_input_index": 3,
           "fit_volume_A3_per_cell": 12.0, "relative_linear_scale_to_sampled_minimum": 1.0,
           "max_abs_residual_mev_per_atom": 0.0, "residual_tolerance_mev_per_atom": 1}
    data = {"assessment": assessment, "lattice_fit": fit}
    _check_assessment(data, request, 5)
    if case == "outcome":
        assessment["outcome"] = "not_assessed"
    elif case == "reference":
        fit["sampled_minimum_input_index"] = 2
    elif case == "samples":
        fit["sample_input_indices"] = []
    elif case == "order":
        fit["sample_input_indices"] = [2, 1, 3, 4, 5]
    elif case == "center":
        fit["sample_input_indices"] = [1, 3, 2, 4, 5]
    else:
        key = {"volume": "fit_volume_A3_per_cell", "scale": "relative_linear_scale_to_sampled_minimum",
               "residual": "max_abs_residual_mev_per_atom"}[case]
        fit[key] = None
    with pytest.raises(WorkbenchError) as error:
        _check_assessment(data, request, 5)
    assert error.value.code == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize(("scan_type", "outcome"), [
    ("lattice", "condition_met"), ("encut", "sampled_minimum_bracketed"), ("kmesh", "unexpected"),
])
def test_verify_scan_report_rejects_invalid_assessment_outcome(scan_type: str, outcome: str) -> None:
    from dft_workbench.compute_admin.scan_report import _check_assessment

    assessment = {"outcome": outcome, "reason": "test", "sorted_input_indices": [], "reference_input_index": None,
                  "candidate_input_index": None, "evidence_count": 0, "energy_span_meV_per_atom": None,
                  "energy_tolerance_meV_per_atom": 1}
    with pytest.raises(WorkbenchError) as error:
        _check_assessment({"assessment": assessment},
                          {"scan_type": scan_type, "fit_lattice": False, "energy_tolerance_mev_per_atom": 1}, 2)
    assert error.value.code == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize("case", ["axis", "energy", "per_atom", "atoms", "both_orders", "candidate", "duplicate"])
def test_verify_scan_report_decision_points_consistency(case: str) -> None:
    from dft_workbench.compute_admin.scan_report import _check_decision_points

    points = [{"requested_index": i, "scan_value": float(i), "energy_eV": -2.0,
               "energy_per_atom_eV": -1.0, "atom_count": 2} for i in range(1, 6)]
    assessment = {"outcome": "sampled_minimum_bracketed", "sorted_input_indices": [1, 2, 3, 4, 5],
                  "reference_input_index": 3, "candidate_input_index": 3}
    fit = {"status": "accepted", "sample_input_indices": [1, 2, 3, 4, 5]}
    data = {"scan_points": points, "assessment": assessment, "lattice_fit": fit}
    request = {"scan_type": "lattice", "fit_lattice": True}
    _check_decision_points(data, request)
    if case in ("axis", "energy", "per_atom", "atoms"):
        key = {"axis": "scan_value", "energy": "energy_eV", "per_atom": "energy_per_atom_eV", "atoms": "atom_count"}[case]
        points[0][key] = None
    elif case == "both_orders":
        assessment["sorted_input_indices"] = fit["sample_input_indices"] = [2, 1, 3, 4, 5]
    elif case == "candidate":
        assessment["candidate_input_index"] = 1
    else:
        points[1]["scan_value"] = points[0]["scan_value"]
    with pytest.raises(WorkbenchError) as error:
        _check_decision_points(data, request)
    assert error.value.code == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize(("field", "value"), [
    ("fit_volume_A3_per_cell", 0), ("fit_volume_A3_per_cell", -1),
    ("relative_linear_scale_to_sampled_minimum", 0), ("max_abs_residual_mev_per_atom", -0.1),
    ("max_abs_residual_mev_per_atom", 1.1),
])
def test_verify_scan_report_accepted_fit_value_boundaries(field: str, value: float) -> None:
    from dft_workbench.compute_admin.scan_report import _check_assessment

    request = {"scan_type": "lattice", "fit_lattice": True, "energy_quantity": "free_energy_TOTEN_eV",
               "energy_tolerance_mev_per_atom": 1}
    assessment = {"outcome": "sampled_minimum_bracketed", "reason": "test", "sorted_input_indices": [1, 2, 3, 4, 5],
                  "reference_input_index": 3, "candidate_input_index": 3, "evidence_count": 5,
                  "energy_span_meV_per_atom": 0, "energy_tolerance_meV_per_atom": 1}
    fit = {"status": "accepted", "reason": "test", "method": "five_point_local_quadratic",
           "scope": "five neighboring samples within the submitted lattice scan", "energy_quantity": "free_energy_TOTEN_eV",
           "energy_basis": "eV/atom", "sample_input_indices": [1, 2, 3, 4, 5], "sampled_minimum_input_index": 3,
           "fit_volume_A3_per_cell": 12.0, "relative_linear_scale_to_sampled_minimum": 1.0,
           "max_abs_residual_mev_per_atom": 0, "residual_tolerance_mev_per_atom": 1}
    data = {"assessment": assessment, "lattice_fit": fit}
    _check_assessment(data, request, 5)
    fit["max_abs_residual_mev_per_atom"] = 1
    _check_assessment(data, request, 5)
    fit[field] = value
    with pytest.raises(WorkbenchError) as error:
        _check_assessment(data, request, 5)
    assert error.value.code == ErrorCode.COMPUTE_RESULT_INVALID


def test_verify_scan_report_empty_unknown_cannot_claim_decision(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> None:
    from dft_workbench.compute_admin.scan_report import _points_csv

    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    directory = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    analysis = json.loads((directory / "analysis.json").read_bytes())
    analysis["data"]["scan_points"] = []
    analysis["data"]["assessment"].update(reason="comparison_result_invalid", outcome="condition_met")
    contents = {"analysis.json": json.dumps(analysis).encode(),
                "points.csv": _points_csv(analysis, manifest["runs"], manifest["request"])}
    for record in manifest["files"]:
        content = contents[record["name"]]
        (directory / record["name"]).write_bytes(content)
        record.update(size_bytes=len(content), sha256=sha256_bytes(content))
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    verify = ["--home", str(home), "--config", str(home / "config.toml"), "--json", "compute", "verify-scan-report", "scan"]
    assert cli.main(verify) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.fixture
def saved_verify_inputs_scan(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> tuple[Path, Path, str]:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    return home, output, second_id


def _verify_inputs_cli(home: Path, *args: str, json_output: bool = True) -> list[str]:
    result = ["--home", str(home), "--config", str(home / "config.toml")]
    if json_output:
        result.append("--json")
    return [*result, "compute", "verify-scan-report", "scan", *args]


def test_verify_scan_report_inputs_success_and_read_only(
    saved_verify_inputs_scan: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    home, output, _ = saved_verify_inputs_scan
    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)
    tracked = [p for root in (home, output) for p in root.rglob("*") if p.is_file()]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tracked}
    assert cli.main(_verify_inputs_cli(home)) == 0
    original = json.loads(capsys.readouterr().out)
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked == {**original, "input_archives": "verified"}
    assert original["input_archives"] == "not_checked"
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs", json_output=False)) == 0
    assert "Verified all 2 input archives" in capsys.readouterr().out
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tracked} == before


def test_verify_scan_report_inputs_bad_report_precedes_archive(
    saved_verify_inputs_scan: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    home, output, _ = saved_verify_inputs_scan
    (output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan" / "points.csv").write_bytes(b"damaged")
    monkeypatch.setattr(ComputeService, "verify_published_result", lambda *_: pytest.fail("archive accessed"))
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert "details" not in error


def test_verify_scan_report_inputs_prechecks_all_allowed_roots(
    saved_verify_inputs_scan: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    home, output, second_id = saved_verify_inputs_scan
    allowed = output / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    (home / "config.toml").write_text(tomli_w.dumps({
        "core": {"enabled_plugins": []},
        "security": {"output_root": str(output), "allowed_roots": [str(allowed)]},
    }), encoding="utf-8")
    monkeypatch.setattr(ComputeService, "verify_published_result", lambda *_: pytest.fail("archive accessed"))
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.PATH_OUTSIDE_WORKSPACE
    assert error["details"]["run_id"] == second_id
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs", json_output=False)) == 2
    text = capsys.readouterr().err
    assert second_id in text and str(output) not in text


@pytest.mark.parametrize("case", ["identity", "missing_file", "extra_file", "file_size", "file_hash"])
def test_verify_scan_report_inputs_rejects_report_archive_mismatch(
    saved_verify_inputs_scan: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    home, output, _ = saved_verify_inputs_scan
    path = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan" / "manifest.json"
    manifest = json.loads(path.read_bytes())
    run = manifest["runs"][0]
    if case == "identity":
        run["config_digest"] = "a" * 64
    elif case == "missing_file":
        run["files"].clear()
    elif case == "extra_file":
        run["files"].append({"name": "INCAR", "size_bytes": 1, "sha256": "a" * 64})
    elif case == "file_size":
        run["files"][0]["size_bytes"] += 1
    else:
        run["files"][0]["sha256"] = "a" * 64
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert error["details"]["run_id"] == RUN_ID


def test_verify_scan_report_inputs_detects_damaged_archive(
    saved_verify_inputs_scan: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> None:
    home, output, second_id = saved_verify_inputs_scan
    (output / COMPUTE_DIR / RESULTS_DIR / second_id / "OUTCAR").write_bytes(b"damaged")
    assert cli.main(_verify_inputs_cli(home)) == 0
    capsys.readouterr()
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert error["details"]["run_id"] == second_id


@pytest.mark.parametrize(("result_set", "extension"), [("dos", "DOSCAR"), ("band", "PROCAR")])
def test_verify_scan_report_inputs_checks_extended_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], result_set: str, extension: str,
) -> None:
    config, home, output = _make_environment(tmp_path, enabled=("vasp", "convergence"))
    second_id = "1" * 32
    for run_id, kind in ((RUN_ID, result_set), (second_id, "basic")):
        fake = FakeAdapter(files={"OUTCAR": b" vasp.6.5.0\n ENCUT = 400 eV\n NIONS = 2\n", extension: b"data"})
        _, service = _terminal_run(config, fake, run_id=run_id, result_set=kind)
        service.fetch(run_id)
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 0
    capsys.readouterr()
    (output / COMPUTE_DIR / RESULTS_DIR / RUN_ID / extension).write_bytes(b"broken")
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert error["details"]["run_id"] == RUN_ID


def test_verify_scan_report_inputs_uses_one_report_snapshot_without_runtime(
    saved_verify_inputs_scan: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dft_workbench.compute_admin import scan_report

    home, _, _ = saved_verify_inputs_scan
    original = scan_report._snapshot
    names = []

    def snapshot(root: Path, directory: Path, name: str, limit: int) -> bytes:
        names.append(name)
        return original(root, directory, name, limit)

    monkeypatch.setattr(scan_report, "_snapshot", snapshot)
    monkeypatch.setattr(cli, "Runtime", lambda *_args, **_kwargs: pytest.fail("Runtime initialized"))
    monkeypatch.setattr(service_module, "default_adapter_factory", _reject_scan_ssh)
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 0
    assert json.loads(capsys.readouterr().out)["input_archives"] == "verified"
    assert names == ["manifest.json", "analysis.json", "points.csv"]


def test_verify_scan_report_inputs_preserves_underlying_error_and_run_id(
    saved_verify_inputs_scan: tuple[Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home, _, _ = saved_verify_inputs_scan

    def missing(_service: ComputeService, _run_id: str) -> dict[str, Any]:
        raise WorkbenchError(ErrorCode.COMPUTE_JOB_NOT_FOUND, "Plan unavailable.")

    monkeypatch.setattr(ComputeService, "verify_published_result", missing)
    assert cli.main(_verify_inputs_cli(home)) == 0
    assert json.loads(capsys.readouterr().out)["input_archives"] == "not_checked"
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_JOB_NOT_FOUND
    assert error["details"]["run_id"] == RUN_ID


@pytest.mark.parametrize("case", ["plan_integer", "plan_depth", "receipt_integer", "receipt_depth"])
def test_verify_scan_report_inputs_parser_failures_are_safe(
    saved_verify_inputs_scan: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    home, output, second_id = saved_verify_inputs_scan
    oversized = "1" * 5000
    deep = "[" * 1100 + "0" + "]" * 1100
    if case.startswith("plan_"):
        payload = oversized if case == "plan_integer" else deep
        path = output / COMPUTE_DIR / "plans" / second_id / "plan.json"
        path.write_text('{"bad":' + payload + '}', encoding="utf-8")
        code, run_id = ErrorCode.COMPUTE_PLAN_CHANGED, second_id
    else:
        payload = oversized if case == "receipt_integer" else deep
        with sqlite3.connect(home / LEDGER_FILENAME) as db:
            db.execute("UPDATE jobs SET receipt_json=? WHERE run_id=?", ('{"bad":' + payload + '}', second_id))
        code, run_id = ErrorCode.COMPUTE_RESULT_INVALID, second_id
    assert cli.main(_verify_inputs_cli(home)) == 0
    assert json.loads(capsys.readouterr().out)["input_archives"] == "not_checked"
    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 2
    captured = capsys.readouterr()
    error = json.loads(captured.out)["error"]
    assert error["code"] == code
    assert error["details"]["run_id"] == run_id
    assert captured.err == ""


@pytest.mark.parametrize("payload", [None, "bad = " + "1" * 5000, "bad = " + "[" * 1100 + "0" + "]" * 1100])
def test_verify_scan_report_inputs_needs_no_live_site_config(
    saved_verify_inputs_scan: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str], payload: str | None,
) -> None:
    home, _output, _second_id = saved_verify_inputs_scan
    config = home / "compute.toml"
    if payload is None:
        config.unlink()
    else:
        config.write_text(payload + "\n", encoding="utf-8")

    assert cli.main(_verify_inputs_cli(home, "--verify-inputs")) == 0
    assert json.loads(capsys.readouterr().out)["input_archives"] == "verified"


def _list_reports_cli(home: Path, *args: str, json_output: bool = True) -> list[str]:
    prefix = ["--home", str(home), "--config", str(home / "config.toml")]
    return [*prefix, *(["--json"] if json_output else []), "compute", "list-scan-reports", *args]


def test_list_scan_reports_missing_root_zero_write(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "missing-home"
    assert cli.main(_list_reports_cli(home)) == 0
    assert json.loads(capsys.readouterr().out) == {
        "ok": True, "verification": "not_checked", "reports": [], "issues": [], "next_after": None,
    }
    assert not home.exists()
    assert cli.main(_list_reports_cli(home, json_output=False)) == 0
    assert "No saved scan reports" in capsys.readouterr().out
    assert cli.main(_list_reports_cli(home, "--after", "con")) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.PATH_INVALID
    assert not home.exists()


def test_list_scan_reports_mixed_and_paged(
    published_scan: tuple[Config, Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import shutil

    from dft_workbench.compute_admin import scan_report

    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "z-good"]) == 0
    capsys.readouterr()
    root = output / COMPUTE_DIR / SCAN_REPORTS_DIR
    shutil.copytree(root / "z-good", root / "a-good")
    shutil.copytree(root / "z-good", root / "b-bad")
    (root / "b-bad" / "manifest.json").write_bytes(b"{bad")
    (root / "c-notes").mkdir()
    (root / "invalid name").mkdir()
    (root / "ordinary-file").write_text("ignore", encoding="utf-8")
    (root / "z-good" / "points.csv").write_bytes(b"changed data")
    (home / "config.toml").write_text(tomli_w.dumps({
        "core": {"enabled_plugins": []},
        "security": {"output_root": str(output), "max_scan_results": 2},
    }), encoding="utf-8")
    original_snapshot = scan_report._snapshot
    opened = []

    def snapshot(root_path: Path, directory: Path, name: str, limit: int) -> bytes:
        opened.append((directory.name, name))
        return original_snapshot(root_path, directory, name, limit)

    monkeypatch.setattr(scan_report, "_snapshot", snapshot)
    monkeypatch.setattr(cli, "Runtime", lambda *_args, **_kwargs: pytest.fail("runtime accessed"))
    assert cli.main(_list_reports_cli(home)) == 0
    first = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in first["reports"]] == ["a-good"]
    assert first["reports"][0]["analysis_status"] == "unknown"
    assert first["reports"][0]["run_count"] == 2
    assert first["issues"] == [{"name": "b-bad", "code": ErrorCode.COMPUTE_RESULT_INVALID}]
    assert first["next_after"] == "b-bad"
    assert opened == [("a-good", "manifest.json"), ("b-bad", "manifest.json")]
    opened.clear()
    assert cli.main(_list_reports_cli(home, "--after", first["next_after"])) == 0
    second = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in second["reports"]] == ["z-good"]
    assert second["issues"] == [] and second["next_after"] is None
    assert opened == [("z-good", "manifest.json")]
    assert cli.main(["--home", str(home), "--config", str(home / "config.toml"), "--json",
                     "compute", "verify-scan-report", "z-good"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.COMPUTE_RESULT_INVALID


@pytest.mark.parametrize(("kind", "expected"), [
    ("missing", ErrorCode.FILE_UNREADABLE), ("not_file", ErrorCode.PATH_NOT_FILE),
    ("large", ErrorCode.FILE_TOO_LARGE), ("unknown", ErrorCode.COMPUTE_RESULT_INVALID),
])
def test_list_scan_reports_fixed_member_issues(
    published_scan: tuple[Config, Path, Path, str], capsys: pytest.CaptureFixture[str], kind: str, expected: ErrorCode,
) -> None:
    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "scan"]) == 0
    capsys.readouterr()
    root = output / COMPUTE_DIR / SCAN_REPORTS_DIR / "scan"
    if kind == "missing":
        (root / "points.csv").unlink()
    elif kind == "not_file":
        (root / "points.csv").unlink()
        (root / "points.csv").mkdir()
    elif kind == "large":
        (root / "manifest.json").write_bytes(b" " * 65537)
    else:
        path = root / "manifest.json"
        value = json.loads(path.read_bytes())
        value["schema_version"] = "9.0"
        path.write_text(json.dumps(value), encoding="utf-8")
    assert cli.main(_list_reports_cli(home)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reports"] == []
    assert result["issues"] == [{"name": "scan", "code": expected}]


def test_list_scan_reports_direct_entry_limit_before_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from dft_workbench.compute_admin import scan_report

    _, home, output = _make_environment(tmp_path)
    (output / COMPUTE_DIR / SCAN_REPORTS_DIR).mkdir(parents=True)

    class Entries:
        def __init__(self, count: int) -> None:
            self.count = count
        def __enter__(self) -> Any:
            return iter([SimpleNamespace(name=f"n{i:05d}", stat=lambda **_: SimpleNamespace(st_mode=0o100644))
                         for i in range(self.count)])
        def __exit__(self, *_args: Any) -> None:
            pass

    monkeypatch.setattr(scan_report, "_snapshot", lambda *_args: pytest.fail("manifest opened"))
    monkeypatch.setattr(scan_report.os, "scandir", lambda _path: Entries(10000))
    assert cli.main(_list_reports_cli(home)) == 0
    assert json.loads(capsys.readouterr().out)["reports"] == []
    monkeypatch.setattr(scan_report.os, "scandir", lambda _path: Entries(10001))
    assert cli.main(_list_reports_cli(home)) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == ErrorCode.COMPUTE_RESULT_INVALID
    assert error["details"] == {"reason": "directory_entry_limit", "limit": 10000}


def test_list_scan_reports_rejects_parent_file_and_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _, home, output = _make_environment(tmp_path)
    output.mkdir()
    parent = output / COMPUTE_DIR
    parent.write_text("not a directory", encoding="utf-8")
    assert cli.main(_list_reports_cli(home)) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.PATH_NOT_DIRECTORY
    monkeypatch.setattr(paths_module, "is_link_like", lambda path: path == parent)
    assert cli.main(_list_reports_cli(home)) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == ErrorCode.PATH_SYMLINK_DENIED


def test_list_scan_reports_reports_candidate_and_member_links(
    published_scan: tuple[Config, Path, Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    import shutil

    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "a-link"]) == 0
    capsys.readouterr()
    root = output / COMPUTE_DIR / SCAN_REPORTS_DIR
    shutil.copytree(root / "a-link", root / "b-link")
    linked = {root / "a-link", root / "b-link" / "analysis.json"}
    monkeypatch.setattr(paths_module, "is_link_like", lambda path: path in linked)
    assert cli.main(_list_reports_cli(home)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reports"] == []
    assert result["issues"] == [{"name": "a-link", "code": ErrorCode.PATH_SYMLINK_DENIED},
                                {"name": "b-link", "code": ErrorCode.PATH_SYMLINK_DENIED}]


@pytest.mark.subprocess
@pytest.mark.parametrize("placement", ["parent", "candidate"])
def test_list_scan_reports_real_directory_junction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], placement: str,
) -> None:
    import subprocess

    _, home, output = _make_environment(tmp_path)
    target = tmp_path / "link-target"
    target.mkdir()
    compute = output / COMPUTE_DIR
    compute.mkdir(parents=True)
    if placement == "parent":
        junction = compute / SCAN_REPORTS_DIR
    else:
        reports = compute / SCAN_REPORTS_DIR
        reports.mkdir()
        junction = reports / "linked"
    if os.name == "nt":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(target)],
                                capture_output=True, check=False)
        if result.returncode:
            pytest.skip("This Windows environment cannot create a directory junction.")
    else:
        os.symlink(target, junction, target_is_directory=True)
    expected = ErrorCode.PATH_SYMLINK_DENIED
    if placement == "parent":
        assert cli.main(_list_reports_cli(home)) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == expected
    else:
        assert cli.main(_list_reports_cli(home)) == 0
        assert json.loads(capsys.readouterr().out)["issues"] == [{"name": "linked", "code": expected}]


@pytest.mark.parametrize("error_type", [FileNotFoundError, PermissionError])
def test_list_scan_reports_candidate_disappears_during_member_checks(
    published_scan: tuple[Config, Path, Path, str], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], error_type: type[OSError],
) -> None:
    import shutil

    _, home, output, second_id = published_scan
    assert cli.main([*_scan_cli(home, RUN_ID, second_id), "--report", "a-good"]) == 0
    capsys.readouterr()
    reports = output / COMPUTE_DIR / SCAN_REPORTS_DIR
    shutil.copytree(reports / "a-good", reports / "b-gone")
    (reports / "c-empty").mkdir()
    shutil.copytree(reports / "a-good", reports / "z-good")
    (home / "config.toml").write_text(tomli_w.dumps({
        "core": {"enabled_plugins": []},
        "security": {"output_root": str(output), "max_scan_results": 2},
    }), encoding="utf-8")
    original_stat = Path.stat
    disappearing = reports / "b-gone"
    state = {"gone": False}

    def simulated_stat(path: Path, *args: Any, **kwargs: Any) -> Any:
        caller = sys._getframe(1).f_code.co_name
        if (caller == "_list_report_candidate" and path.parent == disappearing
                and path.name in {"manifest.json", "analysis.json", "points.csv"}):
            state["gone"] = True
            raise FileNotFoundError("simulated disappearance")
        if caller == "_check_list_candidate_directory" and path == disappearing and state["gone"]:
            raise error_type("simulated metadata failure")
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", simulated_stat)
        assert cli.main(_list_reports_cli(home)) == 0
    result = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in result["reports"]] == ["a-good"]
    assert result["issues"] == [{"name": "b-gone", "code": ErrorCode.FILE_UNREADABLE}]
    assert result["next_after"] == "b-gone"
    assert cli.main(_list_reports_cli(home, "--after", "b-gone")) == 0
    next_page = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in next_page["reports"]] == ["z-good"]
    assert next_page["issues"] == [] and next_page["next_after"] is None
