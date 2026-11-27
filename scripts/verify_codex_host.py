"""Actual installed Codex app-server direct MCP acceptance; never starts a model turn."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import queue
import subprocess
import threading
import time
import traceback
from pathlib import Path

from host_acceptance_support import WindowsJob, minimal_env, start_contained
from prepare_host_acceptance import save_toml

ALLOWED_METHODS = {"initialize", "thread/start", "thread/unsubscribe", "mcpServerStatus/list", "mcpServer/tool/call"}
REQUIRED_TOOLS = {"core_echo", "knowledge_search", "knowledge_read", "vasp_inspect_calculation", "sumo_plot", "sumo_validate"}


class RpcError(Exception):
    def __init__(self, error: dict) -> None:
        self.code = error.get("code")
        self.detail = error
        super().__init__(f"App-server RPC error {self.code}")


def envelope(result: dict) -> dict:
    payload = result.get("structuredContent")
    if payload is None:
        payload = json.loads("\n".join(item["text"] for item in result["content"] if item["type"] == "text"))
    assert isinstance(payload, dict) and "status" in payload, "Missing Workbench result envelope"
    return payload


def healthy(result: dict) -> dict:
    payload = envelope(result)
    assert not result.get("isError") and payload["status"] in {"ok", "partial"}, (
        "Workbench error " + ",".join(str(item.get("code")) for item in payload.get("errors", []))
    )
    return payload


def pids(record: Path) -> list[int]:
    return [json.loads(line)["pid"] for line in record.read_text(encoding="utf-8").splitlines()] if record.exists() else []


def disconnect_own_wrapper(record: Path, run: Path) -> int:
    row = json.loads(record.read_text(encoding="utf-8").splitlines()[-1])
    flag = Path(row["disconnect_flag"])
    assert flag.parent.resolve() == run.resolve() and flag.name.startswith(record.stem + "-disconnect-")
    with flag.open("x", encoding="utf-8") as handle:
        handle.write("disconnect")
    time.sleep(0.15)
    return row["pid"]


class CodexHost:
    def __init__(self, plan: dict, binary: str, label: str, report: dict, home: str | None = None) -> None:
        self.plan, self.report, self.label = plan, report, label
        self.run = Path(plan["run_dir"])
        self.record = self.run / f"codex-{label}-pids.jsonl"
        self.codex_home = self.run / f"codex-home-{label}"
        self.codex_home.mkdir(exist_ok=False)
        config = {
            "analytics": {"enabled": False},
            "features": {"apps": False},
            "mcp_servers": {"dft_workbench": {
                "command": plan["python"],
                "args": [plan["server_script"], "serve", "--home", home or plan["home"], "--record", str(self.record)],
                "cwd": plan["project"], "env": {"PYTHONUTF8": "1"},
                "startup_timeout_sec": 30, "tool_timeout_sec": 150,
            }},
        }
        save_toml(self.codex_home / "config.toml", config)
        self.job = WindowsJob()
        self.stderr = (self.run / f"codex-{label}-stderr.log").open("xb")
        self.process = start_contained(self.job, [binary, "app-server", "--stdio"], cwd=self.run,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
                                       env=minimal_env(CODEX_HOME=str(self.codex_home)))
        self.messages: queue.Queue = queue.Queue()
        self.next_id = 0
        self.request_methods: list[str] = []
        self.notification_methods: list[str] = []
        self.server_requests: list[str] = []
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.thread_ids: list[str] = []

    def _read(self) -> None:
        try:
            assert self.process.stdout
            while True:
                line = self.process.stdout.readline(4_194_305)
                if not line:
                    self.messages.put(EOFError("App-server stdout closed"))
                    break
                if len(line) > 4_194_304 or not line.endswith(b"\n"):
                    raise ValueError("App-server frame exceeds the acceptance limit")
                self.messages.put(json.loads(line))
        except BaseException as error:
            self.messages.put(error)

    def send(self, payload: dict) -> None:
        assert self.process.stdin
        self.process.stdin.write((json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 160) -> dict:
        assert method in ALLOWED_METHODS, "Model or unreviewed methods are forbidden"
        self.next_id += 1
        request_id = self.next_id
        self.request_methods.append(method)
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            try:
                item = self.messages.get(timeout=max(0.001, deadline - time.monotonic()))
            except queue.Empty:
                # Termination also stops every server/worker owned by this host.
                self.job.terminate()
                raise TimeoutError(f"Host deadline for {method}; owned tree terminated") from None
            if isinstance(item, BaseException):
                raise item
            if "method" in item:
                if "id" in item:
                    self.server_requests.append(item["method"])
                    # No blanket approvals, login, model calls or permission changes.
                    self.send({"id": item["id"], "error": {"code": -32601, "message": "Acceptance client does not authorize this request"}})
                    raise RuntimeError("Unexpected app-server request: " + item["method"])
                self.notification_methods.append(item["method"])
                continue
            if item.get("id") != request_id:
                raise RuntimeError("Unexpected app-server response id")
            if "error" in item:
                raise RpcError(item["error"])
            return item["result"]

    def initialize(self) -> dict:
        result = self.request("initialize", {"clientInfo": {"name": "dft-workbench-host-acceptance", "version": "1"},
                                             "capabilities": {"experimentalApi": True}})
        self.send({"method": "initialized"})
        return result

    def start_thread(self) -> str:
        result = self.request("thread/start", {"cwd": str(self.run), "ephemeral": True,
                                               "approvalPolicy": "never", "sandbox": "danger-full-access"})
        thread = result["thread"]
        assert isinstance(thread["id"], str)
        self.thread_ids.append(thread["id"])
        return thread["id"]

    def inventory(self, thread: str) -> dict:
        result = self.request("mcpServerStatus/list", {"threadId": thread, "serverName": "dft_workbench", "detail": "toolsAndAuthOnly"})
        servers = result["data"]
        assert len(servers) == 1 and servers[0]["name"] == "dft_workbench", "Unexpected MCP servers in isolated home"
        server = servers[0]
        assert REQUIRED_TOOLS <= set(server["tools"]), "Required tools missing"
        assert server.get("toolsError") is None, "Tool discovery failed"
        return {"tool_count": len(server["tools"]), "names": sorted(server["tools"]),
                "runtime_status": server.get("runtimeStatus"), "server_info": server.get("serverInfo"),
                "server_capabilities": server.get("serverCapabilities"), "auth_status": server["authStatus"]}

    def call(self, thread: str, tool: str, arguments: dict, timeout: float = 160) -> dict:
        assert tool in REQUIRED_TOOLS, "Only the reviewed local tools may be invoked"
        return self.request("mcpServer/tool/call", {"threadId": thread, "server": "dft_workbench", "tool": tool, "arguments": arguments}, timeout)

    def close(self) -> None:
        detail = {"label": self.label, "app_server_pid": self.process.pid, "server_pids": pids(self.record),
                  "request_methods": sorted(set(self.request_methods)), "server_requests": self.server_requests,
                  "notifications": sorted(set(self.notification_methods))}
        try:
            if self.process.stdin:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=15)
                detail["graceful_exit"] = True
            except subprocess.TimeoutExpired:
                detail["graceful_exit"] = False
            detail["remaining_before_cleanup"] = self.job.active_count()
            self.job.terminate()
            self.process.wait(timeout=10)
            deadline = time.monotonic() + 10
            while self.job.active_count() and time.monotonic() < deadline:
                time.sleep(0.05)
            detail["remaining_after_cleanup"] = self.job.active_count()
            assert detail["remaining_after_cleanup"] == 0, "Owned host processes remain alive"
        finally:
            self.job.close()
            self.stderr.close()
            if self.process.stdout:
                self.process.stdout.close()
            self.report["cleanup"].append(detail)


def schema_check(schema_root: Path) -> dict:
    shapes = {
        "v1/InitializeParams.json": {"clientInfo", "capabilities"},
        "v2/ThreadStartParams.json": {"cwd", "ephemeral", "approvalPolicy", "sandbox"},
        "v2/ListMcpServerStatusParams.json": {"threadId", "serverName", "detail"},
        "v2/McpServerToolCallParams.json": {"threadId", "server", "tool", "arguments"},
    }
    for name, fields in shapes.items():
        schema = json.loads((schema_root / name).read_text(encoding="utf-8"))
        assert fields <= set(schema["properties"]), "Installed schema does not support the required fields"
    requests = json.loads((schema_root / "ClientRequest.json").read_text(encoding="utf-8"))
    methods = {method for shape in requests["oneOf"] for method in shape.get("properties", {}).get("method", {}).get("enum", [])}
    assert ALLOWED_METHODS <= methods
    cancel_methods = sorted(method for method in methods if "mcp" in method.lower() and ("cancel" in method.lower() or "interrupt" in method.lower()))
    return {"parameter_shapes_checked": list(shapes), "mcp_cancel_methods": cancel_methods,
            "source": str(schema_root), "validation": "Required method/field presence in locally generated 0.167.0 schema"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--codex-binary", required=True)
    parser.add_argument("--schema-root", required=True)
    args = parser.parse_args()
    if os.environ.get("DFTW_HOST_ACCEPTANCE_CONTAINED") != "1":
        parser.error("Launch through host_acceptance_support.py for hard process containment")
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    run = Path(plan["run_dir"])
    report_file = run / "codex-report.json"
    if report_file.exists():
        raise ValueError("Acceptance reports are never overwritten")
    version = subprocess.run([args.codex_binary, "--version"], capture_output=True, text=True,
                             timeout=15, check=True, env=minimal_env()).stdout.strip()
    report = {"host": "Installed Codex app-server direct MCP", "version": version,
              "started_at": time.time(), "no_model_calls": True, "no_turn_start": True,
              "credentials_copied": False, "global_config_modified": False,
              "mcp_sdk_version": importlib.metadata.version("mcp"), "checks": [], "cleanup": [],
              "limitations": ["App-server direct tool-call path only; no model selection or reasoning acceptance",
                              "Negotiated MCP protocol version is not exposed by app-server inventory"],
              "knowledge_clone": "Existing query SQLite + immutable manifests + state; no original documents or normalized body files"}
    hosts: list[CodexHost] = []
    failed = False

    def checkpoint() -> None:
        report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")

    def check(name: str, action):
        nonlocal failed
        started = time.monotonic()
        try:
            detail = action()
            report["checks"].append({"name": name, "passed": True, "elapsed_ms": round((time.monotonic() - started) * 1000), "detail": detail})
            return detail
        except BaseException as error:
            failed = True
            report["checks"].append({"name": name, "passed": False, "elapsed_ms": round((time.monotonic() - started) * 1000),
                                     "error_type": type(error).__name__, "error": str(error)[:350]})
            return None
        finally:
            checkpoint()

    try:
        assert version == "codex-cli 0.167.0", "Regenerate and review schema for this installed version"
        report["schema"] = schema_check(Path(args.schema_root))
        if not report["schema"]["mcp_cancel_methods"]:
            report["limitations"].append("Installed ClientRequest schema has no MCP direct-call cancellation method; no turn/interrupt was sent")
        first = CodexHost(plan, args.codex_binary, "first", report)
        hosts.append(first)
        initialized = first.initialize()
        report["initialization"] = {key: initialized.get(key) for key in ("userAgent", "platformFamily", "platformOs") if key in initialized}
        thread = first.start_thread()
        check("tool_discovery_isolated_ephemeral_thread", lambda: first.inventory(thread))

        def search_read(host=first, target=thread) -> dict:
            search = healthy(host.call(target, "knowledge_search", {"query": "ENCUT", "source_type": "official_manual", "target_version": "6.5.0", "limit": 2}))
            hit = search["data"]["hits"][0]
            assert hit["access"] == "public" and hit["source_type"] == "official_manual"
            read = healthy(host.call(target, "knowledge_read", {"collection_id": hit["collection_id"], "chunk_id": hit["chunk_id"], "max_chars": 500}))["data"]
            assert read["text"] and read["chunk_id"] == hit["chunk_id"] and read["revision_id"] == hit["revision_id"]
            assert read["citation"]["revision_id"] == hit["revision_id"] and len(read["citation"]["content_sha256"]) == 64
            assert read["access"] == "public" and hit["catalog_metadata"] and read["catalog_metadata"]
            return {"index_revision": search["data"]["index_revision"], "chunk_id": hit["chunk_id"],
                    "revision_id": hit["revision_id"], "returned_chars": read["returned_chars"], "citation_present": True}

        check("knowledge_search_read_real_index", search_read)

        def plot_validate() -> dict:
            inspect = healthy(first.call(thread, "vasp_inspect_calculation", {"workspace_id": "gaas", "calculation_path": "5-scf"}))
            plot = healthy(first.call(thread, "sumo_plot", {"workspace_id": "gaas", "band_path": "7-band", "dos_path": "6-dos", "scf_path": "5-scf",
                                                          "plot_types": ["band_dos"], "formats": ["png"], "run_id": "codex-real"}))
            assert plot["data"]["verified"] is True and plot["data"]["visual_reviewed"] is False
            validation = healthy(first.call(thread, "sumo_validate", {"manifest_path": plot["data"]["manifest_path"]}))
            assert validation["data"]["verified"] is True
            return {"inspect_status": inspect["status"], "manifest_path": plot["data"]["manifest_path"], "files": plot["data"]["files"],
                    "verified": True, "visual_reviewed": False, "warnings": inspect["warnings"] + plot["warnings"]}

        check("gaas_inspect_plot_validate", plot_validate)

        def invalid_continue() -> dict:
            invalid = first.call(thread, "vasp_inspect_calculation", {"workspace_id": "gaas", "calculation_path": "../outside"})
            payload = envelope(invalid)
            code = payload["errors"][0]["code"]
            assert invalid.get("isError") and code in {"PATH_INVALID", "PATH_OUTSIDE_WORKSPACE"}
            healthy(first.call(thread, "core_echo", {"message": "after invalid"}))
            return {"error_code": code, "recovered": True}

        check("invalid_input_then_continue", invalid_continue)

        def disconnect_refresh() -> dict:
            old = disconnect_own_wrapper(first.record, run)
            observation = {"old_pid": old, "disconnect_method": "unique wrapper self-exit flag"}
            try:
                healthy(first.call(thread, "core_echo", {"message": "after disconnect"}, timeout=15))
                observation["same_thread_call_recovered"] = True
            except Exception as error:
                observation["same_thread_call_recovered"] = False
                observation["same_thread_error_type"] = type(error).__name__
            new_thread = first.start_thread()
            inventory = first.inventory(new_thread)
            healthy(first.call(new_thread, "core_echo", {"message": "new thread"}))
            new = pids(first.record)[-1]
            assert new != old
            observation.update({"new_thread_refreshed": True, "new_pid": new, "tool_count": inventory["tool_count"],
                                "automatic_reconnect_claimed": False})
            return observation

        check("disconnect_and_new_thread_refresh", disconnect_refresh)
        first.close()
        hosts.remove(first)
        second = CodexHost(plan, args.codex_binary, "new-connection", report)
        hosts.append(second)
        second.initialize()
        second_thread = second.start_thread()

        def fresh_connection() -> dict:
            inventory = second.inventory(second_thread)
            result = search_read(second, second_thread)
            return {"new_app_server_connection": True, "tool_count": inventory["tool_count"], **result}

        check("new_connection_discovery_and_search_read", fresh_connection)
        second.close()
        hosts.remove(second)
        limited = CodexHost(plan, args.codex_binary, "deadline", report, plan["deadline_home"])
        hosts.append(limited)
        limited.initialize()
        short_thread = limited.start_thread()
        limited.inventory(short_thread)

        def short_deadline() -> dict:
            result = limited.call(short_thread, "vasp_inspect_calculation", {"workspace_id": "gaas", "calculation_path": "5-scf"})
            payload = envelope(result)
            code = payload["errors"][0]["code"] if payload["errors"] else None
            assert result.get("isError") and code == "MCP_TIMEOUT", "One-second real inspect did not produce MCP_TIMEOUT"
            recovery = limited.call(short_thread, "core_echo", {"message": "after deadline"})
            healthy(recovery)
            return {"timeout_seconds": 1, "error_code": code, "recovered": True}

        check("server_deadline_then_continue", short_deadline)
    except BaseException as error:
        failed = True
        report["fatal_error"] = {"type": type(error).__name__, "message": str(error)[:350],
                                 "location": traceback.extract_tb(error.__traceback__)[-1].lineno if error.__traceback__ else None}
    finally:
        for host in reversed(hosts):
            try:
                host.close()
            except BaseException as error:
                failed = True
                report["cleanup"].append({"label": host.label, "error_type": type(error).__name__})
        report["request_methods"] = sorted({method for row in report["cleanup"] for method in row.get("request_methods", [])})
        report["finished_at"] = time.time()
        report["passed"] = not failed
        checkpoint()
        print(json.dumps({"passed": not failed, "report": str(report_file)}))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
