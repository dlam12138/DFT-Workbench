"""Parent-owned process containment shared by fixed workers.

On Windows, the MCP adapter and optional knowledge PDF workers share a
parent-owned Job Object configured with ``KILL_ON_JOB_CLOSE``. On Linux and
macOS, they share a new session/process group (``start_new_session=True``)
paired with an isolated stdlib-only parent-lifetime guardian that uses a
single-byte disarm handshake (``b"D"``) on clean close and ``os.killpg(...,
SIGKILL)`` on parent death. Keeping this abstraction in ``core`` avoids a
plugin importing the MCP adapter while preserving ``WindowsJob`` in
``dft_workbench.interfaces.mcp_process``.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import select
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

if sys.platform == "win32":
    from ctypes import wintypes

    _JOB_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    class _BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BasicLimitInformation), ("IoInfo", _IoCounters)] + [
            (name, ctypes.c_size_t)
            for name in ("ProcessMemoryLimit", "JobMemoryLimit", "PeakProcessMemoryUsed", "PeakJobMemoryUsed")
        ]

    _ORIGINAL_WINDLL = ctypes.WinDLL
    _KERNEL32: ctypes.WinDLL | None = None

    def _configure_kernel32(api: ctypes.WinDLL) -> ctypes.WinDLL:
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenProcess.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        api.TerminateJobObject.restype = wintypes.BOOL
        api.QueryInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        api.QueryInformationJobObject.restype = wintypes.BOOL
        return api

    def _get_kernel32() -> ctypes.WinDLL:
        global _KERNEL32
        if ctypes.WinDLL is not _ORIGINAL_WINDLL:
            return _configure_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))
        if _KERNEL32 is None:
            _KERNEL32 = _configure_kernel32(ctypes.WinDLL("kernel32", use_last_error=True))
        return _KERNEL32


class WindowsJob:
    """Non-inheritable parent-owned job: parent death kills the entire tree."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("Windows job objects are unavailable on this platform.")
        self.api = _get_kernel32()
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("Cannot create a process containment job.")
        settings = _ExtendedLimitInformation()
        settings.BasicLimitInformation.LimitFlags = _JOB_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(settings), ctypes.sizeof(settings)):
            self.close()
            raise OSError("Cannot configure process containment.")

    @property
    def active(self) -> bool:
        return bool(self.handle)

    def spawn_kwargs(self) -> dict[str, Any]:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}

    def assign(self, pid: int) -> None:
        process = self.api.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise OSError("Cannot open the worker for containment.")
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise OSError("Cannot contain the worker process.")
        finally:
            self.api.CloseHandle(process)

    async def assign_async(self, pid: int) -> None:
        self.assign(pid)

    def close(self) -> None:
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None

    async def close_async(self) -> None:
        self.close()

    def terminate(self) -> None:
        if self.handle and not self.api.TerminateJobObject(self.handle, 1):
            raise OSError("Cannot terminate the contained process tree.")

    def active_count(self) -> int:
        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: four LARGE_INTEGERs,
        # TotalPageFaultCount, TotalProcesses, ActiveProcesses, terminated.
        accounting = (ctypes.c_uint64 * 6)()
        if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(accounting), 48, None):
            raise OSError("Cannot verify process tree termination.")
        return (ctypes.c_uint32 * 12).from_buffer(accounting)[10]


