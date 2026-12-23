from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.runtime import Runtime

_REAL_SUBPROCESS_RUN = subprocess.run


@pytest.fixture
def sumo_runtime(config: Config, tmp_path: Path):
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    calc = tmp_path / "source"
    calc.mkdir()
    for name in ("vasprun.xml", "OUTCAR", "KPOINTS"):
        (calc / name).write_text("private synthetic input", encoding="utf-8")
    runtime.workspaces.add(name="source", path=calc, workspace_id="source")
    return runtime


def explicit_params(**kwargs):
    return {
        "workspace_id": "source",
        "dos_path": ".",
        "plot_types": ["dos"],
        "energy_reference": "explicit",
        "energy_zero_ev": 1.5,
        **kwargs,
    }


def test_sumo_lifecycle_without_importing_optional_backend(config):
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    assert not runtime.plugin_errors
    assert {t["name"] for t in runtime.list_tools()} >= {"sumo_plot", "sumo_validate"}
    config.set_enabled_plugins([])
    assert "sumo_plot" not in {t["name"] for t in Runtime(config).list_tools()}


@pytest.mark.parametrize(
    "change",
    [
        {"plot_types": ["dos", "dos"]},
        {"formats": ["png", "png"]},
        {"plot_types": ["phonon"]},
        {"python": "arbitrary.py"},
        {"energy_min_ev": 2, "energy_max_ev": 1},
        {"energy_zero_ev": float("nan")},
        {"run_id": "../escape"},
        {"dos_path": "../escape"},
        {"dos_path": "C:/secret"},
        {"energy_reference": "scf_fermi"},
        {"plot_types": ["band_dos"]},
    ],
)
def test_invalid_requests_never_launch_worker(sumo_runtime, monkeypatch, change):
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid request launched the backend")

    monkeypatch.setattr(subprocess, "run", forbidden)
    result = sumo_runtime.call("sumo.plot", explicit_params(**change))
    assert result.status.value == "invalid"


def test_output_must_not_be_inside_raw_calculation(config, tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "vasprun.xml").write_text("private raw XML", encoding="utf-8")
    config.raw["security"]["output_root"] = str(raw / "plots")
    config.raw["core"]["enabled_plugins"] = ["sumo"]
    config.save()
    runtime = Runtime(Config.load(home=config.home))
    runtime.workspaces.add(name="source", path=raw, workspace_id="source")
    result = runtime.call("sumo.plot", explicit_params())
    assert result.errors[0].code == "PATH_OUTSIDE_WORKSPACE"
    assert not (raw / "plots").exists()


def test_existing_empty_run_is_not_reused(sumo_runtime):
    run = sumo_runtime.config.security.output_root / "plots" / "existing"
    run.mkdir(parents=True)
    result = sumo_runtime.call("sumo.plot", explicit_params(run_id="existing"))
    assert result.errors[0].code == "OUTPUT_EXISTS"


