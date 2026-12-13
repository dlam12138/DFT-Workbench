"""Parent-owned Windows process containment shared by fixed workers.

The MCP adapter and the optional knowledge PDF workers use the same job object:
a non-inheritable handle owned by the parent, configured to kill the whole
process tree when the last handle closes. Keeping it in ``core`` avoids a plugin
importing the MCP adapter while preserving the historical public import name in
``dft_workbench.interfaces.mcp_process``.
"""

from __future__ import annotations

import ctypes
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
        self.api = _get_kernel32()
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise OSError("Cannot create a process containment job.")
        settings = _ExtendedLimitInformation()
        settings.BasicLimitInformation.LimitFlags = _JOB_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(settings), ctypes.sizeof(settings)):
            self.close()
            raise OSError("Cannot configure process containment.")

    def assign(self, pid: int) -> None:
        process = self.api.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise OSError("Cannot open the worker for containment.")
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise OSError("Cannot contain the worker process.")
        finally:
            self.api.CloseHandle(process)

    def close(self) -> None:
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None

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