class PosixProcessGroup:
    """Process-group containment paired with a parent-lifetime guardian."""

    def __init__(self) -> None:
        if os.name != "posix":
            raise OSError("POSIX process-group containment is unavailable on this platform.")
        self._guardian_path = Path(__file__).with_name("_posix_guardian.py")
        if not self._guardian_path.is_file():
            raise OSError("Process lifetime guardian script is unavailable.")
        self.pgid: int | None = None
        self.handle: int | None = None
        self._guardian_sync: subprocess.Popen[bytes] | None = None
        self._guardian_async: asyncio.subprocess.Process | None = None

    @property
    def active(self) -> bool:
        return self.pgid is not None

    def spawn_kwargs(self) -> dict[str, Any]:
        return {"start_new_session": True}

    def assign(self, pid: int) -> None:
        if type(pid) is not int or pid <= 0:
            raise OSError("Cannot contain an invalid worker PID.")
        self.pgid = pid
        self.handle = pid
        guardian = subprocess.Popen(
            [sys.executable, "-I", "-B", "-S", str(self._guardian_path), str(pid)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._guardian_sync = guardian
        try:
            assert guardian.stdout is not None
            readable, _, _ = select.select([guardian.stdout], [], [], 10.0)
            line = guardian.stdout.readline() if readable else b""
            if line != b"ready\n":
                raise OSError("Process lifetime guardian is unavailable.")
        except Exception:
            self._kill_sync_guardian()
            raise

    async def assign_async(self, pid: int) -> None:
        import anyio

        if type(pid) is not int or pid <= 0:
            raise OSError("Cannot contain an invalid worker PID.")
        self.pgid = pid
        self.handle = pid
        with anyio.CancelScope(shield=True):
            guardian = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-B",
                "-S",
                str(self._guardian_path),
                str(pid),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._guardian_async = guardian
        assert guardian.stdout is not None
        ready = await guardian.stdout.readline()
        if ready != b"ready\n":
            raise OSError("Process lifetime guardian is unavailable.")

    def terminate(self) -> None:
        if self.pgid is not None:
            try:
                os.killpg(self.pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def active_count(self) -> int:
        if self.pgid is None:
            return 0
        try:
            os.killpg(self.pgid, 0)
        except (ProcessLookupError, PermissionError):
            return 0
        return 1

    def _kill_sync_guardian(self) -> None:
        guardian = self._guardian_sync
        self._guardian_sync = None
        if guardian is None:
            return
        with suppress(OSError):
            if guardian.stdin is not None:
                guardian.stdin.close()
        with suppress(OSError):
            if guardian.poll() is None:
                guardian.kill()
        with suppress(OSError, subprocess.TimeoutExpired):
            guardian.wait(timeout=2)
        with suppress(OSError):
            if guardian.stdout is not None:
                guardian.stdout.close()

    def close(self) -> None:
        guardian = self._guardian_sync
        self._guardian_sync = None
        try:
            if guardian is not None:
                try:
                    if guardian.stdin is not None:
                        guardian.stdin.write(b"D")
                        guardian.stdin.flush()
                        guardian.stdin.close()
                except OSError:
                    pass
                try:
                    guardian.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    with suppress(OSError):
                        guardian.kill()
                    with suppress(OSError, subprocess.TimeoutExpired):
                        guardian.wait(timeout=2)
                with suppress(OSError):
                    if guardian.stdout is not None:
                        guardian.stdout.close()
        finally:
            self.handle = None
            self.pgid = None

    async def close_async(self) -> None:
        import anyio

        guardian = self._guardian_async
        self._guardian_async = None
        try:
            if guardian is not None:
                try:
                    if guardian.stdin is not None:
                        guardian.stdin.write(b"D")
                        await guardian.stdin.drain()
                        guardian.stdin.close()
                except OSError:
                    pass
                try:
                    with anyio.fail_after(2):
                        await guardian.wait()
                except TimeoutError:
                    with suppress(ProcessLookupError, OSError):
                        guardian.kill()
                    with suppress(TimeoutError, OSError):
                        with anyio.fail_after(2):
                            await guardian.wait()
            if self._guardian_sync is not None:
                self._kill_sync_guardian()
        finally:
            self.handle = None
            self.pgid = None


type ProcessContainment = WindowsJob | PosixProcessGroup


def create_process_containment() -> ProcessContainment:
    """Create the platform-native parent-owned process-tree containment primitive."""
    if sys.platform == "win32":
        return WindowsJob()
    if os.name == "posix":
        return PosixProcessGroup()
    raise OSError("Process containment is unavailable on this platform.")