def test_worker_timeout_cleans_snapshots_and_leaves_sources_unchanged(sumo_runtime, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    result = sumo_runtime.call("sumo.plot", explicit_params(run_id="timeout"))
    assert result.errors[0].code == "PLOT_TIMEOUT"
    run = sumo_runtime.config.security.output_root / "plots" / "timeout"
    assert not (run / "manifest.json").exists()
    assert not (run / ".inputs").exists()
    assert not (run / ".request.json").exists()
    assert (sumo_runtime.workspaces.get("source").root / "vasprun.xml").read_text() == "private synthetic input"


def test_worker_failure_does_not_expose_stdout_or_traceback(sumo_runtime, monkeypatch):
    def failed(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, b"POTCAR private body", b"Traceback: secret token")

    monkeypatch.setattr(subprocess, "run", failed)
    result = sumo_runtime.call("sumo.plot", explicit_params())
    assert result.errors[0].code == "PLOT_BACKEND_FAILED"
    assert "secret" not in result.model_dump_json()
    assert "private" not in result.model_dump_json()


def _worker_environment(evidence_dir: Path) -> tuple[dict[str, str], dict[str, str]]:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    home = evidence_dir / "home"
    temp = evidence_dir / "temp"
    mpl = evidence_dir / "mpl"
    for directory in (home, temp, mpl):
        directory.mkdir(exist_ok=True)
    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env.pop("DFTW_PRIVATE_GAAS_ROOT", None)
    env.pop("DFTW_SUMO_PYTHON", None)
    env.update(
        {
            "DFTW_HOME": str(home),
            "TEMP": str(temp),
            "TMP": str(temp),
            "MPLCONFIGDIR": str(mpl),
            "MPLBACKEND": "Agg",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    report = {key: env.get(key, "") for key in ("DFTW_HOME", "DFTW_CONFIG", "DFTW_PRIVATE_GAAS_ROOT", "DFTW_SUMO_PYTHON", "TEMP", "TMP", "MPLCONFIGDIR", "MPLBACKEND")}
    return env, report


def _record_worker_capture(
    evidence_dir: Path,
    args: list[str],
    cwd: Path,
    env_report: dict[str, str],
    completed: subprocess.CompletedProcess,
    *,
    request_path: Path | None = None,
    wrapper_path: Path | None = None,
) -> None:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = evidence_dir / "stdout.bin"
    stderr_path = evidence_dir / "stderr.bin"
    stdout_path.write_bytes(completed.stdout)
    stderr_path.write_bytes(completed.stderr)
    files = {}
    for name, path in (("stdout", stdout_path), ("stderr", stderr_path)):
        payload = path.read_bytes()
        files[name] = {"path": str(path), "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
    request_info = None
    if request_path is not None:
        request_info = {"path": str(request_path), "exists": request_path.is_file()}
        if request_path.is_file():
            payload = request_path.read_bytes()
            request_copy = evidence_dir / "request.input.json"
            request_copy.write_bytes(payload)
            request_info.update({"capture": str(request_copy), "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})
    if wrapper_path is not None:
        wrapper_bytes = wrapper_path.read_bytes()
        files["wrapper"] = {"path": str(wrapper_path), "bytes": len(wrapper_bytes), "sha256": hashlib.sha256(wrapper_bytes).hexdigest()}
    report = {
        "argv": args,
        "cwd": str(cwd),
        "exit_code": completed.returncode,
        "environment": env_report,
        "request": request_info,
        "files": files,
    }
    (evidence_dir / "command-result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _run_sumo_worker(
    worker: Path,
    cwd: Path,
    request_path: Path,
    *,
    evidence_dir: Path | None = None,
    site_isolated: bool = False,
    wrapper_path: Path | None = None,
    mode: str | None = None,
) -> subprocess.CompletedProcess:
    evidence_root = evidence_dir or cwd / ".worker-capture"
    env, env_report = _worker_environment(evidence_root)
    args = [sys.executable, "-I"]
    if site_isolated:
        args.append("-S")
    if wrapper_path is None:
        args.extend([str(worker), str(request_path)])
    else:
        args.extend([str(wrapper_path), str(worker), mode or "", str(request_path)])
    completed = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    _record_worker_capture(evidence_root, args, cwd, env_report, completed, request_path=request_path, wrapper_path=wrapper_path)
    return completed


def _run_sumo_probe(worker: Path, cwd: Path, evidence_dir: Path, *, mode: str | None = None) -> subprocess.CompletedProcess:
    env, env_report = _worker_environment(evidence_dir)
    wrapper_path = None
    if mode is None:
        args = [sys.executable, "-I", str(worker), "--probe"]
    else:
        wrapper_path = evidence_dir / "probe-injection.py"
        wrapper_path.write_text(_probe_wrapper_source(), encoding="utf-8")
        args = [sys.executable, "-I", str(wrapper_path), str(worker), mode]
    completed = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=60, check=False)
    _record_worker_capture(evidence_dir, args, cwd, env_report, completed, wrapper_path=wrapper_path)
    return completed


def _probe_wrapper_source() -> str:
    return r"""import importlib.machinery
import importlib.util
import sys
from pathlib import Path

worker_path = sys.argv[1]
mode = sys.argv[2]
spec = importlib.util.spec_from_file_location("worker_probe_fixture", worker_path)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
original = importlib.util.spec_from_file_location

class ProbeLoader:
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        if mode == "probe-call":
            def probe():
                raise RuntimeError("PROBE_TOKEN_CANARY " + str(Path(worker_path).resolve()))
        elif mode == "probe-systemexit-call":
            def probe():
                raise SystemExit("PROBE_TOKEN_CANARY " + str(Path(worker_path).resolve()))
        else:
            def probe():
                return {"available": True, "bad": object()}
        module.probe = probe

class TypedLoader:
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        class OperationFailure(Exception):
            def __init__(self):
                self.code = "CALCULATION_INVALID"
                self.reason_code = "reason_secret_canary"
        module.OperationFailure = OperationFailure
        def run(request):
            raise OperationFailure()
        module.run = run

def injected(name, path, *args, **kwargs):
    if name == "dftw_sumo_worker.operations_worker":
        if mode == "probe-load":
            raise OSError("PROBE_TOKEN_CANARY " + str(Path(path).resolve()))
        if mode == "probe-systemexit-load":
            raise SystemExit("PROBE_TOKEN_CANARY " + str(Path(path).resolve()))
        if mode in {"probe-call", "probe-systemexit-call", "probe-serialize"}:
            return importlib.machinery.ModuleSpec(name, ProbeLoader())
        if mode == "typed-reason":
            return importlib.machinery.ModuleSpec(name, TypedLoader())
    return original(name, path, *args, **kwargs)

importlib.util.spec_from_file_location = injected
if mode.startswith("probe-"):
    sys.argv = [worker_path, "--probe"]
else:
    sys.argv = [worker_path, sys.argv[3]]
raise SystemExit(worker.main())
"""


@pytest.mark.subprocess
def test_worker_request_and_result_io_failures_are_silent(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    canaries = ("SUMO_REQUEST_PATH_CANARY", "SUMO_TOKEN_CANARY", "SUMO_BODY_CANARY")

    def write_request(case: Path, output_root: Path) -> Path:
        case.mkdir(parents=True)
        request_path = case / "request.json"
        request_path.write_text(
            json.dumps(
                {
                    "input_root": str(case / "inputs"),
                    "output_root": str(output_root),
                    "parameters": {"plot_types": []},
                }
            ),
            encoding="utf-8",
        )
        return request_path

    missing_output = tmp_path / "missing-output"
    missing_request = write_request(tmp_path / "missing-output-case", missing_output)
    completed = _run_sumo_worker(worker, tmp_path, missing_request, evidence_dir=tmp_path / "captures" / "missing-output")
    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""
    assert not (missing_output / ".result.json").exists()

    existing_output = tmp_path / "existing-output"
    existing_output.mkdir()
    existing_result = existing_output / ".result.json"
    original = b'{"marker":"SUMO_NO_OVERWRITE_CANARY"}\n'
    existing_result.write_bytes(original)
    completed = _run_sumo_worker(
        worker,
        tmp_path,
        write_request(tmp_path / "existing-output-case", existing_output),
        evidence_dir=tmp_path / "captures" / "existing-output",
    )
    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""
    assert existing_result.read_bytes() == original

    blocked_output = tmp_path / "blocked-output"
    blocked_output.write_text("SUMO_BLOCKER_CANARY", encoding="utf-8")
    completed = _run_sumo_worker(
        worker,
        tmp_path,
        write_request(tmp_path / "blocked-output-case", blocked_output),
        evidence_dir=tmp_path / "captures" / "blocked-output",
    )
    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""

    missing_request = tmp_path / "SUMO_REQUEST_PATH_CANARY" / "missing.json"
    completed = _run_sumo_worker(worker, tmp_path, missing_request, evidence_dir=tmp_path / "captures" / "missing-request")
    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""
    assert canaries[0].encode() not in completed.stdout + completed.stderr

    invalid_case = tmp_path / "invalid-request"
    invalid_case.mkdir()
    invalid_request = invalid_case / "SUMO_REQUEST_PATH_CANARY.json"
    invalid_request.write_bytes(b'{"token":"SUMO_TOKEN_CANARY","body":"SUMO_BODY_CANARY",broken}')
    completed = _run_sumo_worker(worker, tmp_path, invalid_request, evidence_dir=tmp_path / "captures" / "invalid-request")
    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""
    assert all(value.encode() not in completed.stdout + completed.stderr for value in canaries)


@pytest.mark.subprocess
def test_worker_missing_optional_backend_writes_fixed_result(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    run = tmp_path / "valid-unavailable-backend"
    run.mkdir()
    inputs = run / ".inputs"
    inputs.mkdir()
    request = {
        "input_root": str(inputs),
        "output_root": str(run),
        "parameters": {
            "plot_types": ["dos"],
            "energy_reference": "explicit",
            "energy_zero_ev": 0.0,
            "energy_min_ev": -4.0,
            "energy_max_ev": 4.0,
            "formats": ["png"],
            "style": "color",
        },
    }
    request_path = run / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    completed = _run_sumo_worker(worker, run, request_path, evidence_dir=tmp_path / "captures" / "optional-backend", site_isolated=True)
    result_path = run / ".result.json"
    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""
    assert json.loads(result_path.read_text(encoding="utf-8")) == {
        "ok": False,
        "error": "PLOT_BACKEND_UNAVAILABLE",
    }


@pytest.mark.subprocess
def test_parent_audits_result_write_failure_with_fixed_error(sumo_runtime, monkeypatch, tmp_path: Path) -> None:
    real_run = subprocess.run
    process_output: list[tuple[int, bytes, bytes]] = []

    def block_result_write(args, **kwargs):
        result_path = Path(kwargs["cwd"]) / ".result.json"
        result_path.mkdir()
        try:
            completed = real_run(args, **kwargs)
        finally:
            result_path.rmdir()
        process_output.append((completed.returncode, completed.stdout, completed.stderr))
        (tmp_path / "worker.stdout.bin").write_bytes(completed.stdout)
        (tmp_path / "worker.stderr.bin").write_bytes(completed.stderr)
        return completed

    monkeypatch.setattr(subprocess, "run", block_result_write)
    result = sumo_runtime.call("sumo.plot", explicit_params(run_id="worker-write-blocked"))
    captured = result.errors[0]
    assert captured.code == "PLOT_BACKEND_FAILED"
    assert captured.details["event_id"]
    assert process_output == [(1, b"", b"")]
    audit_bytes = sumo_runtime.audit.path.read_bytes()
    records = [json.loads(line) for line in audit_bytes.decode("utf-8").splitlines()]
    matches = [
        record.get("command") == "sumo.plot"
        and record.get("error_code") == "PLOT_BACKEND_FAILED"
        and record.get("event_id") == captured.details["event_id"]
        for record in records
    ]
    assert any(matches)
    assert b"Traceback" not in audit_bytes
    assert b"worker.py" not in audit_bytes


def test_validate_detects_tamper_missing_output_and_path_escape(sumo_runtime):
    root = sumo_runtime.config.security.output_root
    run = root / "plots" / "fixture"
    run.mkdir(parents=True)
    (run / "data.csv").write_text("energy,dos\n0,2\n1,3\n", encoding="utf-8")
    (run / "plot.json").write_text("{}", encoding="utf-8")
    (run / "validation.json").write_text('{"numeric_readback":true}', encoding="utf-8")
    files = []
    for path in run.iterdir():
        files.append(
            {
                "relative_path": path.relative_to(root).as_posix(),
                "size_bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    manifest = {
        "schema_version": "1.0",
        "kind": "sumo.plot",
        "status": "partial",
        "output_files": files,
        "validation_path": "plots/fixture/validation.json",
    }
    marker = run / "manifest.json"
    marker.write_text(json.dumps(manifest), encoding="utf-8")
    assert sumo_runtime.call("sumo.validate", {"manifest_path": "plots/fixture/manifest.json"}).data["verified"]
    (run / "data.csv").write_text("energy,dos\n0,9\n1,3\n", encoding="utf-8")
    assert not sumo_runtime.call("sumo.validate", {"manifest_path": "plots/fixture/manifest.json"}).data["verified"]
    (run / "data.csv").unlink()
    assert not sumo_runtime.call("sumo.validate", {"manifest_path": "plots/fixture/manifest.json"}).data["verified"]
    (run / "validation.json").unlink()
    assert not sumo_runtime.call("sumo.validate", {"manifest_path": "plots/fixture/manifest.json"}).data["verified"]
    files[0]["relative_path"] = "../outside"
    marker.write_text(json.dumps(manifest), encoding="utf-8")
    assert (
        sumo_runtime.call("sumo.validate", {"manifest_path": "plots/fixture/manifest.json"}).status.value == "invalid"
    )


def test_legacy_worker_reads_xml_observations_before_checking_convergence(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from dft_workbench.plugins.sumo import worker

    outputs = pytest.importorskip("pymatgen.io.vasp.outputs")
    pytest.importorskip("matplotlib")
    monkeypatch.setattr(outputs, "BSVasprun", lambda *a, **kw: SimpleNamespace(parameters={"NELM": 1}))
    monkeypatch.setitem(sys.modules, "sumo.electronic_structure.dos", SimpleNamespace(get_pdos=None))
    monkeypatch.setitem(sys.modules, "sumo.plotting.bs_plotter", SimpleNamespace(SBSPlotter=None))
    monkeypatch.setitem(sys.modules, "sumo.plotting.dos_plotter", SimpleNamespace(SDOSPlotter=None))
    band = tmp_path / "band"
    band.mkdir()
    (band / "vasprun.xml").write_text(
        "<modeling><generator><i name='version'>6.5.0</i></generator>"
        "<calculation><scstep/></calculation></modeling>", encoding="utf-8",
    )
    request = {"input_root": str(tmp_path), "output_root": str(tmp_path),
               "parameters": {"plot_types": ["band"], "energy_min_ev": -2, "energy_max_ev": 2}}
    with pytest.raises(worker.InvalidCalculation, match="Band electronic iteration limit reached"):
        worker.render(request)


@pytest.mark.external_backend
@pytest.mark.subprocess
@pytest.mark.skipif(
    not os.environ.get("DFTW_PRIVATE_GAAS_ROOT") or not os.environ.get("DFTW_SUMO_PYTHON"),
    reason="opt-in local GaAs/Sumo backend required",
)
def test_real_gaas_all_five_plots_and_original_zero(config):
    config.raw["plugins"]["sumo"] = {"python_executable": os.environ["DFTW_SUMO_PYTHON"]}
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    runtime.workspaces.add(name="GaAs", path=os.environ["DFTW_PRIVATE_GAAS_ROOT"], workspace_id="gaas")
    result = runtime.call(
        "sumo.plot",
        {
            "workspace_id": "gaas",
            "band_path": "7-band",
            "dos_path": "6-dos",
            "scf_path": "5-scf",
            "plot_types": ["band", "dos", "element_pdos", "orbital_pdos", "band_dos"],
        },
    )
    assert result.status.value == "partial", result.model_dump_json()
    assert result.data["verified"]
    assert result.data["science"]["energy_reference"]["value_eV"] == pytest.approx(2.3218867307, abs=1e-9)
    assert result.data["science"]["band_gap_sampled_eV"] == pytest.approx(0.156)
    assert result.data["science"]["band_path"]["labels"] == ["L", "Γ", "X", "W", "K", "Γ"]
    assert len([p for p in result.data["files"] if p.endswith(".png")]) == 5
    manifest = runtime.config.security.output_root / result.data["manifest_path"]
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    assert metadata["source_hashes_unchanged"]
    assert all(Path(s["relative_path"]).name in {"vasprun.xml", "OUTCAR", "KPOINTS"} for s in metadata["source_files"])
    assert not (manifest.parent / ".inputs").exists()
    # Compare against the separately reviewed pre-integration extraction, when present.
    previous = Path(__file__).parents[1] / "output/gaas-sumo-reviewed-20261109/data/band_structure_sumo_unique.csv"
    if previous.exists():
        import csv

        with previous.open(encoding="utf-8") as fh:
            old = list(csv.reader(fh))
        with (manifest.parent / "data/bands.csv").open(encoding="utf-8") as fh:
            new = list(csv.reader(fh))
        assert len(old) >= 97
        assert len(new[0]) == 34  # branch + distance + 32 bands
        from pymatgen.electronic_structure.core import Spin
        from pymatgen.io.vasp.outputs import BSVasprun

        original = BSVasprun(
            Path(os.environ["DFTW_PRIVATE_GAAS_ROOT"]) / "7-band/vasprun.xml", parse_potcar_file=False
        ).get_band_structure(line_mode=True, efermi=2.3218867307)
        boundaries = result.data["science"]["band_path"]["distance"]
        for row in new[1:]:
            distance, energies = float(row[1]), [float(x) for x in row[2:]]
            # Preserve both raw samples at duplicate endpoints; the old 96-row table kept only one.
            raw_indices = [i for i, d in enumerate(original.distance) if abs(d - distance) < 1e-7]
            assert any(
                max(abs(original.bands[Spin.up][j, i] - 2.3218867307 - e) for j, e in enumerate(energies)) < 1e-7
                for i in raw_indices
            )
            if any(abs(distance - d) < 1e-7 for d in boundaries):
                continue
            candidates = [r for r in old[1:] if abs(float(r[0]) - distance) < 1e-7]
            assert any(max(abs(float(a) - b) for a, b in zip(r[1:], energies, strict=True)) < 1e-7 for r in candidates)
    checked = runtime.call_mcp_tool("sumo_validate", {"manifest_path": result.data["manifest_path"]})
    assert checked.data["verified"]


@pytest.mark.subprocess
def test_validation_interface_parity(config):
    config.set_enabled_plugins(["sumo"])
    runtime = Runtime(config)
    params = {"manifest_path": "../outside"}
    api = runtime.call("sumo.validate", params).to_jsonable()
    mcp = runtime.call_mcp_tool("sumo_validate", params).to_jsonable()
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(config.home),
            "--json",
            "call",
            "sumo.validate",
            "--params",
            json.dumps(params),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    cli = json.loads(completed.stdout)
    event_ids = [
        envelope["errors"][0]["details"]["event_id"]
        for envelope in (api, mcp, cli)
    ]
    assert all(event_ids)
    assert len(set(event_ids)) == len(event_ids)

    def without_event_ids(envelope):
        normalized = json.loads(json.dumps(envelope))
        for error in normalized.get("errors", []):
            error.get("details", {}).pop("event_id", None)
        return normalized

    assert without_event_ids(cli) == without_event_ids(api) == without_event_ids(mcp)
@pytest.mark.subprocess
def test_probe_child_load_call_and_serialization_failures_are_fixed(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    expected = {"available": False, "reason_code": "backend_probe_failed", "operations": {}}
    for mode in (
        "probe-load",
        "probe-systemexit-load",
        "probe-call",
        "probe-systemexit-call",
        "probe-serialize",
    ):
        capture = tmp_path / "captures" / mode
        completed = _run_sumo_probe(worker, tmp_path, capture, mode=mode)
        assert completed.returncode == 1
        assert json.loads(completed.stdout) == expected
        assert completed.stderr == b""
        output = completed.stdout + completed.stderr
        assert b"Traceback" not in output
        assert str(worker).encode() not in output
        assert b"PROBE_TOKEN_CANARY" not in output
        assert b"reason_secret_canary" not in output


def test_probe_does_not_swallow_keyboard_interrupt(monkeypatch) -> None:
    import importlib.util
    from types import SimpleNamespace

    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    spec = importlib.util.spec_from_file_location("sumo_worker_keyboard_interrupt_test", worker)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def load_sibling(name):
        if name == "diagnostics":
            return SimpleNamespace(sanitize_probe_payload=lambda value: value)

        def probe():
            raise KeyboardInterrupt()

        return SimpleNamespace(probe=probe)

    monkeypatch.setattr(module, "_load_sibling", load_sibling)
    with pytest.raises(KeyboardInterrupt):
        module._probe()


@pytest.mark.subprocess
def test_normal_probe_child_emits_bounded_json_without_traceback(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    completed = _run_sumo_probe(worker, tmp_path, tmp_path / "captures" / "normal")
    assert completed.returncode == 0
    assert json.loads(completed.stdout)
    assert completed.stderr == b""
    assert b"Traceback" not in completed.stdout + completed.stderr
    assert str(worker).encode() not in completed.stdout + completed.stderr


def _validator_failure_wrapper_source() -> str:
    return r'''import importlib.util
import sys

worker_path, mode, request_path = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("worker_readback_fixture", worker_path)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
original_load = worker._load_sibling

def load_sibling(name):
    module = original_load(name)
    if name == "operations_worker":
        def bypass_backend(operation, parameters, inputs, output):
            if mode == "invalid-json":
                (output / "plot_data.json").write_text("{", encoding="utf-8")
                (output / "sumo_bandplot.pdf").write_bytes(
                    b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\nstartxref\n0\n%%EOF\n"
                )
        module._call = bypass_backend
    return module

worker._load_sibling = load_sibling
sys.argv = [worker_path, request_path]
raise SystemExit(worker.main())
'''


@pytest.mark.subprocess
@pytest.mark.parametrize(
    ("mode", "expected_reason"),
    (("empty", "plot_data_missing"), ("invalid-json", "artifact_readback_failed")),
)
def test_actual_worker_preserves_validator_failure_reasons(
    tmp_path: Path, mode: str, expected_reason: str
) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    case = tmp_path / mode
    output = case / "output"
    output.mkdir(parents=True)
    request_path = case / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "kind": "sumo.operation",
                "operation": "bandplot",
                "parameters": {},
                "inputs": {},
                "output_root": str(output),
            }
        ),
        encoding="utf-8",
    )
    wrapper = case / "worker-injection.py"
    wrapper.write_text(_validator_failure_wrapper_source(), encoding="utf-8")
    capture = tmp_path / "captures" / mode
    completed = _run_sumo_worker(
        worker,
        output,
        request_path,
        evidence_dir=capture,
        wrapper_path=wrapper,
        mode=mode,
    )

    assert completed.returncode == 1
    assert completed.stdout == completed.stderr == b""
    result_path = output / ".result.json"
    result_bytes = result_path.read_bytes()
    (capture / "worker-result.json").write_bytes(result_bytes)
    result = json.loads(result_bytes)
    assert result == {
        "ok": False,
        "error": "PLOT_VERIFICATION_FAILED",
        "reason_code": expected_reason,
    }
    assert b"Traceback" not in result_bytes
    assert b"READBACK_CANARY" not in result_bytes
    (capture / "worker-result-check.json").write_text(
        json.dumps(
            {
                "path": str(capture / "worker-result.json"),
                "bytes": len(result_bytes),
                "sha256": hashlib.sha256(result_bytes).hexdigest(),
                "expected": result,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


@pytest.mark.subprocess
def test_worker_ignores_foreign_and_unapproved_reason_codes(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    expected = {"ok": False, "error": "PLOT_BACKEND_FAILED", "reason_code": "upstream_operation_failed"}
    for mode in ("foreign-reason", "typed-reason"):
        case = tmp_path / mode
        case.mkdir()
        output = case / "output"
        output.mkdir()
        request_path = case / "request.json"
        request_path.write_text(
            json.dumps({"kind": "sumo.operation" if mode == "typed-reason" else "legacy", "output_root": str(output)}),
            encoding="utf-8",
        )
        wrapper = case / "worker-injection.py"
        wrapper.write_text(_reason_wrapper_source(), encoding="utf-8")
        capture = tmp_path / "captures" / mode
        completed = _run_sumo_worker(
            worker, case, request_path, evidence_dir=capture, wrapper_path=wrapper, mode=mode
        )
        assert completed.returncode == 1
        assert completed.stdout == completed.stderr == b""
        result = json.loads((output / ".result.json").read_text(encoding="utf-8"))
        assert result == expected
        assert b"reason_secret_canary" not in (output / ".result.json").read_bytes()


def _reason_wrapper_source() -> str:
    return r'''import importlib.util
import sys
worker_path = sys.argv[1]
mode = sys.argv[2]
request_path = sys.argv[3]
spec = importlib.util.spec_from_file_location("worker_reason_fixture", worker_path)
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
if mode == "foreign-reason":
    class ForeignError(Exception):
        code = "CALCULATION_INVALID"
        reason_code = "reason_secret_canary"
    def fail(request):
        raise ForeignError("reason_secret_canary /synthetic/path")
    worker.render = fail
else:
    original = importlib.util.spec_from_file_location
    class Loader:
        def create_module(self, spec):
            return None
        def exec_module(self, module):
            class OperationFailure(Exception):
                def __init__(self):
                    self.code = "CALCULATION_INVALID"
                    self.reason_code = "reason_secret_canary"
            module.OperationFailure = OperationFailure
            def run(request):
                raise OperationFailure()
            module.run = run
    def injected(name, path, *args, **kwargs):
        if name == "dftw_sumo_worker.operations_worker":
            return importlib.machinery.ModuleSpec(name, Loader())
        return original(name, path, *args, **kwargs)
    import importlib.machinery
    importlib.util.spec_from_file_location = injected
sys.argv = [worker_path, request_path]
raise SystemExit(worker.main())
'''


def test_parent_permanent_result_blocker_is_audited_internal_error(sumo_runtime, monkeypatch, capsys):
    def leave_directory_blocker(args, **kwargs):
        (Path(kwargs["cwd"]) / ".result.json").mkdir()
        return subprocess.CompletedProcess(args, 1, b"", b"")

    monkeypatch.setattr(subprocess, "run", leave_directory_blocker)
    result = sumo_runtime.call("sumo.plot", explicit_params(run_id="permanent-result-blocker"))
    captured = result.errors[0]
    assert captured.code == "INTERNAL_ERROR"
    assert captured.details["event_id"]
    run = sumo_runtime.config.security.output_root / "plots" / "permanent-result-blocker"
    assert (run / ".result.json").is_dir()
    captured_output = capsys.readouterr()
    assert captured_output.out == captured_output.err == ""
    records = [json.loads(line) for line in sumo_runtime.audit.path.read_bytes().splitlines()]
    assert any(
        record.get("command") == "sumo.plot"
        and record.get("error_code") == "INTERNAL_ERROR"
        and record.get("event_id") == captured.details["event_id"]
        for record in records
    )
    assert b"Traceback" not in sumo_runtime.audit.path.read_bytes()


def test_worker_checks_sumo_before_matplotlib_and_silences_font_cache_warning(monkeypatch) -> None:
    import importlib.util
    import logging

    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    spec = importlib.util.spec_from_file_location("sumo_worker_fast_fail_test", worker)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    logger = logging.getLogger("matplotlib.font_manager")
    previous_level = logger.level
    logger.setLevel(logging.NOTSET)
    calls: list[str] = []

    def fake_import(name: str):
        calls.append(name)
        raise ImportError("sumo missing")

    monkeypatch.setattr(module.importlib, "import_module", fake_import)
    try:
        with pytest.raises(ImportError, match="sumo missing"):
            module.render({"parameters": {}, "input_root": "", "output_root": ""})
        assert calls == ["sumo.electronic_structure.dos"]
        assert logger.level == logging.ERROR
    finally:
        logger.setLevel(previous_level)
