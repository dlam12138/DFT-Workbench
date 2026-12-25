"""Unit, local POSIX shell, closed-loop, and CLI tests for ADR 0029 Increment 2."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from pydantic import ValidationError
from test_compute_jobs import _complete_files, _make_environment

from dft_workbench.compute_admin import slurm
from dft_workbench.compute_admin.config import (
    ComputeConfig,
    ComputeProfile,
    config_digest,
    derived_config_digest,
    load_compute_config,
    load_compute_config_snapshot,
    public_profile,
    save_compute_config,
)
from dft_workbench.compute_admin.ledger import utc_now
from dft_workbench.compute_admin.paths import plans_root
from dft_workbench.compute_admin.plans import load_plan
from dft_workbench.compute_admin.scan import analyze_scan
from dft_workbench.compute_admin.scan_report import verify_scan_report
from dft_workbench.compute_admin.service import ComputeService, ResultManifest
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.workflows import (
    DerivedInputsSpec,
    JudgmentGate,
    RelaxToStaticSpec,
    ReviewDecision,
    approve_workflow,
    link_compute_run,
    prepare_workflow,
    review_workflow,
    run_workflow,
    verify_workflow_task,
)
from dft_workbench.workspace_layout import init_user_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
SH = shutil.which("sh")
WORKSPACE_ID = "research"
RUN_ID = "abcdef0123456789abcdef0123456789"
OTHER_RUN_ID = "1234567890abcdef1234567890abcdef"

_GA_POTCAR = (
    b"  PAW_PBE Ga_d 06Jul2010\n"
    b"   13.0000000000000\n"
    b" parameters from PSCTR are:\n"
    b"   VRHFIN =Ga: d10 s2 p1\n"
    b"   ENMAX  =  282.697; ENMIN =  212.023 eV\n"
    b"   SUPER_SECRET_POTCAR_BODY_GA_MARKER\n"
)
_AS_POTCAR = (
    b"  PAW_PBE As 22Sep2009\n"
    b"   5.00000000000000\n"
    b" parameters from PSCTR are:\n"
    b"   VRHFIN =As: s2 p3\n"
    b"   ENMAX  =  208.702; ENMIN =  156.526 eV\n"
    b"   SUPER_SECRET_POTCAR_BODY_AS_MARKER\n"
)
# Ensure TITEL lines match standard VASP format too.
_GA_POTCAR_FULL = b"   TITEL  = PAW_PBE Ga_d 06Jul2010\n" + _GA_POTCAR
_AS_POTCAR_FULL = b"   TITEL  = PAW_PBE As 22Sep2009\n" + _AS_POTCAR


def _posix(path: Path) -> str:
    assert SH is not None
    completed = subprocess.run(
        [SH, "-c", 'cd "$1" && pwd -P', "sh", path.parent.as_posix()],
        capture_output=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.decode("utf-8").strip() + "/" + path.name


def _write_tool(bin_path: Path, name: str, body: str) -> None:
    path = bin_path / name
    path.write_bytes(("#!/bin/sh\n" + body).encode("utf-8"))
    path.chmod(0o755)


def _write_poscar(root: Path, rel_dir: str) -> Path:
    d = root / rel_dir
    d.mkdir(parents=True, exist_ok=True)
    p = d / "POSCAR"
    p.write_text(
        "synthetic GaAs\n"
        "1.0\n"
        "  0.0000000000  2.8250000000  2.8250000000\n"
        "  2.8250000000  0.0000000000  2.8250000000\n"
        "  2.8250000000  2.8250000000  0.0000000000\n"
        "  Ga  As\n"
        "  1  1\n"
        "Direct\n"
        "  0.0000000000  0.0000000000  0.0000000000\n"
        "  0.2500000000  0.2500000000  0.2500000000\n",
        encoding="utf-8",
    )
    return p


class _LocalSSH(slurm.SlurmSSH):
    """Execute generated POSIX sh programs locally with no network or real Slurm."""

    def _execute_remote(self, remote_command: str, *, payload: bytes | None, stdout_limit: int) -> bytes:
        assert SH is not None
        with TemporaryDirectory(dir=Path(self._settings.known_hosts).parent) as directory:
            cmd_file = Path(directory) / "remote.sh"
            cmd_file.write_bytes((remote_command + "\n").encode("utf-8"))
            result = slurm._run_process(
                [SH, cmd_file.as_posix()],
                payload=payload,
                timeout_seconds=self._settings.timeout_seconds,
                stdout_limit=stdout_limit,
            )
        if result.returncode != 0:
            raise WorkbenchError(slurm.COMPUTE_SSH_FAILED, slurm._SSH_FAILED_MESSAGE)
        return result.stdout


def _setup_local_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    if SH is None:
        pytest.skip("A POSIX sh is required for local script tests.")
    base = tmp_path / "site_root"
    runs_dir = base / "runs"
    lib_dir = base / "potpaw_PBE"
    bin_dir = base / "bin"
    for d in (runs_dir, lib_dir / "Ga_d", lib_dir / "As", lib_dir / "BadMeta", bin_dir):
        d.mkdir(parents=True)
    (lib_dir / "Ga_d" / "POTCAR").write_bytes(_GA_POTCAR_FULL)
    (lib_dir / "As" / "POTCAR").write_bytes(_AS_POTCAR_FULL)
    (lib_dir / "BadMeta" / "POTCAR").write_bytes(b"NO_HEADER_BODY_SECRET\n")

    counter = base / "sbatch.counter"
    counter.write_bytes(b"")
    job_seq = base / "job.seq"
    job_seq.write_text("8000\n", encoding="utf-8")

    path_entries = [str(bin_dir)]
    if os.name == "nt":
        sh_path = Path(SH).resolve()
        git_usr_bin = sh_path.parent.parent / "usr" / "bin"
        if sh_path.parent.name.lower() == "bin" and git_usr_bin.is_dir():
            path_entries.append(str(git_usr_bin))
    existing_path = os.environ.get("PATH", "")
    if existing_path:
        path_entries.append(existing_path)
    monkeypatch.setenv("PATH", os.pathsep.join(path_entries))

    if shutil.which("awk") is None:
        pytest.skip("awk is required for local derived-submit script tests.")

    # Provide sha256sum shim only if absent on the host.
    if shutil.which("sha256sum") is None:
        _write_tool(
            bin_dir,
            "sha256sum",
            f'exec {shlex.quote(_posix(Path(sys.executable)))} -c "import hashlib, sys; '
            'p=sys.argv[1]; print(hashlib.sha256(open(p,\'rb\').read()).hexdigest(), p)" "$1"\n',
        )

    _write_tool(
        bin_dir,
        "sbatch",
        'printf \'x\\n\' >> "$DFTW_COUNTER"\n'
        'if [ -n "${SBATCH_PARTITION+x}" ]; then printf \'polluted\\n\' > sbatch.polluted; fi\n'
        'n=$(cat "$DFTW_JOB_SEQ")\n'
        'n=$((n + 1))\n'
        'printf \'%s\\n\' "$n" > "$DFTW_JOB_SEQ"\n'
        'printf \'%s\\n\' "$n"\n',
    )
    _write_tool(
        bin_dir,
        "squeue",
        "exit 0\n",
    )
    _write_tool(
        bin_dir,
        "sacct",
        'printf \'%s|COMPLETED|0:0|dftw-test|%s\\n\' "${DFTW_FAKE_JOB_ID:-8001}" "$USER"\n',
    )

    monkeypatch.setenv("DFTW_COUNTER", _posix(counter))
    monkeypatch.setenv("DFTW_JOB_SEQ", _posix(job_seq))
    monkeypatch.setenv("SBATCH_PARTITION", "must-not-leak")

    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("login.example.test ssh-ed25519 AAAATEST\n", encoding="utf-8")
    profile = ComputeProfile(
        host="login.example.test",
        port=2222,
        user="researcher",
        known_hosts=known_hosts,
        remote_run_root=_posix(runs_dir),
        partition="compute",
        vasp_executable="/opt/vasp/6.5.0/bin/vasp_std",
        input_sets={"static": "/srv/dftw/inputs/static"},
        potcar_libraries={"paw_pbe": _posix(lib_dir)},
    )
    return {
        "runs_dir": runs_dir,
        "lib_dir": lib_dir,
        "counter": counter,
        "profile": profile,
    }


def _fake_outcar_with_energy(encut: float, energy: float) -> bytes:
    text = (
        " vasp.6.5.0 16Dec24 complex\n"
        f"   ENCUT  =  {encut:.1f} eV\n"
        "   NIONS =      2\n"
        "   NSW    =      0\n"
        "   IBRION =     -1\n"
        "   EDIFF  = 0.1E-05\n"
        "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        "  aborting loop because EDIFF is reached\n"
        "  FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        "  ---------------------------------------------------\n"
        f"  free  energy   TOTEN  =     {energy:.8f} eV\n\n"
        f"  energy  without entropy=    {energy:.8f}  energy(sigma->0) =    {energy:.8f}\n"
        " General timing and accounting informations for this job:\n"
        " Elapsed time (sec):        1.234\n"
    )
    return text.encode("utf-8")


def test_potcar_libraries_validation_public_redaction_and_digest_invariance(tmp_path: Path) -> None:
    config, _home, _output = _make_environment(tmp_path)
    profile = load_compute_config(config.home).profiles["site"]
    before_digest = config_digest(profile, "static")

    updated = profile.model_copy(update={"potcar_libraries": {"paw_pbe": "/opt/vasp/potpaw_PBE"}})
    assert config_digest(updated, "static") == before_digest
    assert derived_config_digest(updated, "paw_pbe") != before_digest

    projected = public_profile("site", updated)
    assert projected["potcar_libraries"] == ["paw_pbe"]
    assert "/opt/vasp/potpaw_PBE" not in json.dumps(projected)

    with pytest.raises(ValidationError):
        ComputeProfile.model_validate({**profile.model_dump(), "potcar_libraries": {"Bad Lib": "/opt/vasp"}})
    with pytest.raises(ValidationError):
        ComputeProfile.model_validate({**profile.model_dump(), "potcar_libraries": {"paw_pbe": "/opt/../bad"}})


@pytest.mark.subprocess
def test_local_check_potcar_and_submit_derived_metadata_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_local_site(tmp_path, monkeypatch)
    profile: ComputeProfile = env["profile"]
    lib_dir: Path = env["lib_dir"]
    runs_dir: Path = env["runs_dir"]
    counter: Path = env["counter"]
    adapter = _LocalSSH(profile)

    # 1. Valid multi-alias check returns exact metadata and zero body markers.
    checked = adapter.check_potcar(_posix(lib_dir), ["Ga_d", "As"])
    assert checked["ok"] is True and checked["library_ok"] is True
    rendered = json.dumps(checked)
    assert "SUPER_SECRET_POTCAR_BODY" not in rendered
    assert checked["aliases"]["Ga_d"]["sha256"] == hashlib.sha256(_GA_POTCAR_FULL).hexdigest()
    assert checked["aliases"]["Ga_d"]["enmax"] == 282.697
    assert checked["aliases"]["Ga_d"]["titel"] == "PAW_PBE Ga_d 06Jul2010"
    assert checked["aliases"]["As"]["titel"] == "PAW_PBE As 22Sep2009"

    # 2. Missing alias, bad metadata, symlink dir, symlink POTCAR, and overlapping lib dir fail cleanly.
    bad_alias = adapter.check_potcar(_posix(lib_dir), ["Ga_d", "Missing", "BadMeta"])
    assert bad_alias["ok"] is False
    assert bad_alias["aliases"]["Ga_d"]["status"] == "ok"
    assert bad_alias["aliases"]["Missing"] == {"status": "failed", "reason": "alias_missing"}
    assert bad_alias["aliases"]["BadMeta"] == {"status": "failed", "reason": "metadata_missing"}
    assert "NO_HEADER_BODY_SECRET" not in json.dumps(bad_alias)

    link_alias = lib_dir / "LinkAlias"
    link_pot_dir = lib_dir / "LinkPot"
    symlink_supported = False
    try:
        link_alias.symlink_to(lib_dir / "Ga_d", target_is_directory=True)
        link_pot_dir.mkdir()
        (link_pot_dir / "POTCAR").symlink_to(lib_dir / "Ga_d" / "POTCAR")
        symlink_supported = True
    except (OSError, NotImplementedError):
        pass
    if symlink_supported:
        assert adapter.check_potcar(_posix(lib_dir), ["LinkAlias"])["aliases"]["LinkAlias"]["status"] == "failed"
        assert adapter.check_potcar(_posix(lib_dir), ["LinkPot"])["aliases"]["LinkPot"]["status"] == "failed"

    with pytest.raises(WorkbenchError):
        adapter.check_potcar(_posix(runs_dir), ["Ga_d"])

    # 3. submit_derived assembles POTCAR in exact sequence (including repeats), scrubs SBATCH_*, and recovers.
    incar = b"SYSTEM = test\nENCUT = 400.0\n"
    poscar = b"gaas\n1.0\n1 0 0\n0 1 0\n0 0 1\nGa As Ga\n1 1 1\nDirect\n0 0 0\n0.25 0.25 0.25\n0.5 0.5 0.5\n"
    kpoints = b"k\n0\nGamma\n4 4 4\n0 0 0\n"
    script = b"#!/bin/bash\n#SBATCH --job-name=dftw-test\necho hi\n"

    receipt = adapter.submit_derived(RUN_ID, _posix(lib_dir), ["Ga_d", "As", "Ga_d"], incar, poscar, kpoints, script)
    assert receipt["job_id"] == "8001"
    run_dir = runs_dir / RUN_ID
    assert (run_dir / "INCAR").read_bytes() == incar
    assert (run_dir / "POSCAR").read_bytes() == poscar
    assert (run_dir / "KPOINTS").read_bytes() == kpoints
    assert (run_dir / "job.sh").read_bytes() == script
    expected_potcar = _GA_POTCAR_FULL + _AS_POTCAR_FULL + _GA_POTCAR_FULL
    assert (run_dir / "POTCAR").read_bytes() == expected_potcar
    assert not (run_dir / "sbatch.polluted").exists()
    assert counter.read_text(encoding="utf-8").splitlines() == ["x"]

    meta = receipt["potcar_metadata"]
    assert meta["potcar_sha256"] == hashlib.sha256(expected_potcar).hexdigest()
    assert [seg["alias"] for seg in meta["segments"]] == ["Ga_d", "As", "Ga_d"]
    assert "SUPER_SECRET_POTCAR_BODY" not in json.dumps(receipt)
    assert adapter.recover(RUN_ID) == {"job_id": "8001", "cluster": None}

    # 4. Existing run_dir and symlink POTCAR abort before sbatch.
    with pytest.raises(WorkbenchError):
        adapter.submit_derived(RUN_ID, _posix(lib_dir), ["Ga_d"], incar, poscar, kpoints, script)
    if symlink_supported:
        with pytest.raises(WorkbenchError):
            adapter.submit_derived(OTHER_RUN_ID, _posix(lib_dir), ["LinkPot"], incar, poscar, kpoints, script)
        assert not (runs_dir / OTHER_RUN_ID).exists()
    assert counter.read_text(encoding="utf-8").splitlines() == ["x"]


@pytest.mark.subprocess
def test_closed_loop_derived_inputs_to_batch_slurm_and_scan_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup_local_site(tmp_path, monkeypatch)
    profile: ComputeProfile = env["profile"]
    config, _home, _output = _make_environment(tmp_path)
    config.set_enabled_plugins(["vasp", "convergence", "compute_jobs"])
    save_compute_config(
        config.home,
        ComputeConfig(profiles={"cluster": profile}),
        expected_revision=load_compute_config_snapshot(config.home).revision,
    )

    paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="Closed loop", inbox_root=tmp_path / "inboxes")
    inbox = Path(paths["inbox_path"])
    _write_poscar(inbox, "gaas")

    # Step 1: Prepare & approve derived_inputs 3-point ENCUT scan, but verify unarchived blocks prepare_derived_plans.
    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-encut-loop",
        source_calculation_path="gaas",
        calculation_type="static",
        scan_mode="encut",
        encut_values_ev=[350.0, 450.0, 550.0],
        kmesh=[4, 4, 4],
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name, expected_spec_sha256=prep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name=spec.task_name)

    res_spec = {"nodes": 1, "mpi_ranks": 4, "threads_per_rank": 1, "memory_mib_per_node": 4096, "walltime_min": 30}
    service = ComputeService(config, adapter_factory=lambda p: _LocalSSH(p))
    with pytest.raises(WorkbenchError) as exc_unarchived:
        service.prepare_derived_plans(
            workspace_id=WORKSPACE_ID,
            task_name=spec.task_name,
            profile_id="cluster",
            potcar_library_id="paw_pbe",
            resources=res_spec,
        )
    assert exc_unarchived.value.code == ErrorCode.WORKFLOW_APPROVAL_REQUIRED

    # Review input_review -> archived.
    review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name=spec.task_name,
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="Verified ENCUT scan inputs.",
    )

    # Check remote POTCAR library metadata first.
    pot_check = service.check_potcar("cluster", "paw_pbe", ["Ga_d", "As"])
    assert pot_check["ok"] is True

    # Prepare 3 schema-4.0 compute plans.
    batch = service.prepare_derived_plans(
        workspace_id=WORKSPACE_ID,
        task_name=spec.task_name,
        profile_id="cluster",
        potcar_library_id="paw_pbe",
        resources=res_spec,
        result_set="basic",
    )
    run_ids: list[str] = batch["run_ids"]
    assert len(run_ids) == 3

    # Verify approval preview exposes derived binding and approve all 3.
    for rid in run_ids:
        preview = service.approval_preview(rid)
        assert preview["schema_version"] == "4.0"
        assert preview["derived_input"]["ordered_potcar_sequence"] == ["Ga_d", "As"]
        service.approve(rid, expected_plan_sha256=preview["plan_sha256"], expected_script_sha256=preview["script_sha256"])

    # Tampering derived INCAR blocks submit BEFORE SSH or ledger claim.
    first_rid = run_ids[0]
    first_plan = load_plan(config.security.output_root, first_rid).plan
    assert first_plan.derived_input is not None
    first_im_path = (
        Path(paths["runs_path"])
        / spec.task_name
        / Path(*first_plan.derived_input.input_manifest_relative_path.split("/"))
    )
    first_incar_path = first_im_path.parent / "INCAR"
    saved_incar = first_incar_path.read_bytes()
    first_incar_path.write_bytes(saved_incar + b"# tampered\n")
    with pytest.raises(WorkbenchError) as exc_tampered:
        service.submit(first_rid)
    assert exc_tampered.value.code == ErrorCode.COMPUTE_PLAN_CHANGED
    assert env["counter"].read_bytes() == b""
    first_incar_path.write_bytes(saved_incar)

    # Submit all 3 through real local POSIX shell script.
    energies = {350.0: -10.000, 450.0: -10.001, 550.0: -10.0012}
    for rid, encut in zip(run_ids, (350.0, 450.0, 550.0), strict=True):
        submitted = service.submit(rid)
        assert submitted["state"] == "submitted"
        assert [s["alias"] for s in submitted["potcar_metadata"]["segments"]] == ["Ga_d", "As"]
        assert "SUPER_SECRET_POTCAR_BODY" not in json.dumps(submitted)
        # Transition ledger to completed and stage synthetic outputs for fetch via adapter wrapper.
        job = service.ledger.get_job(rid)
        assert job is not None and job.receipt is not None
        service.ledger.update_status(rid, "completed", "COMPLETED", "0:0", utc_now())
        files = _complete_files(first_plan.result_files)
        files["OUTCAR"] = _fake_outcar_with_energy(encut, energies[encut])
        fetch_root = env["runs_dir"] / rid
        for name, data in files.items():
            if name in {"INCAR", "POSCAR", "KPOINTS"}:
                # Keep real derived inputs on disk for OUTCAR-compatible check? Overwrite only OUTCAR.
                continue
            (fetch_root / name).write_bytes(data)
        fetched = service.fetch(rid)
        assert fetched["schema_version"] == "4.0"
        assert fetched["result_set"] == "basic"
        assert fetched["potcar_metadata"]["potcar_sha256"] == submitted["potcar_metadata"]["potcar_sha256"]
        manifest_file = config.security.output_root / fetched["manifest_path"]
        rm = ResultManifest.model_validate_json(manifest_file.read_bytes())
        assert rm.schema_version == "4.0" and rm.potcar_metadata is not None

    # compute_jobs.status works with schema-4.0 derived_config_digest.
    rt = Runtime(config)
    cj_status = rt.call("compute_jobs.status", {"run_id": first_rid}).to_jsonable()
    assert cj_status["status"] == "ok"
    assert cj_status["data"]["schema_version"] == "4.0"
    assert cj_status["data"]["config_matches_plan"] is True

    # analyze-scan + report + verify-scan-report --verify-inputs.
    analysis = analyze_scan(
        config,
        run_ids,
        {"scan_type": "encut", "energy_tolerance_mev_per_atom": 1.0, "energy_quantity": "energy_sigma_to_zero_eV"},
        report_name="gaas-derived-encut",
    )
    assert analysis.status.value in {"ok", "partial", "unknown"}
    verified_report = verify_scan_report(config, "gaas-derived-encut", verify_inputs=True)
    assert verified_report["input_archives"] == "verified"

    # Link all 3 verified schema-4.0 runs into a single downstream workflow task (draft -> fetched -> fetched).
    downstream = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="downstream-link",
        relax_path="gaas",
        static_path="gaas2",
    )
    prepare_workflow(config, spec=downstream)
    linked: dict[str, Any] = {}
    for rid in run_ids:
        linked = link_compute_run(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="downstream-link",
            run_id=rid,
            compute_service=service,
        )
    assert len(linked["linked_compute_runs"]) == 3
    assert [item["run_id"] for item in linked["linked_compute_runs"]] == run_ids
    assert all(item["schema_version"] == "4.0" for item in linked["linked_compute_runs"])
    verified_downstream = verify_workflow_task(config, WORKSPACE_ID, "downstream-link")
    assert verified_downstream["verified"] is True
    assert verified_downstream["state"] == "fetched"
    assert verified_downstream["events_verified"] == 4
    assert (plans_root(config.security.output_root) / first_rid / "plan.json").is_file()


@pytest.mark.subprocess
def test_compute_prepare_derived_cli_subprocess(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cfg_path = home / "config.toml"
    home.mkdir()
    config = Config.load(home=home, config_path=cfg_path)
    config.ensure_home()
    known_hosts = tmp_path / "known_hosts"
    known_hosts.write_text("login.example.test ssh-ed25519 AAAATEST\n", encoding="utf-8")
    save_compute_config(
        home,
        ComputeConfig(
            profiles={
                "cluster": ComputeProfile(
                    host="login.example.test",
                    user="alice",
                    known_hosts=known_hosts,
                    remote_run_root="/srv/dftw/runs",
                    partition="compute",
                    vasp_executable="/opt/vasp/vasp_std",
                    potcar_libraries={"paw_pbe": "/opt/vasp/potpaw_PBE"},
                )
            }
        ),
        expected_revision=None,
    )
    _paths = init_user_workspace(config, workspace_id=WORKSPACE_ID, name="CLI", inbox_root=tmp_path / "inboxes")
    _write_poscar(Path(_paths["inbox_path"]), "gaas")

    spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_ID,
        task_name="cli-batch",
        source_calculation_path="gaas",
        potcar_aliases={"Ga": "Ga_d", "As": "As"},
    )
    prep = prepare_workflow(config, spec=spec)
    approve_workflow(config, workspace_id=WORKSPACE_ID, task_name="cli-batch", expected_spec_sha256=prep["spec_sha256"])
    run_workflow(config, workspace_id=WORKSPACE_ID, task_name="cli-batch")
    review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="cli-batch",
        gate=JudgmentGate.input_review,
        decision=ReviewDecision.approved,
        note="CLI approved.",
    )

    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(home)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(home),
            "--config",
            str(cfg_path),
            "--json",
            "compute",
            "prepare-derived",
            WORKSPACE_ID,
            "--task",
            "cli-batch",
            "--profile",
            "cluster",
            "--potcar-library",
            "paw_pbe",
            "--nodes",
            "1",
            "--mpi-ranks",
            "4",
            "--threads-per-rank",
            "1",
            "--memory-mib-per-node",
            "4096",
            "--walltime-min",
            "30",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert len(payload["plans"]) == 1
    assert payload["plans"][0]["schema_version"] == "4.0"
