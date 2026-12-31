"""Measure the tray's idle budget (roadmap 2a): private memory < 25 MB and ~0% CPU.

Starts the tray, lets it settle, samples its working set (RSS), private bytes and CPU time for
`--seconds` of idle, prints the figures and exits 0 only when both budgets hold.

The budget is on private bytes, the memory only the tray uses. The working set is printed
but not judged: most of it is program files read into memory (62 of 66 MB on the installed
build), which Windows can drop at any time without saving them (ADR-0052).

  python scripts/measure_tray_budget.py                 # source run: `python -m reclaim.tray`
  python scripts/measure_tray_budget.py --exe PATH      # the packaged exe: `PATH tray`

A source run uses the BASE interpreter (the venv's python.exe is a launcher that starts a child,
and the launcher's own figures would not be the tray's). The tray imports only the standard
library and `reclaim`, so the base interpreter is enough. A source run is a stand-in for the
packaged build, not the same thing: measure the `--exe` form once an installed build has the
`tray` argument (packaging/entry_point.py).

The tray is started in an empty scratch directory, so it reads no real state files (its data
folder is relative to the working directory in a source run); the disk figure is still a real
`shutil.disk_usage` call. It is stopped by PID, only this script's own child. Windows only.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import statistics
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

PRIVATE_BUDGET_MB = 25.0  # the installed tray stayed at 18.9 to 19.8 MB for 8.5 h
CPU_BUDGET_PERCENT = 0.5  # "~0%": half a percent of one core, averaged over the whole window
SETTLE_SECONDS = 10.0
SAMPLE_EVERY_SECONDS = 5.0

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_VM_READ = 0x0010


class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_kernel32.GetProcessTimes.restype = wintypes.BOOL
_psapi.GetProcessMemoryInfo.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(_MemoryCounters),
    wintypes.DWORD,
]
_psapi.GetProcessMemoryInfo.restype = wintypes.BOOL


def _filetime_seconds(ft: wintypes.FILETIME) -> float:
    return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7


def sample(pid: int) -> tuple[float, float, float]:
    """(working set MB, private MB, cumulative CPU seconds) of one process."""
    handle = _kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ, False, pid
    )
    if not handle:
        raise OSError(f"cannot open pid {pid}: {ctypes.WinError(ctypes.get_last_error())}")
    try:
        counters = _MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not _psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not _kernel32.GetProcessTimes(
            handle, *(ctypes.byref(t) for t in (created, exited, kernel, user))
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        cpu = _filetime_seconds(kernel) + _filetime_seconds(user)
        return counters.WorkingSetSize / 2**20, counters.PagefileUsage / 2**20, cpu
    finally:
        _kernel32.CloseHandle(handle)


def build_command(exe: Path | None) -> list[str]:
    if exe is not None:
        return [str(exe), "tray"]
    base = getattr(sys, "_base_executable", sys.executable)
    return [base, "-m", "reclaim.tray"]


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--seconds", type=float, default=60.0, help="idle window (default 60)")
    parser.add_argument("--exe", type=Path, default=None, help="measure the packaged reclaim.exe")
    args = parser.parse_args()

    repo = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(repo / "src")}
    with tempfile.TemporaryDirectory(prefix="tray_budget_") as scratch:
        # The tray refuses to start without an exclusion list (ADR-0054). From source it reads the
        # working directory; a packaged tray reads the config next to its own exe.
        Path(scratch, "config.toml").write_text(
            '[exclusions]\nproject_names = [".ssh", ".gnupg"]\n', encoding="utf-8"
        )
        command = build_command(args.exe)
        started = time.monotonic()
        proc = subprocess.Popen(command, cwd=scratch, env=env)  # noqa: S603 -- own fixed argv
        try:
            time.sleep(SETTLE_SECONDS)
            if proc.poll() is not None:
                print(f"tray exited early with code {proc.returncode}")
                return 2
            rss: list[float] = []
            private: list[float] = []
            _, _, cpu_start = sample(proc.pid)
            wall_start = time.monotonic()
            while time.monotonic() - wall_start < args.seconds:
                time.sleep(SAMPLE_EVERY_SECONDS)
                if proc.poll() is not None:
                    print(f"tray exited during the window with code {proc.returncode}")
                    return 2
                ws, priv, cpu_now = sample(proc.pid)
                rss.append(ws)
                private.append(priv)
            wall = time.monotonic() - wall_start
            cpu_percent = 100.0 * (cpu_now - cpu_start) / wall
        finally:
            proc.terminate()  # this script's own child, by handle (PID)
            proc.wait(timeout=10)
    ok = max(private) < PRIVATE_BUDGET_MB and cpu_percent < CPU_BUDGET_PERCENT
    print(f"command        : {command}")
    print(
        f"window         : {wall:.1f} s idle after a {SETTLE_SECONDS:.0f} s settle "
        f"({len(rss)} samples, total run {time.monotonic() - started:.1f} s)"
    )
    print(
        f"working set MB : min {min(rss):.1f}  median {statistics.median(rss):.1f}  "
        f"max {max(rss):.1f}   (mostly program files, no budget)"
    )
    print(f"private MB     : max {max(private):.1f}   (budget < {PRIVATE_BUDGET_MB:.0f})")
    print(f"CPU            : {cpu_percent:.3f}% of one core   (budget < {CPU_BUDGET_PERCENT}%)")
    print("RESULT         :", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    from hard_exclusion import require_ready

    require_ready(*sys.argv[1:])
    sys.exit(main())
