from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

import pytest
from test_compute_jobs import (
    BAND_RESULT_FILES,
    RESULT_FILES,
    RUN_ID,
    FakeAdapter,
    _complete_files,
    _make_environment,
    _terminal_run,
)
from test_electronic_structure import _write_calculation

from dft_workbench import Workbench
from dft_workbench.compute_admin.ledger import LEDGER_FILENAME
from dft_workbench.compute_admin.paths import COMPUTE_DIR, PLANS_DIR, RESULTS_DIR
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.core.security import sha256_file
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.workspace_layout import (
    collect_slurm_run,
    collect_sumo_deliverable,
    get_user_workspace_paths,
    init_user_workspace,
)
from dft_workbench.workspace_layout import collection as workspace_collection
from dft_workbench.workspace_layout import publication as workspace_publication

WORKSPACE_ID = "research"


def _init(config: Config, tmp_path: Path, workspace_id: str = WORKSPACE_ID) -> dict:
    return init_user_workspace(
        config,
        workspace_id=workspace_id,
        name="Research workspace",
        inbox_root=tmp_path / "inboxes",
    )


def _hash_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _prepare_sumo_fixture(output_root: Path) -> tuple[str, Path, dict[str, str]]:
    relative_run = "sumo/fixture-run"
    run = output_root / relative_run
    run.mkdir(parents=True)
    (run / "plot.png").write_bytes(b"synthetic plot bytes\n")
    (run / "data.csv").write_text("energy,dos\n0,1\n1,2\n", encoding="utf-8")
    (run / "validation.json").write_text('{"numeric_readback":true}\n', encoding="utf-8")
    output_files = []
    for name in ("plot.png", "data.csv", "validation.json"):
        path = run / name
        output_files.append(
            {
                "relative_path": f"{relative_run}/{name}",
                "size_bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
    manifest = {
        "schema_version": "1.0",
        "kind": "sumo.plot",
        "status": "partial",
        "output_files": output_files,
        "validation_path": f"{relative_run}/validation.json",
    }
    manifest_path = run / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    relative_manifest = f"{relative_run}/manifest.json"
    return relative_manifest, run, _hash_tree(run)


def test_init_workspace_persists_mapping_and_is_idempotent(config: Config, tmp_path: Path) -> None:
    first = _init(config, tmp_path)
    persisted = config.home / "workspace_layouts.toml"
    assert persisted.is_file()
    assert Path(first["inbox_path"]).is_dir()
    assert Path(first["runs_path"]).is_dir()
    assert Path(first["deliverables_path"]).is_dir()
    assert first["runs_relative"] == f"user-workspace/{WORKSPACE_ID}/runs"
    assert first["deliverables_relative"] == f"user-workspace/{WORKSPACE_ID}/deliverables"
    assert WorkspaceRegistry(config).get(WORKSPACE_ID).root == Path(first["inbox_path"])

    independent_config = Config.load(home=config.home, config_path=config.config_path)
    reopened = get_user_workspace_paths(independent_config, WORKSPACE_ID)
    assert reopened == first
    repeated = init_user_workspace(
        independent_config,
        workspace_id=WORKSPACE_ID,
        name="A different display name is ignored for an existing mapping",
        inbox_root=tmp_path / "inboxes",
    )
    assert repeated == first
    assert len([item for item in WorkspaceRegistry(independent_config).list() if item.workspace_id == WORKSPACE_ID]) == 1


def test_init_rejects_reusing_id_or_path_for_a_different_mapping(config: Config, tmp_path: Path) -> None:
    _init(config, tmp_path)
    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(config, workspace_id=WORKSPACE_ID, inbox_root=tmp_path / "other-inboxes")
    assert caught.value.code == ErrorCode.WORKSPACE_EXISTS

    conflicting_inbox = tmp_path / "inboxes" / "another" / "inbox"
    conflicting_inbox.mkdir(parents=True)
    WorkspaceRegistry(config).add(name="Blocker", path=conflicting_inbox, workspace_id="blocker")
    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(config, workspace_id="another", inbox_root=tmp_path / "inboxes")
    assert caught.value.code == ErrorCode.WORKSPACE_EXISTS


def test_init_rejects_registered_workspace_in_deliverables_before_creating_layout(
    config: Config, tmp_path: Path
) -> None:
    deliverables = config.security.output_root / "user-workspace" / WORKSPACE_ID / "deliverables"
    deliverables.mkdir(parents=True)
    WorkspaceRegistry(config).add(name="Protected output", path=deliverables, workspace_id="protected-output")
    inbox = tmp_path / "inboxes" / WORKSPACE_ID / "inbox"

    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(config, workspace_id=WORKSPACE_ID, inbox_root=tmp_path / "inboxes")

    assert caught.value.code == ErrorCode.WORKSPACE_INVALID
    assert not inbox.exists()
    assert not (config.security.output_root / "user-workspace" / WORKSPACE_ID / "runs").exists()
    assert not (config.home / "workspace_layouts.toml").exists()


def test_get_user_workspace_paths_rejects_registered_workspace_under_deliverables(
    config: Config, tmp_path: Path
) -> None:
    paths = _init(config, tmp_path)
    protected = Path(paths["deliverables_path"]) / "registered-source"
    protected.mkdir()
    WorkspaceRegistry(config).add(name="Protected output", path=protected, workspace_id="protected-output")
    before = _hash_tree(config.security.output_root)

    with pytest.raises(WorkbenchError) as caught:
        get_user_workspace_paths(config, WORKSPACE_ID)

    assert caught.value.code == ErrorCode.WORKSPACE_INVALID
    assert _hash_tree(config.security.output_root) == before


def test_init_preserves_nonempty_inbox_bytes(config: Config, tmp_path: Path) -> None:
    original_inbox = tmp_path / "inboxes" / WORKSPACE_ID / "inbox"
    calculation = original_inbox / "calc" / "OUTCAR"
    calculation.parent.mkdir(parents=True)
    calculation.write_bytes(b"user-owned original bytes\x00\n")
    before = sha256_file(calculation)

    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, inbox_root=tmp_path / "inboxes")

    assert Path(paths["inbox_path"]) == original_inbox
    assert sha256_file(calculation) == before
    assert calculation.read_bytes() == b"user-owned original bytes\x00\n"


@pytest.mark.subprocess
def test_default_checkout_inbox_is_separate_and_git_ignored(config: Config, tmp_path: Path) -> None:
    repo_root = tmp_path / "checkout"
    repo_root.mkdir()
    (repo_root / ".gitignore").write_text("user-workspace/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_root), "init", "--quiet"], check=True)
    inbox = repo_root / "user-workspace" / WORKSPACE_ID / "inbox"
    inbox.mkdir(parents=True)
    original = inbox / "original.dat"
    original.write_bytes(b"raw input\n")
    before = sha256_file(original)

    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, repo_root=repo_root)

    assert Path(paths["inbox_path"]) == inbox
    assert not config.security.output_root.is_relative_to(inbox)
    assert not inbox.is_relative_to(config.security.output_root)
    ignored = subprocess.run(
        ["git", "-C", str(repo_root), "check-ignore", "--no-index", "-q", "--", "user-workspace/research/inbox/original.dat"],
        check=False,
    )
    assert ignored.returncode == 0
    assert sha256_file(original) == before


def _make_verified_band_run(tmp_path: Path):
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(BAND_RESULT_FILES))
    artifact, service = _terminal_run(config, fake, result_set="band")
    service.fetch(RUN_ID)
    paths = _init(config, tmp_path)
    return config, output_root, fake, artifact, service, paths


