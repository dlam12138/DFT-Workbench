"""Installed-package smoke, run with ``python -I`` outside the source checkout."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import queue
import subprocess
import sys
import tempfile
import threading
from importlib import resources
from pathlib import Path


def smoke_pwscf(root: Path) -> None:
    """Check second-engine dispatch independently of all VASP plugins."""
    from dft_workbench import Workbench
    from dft_workbench.core.config import Config

    home = root / "pw-home"
    calculation = root / "pw-calc"
    calculation.mkdir()
    (calculation / "pw.out").write_text(
        "Program PWSCF v.7.3.1 starts on 12Dec2026\nnumber of atoms/cell = 1\n"
        "number of atomic types = 1\nSelf-consistent Calculation\niteration # 1 ecut=40 Ry beta=0.7\n"
        "End of self-consistent calculation\n! total energy = -1.25 Ry\n"
        "convergence has been achieved in 1 iteration\nJOB DONE.\n", encoding="utf-8",
    )
    config = Config.load(home=home, config_path=home / "config.toml")
    config.set_enabled_plugins(["qe"])
    workbench = Workbench(config)
    workbench.runtime.workspaces.add(name="synthetic", workspace_id="synthetic", path=calculation)
    assert {entry["name"] for entry in workbench.runtime.list_tools()} == {
        "core_echo", "qe_inspect_calculation", "qe_read_scf", "qe_read_forces",
    }
    result = workbench.call("qe.inspect_calculation", workspace_id="synthetic")
    assert result.status.value == "ok" and result.data["final_scf_energy_Ry"] == -1.25
    page = workbench.call("qe.read_scf", workspace_id="synthetic", view="iterations")
    assert page.status.value == "ok" and page.data["rows"][0]["marked_total"] is True
    forces = workbench.call("qe.read_forces", workspace_id="synthetic")
    assert forces.status.value == "unknown" and forces.data["rows"] == []


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    import mcp
    import pydantic
    import tomli_w

    import dft_workbench
    from dft_workbench import Workbench
    from dft_workbench.starter import RESOURCE_PATHS, load_resources

    version = importlib.metadata.version("dft-workbench")
    assert dft_workbench.__version__ == version
    module = Path(dft_workbench.__file__).resolve()
    assert module.is_relative_to(Path(sys.prefix).resolve()), (module, sys.prefix)
    assert not module.is_relative_to(args.repo.resolve())
    assert sys.prefix != sys.base_prefix
    assert sys.flags.isolated
    assert not any(Path(p).resolve().is_relative_to(args.repo.resolve()) for p in sys.path if p)
    for dependency in (mcp, pydantic, tomli_w):
        assert dependency.__file__ and Path(dependency.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    assert "include-system-site-packages = false" in (Path(sys.prefix) / "pyvenv.cfg").read_text().lower()
    package = resources.files("dft_workbench")
    for plugin in ("vasp", "data_export", "electronic_structure", "convergence", "structure_analysis", "catalysis", "thermodynamics", "qe", "sumo", "knowledge", "compute_jobs", "workflow_board"):
        for filename in ("plugin.toml", "tools.toml", "agent.md"):
            assert package.joinpath(f"plugins/{plugin}/{filename}").is_file()
    assert package.joinpath("core/tools.toml").is_file()
    for relative, content in load_resources().items():
        assert package.joinpath(f"_starter_resources/{relative}").read_bytes() == content
    assert len(RESOURCE_PATHS) == 8
    console = Path(sys.prefix) / ("Scripts/dftw.exe" if sys.platform == "win32" else "bin/dftw")
    assert console.is_file()
    worker = module.parent / "plugins/sumo/worker.py"
    probe = subprocess.run(
        [sys.executable, "-I", str(worker), "--probe"], capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert probe.returncode == 0 and not probe.stderr
    assert json.loads(probe.stdout)["reason_code"] == "sumo_distribution_missing"

    from dft_workbench.core.config import Config
    with tempfile.TemporaryDirectory(prefix="dftw-electronic-smoke-") as electronic_temp:
        isolated_root = Path(electronic_temp)
        smoke_pwscf(isolated_root)
        electronic_home = isolated_root / "home"
        calculation = isolated_root / "calc"
        calculation.mkdir()
        (calculation / "INCAR").write_text("ISPIN = 1\n", encoding="utf-8")
        (calculation / "OUTCAR").write_text(
            " vasp.6.5.0 15Apr\nISPIN = 1\nEDIFF is reached\n", encoding="utf-8"
        )
        (calculation / "DOSCAR").write_text(
            "1 1 1\nsynthetic\nheader\nheader\nheader\n1 -1 2 0\n-1 1 0\n1 2 1\n",
            encoding="utf-8",
        )
        electronic_config = Config.load(home=electronic_home, config_path=electronic_home / "config.toml")
        electronic_config.set_enabled_plugins(["vasp", "electronic_structure", "convergence", "structure_analysis"])
        electronic = Workbench(electronic_config)
        electronic.runtime.workspaces.add(name="synthetic", workspace_id="synthetic", path=calculation)
        # The smoke environment has no optional structure parser. Verify
        # dispatch through the public VASP reader before any parser import.
        geometry = electronic.call("structure_analysis.relaxation", workspace_id="synthetic")
        assert geometry.status.value == "invalid" and geometry.errors[0].details["reason"] == "source_missing"
        analysis = electronic.call(
            "electronic_structure.dos", workspace_id="synthetic", energy_reference="file", limit=2,
        )
        assert analysis.status.value == "ok", analysis.to_jsonable()
        assert analysis.data["rows"] and analysis.data["rows"][0]["energy_eV"] == -1.0
        scan = electronic.call(
            "convergence.analyze",
            workspace_id="synthetic",
            calculation_paths=[".", "absent"],
            scan_type="encut",
            energy_tolerance_mev_per_atom=1,
        )
        assert scan.data["coverage"]["all_inputs_read"] is False, scan.to_jsonable()
        assert [point["read_status"] for point in scan.data["scan_points"]] == ["read", "failed"]

    def cli(*parts: str) -> dict:
        called = subprocess.run(
            [str(console), "--home", str(args.home), "--json", *parts],
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        assert called.returncode == 0, (parts, called.stdout, called.stderr)
        return json.loads(called.stdout)

    assert cli("starter", "init")["resource_count"] == 8
    doctor = cli("doctor")
    assert doctor["ok"] and doctor["workbench_version"] == version
    assert cli("call", "core.echo", "--params", '{"message":"clean-cli"}')["data"]["message"] == "clean-cli"
    fetched = cli("knowledge", "fetch")
    assert fetched["status"] == "ok", fetched
    cli_search = cli("knowledge", "search", "ENCUT", "--limit", "2")
    assert cli_search["status"] == "ok" and cli_search["data"]["hits"], cli_search
    cli_hit = cli_search["data"]["hits"][0]
    cli_read = cli("knowledge", "read", "--collection", cli_hit["collection_id"], "--chunk", cli_hit["chunk_id"])
    assert cli_read["status"] == "ok" and cli_read["data"]["chunk_id"] == cli_hit["chunk_id"]
    versioned_cli = cli("knowledge", "search", "ENCUT", "--target-version", "6.5.0", "--limit", "2")
    assert versioned_cli["status"] == "partial", versioned_cli
    workbench = Workbench.from_config(home=args.home)
    assert workbench.call("core.echo", message="clean-python").data["message"] == "clean-python"
    found = workbench.call("knowledge.search", query="ENCUT", limit=2)
    assert found.status.value == "ok" and found.data["hits"], found.to_jsonable()
    hit = found.data["hits"][0]
    read = workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    assert read.status.value == "ok" and read.data["chunk_id"] == hit["chunk_id"]
    assert workbench.call("knowledge.search", query="ENCUT", target_version="6.5.0", limit=2).status.value == "partial"
    for entry in json.loads((args.home / "output/starter/manifest.json").read_text())["files"]:
        content = (args.home / "output/starter" / entry["path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == entry["sha256"]

    messages: queue.Queue = queue.Queue()
    stderr_path = args.report.with_suffix(".stderr.log")
    with stderr_path.open("w", encoding="utf-8") as stderr:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-m", "dft_workbench", "--home", str(args.home), "mcp", "serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
            text=True, encoding="utf-8", bufsize=1,
        )

        def reader() -> None:
            assert proc.stdout
            for line in proc.stdout:
                messages.put(json.loads(line))
            messages.put(None)

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()

        def send(payload: dict) -> None:
            assert proc.stdin
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **payload}) + "\n")
            proc.stdin.flush()

        sequence = 0

        def request(method: str, params: dict) -> dict:
            nonlocal sequence
            sequence += 1
            send({"id": sequence, "method": method, "params": params})
            while True:
                response = messages.get(timeout=60)
                assert response is not None, stderr_path.read_text()
                if response.get("id") == sequence:
                    assert "error" not in response, response
                    return response["result"]

        def call(name: str, arguments: dict) -> dict:
            result = request("tools/call", {"name": name, "arguments": arguments})
            assert not result.get("isError"), result
            return json.loads(result["content"][0]["text"])

        try:
            request("initialize", {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "clean-delivery-smoke", "version": "1"},
            })
            send({"method": "notifications/initialized", "params": {}})
            names = {tool["name"] for tool in request("tools/list", {})["tools"]}
            assert names == {"core_echo", "knowledge_search", "knowledge_read"}, names
            assert call("core_echo", {"message": "clean-mcp"})["data"]["message"] == "clean-mcp"
            search = call("knowledge_search", {"query": "ENCUT", "limit": 2})
            assert search["status"] == "ok" and search["data"]["hits"], search
            mcp_hit = search["data"]["hits"][0]
            mcp_read = call("knowledge_read", {
                "collection_id": mcp_hit["collection_id"], "chunk_id": mcp_hit["chunk_id"],
            })
            assert mcp_read["status"] == "ok" and mcp_read["data"]["chunk_id"] == mcp_hit["chunk_id"]
            assert call("knowledge_search", {"query": "ENCUT", "target_version": "6.5.0", "limit": 2})["status"] == "partial"
        finally:
            if proc.stdin:
                proc.stdin.close()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
                raise
            if proc.stdout:
                proc.stdout.close()
        assert proc.returncode == 0
    args.report.write_text(json.dumps({
        "ok": True, "python": sys.version, "executable": sys.executable,
        "prefix": sys.prefix, "module_path": str(module), "isolated": True,
        "workbench_version": version, "mcp_version": importlib.metadata.version("mcp"), "tool_names": sorted(names),
        "resource_count": len(RESOURCE_PATHS), "console_path": str(console),
        "cli": ["console_entrypoint", "init", "doctor", "echo", "local_fetch", "search", "citation_readback", "unknown_version_partial"],
        "python_api": ["echo", "search", "citation_readback", "convergence_incomplete_coverage", "structure_missing_source"],
        "mcp": ["initialize", "tools/list", "echo", "search", "citation_readback", "clean_exit"],
        "sumo_worker": "isolated probe loaded the installed modules and reported sumo_distribution_missing",
        "scope": "Core + MCP + offline authored starter + synthetic electronic analysis. Optional backends excluded.",
    }, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
