"""Stdlib-only POSIX parent-lifetime guardian for process-group containment."""

from __future__ import annotations

import os
import signal
import sys
import time


def _write_ready() -> None:
    payload = b"ready\n"
    view = memoryview(payload)
    while view:
        written = os.write(1, view)
        view = view[written:]


def main() -> int:
    if len(sys.argv) != 2:
        return 2
    try:
        pgid = int(sys.argv[1])
    except ValueError:
        return 2
    if pgid <= 0:
        return 2

    _write_ready()
    while True:
        try:
            data = os.read(0, 1)
        except InterruptedError:
            continue
        except OSError:
            data = b""
        break
    if data == b"D":
        return 0

    for _ in range(10):
        try:
            os.killpg(pgid, signal.SIGKILL)
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            break
        time.sleep(0.02)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