def test_collect_slurm_band_v3_calls_local_verifier_and_never_constructs_ssh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, output_root, fake, artifact, _service, paths = _make_verified_band_run(tmp_path)
    plan_root = output_root / COMPUTE_DIR / PLANS_DIR / RUN_ID
    result_root = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    before_files = {**_hash_tree(plan_root), **{f"result/{k}": v for k, v in _hash_tree(result_root).items()}}
    ledger_path = config.home / LEDGER_FILENAME
    ledger_before = sha256_file(ledger_path)
    fetch_calls = list(fake.fetch_calls)

    def forbidden_adapter(_profile):
        raise AssertionError("published-result collection must not create an SSH adapter")

    from dft_workbench.compute_admin import service as service_module

    monkeypatch.setattr(service_module, "default_adapter_factory", forbidden_adapter)
    collected = collect_slurm_run(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="band-check",
        run_id=RUN_ID,
    )

    target = Path(paths["runs_path"]) / "band-check" / RUN_ID
    archived = json.loads((target / "result" / "manifest.json").read_text(encoding="utf-8"))
    assert artifact.plan.schema_version == "3.0"
    assert archived["schema_version"] == "3.0"
    assert (target / "plan" / "plan.json").is_file()
    assert (target / "plan" / "run.sh").is_file()
    assert {item["relative_path"] for item in collected["files"]} == {
        "plan/plan.json",
        "plan/run.sh",
        "result/manifest.json",
        *(f"result/{name}" for name in BAND_RESULT_FILES),
    }
    assert json.loads((target / "collection_manifest.json").read_text(encoding="utf-8"))["source_run_id"] == RUN_ID
    assert _hash_tree(plan_root) == {k: v for k, v in before_files.items() if not k.startswith("result/")}
    assert _hash_tree(result_root) == {k.removeprefix("result/"): v for k, v in before_files.items() if k.startswith("result/")}
    assert sha256_file(ledger_path) == ledger_before
    assert fake.fetch_calls == fetch_calls


