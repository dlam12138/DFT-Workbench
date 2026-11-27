"""Supervise an acceptance-owned Windows host tree with a hard deadline."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

from dft_workbench.interfaces.mcp_process import WindowsJob


def minimal_env(**extra: str) -> dict[str, str]:
    allowed = {"systemroot", "windir", "comspec", "pathext", "path", "temp", "tmp",
               "processor_architecture", "number_of_processors", "localappdata", "appdata", "userprofile"}
    environment = {key: value for key, value in os.environ.items() if key.lower() in allowed}
    environment.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", **extra})
    return environment


def start_contained(job: WindowsJob, command: list[str], **kwargs) -> subprocess.Popen:
    # Suspend before assignment: Node/Codex cannot spawn uncontained children.
    process = subprocess.Popen(command, creationflags=0x4 | subprocess.CREATE_NO_WINDOW, **kwargs)
    try:
        job.assign(process.pid)
        api = ctypes.WinDLL("ntdll")
        api.NtResumeProcess.argtypes = [wintypes.HANDLE]
        api.NtResumeProcess.restype = wintypes.LONG
        if api.NtResumeProcess(wintypes.HANDLE(process._handle)) != 0:
            raise RuntimeError("Cannot resume the contained host")
        return process
    except BaseException:
        process.kill()
        process.wait(timeout=10)
        raise


def supervise(plan: dict, command: list[str], seconds: int, report_name: str) -> int:
    run = Path(plan["run_dir"])
    report_path = run / report_name
    if report_path.exists():
        raise ValueError("Acceptance reports are never overwritten")
    report = {"command_executable": command[0], "hard_deadline_seconds": seconds,
              "owned_tree_only": True, "assigned_before_execution": True, "started_at": time.time()}
    job = WindowsJob()
    code = 1
    try:
        with (run / "host-stdout.log").open("xb") as stdout, (run / "host-stderr.log").open("xb") as stderr:
            process = start_contained(job, command, cwd=plan["project"], stdin=subprocess.DEVNULL,
                                      stdout=stdout, stderr=stderr,
                                      env=minimal_env(DFTW_HOST_ACCEPTANCE_CONTAINED="1"))
            report["host_pid"] = process.pid
            try:
                code = process.wait(timeout=seconds)
            except subprocess.TimeoutExpired:
                report["hard_deadline_exceeded"] = True
                job.terminate()
                process.wait(timeout=15)
            report["exit_code"] = process.returncode
    finally:
        try:
            report["remaining_before_cleanup"] = job.active_count()
            job.terminate()
            deadline = time.monotonic() + 10
            while job.active_count() and time.monotonic() < deadline:
                time.sleep(0.05)
            report["remaining_after_cleanup"] = job.active_count()
        except BaseException as error:
            code = 1
            report["cleanup_error_type"] = type(error).__name__
        finally:
            job.close()
            report["finished_at"] = time.time()
            report["passed"] = code == 0 and report.get("remaining_after_cleanup") == 0
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "report": str(report_path)}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--timeout", type=int, default=480)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    arguments = parser.parse_args()
    command = arguments.command
    if command and command[0] == "--":
        command = command[1:]
    if not command or not 1 <= arguments.timeout <= 1200:
        parser.error("Provide a command and a timeout in 1..1200 seconds")
    plan = json.loads(Path(arguments.plan).read_text(encoding="utf-8"))
    raise SystemExit(supervise(plan, command, arguments.timeout, "supervisor-report.json"))