def test_collect_slurm_accepts_legacy_v1_manifest_without_schema_version(tmp_path: Path) -> None:
    config, _home, output_root = _make_environment(tmp_path)
    fake = FakeAdapter(files=_complete_files(RESULT_FILES))
    artifact, service = _terminal_run(config, fake)
    service.fetch(RUN_ID)
    paths = _init(config, tmp_path)

    source_manifest = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID / "manifest.json"
    raw_manifest = json.loads(source_manifest.read_text(encoding="utf-8"))
    assert raw_manifest["schema_version"] == "1.0"
    raw_manifest.pop("schema_version")
    source_bytes = (json.dumps(raw_manifest, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    source_manifest.write_bytes(source_bytes)

    verified = service.verify_published_result(RUN_ID)
    assert verified["schema_version"] == "1.0"
    collected = collect_slurm_run(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="legacy-v1",
        run_id=RUN_ID,
        compute_service=service,
    )

    target = Path(paths["runs_path"]) / "legacy-v1" / RUN_ID
    archived_manifest = target / "result" / "manifest.json"
    assert artifact.plan.schema_version == "1.0"
    assert archived_manifest.read_bytes() == source_bytes
    collection_manifest = json.loads((target / "collection_manifest.json").read_text(encoding="utf-8"))
    manifest_record = next(item for item in collection_manifest["files"] if item["relative_path"] == "result/manifest.json")
    assert manifest_record == {
        "source_relative_path": f"{COMPUTE_DIR}/{RESULTS_DIR}/{RUN_ID}/manifest.json",
        "relative_path": "result/manifest.json",
        "size_bytes": len(source_bytes),
        "sha256": sha256_file(source_manifest),
    }
    assert collected["collection_manifest_path"] == str(target / "collection_manifest.json")


def test_collect_slurm_rejects_registered_workspace_under_deliverables_without_writing(
    tmp_path: Path,
) -> None:
    config, output_root, _fake, _artifact, _service, paths = _make_verified_band_run(tmp_path)
    protected = Path(paths["deliverables_path"]) / "registered-source"
    protected.mkdir()
    WorkspaceRegistry(config).add(name="Protected output", path=protected, workspace_id="protected-output")
    before = _hash_tree(output_root)
    target = Path(paths["runs_path"]) / "blocked" / RUN_ID

    with pytest.raises(WorkbenchError) as caught:
        collect_slurm_run(config, workspace_id=WORKSPACE_ID, task_name="blocked", run_id=RUN_ID)

    assert caught.value.code == ErrorCode.WORKSPACE_INVALID
    assert not target.exists()
    assert _hash_tree(output_root) == before


def test_collect_slurm_resumes_matching_files_and_completes_archive(tmp_path: Path) -> None:
    config, output_root, _fake, _artifact, _service, paths = _make_verified_band_run(tmp_path)
    target = Path(paths["runs_path"]) / "restart" / RUN_ID
    source_plan = output_root / COMPUTE_DIR / PLANS_DIR / RUN_ID
    source_result = output_root / COMPUTE_DIR / RESULTS_DIR / RUN_ID
    for source, relative in (
        (source_plan / "plan.json", "plan/plan.json"),
        (source_result / "INCAR", "result/INCAR"),
    ):
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.read_bytes())
    preserved = {
        "plan/plan.json": sha256_file(target / "plan" / "plan.json"),
        "result/INCAR": sha256_file(target / "result" / "INCAR"),
    }

    collected = collect_slurm_run(config, workspace_id=WORKSPACE_ID, task_name="restart", run_id=RUN_ID)

    assert sha256_file(target / "plan" / "plan.json") == preserved["plan/plan.json"]
    assert sha256_file(target / "result" / "INCAR") == preserved["result/INCAR"]
    assert (target / "collection_manifest.json").is_file()
    assert len(collected["files"]) == len(BAND_RESULT_FILES) + 3


def test_collect_slurm_refuses_foreign_same_name_file(tmp_path: Path) -> None:
    config, _output_root, _fake, _artifact, _service, paths = _make_verified_band_run(tmp_path)
    target = Path(paths["runs_path"]) / "conflict" / RUN_ID / "result" / "OUTCAR"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"foreign content\n")

    with pytest.raises(WorkbenchError) as caught:
        collect_slurm_run(config, workspace_id=WORKSPACE_ID, task_name="conflict", run_id=RUN_ID)

    assert caught.value.code == ErrorCode.OUTPUT_EXISTS
    assert target.read_bytes() == b"foreign content\n"
    assert not target.parents[1].joinpath("collection_manifest.json").exists()


def test_collect_sumo_validates_then_copies_and_preserves_source(config: Config, tmp_path: Path) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, source_run, source_hashes = _prepare_sumo_fixture(config.security.output_root)

    collected = collect_sumo_deliverable(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="dos-plot",
        manifest_path=manifest_relative,
        runtime=runtime,
    )

    target = Path(paths["deliverables_path"]) / "dos-plot"
    record = json.loads((target / "collection_manifest.json").read_text(encoding="utf-8"))
    assert record["source_manifest_path"] == manifest_relative
    assert record["source_manifest_sha256"] == sha256_file(source_run / "manifest.json")
    assert {item["relative_path"] for item in collected["files"]} == {"plot.png", "data.csv", "validation.json"}
    assert (target / "plot.png").read_bytes() == (source_run / "plot.png").read_bytes()
    assert _hash_tree(source_run) == source_hashes


def test_collect_sumo_rejects_unverified_manifest(config: Config, tmp_path: Path) -> None:
    _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    (source_run / "data.csv").write_text("tampered\n", encoding="utf-8")

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="invalid-plot",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert caught.value.code == ErrorCode.PLOT_VERIFICATION_FAILED
    assert not (Path(_init(config, tmp_path)["deliverables_path"]) / "invalid-plot").exists()


def test_collect_sumo_rejects_registered_workspace_under_deliverables_without_writing(
    config: Config, tmp_path: Path
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, _source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    protected = Path(paths["deliverables_path"]) / "registered-source"
    protected.mkdir()
    WorkspaceRegistry(config).add(name="Protected output", path=protected, workspace_id="protected-output")
    before = _hash_tree(config.security.output_root)
    target = Path(paths["deliverables_path"]) / "blocked"

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="blocked",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert caught.value.code == ErrorCode.WORKSPACE_INVALID
    assert not target.exists()
    assert _hash_tree(config.security.output_root) == before


@pytest.mark.subprocess
def test_collect_rejects_parent_replaced_by_junction_before_publication(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, _source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    target = Path(paths["deliverables_path"]) / "junction-race"
    outside = tmp_path / "outside"
    outside.mkdir()
    original_ensure = workspace_collection._ensure_directory
    replaced = False

    def replace_parent(path: Path, *, allowed_root: Path | None = None) -> None:
        nonlocal replaced
        original_ensure(path, allowed_root=allowed_root)
        if Path(path) == target and not replaced:
            target.rmdir()
            if os.name == "nt":
                result = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(target), str(outside)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if result.returncode != 0:
                    pytest.skip("junction creation is unavailable on this host")
            else:
                os.symlink(outside, target, target_is_directory=True)
            replaced = True

    monkeypatch.setattr(workspace_collection, "_ensure_directory", replace_parent)

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="junction-race",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert replaced
    assert caught.value.code == ErrorCode.PATH_SYMLINK_DENIED
    assert list(outside.iterdir()) == []


def test_hard_link_publication_keeps_parent_pinned_until_link(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "nt":
        pytest.skip("Directory handle sharing semantics are Windows-specific.")
    output_root = config.security.output_root
    output_root.mkdir(parents=True, exist_ok=True)
    target_parent = output_root / "link-race"
    target_parent.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    temporary = output_root / "temporary.bin"
    temporary.write_bytes(b"publication payload")
    with temporary.open("rb") as handle:
        temporary_windows_identity = workspace_publication._temporary_file_identity(handle.fileno())
    destination = target_parent / "published.bin"
    original_link = workspace_publication.os.link
    replacement_blocked = False

    def attempt_parent_replacement(source: Path, dest: Path) -> None:
        nonlocal replacement_blocked
        try:
            target_parent.rename(outside / "moved-parent")
        except OSError:
            replacement_blocked = True
        else:
            pytest.fail("A pinned collection directory was renamed during publication.")
        original_link(source, dest)

    monkeypatch.setattr(workspace_publication.os, "link", attempt_parent_replacement)
    workspace_publication._link_temp_no_replace(
        temporary,
        destination,
        temporary.stat().st_size,
        sha256_file(temporary),
        allowed_root=output_root,
        expected_temporary_windows_identity=temporary_windows_identity,
    )

    assert replacement_blocked
    assert destination.read_bytes() == b"publication payload"
    assert list(outside.iterdir()) == []
    temporary.unlink()


def test_pin_directory_chain_blocks_rename_of_every_pinned_directory(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Directory handle sharing semantics are Windows-specific.")
    root = tmp_path / "pinned-output"
    target = root / "one" / "two"
    target.mkdir(parents=True)
    pinned = (root, root / "one", target)

    with workspace_publication._pin_directory_chain(root, target):
        for directory in pinned:
            renamed = directory.with_name(f"{directory.name}-renamed")
            with pytest.raises(OSError):
                os.rename(directory, renamed)
            assert directory.is_dir()
            assert not renamed.exists()


def test_temporary_cleanup_preserves_replacement_with_a_different_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    output_root.mkdir()
    destination = output_root / "manifest.json"
    foreign_bytes = b"foreign file replacing the temporary\n"
    replaced_temp: list[Path] = []

    def replace_temporary(source: Path, _dest: Path) -> None:
        original_identity = os.lstat(source).st_dev, os.lstat(source).st_ino
        foreign = source.with_name(f"{source.name}.foreign")
        foreign.write_bytes(foreign_bytes)
        foreign_identity = os.lstat(foreign).st_dev, os.lstat(foreign).st_ino
        assert foreign_identity != original_identity
        source.unlink()
        foreign.replace(source)
        replaced_temp.append(source)
        raise OSError("injected replacement before link")

    monkeypatch.setattr(workspace_publication.os, "link", replace_temporary)
    with pytest.raises(WorkbenchError) as caught:
        workspace_publication._publish_bytes_no_replace(destination, b"owned payload\n", allowed_root=output_root)

    assert caught.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert len(replaced_temp) == 1
    assert replaced_temp[0].read_bytes() == foreign_bytes
    assert not destination.exists()
    replaced_temp[0].unlink()


@pytest.mark.skipif(os.name != "nt", reason="Handle disposition semantics are Windows-specific.")
def test_temporary_cleanup_preserves_path_replacement_after_identity_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owned_file = tmp_path / "temporary.bin"
    owned_bytes = b"owned temporary payload\n"
    foreign_bytes = b"foreign replacement payload\n"
    displaced_owned_file = tmp_path / "displaced-owned.bin"
    owned_file.write_bytes(owned_bytes)
    with owned_file.open("rb") as handle:
        expected_identity = workspace_publication._temporary_file_identity(handle.fileno())

    original_mark = workspace_publication._mark_file_for_deletion
    replaced_after_check = False

    def replace_path_before_mark(kernel32, handle) -> None:
        nonlocal replaced_after_check
        owned_file.rename(displaced_owned_file)
        owned_file.write_bytes(foreign_bytes)
        replaced_after_check = True
        original_mark(kernel32, handle)

    monkeypatch.setattr(workspace_publication, "_mark_file_for_deletion", replace_path_before_mark)
    workspace_publication._remove_owned_temp_file(owned_file, expected_identity)

    assert replaced_after_check
    assert owned_file.is_file()
    assert owned_file.read_bytes() == foreign_bytes
    assert not displaced_owned_file.exists()


@pytest.mark.skipif(os.name != "nt", reason="Handle disposition semantics are Windows-specific.")
def test_published_file_cleanup_preserves_path_replacement_after_identity_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published_file = tmp_path / "published.bin"
    published_bytes = b"published payload\n"
    foreign_bytes = b"foreign replacement payload\n"
    displaced_published_file = tmp_path / "displaced-published.bin"
    published_file.write_bytes(published_bytes)
    with published_file.open("rb") as handle:
        expected_identity = workspace_publication._temporary_file_identity(handle.fileno())

    original_mark = workspace_publication._mark_file_for_deletion
    replaced_after_check = False

    def replace_path_before_mark(kernel32, handle) -> None:
        nonlocal replaced_after_check
        published_file.rename(displaced_published_file)
        published_file.write_bytes(foreign_bytes)
        replaced_after_check = True
        original_mark(kernel32, handle)

    monkeypatch.setattr(workspace_publication, "_mark_file_for_deletion", replace_path_before_mark)
    workspace_publication._unlink_published_file_if_same(published_file, expected_identity)

    assert replaced_after_check
    assert published_file.is_file()
    assert published_file.read_bytes() == foreign_bytes
    assert not displaced_published_file.exists()


def test_collect_rechecks_matching_destination_after_preflight_replacement(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, _source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    target = Path(paths["deliverables_path"]) / "replace-race"
    target.mkdir()
    destination = target / "plot.png"
    destination.write_bytes(b"synthetic plot bytes\n")
    original_read = workspace_publication._read_verified_file
    replaced = False
    reads = 0

    def replace_after_read(path: Path, *args, **kwargs):
        nonlocal reads, replaced
        result = original_read(path, *args, **kwargs)
        if Path(path) == destination:
            reads += 1
        if Path(path) == destination and reads == 2 and not replaced:
            replacement = target / "replacement.bin"
            replacement.write_bytes(b"replacement after hash preflight\n")
            replacement.replace(destination)
            replaced = True
        return result

    monkeypatch.setattr(workspace_publication, "_read_verified_file", replace_after_read)

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="replace-race",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert replaced
    assert caught.value.code == ErrorCode.OUTPUT_EXISTS
    assert destination.read_bytes() == b"replacement after hash preflight\n"
    assert not (target / "collection_manifest.json").exists()


def test_collect_rejects_foreign_file_created_before_hard_link_publication(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, _source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    target = Path(paths["deliverables_path"]) / "link-existing-race"
    destination = target / "plot.png"
    original_link = workspace_publication.os.link
    raced = False

    def create_foreign_destination(source: Path, dest: Path) -> None:
        nonlocal raced
        if Path(dest) == destination and not raced:
            destination.write_bytes(b"foreign destination at link time\n")
            raced = True
            raise FileExistsError("destination appeared during publication")
        original_link(source, dest)

    monkeypatch.setattr(workspace_publication.os, "link", create_foreign_destination)

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="link-existing-race",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert raced
    assert caught.value.code == ErrorCode.OUTPUT_EXISTS
    assert destination.read_bytes() == b"foreign destination at link time\n"
    assert not (target / "collection_manifest.json").exists()
    assert not list(target.rglob("*.tmp"))


def test_collect_rechecks_existing_manifest_before_reuse(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, _source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    target = Path(paths["deliverables_path"]) / "manifest-race"
    collect_sumo_deliverable(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="manifest-race",
        manifest_path=manifest_relative,
        runtime=runtime,
    )
    collection_path = target / "collection_manifest.json"
    original_publish = workspace_collection._publish_copy_no_replace
    replaced = False

    def replace_manifest_after_file(path: Path, *args, **kwargs) -> None:
        nonlocal replaced
        original_publish(path, *args, **kwargs)
        if not replaced:
            collection_path.write_bytes(b"{}\n")
            replaced = True

    monkeypatch.setattr(workspace_collection, "_publish_copy_no_replace", replace_manifest_after_file)

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="manifest-race",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert replaced
    assert caught.value.code == ErrorCode.OUTPUT_EXISTS
    assert collection_path.read_bytes() == b"{}\n"


def test_collect_stops_copy_when_source_grows_past_verified_size(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    source = source_run / "plot.png"
    target = Path(paths["deliverables_path"]) / "growing-source"
    original_collection_source = workspace_collection._collection_source
    original_named_temporary_file = tempfile.NamedTemporaryFile
    write_sizes: list[int] = []
    grown = False

    class TrackedFile:
        def __init__(self, file_handle) -> None:
            self.file_handle = file_handle

        def __enter__(self):
            self.file_handle.__enter__()
            return self

        def __exit__(self, *args):
            return self.file_handle.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.file_handle, name)

        def write(self, data: bytes) -> int:
            write_sizes.append(len(data))
            return self.file_handle.write(data)

    def grow_after_preflight(*args, **kwargs):
        nonlocal grown
        item = original_collection_source(*args, **kwargs)
        if Path(args[1]) == source and not grown:
            with source.open("ab") as handle:
                handle.write(b"x")
            grown = True
        return item

    def track_temporary_file(*args, **kwargs):
        return TrackedFile(original_named_temporary_file(*args, **kwargs))

    monkeypatch.setattr(workspace_collection, "_collection_source", grow_after_preflight)
    monkeypatch.setattr(workspace_publication.tempfile, "NamedTemporaryFile", track_temporary_file)

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="growing-source",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert grown
    assert caught.value.code == ErrorCode.COMPUTE_RESULT_INVALID
    assert sum(write_sizes) <= source.stat().st_size - 1
    assert not (target / "plot.png").exists()
    assert not (target / "collection_manifest.json").exists()
    assert not list(target.rglob("*.tmp"))


@pytest.mark.parametrize("conflict", ["tampered", "foreign"])
def test_collect_sumo_no_replace_conflicts(config: Config, tmp_path: Path, conflict: str) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    manifest_relative, _source_run, _ = _prepare_sumo_fixture(config.security.output_root)
    target = Path(paths["deliverables_path"]) / "conflict"
    if conflict == "tampered":
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="conflict",
            manifest_path=manifest_relative,
            runtime=runtime,
        )
        (target / "plot.png").write_bytes(b"tampered collected copy\n")
    else:
        target.mkdir(parents=True)
        (target / "plot.png").write_bytes(b"foreign same-name file\n")
    source_before = _hash_tree(config.security.output_root / "sumo" / "fixture-run")

    with pytest.raises(WorkbenchError) as caught:
        collect_sumo_deliverable(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="conflict",
            manifest_path=manifest_relative,
            runtime=runtime,
        )

    assert caught.value.code == ErrorCode.OUTPUT_EXISTS
    assert _hash_tree(config.security.output_root / "sumo" / "fixture-run") == source_before


def test_exports_from_inbox_to_deliverables_and_validate_without_changing_sources(
    config: Config, tmp_path: Path
) -> None:
    paths = _init(config, tmp_path)
    config.set_enabled_plugins(["vasp", "data_export", "electronic_structure"])
    inbox = Path(paths["inbox_path"])
    calculation = _write_calculation(inbox)
    (calculation / "OSZICAR").write_text(
        "DAV:   1    -10.000000\nDAV:   2    -10.100000\n   1 F= -.101000E+02 E0= -.101000E+02 d E =-.100000E-03\n",
        encoding="utf-8",
    )
    source_hashes = _hash_tree(inbox)
    workbench = Workbench(config=config)

    p0 = workbench.call(
        "data_export.export",
        workspace_id=WORKSPACE_ID,
        calculation_path="calc",
        series_name="ionic_energy",
        format="csv",
        output_path=f"{paths['deliverables_relative']}/ionic-energy.csv",
    )
    assert p0.status.value == "ok", p0.to_jsonable()
    p0_validation = workbench.call("data_export.validate", manifest_path=p0.data["manifest_path"])
    assert p0_validation.data["verified"] is True

    electronic = workbench.call(
        "data_export.export_electronic",
        workspace_id=WORKSPACE_ID,
        calculation_path="calc",
        dataset="dos",
        format="csv",
        energy_reference="file",
        output_path=f"{paths['deliverables_relative']}/total-dos.csv",
    )
    assert electronic.status.value in {"ok", "partial"}, electronic.to_jsonable()
    electronic_validation = workbench.call("data_export.validate", manifest_path=electronic.data["manifest_path"])
    assert electronic_validation.data["verified"] is True
    assert Path(config.security.output_root, p0.data["output_path"]).is_file()
    assert Path(config.security.output_root, electronic.data["output_path"]).is_file()
    assert _hash_tree(inbox) == source_hashes


def test_posix_pin_directory_chain_rejects_symlink_and_detects_swap(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX O_NOFOLLOW directory descriptor pinning test.")
    root = tmp_path / "pinned-root"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = root / "real" / "leaf"
    target.mkdir(parents=True)

    linked_target = root / "alias" / "leaf"
    os.symlink(outside, root / "alias")
    with pytest.raises(WorkbenchError) as caught:
        with workspace_publication._pin_directory_chain(root, linked_target):
            pass
    assert caught.value.code == ErrorCode.PATH_SYMLINK_DENIED

    swapped = root / "swapped"
    with pytest.raises(WorkbenchError) as caught_swap:
        with workspace_publication._pin_directory_chain(root, target):
            (root / "real").rename(swapped)
            (root / "real").mkdir()
            (root / "real" / "leaf").mkdir()
    assert caught_swap.value.code == ErrorCode.OUTPUT_EXISTS


def test_posix_remove_owned_temp_file_checks_identity(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX owned-file cleanup test.")
    owned = tmp_path / "owned.tmp"
    owned.write_bytes(b"owned")
    with owned.open("rb") as handle:
        identity = workspace_publication._temporary_file_identity(handle.fileno())
    workspace_publication._remove_owned_temp_file(owned, identity)
    assert not owned.exists()

    displaced = tmp_path / "displaced.tmp"
    replacement = tmp_path / "replacement.tmp"
    displaced.write_bytes(b"first")
    replacement.write_bytes(b"second")
    with displaced.open("rb") as handle:
        old_identity = workspace_publication._temporary_file_identity(handle.fileno())
    displaced.unlink()
    replacement.replace(displaced)
    workspace_publication._remove_owned_temp_file(displaced, old_identity)
    assert displaced.is_file()
    assert displaced.read_bytes() == b"second"
