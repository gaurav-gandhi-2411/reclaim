"""Run a heavy job (build, full verify, soak, real-machine dry run) outside Claude Code's shells.

Why: Claude Code's low-memory reaper stops the process tree of a session's background shells when
the machine runs short of RAM. In the 2026-10 autonomous run it stopped every build and full verify
that way, even jobs still waiting for RAM. A job registered as a one-time per-user scheduled task
is started by the Task Scheduler service, so it has no ancestor in any Claude Code shell and a
reaper event (or the session ending) cannot reach it.

The job keeps its own watchdog instead:
- start gate: free RAM >= --start-ram-gb (default 8, the build floor; never lower it) for 3
  consecutive samples, and every disk floor met. Gives up after --wait-max-min. Only a job
  declared `--kind soak` (it runs the app and nothing else) may start from 3 GB.
- while running: every --sample-seconds it logs free RAM and disk space. It aborts if free RAM
  stays below --abort-ram-gb for 2 consecutive samples, or a disk floor is crossed.
- abort: the whole child tree is ended (a Job Object, with taskkill /T as a fallback). Then, in
  each --cleanup dir, only the top-level entries that did not exist when the job started are
  deleted. A cleanup dir outside CLEANUP_ROOT, or any new entry holding a reparse point
  (junction/symlink), is refused and left in place, so an abort can never delete through a link
  or touch anything the job did not create.
- success check: rc 0 proves only that the command exited 0 (a mangled `cmd C:/` once exited 0
  having built nothing). Every job declares --expect-file (must exist afterwards with an mtime
  after the child started; its SHA-256 is recorded) and/or --expect-line (text a line of
  output.log must contain). rc 0 with every check met is `done`; rc 0 otherwise is `suspect`.
- failure evidence: any end other than `done` copies the job's files, every --evidence path
  (files or trees, links never followed, 256 MB cap) and a 200-line tail of each log into a fresh
  FAILED_ROOT\\NAME\\ (never overwritten, never deleted by this script), then shows a toast, but
  only for a job of a kind in TOAST_KINDS (build, install; a spec with no kind is a build). A
  failed verify/soak job is kept the same way and MANIFEST says `toast: skipped (kind=...)`. An
  abort copies the evidence before its cleanup runs, and skips the cleanup (leaving the partial
  output in place) unless every evidence path was kept in full. Declare a build's own logs as
  --evidence: build 15's Nuitka logs lived in a scratch clone that was deleted, so its cause
  was lost.
- operator cancel: `cancel NAME` writes JOBS_ROOT\\NAME\\cancel.request; the runner (never the
  cancelling command) sees it at the next start-gate or watch sample, ends the child tree itself
  and finishes `cancelled`. Only genuine failures toast: `cancelled` keeps no failure dir and
  shows no toast, and the abort cleanup is skipped (a cancel deletes nothing). A child that
  exits on its own before the request is seen is judged as usual; a cancel never relabels it.

Usage (venv python; see packaging/DETACHED_JOBS.md):
  detached_job.py launch --name NAME --watch|--no-watch --expect-file PATH|--expect-line TEXT
                         [options] -- COMMAND...
  detached_job.py wait NAME     # stay until the job ends; exit code as `status`
  detached_job.py status NAME   # exit 0 done, 1 failed/aborted/suspect/orphaned/cancelled
                                # (recorded), 2 waiting/running, 3 stale, 4 orphaned (proved and
                                # recorded by this very call, with its failure dir and toast)
  detached_job.py cancel NAME [--reason TEXT]   # ask a waiting/running job to end `cancelled`
  detached_job.py forget NAME   # deletes a finished or proved-orphaned job's scheduled task (not
                                # its logs); an orphan is first recorded as state=orphaned
  (`launch` also records any other job it can prove orphaned before it starts.)
Task Scheduler runs the job, so nothing tells the launching session when it ends (build 19 sat
finished for almost three hours). `--watch` makes launch stay until the job ends: run it as a
background task of the session and the task's completion is the notice. If the watcher is
stopped the job runs on, and `wait NAME` picks it up again. `--no-watch` says it out loud: nobody
will be told.
Each job writes to JOBS_ROOT\\NAME\\: spec.json, status.json (state + heartbeat), runner.log
(gate, samples, abort, END line), output.log (the command's stdout and stderr), and
cancel.request while an operator cancel is pending.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import csv
import ctypes
import datetime as dt
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# Projects no job may read, write or clean. A copy of scripts/hard_exclusion.py's lists, because
# this file is deployed on its own; tests/test_exclusions_fail_closed.py keeps the two equal.
EXCLUDED_PREFIXES = ("fr-en-", "intent-router", "shipdoc")
EXCLUDED_NAMES = ("fr-en-", "intent-router", "shipdoc")
JOBS_ROOT = Path(r"D:\reclaim-build\jobs")
CLEANUP_ROOT = Path(r"D:\reclaim-build")
# Every job that does not end `done` gets a copy of its logs and declared --evidence here, kept
# until a person reviews it. Build 15 failed on 3 Nov 2026 with its Nuitka logs inside a scratch
# clone that was deleted 11 minutes later, so the cause was lost; nothing here is ever deleted
# by this script, and no cleanup dir may contain it (cleanup_dir_problems).
FAILED_ROOT = Path(r"D:\reclaim-build\failed")
TAIL_LINES = 200
EVIDENCE_CAP_BYTES = 256 * 2**20  # per failed job: logs, not a whole build tree
# The byte cap alone does not bound the walk (a tree of millions of empty files costs nothing in
# bytes), and finish() must not block on one, so entries visited and notes kept are capped too.
MAX_EVIDENCE_ENTRIES = 100_000
MAX_EVIDENCE_NOTES = 1_000
TASK_PREFIX = "ReclaimJob-"
TERMINAL = ("done", "failed", "aborted", "gave_up", "error", "suspect", "orphaned", "cancelled")
# Ends that are not failures: finish() keeps no failure dir and shows no toast for these.
QUIET_ENDS = ("done", "cancelled")
CANCEL_FILE = "cancel.request"
WAIT_POLL_S = 10.0
WAIT_STALE_POLLS = 30  # 5 minutes
# The exit code TerminateJobObject gives the child tree. It must not be one a program returns on
# its own: 0xC0DE (49374) is above the 0-255 convention and clear of the NTSTATUS 0xC0000xxx range,
# so a child that exits 1 (or any usual code) by itself in the poll-to-kill window is told apart.
_KILL_EXIT_CODE = 0xC0DE
# taskkill /F, the fallback when the Job Object cannot be terminated, always gives 1.
_TASKKILL_EXIT_CODE = 1
# Recorded in a new job's spec: its runner looks for cancel.request. An older runner ignores the
# file, so `cancel` refuses a job whose spec lacks this.
CANCEL_CAPABILITY = 1
ABORT_RAM_MIN_GB = 0.5  # below this the abort would fire only after the machine is starved
# Lowest allowed start gate per declared job kind. A build or full verify peaks at several GB, so
# 8 GB is its floor. A soak runs the app (under 1 GB resident in every soak so far) and nothing
# else, so it may start at 3 GB (GG decision, 31 Oct 2026); waiting for 8 GB on a machine other
# sessions keep at 4-5 GB free made a soak give up after 3 hours. A spec without a kind is a build.
START_RAM_FLOOR_GB = {"build": 8.0, "install": 8.0, "verify": 8.0, "soak": 3.0}
# Only a failed job of these kinds shows a desktop toast: the owner acts on a build or an install.
# A verify, test or soak failure is still kept in failed\ (and MANIFEST says the toast was skipped)
# but does not interrupt him. A spec with no or an unknown kind is a build, so it toasts: the
# default errs toward telling the owner.
TOAST_KINDS = ("build", "install")
DEFAULT_KIND = "build"
MAX_PERIOD_S = 60  # longest gap between two watchdog samples
MTIME_SLACK_S = 2.0  # filesystem timestamp granularity; the before/after snapshot is the real test
# What Git Bash makes of a POSIX-looking argument: /c -> C:/, /tmp/x -> C:/Users/.../Temp/x,
# --out=/d/x -> --out=D:/x, -I/c/x -> -IC:/x. Nothing in a hand-written Windows command needs a
# forward slash straight after a drive letter, so such an argument is refused rather than run.
# This is only a backstop for a spec written by hand: conversion also yields shapes it cannot
# tell from a real Windows value (/c/a:/c/b -> C:\a;C:\b), so launch refuses to run from a Git
# Bash environment at all unless conversion is off (git_bash_conversion_on).
_MANGLED = re.compile(r"[A-Za-z]:/(?!/)")  # anywhere (-IC:/x); `://` of a URL excepted
# Absolute paths: a job must never run whatever "schtasks" happens to be first on PATH.
_SYSTEM32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
SCHTASKS = str(_SYSTEM32 / "schtasks.exe")
TASKKILL = str(_SYSTEM32 / "taskkill.exe")
# Windows PowerShell 5.1, not pwsh: only it loads the WinRT toast types. Its own AppUserModelID is
# registered on every Windows install, so the toast needs no app identity of ours.
POWERSHELL = str(_SYSTEM32 / "WindowsPowerShell" / "v1.0" / "powershell.exe")
TOAST_AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
TOAST_GROUP = "ReclaimJob"

# Windows constants (ctypes; no psutil in the venv).
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_SUSPENDED = 0x00000004
_TH32CS_SNAPTHREAD = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87  # OpenProcess's answer for a pid that does not exist
_MAX_PID = 0x7FFFFFFF  # a larger pid cannot be a real one and overflows the Win32 DWORD call
# `schtasks /Query /V` Status values (English) that prove the task is not running. Anything else,
# including a localized or unknown string, is "cannot tell" and so never proves an orphan.
_TASK_NOT_RUNNING = ("ready", "disabled", "could not start")


def _now() -> dt.datetime:
    """Local time, timezone-aware (log lines and the task's boundaries are local)."""
    return dt.datetime.now(dt.UTC).astimezone().replace(microsecond=0)


def _say(msg: str, *, err: bool = False) -> None:
    """Print, never raising on text the console code page cannot carry (a redirected stdout is
    cp1252 here): such characters are backslash-escaped instead."""
    stream = sys.stderr if err else sys.stdout
    try:
        print(msg, file=stream, flush=True)  # a watcher can be ended at any moment
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "ascii"
        print(msg.encode(enc, "backslashreplace").decode(enc), file=stream)


class _MemStatus(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def free_ram_gb() -> float:
    m = _MemStatus()
    m.dwLength = ctypes.sizeof(_MemStatus)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return float(m.ullAvailPhys) / 2**30


def disk_free_gb(drive: str) -> float:
    return shutil.disk_usage(drive.rstrip("\\") + "\\").free / 2**30


# ---- pure decision helpers (unit-tested) -------------------------------------------------------


def parse_disk_floors(items: list[str]) -> dict[str, float]:
    """['C:=20', 'D:=50'] -> {'C:': 20.0, 'D:': 50.0}. A malformed item is an error, not skipped."""
    floors: dict[str, float] = {}
    for item in items:
        drive, sep, gb = item.partition("=")
        drive = drive.strip().upper()
        if not sep or len(drive) != 2 or drive[1] != ":" or not drive[0].isalpha():
            raise ValueError(f"disk floor must look like C:=20, got {item!r}")
        value = float(gb)
        if value < 0:
            raise ValueError(f"disk floor must be >= 0, got {item!r}")
        floors[drive] = value
    return floors


def disk_breaches(free: dict[str, float], floors: dict[str, float]) -> list[str]:
    """Drives below their floor. A drive whose free space could not be read counts as a breach."""
    out = []
    for drive, floor in floors.items():
        value = free.get(drive)
        if value is None or value < floor:
            out.append(drive)
    return out


def start_gate_step(ok_count: int, ram_gb: float, start_ram_gb: float, disks_ok: bool) -> int:
    """Consecutive good samples so far; the job starts at 3."""
    return ok_count + 1 if (ram_gb >= start_ram_gb and disks_ok) else 0


def low_ram_step(low_count: int, ram_gb: float, abort_ram_gb: float) -> int:
    """Consecutive low-RAM samples while running; the job aborts at 2."""
    return low_count + 1 if ram_gb < abort_ram_gb else 0


def mangled_args(args: list[str]) -> list[str]:
    """Arguments Git Bash path conversion has rewritten (see _MANGLED)."""
    return [a for a in args if _MANGLED.search(a)]


def git_bash_conversion_on(env: dict[str, str]) -> bool:
    """True when this process was started from Git Bash (MSYSTEM set) with path conversion on,
    so its argv may already have been rewritten in ways no pattern can undo."""
    if not env.get("MSYSTEM"):
        return False
    return env.get("MSYS_NO_PATHCONV") != "1" and env.get("MSYS2_ARG_CONV_EXCL") != "*"


def file_state(path: str) -> tuple[int, int] | None:
    """(mtime_ns, size), or None when the path cannot be stat'ed."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def check_outputs(
    expect_files: list[str],
    expect_lines: list[str],
    output: str,
    started: float,
    before: dict[str, tuple[int, int] | None],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Artifacts found (path, bytes, mtime, sha256) and the unmet checks. No check declared at
    all is itself unmet: rc 0 alone is not success. An expected file must have changed since
    just before the child started (`before`) and carry an mtime inside the job's run, so a file
    that merely already existed, however recent or future-dated its mtime, does not count."""
    found: list[dict[str, Any]] = []
    unmet: list[str] = []
    if not expect_files and not expect_lines:
        unmet.append("no success check declared")
    for f in expect_files:
        p = Path(f)
        try:
            st = p.stat()
        except OSError:
            unmet.append(f"expected file missing: {f}")
            continue
        if not p.is_file():
            unmet.append(f"expected file is not a file: {f}")
            continue
        if before.get(f) == (st.st_mtime_ns, st.st_size):
            unmet.append(f"expected file unchanged since the job started: {f}")
            continue
        if not started - MTIME_SLACK_S <= st.st_mtime <= time.time() + MTIME_SLACK_S:
            unmet.append(f"expected file mtime is outside the job's run: {f}")
            continue
        digest = hashlib.sha256()
        with p.open("rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        found.append(
            {
                "path": f,
                "bytes": st.st_size,
                "mtime": dt.datetime.fromtimestamp(st.st_mtime, dt.UTC).astimezone().isoformat(),
                "sha256": digest.hexdigest(),
            }
        )
    lines = output.splitlines()
    unmet.extend(
        f"expected line not in output: {want!r}"
        for want in expect_lines
        if not any(want in line for line in lines)
    )
    return found, unmet


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def is_under(path: Path, root: Path) -> bool:
    return _real(path).is_relative_to(_real(root))


def holds_reparse_point(path: Path) -> bool:
    """True if path or anything below it is a junction/symlink. Unreadable counts as True."""
    try:
        if path.lstat().st_file_attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            return True
        if not path.is_dir():
            return False
        for dirpath, dirnames, filenames in os.walk(path, onerror=_raise):
            for name in dirnames + filenames:
                attrs = (Path(dirpath) / name).lstat().st_file_attributes
                if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
                    return True
    except OSError:
        return True
    return False


def _raise(err: OSError) -> None:
    raise err


def plan_cleanup(cleanup_dir: Path, before: set[str], root: Path) -> tuple[list[Path], list[str]]:
    """Entries the job created in cleanup_dir (absent from `before`), and notes on refusals."""
    if not is_under(cleanup_dir, root) or _real(cleanup_dir) == _real(root):
        return [], [f"REFUSED {cleanup_dir}: not strictly inside {root}"]
    if not cleanup_dir.exists():
        return [], [f"nothing to clean: {cleanup_dir} does not exist"]
    notes: list[str] = []
    delete: list[Path] = []
    seen = {n.lower() for n in before}  # NTFS names are case-insensitive
    for entry in sorted(cleanup_dir.iterdir()):
        if entry.name.lower() in seen:
            continue
        if holds_reparse_point(entry):
            notes.append(f"REFUSED {entry}: holds a junction/symlink or is unreadable; kept")
            continue
        delete.append(entry)
    return delete, notes


# ---- job object ---------------------------------------------------------------------------------


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]


class _ExtLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _job_for(process_handle: int) -> int | None:
    """A kill-on-close Job Object holding the process (and, from then on, its children)."""
    k32 = ctypes.windll.kernel32
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _ExtLimit()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(
        ctypes.c_void_p(job),
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not k32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(process_handle)):
        k32.CloseHandle(ctypes.c_void_p(job))
        return None
    return int(job)


class _ThreadEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ThreadID", ctypes.c_ulong),
        ("th32OwnerProcessID", ctypes.c_ulong),
        ("tpBasePri", ctypes.c_long),
        ("tpDeltaPri", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
    ]


def resume_threads(pid: int, k32: Any = None) -> bool:
    """Resume every thread of a process created CREATE_SUSPENDED (Popen closes the thread handle,
    so they are found through a Toolhelp thread snapshot). True when at least one thread is
    proven to have gone from suspended to running (ResumeThread returns the previous suspend
    count: 1) and none failed or is still suspended (above 1). False means the child may still
    be suspended: the caller kills it. CPU time is no substitute: it is counted per clock tick,
    so a venv's python.exe launcher can run, start its child and wait at 0 forever.
    `k32` is the kernel32 to call (the real one by default; tests pass a counting stand-in)."""
    k32 = k32 or ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.OpenThread.restype = ctypes.c_void_p
    k32.ResumeThread.restype = ctypes.c_ulong
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if snap in (None, _INVALID_HANDLE):
        return False
    resumed, failed = 0, False
    try:
        entry = _ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = k32.Thread32First(ctypes.c_void_p(snap), ctypes.byref(entry))
        while more:
            if entry.th32OwnerProcessID == pid:
                th = k32.OpenThread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if not th:
                    failed = True
                else:
                    previous = k32.ResumeThread(ctypes.c_void_p(th))
                    if previous == 1:
                        resumed += 1
                    elif previous != 0:  # 0xFFFFFFFF: refused; above 1: still suspended
                        failed = True
                    k32.CloseHandle(ctypes.c_void_p(th))
            entry.dwSize = ctypes.sizeof(entry)
            more = k32.Thread32Next(ctypes.c_void_p(snap), ctypes.byref(entry))
    finally:
        k32.CloseHandle(ctypes.c_void_p(snap))
    return resumed > 0 and not failed


# ---- spec validation (launch and run both check; a hand-edited spec cannot lower a floor) ------


def _finite(v: object) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def excluded_problems(paths: Sequence[str]) -> list[str]:
    """Arguments and paths that name an excluded project, or an empty list to check them against.
    Text only: decided before anything is opened (owner's hard exclusion, ADR-0054)."""
    if not any(EXCLUDED_PREFIXES) or not any(EXCLUDED_NAMES):
        return ["the hard-exclusion list is empty: refusing to run any job"]
    return [f"{text!r} names a protected project" for text in paths if _names_excluded(text)]


def _names_excluded(text: str) -> bool:
    """The same answers as `hard_exclusion.is_excluded` and its 8.3 check, for one argument
    (tests/test_exclusions_fail_closed.py runs one table through all three guards)."""
    for part in re.split(r"[\\/=,;\"']+", text.lower()):
        low = re.sub(r"[_\s]", "-", part) + "-"
        if part and (low.startswith(EXCLUDED_PREFIXES) or any(n in low for n in EXCLUDED_NAMES)):
            return True
        # An 8.3 short name (INTENT~1, or the hashed form IN3F2A~1) hides the long one.
        for word in part.split():
            short = re.match(r"(.+?)~\d", word)
            stem = re.sub(r"[_\s]", "-", short[1]) if short else ""
            hashed = re.fullmatch(r"..[0-9a-f]{4}", stem) is not None
            if stem and any(
                n.startswith(stem) or (hashed and n.startswith(stem[:2]))
                for n in (*EXCLUDED_PREFIXES, *EXCLUDED_NAMES)
            ):
                return True
    return False


def validate_spec(spec: object, jobs_root: Path, cleanup_root: Path) -> list[str]:
    """Problems with a job spec; empty means it may run. Types are checked before values, so a
    hand-edited spec.json fails closed instead of crashing the runner."""
    if not isinstance(spec, dict):
        return ["spec must be a JSON object"]
    nums = ("start_ram_gb", "abort_ram_gb", "wait_max_min", "gate_seconds", "sample_seconds")
    errs = [
        f"{key} must be a finite number, got {spec.get(key)!r}"
        for key in (*nums, "limit_hours")
        if not _finite(spec.get(key))
    ]
    cmd, cleanup, floors = spec.get("command"), spec.get("cleanup"), spec.get("disk_floors")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
        errs.append("command must be a non-empty list of strings")
    if not isinstance(spec.get("cwd"), str):
        errs.append("cwd must be a string")
    if not isinstance(floors, dict) or not all(
        isinstance(k, str) and _finite(v) for k, v in floors.items()
    ):
        errs.append("disk_floors must map drives to finite numbers")
    if not isinstance(cleanup, list) or not all(isinstance(d, str) for d in cleanup):
        errs.append("cleanup must be a list of strings")
    for key in ("expect_files", "expect_lines", "evidence"):  # absent = none declared
        v = spec.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            errs.append(f"{key} must be a list of non-empty strings")
    if errs:
        return errs
    if spec["cleanup"] and not spec.get("evidence"):
        # An abort deletes everything new in a cleanup dir, logs included: the job must say which
        # of its files are logs, so they are kept before anything is deleted (owner rule: a failed
        # job never loses its logs).
        errs.append(
            "a job with --cleanup must declare its logs with --evidence: an abort deletes"
            " everything new in a cleanup dir, and only declared evidence is kept first"
        )
    paths = [
        *spec["command"],
        spec["cwd"],
        *spec["cleanup"],
        *spec.get("expect_files", []),
        *spec.get("evidence", []),
    ]
    errs.extend(excluded_problems(paths))
    errs.extend(
        f"argument {m!r} looks rewritten by Git Bash path conversion (a drive letter then '/');"
        " launch with MSYS_NO_PATHCONV=1 set, or from PowerShell, and write Windows paths"
        for m in mangled_args(paths)
    )
    errs.extend(
        f"expected file {f} must be an absolute path"
        for f in spec.get("expect_files", [])
        if not Path(f).is_absolute()
    )
    errs.extend(
        f"evidence path {f} must be an absolute path"
        for f in spec.get("evidence", [])
        if not Path(f).is_absolute()
    )
    for f in spec.get("evidence", []):
        if Path(f).is_absolute():
            errs.extend(evidence_path_problems(Path(f), jobs_root))
    kind = spec.get("kind", DEFAULT_KIND)
    if not isinstance(kind, str) or kind not in START_RAM_FLOOR_GB:  # a list/dict is unhashable
        errs.append(f"kind must be one of {sorted(START_RAM_FLOOR_GB)}, got {kind!r}")
    elif spec["start_ram_gb"] < START_RAM_FLOOR_GB[kind]:
        floor = START_RAM_FLOOR_GB[kind]
        errs.append(f"start_ram_gb may not be below the {floor:g} GB {kind} floor")
    if not ABORT_RAM_MIN_GB <= spec["abort_ram_gb"] < spec["start_ram_gb"]:
        errs.append(f"abort_ram_gb must be at least {ABORT_RAM_MIN_GB} and below start_ram_gb")
    # A longer period would leave the job effectively unwatched between samples.
    if (
        not 0 < spec["gate_seconds"] <= MAX_PERIOD_S
        or not 0 < spec["sample_seconds"] <= MAX_PERIOD_S
    ):
        errs.append(f"gate_seconds and sample_seconds must be above 0 and at most {MAX_PERIOD_S}")
    if not isinstance(spec["limit_hours"], int) or spec["limit_hours"] < 1:
        errs.append("limit_hours must be a whole number >= 1")
    elif not 0 < spec["wait_max_min"] < spec["limit_hours"] * 60:
        errs.append("wait_max_min must be above 0 and below limit_hours, or the task limit ends it")
    for d in spec["cleanup"]:  # a list of str, checked above
        errs.extend(cleanup_dir_problems(Path(d), jobs_root, cleanup_root))
    return errs


def cleanup_dir_problems(d: Path, jobs_root: Path, cleanup_root: Path) -> list[str]:
    """A cleanup dir must be absolute, strictly inside cleanup_root, not a link, and not the root,
    the jobs dir or an ancestor of either: an abort deletes whatever is new in it, so it must be
    a dir only this job writes to."""
    if not d.is_absolute():
        return [f"cleanup dir {d} must be an absolute path"]
    real = _real(d)
    # A junction on any ancestor (one the job can make at runtime) would point the abort's
    # delete at another dir's files, so the resolved path must be the written path.
    if os.path.normcase(real) != os.path.normcase(os.path.normpath(d)):
        return [f"cleanup dir {d} is reached through a junction/symlink ({real})"]
    if not is_under(d, cleanup_root) or real == _real(cleanup_root):
        return [f"cleanup dir {d} must be strictly inside {cleanup_root}"]
    for kept in (jobs_root, FAILED_ROOT):  # logs and failure evidence are never cleaned
        if _real(kept).is_relative_to(real) or real.is_relative_to(_real(kept)):
            return [f"cleanup dir {d} may not contain or be inside {kept}"]
    if d.exists() and d.lstat().st_file_attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        return [f"cleanup dir {d} is a junction/symlink"]
    return []


def evidence_path_problems(p: Path, jobs_root: Path) -> list[str]:
    """An evidence path may not be, contain or sit inside the jobs dir or the failure dir: the
    copy would walk the failure dir it is writing into (and keep every job's logs as evidence)."""
    real = _real(p)
    for kept in (jobs_root, FAILED_ROOT):
        if _real(kept).is_relative_to(real) or real.is_relative_to(_real(kept)):
            return [f"evidence path {p} may not contain or be inside {kept}"]
    return []


def cleanup_dirs_already_there(dirs: list[str]) -> list[str]:
    """A cleanup dir must not exist before the job starts: the job creates it, so it is private
    to the job and an abort deleting what is new in it deletes only what this job made."""
    return [
        f"cleanup dir {d} already exists; use a new dir the job creates"
        for d in dirs
        if Path(d).exists()
    ]


# ---- failure evidence (kept for a person; never deleted here) -----------------------------------

_JOB_FILES = ("spec.json", "status.json", "runner.log", "output.log")


def tail_lines(path: Path, n: int = TAIL_LINES) -> list[str]:
    """The last n lines of a text file, read from its end so a multi-GB log costs only the tail."""
    with path.open("rb") as f:
        pos = f.seek(0, os.SEEK_END)
        data = b""
        while pos > 0 and data.count(b"\n") <= n:
            step = min(1 << 16, pos)
            pos -= step
            f.seek(pos)
            data = f.read(step) + data
    return data.decode("utf-8", errors="replace").splitlines()[-n:]


def new_failure_dir(root: Path, name: str) -> Path:
    """A fresh dir for one failed job: root\\name, or name-2, name-3... when an earlier failure
    under the same name still holds its slot (it is kept until reviewed, never overwritten)."""
    root.mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        d = root / (name if i == 1 else f"{name}-{i}")
        try:
            d.mkdir()
        except FileExistsError:
            continue
        return d
    raise OSError(f"no free failure dir for {name} under {root}")


class _EvidenceCopy:
    """State of one copy_evidence run: the byte budget left, entries visited, the notes, and
    whether every declared path was kept in full."""

    def __init__(self, cap: int) -> None:
        self.budget = cap
        self.visited = 0
        self.notes: list[str] = []
        self.dropped = 0
        self.complete = True
        self.stopped = False

    def note(self, msg: str, *, incomplete: bool = False) -> None:
        """Record a note; a note that says something was not kept also makes the copy incomplete.
        Notes past MAX_EVIDENCE_NOTES are counted, not stored (a huge tree must not make a huge
        MANIFEST)."""
        if incomplete:
            self.complete = False
        if len(self.notes) < MAX_EVIDENCE_NOTES:
            self.notes.append(msg)
        else:
            self.dropped += 1

    def stop(self, why: str) -> None:
        """End the walk with ONE summary note (never dropped), not one note per skipped file."""
        if not self.stopped:
            self.stopped = True
            self.complete = False
            self.notes.append(f"STOPPED: {why}; the rest of the evidence was not visited")


def _copy_entry(src: Path, target: Path, c: _EvidenceCopy) -> None:
    """Copy src (file or tree) to target without following links, within c's budget."""
    if c.stopped:
        return
    if c.visited >= MAX_EVIDENCE_ENTRIES:
        c.stop(f"{MAX_EVIDENCE_ENTRIES} entries visited")
        return
    if c.budget <= 0:
        c.stop("byte budget spent")
        return
    c.visited += 1
    st = src.lstat()
    if st.st_file_attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
        c.note(f"SKIPPED {src}: a junction/symlink, not followed", incomplete=True)
        return
    if src.is_dir():
        target.mkdir(exist_ok=True)
        for child in sorted(src.iterdir()):
            if c.stopped:
                break
            try:
                _copy_entry(child, target / child.name, c)
            except Exception as e:  # one bad entry (disk full, a lone surrogate) must not end it
                c.note(f"NOT COPIED {child}: {type(e).__name__}: {e}", incomplete=True)
        return
    if st.st_size > c.budget:
        msg = f"SKIPPED {src}: {st.st_size} bytes, over the {c.budget} bytes left of the cap"
        c.note(msg, incomplete=True)
        return
    shutil.copy2(src, target, follow_symlinks=False)
    c.note(f"kept {src} ({st.st_size} bytes)")
    c.budget -= st.st_size


def copy_evidence(
    paths: list[str],
    dest: Path,
    cap: int = EVIDENCE_CAP_BYTES,
    cleanup_dirs: Sequence[str] = (),
) -> tuple[list[str], bool]:
    """Copy each declared evidence path into dest\\evidence\\<i>-<name>. Returns (notes, complete):
    complete is True only when EVERY declared path was kept in full, so a caller that is about to
    delete the originals can tell. A path that does not exist outside every cleanup dir has
    nothing to keep; a declared path INSIDE a cleanup dir that does not exist makes it incomplete
    (the job's real log there has another name, and the cleanup would delete it). Anything
    skipped (a link, over the cap, a copy error, a walk stopped by the byte budget or the entry
    cap) makes it incomplete too. Never raises for one bad path."""
    c = _EvidenceCopy(cap)
    try:
        root = dest / "evidence"
        root.mkdir(exist_ok=True)
        for i, raw in enumerate(paths):
            if c.stopped:
                break
            src = Path(raw)
            # "Missing" is decided by the source's own lstat ONLY: copy2/mkdir also raise
            # FileNotFoundError for a destination over MAX_PATH or a source that vanished
            # mid-copy, and treating that as "nothing to keep" let an abort delete the only copy.
            try:
                src.lstat()
            except FileNotFoundError:
                if _inside_any(src, cleanup_dirs):
                    c.note(
                        f"NOT COPIED {src}: declared inside a cleanup dir but it does not exist;"
                        " the job's real logs there may have another name",
                        incomplete=True,
                    )
                else:
                    c.note(f"NOT COPIED {src}: it does not exist")
                continue
            except Exception as e:
                c.note(f"NOT COPIED {src}: {type(e).__name__}: {e}", incomplete=True)
                continue
            try:
                _copy_entry(src, root / f"{i}-{src.name or 'root'}", c)
            except Exception as e:
                c.note(f"NOT COPIED {src}: {type(e).__name__}: {e}", incomplete=True)
    except Exception as e:  # no evidence dir at all: nothing was kept
        c.note(f"NOT COPIED any evidence: {type(e).__name__}: {e}", incomplete=True)
    if c.dropped:
        c.notes.append(f"{c.dropped} further notes not listed")
    if not c.complete:
        c.notes.append("INCOMPLETE: not every evidence path was kept in full")
    return c.notes, c.complete


def _inside_any(path: Path, dirs: Sequence[str]) -> bool:
    """Whether path is (lexically, case-insensitively) a cleanup dir or inside one."""
    p = os.path.normcase(os.path.normpath(str(path)))
    for d in dirs:
        root = os.path.normcase(os.path.normpath(d))
        if p == root or p.startswith(root.rstrip("\\") + "\\"):
            return True
    return False


def _declared_evidence(spec: object) -> list[str]:
    """The spec's evidence paths that are usable (absolute strings); a bad spec yields none."""
    raw = spec.get("evidence", []) if isinstance(spec, dict) else []
    if not isinstance(raw, list):
        return []
    return [p for p in raw if isinstance(p, str) and p and Path(p).is_absolute()]


def _write_tails(job_dir: Path, evidence: list[str], dest: Path) -> list[str]:
    """tail-200.txt: the last TAIL_LINES lines of output.log (the command's stdout and stderr,
    interleaved) and of every evidence path declared as a file."""
    notes: list[str] = []
    parts: list[str] = []
    # (original, its kept copy): an abort's cleanup may have deleted the original by now.
    sources: list[tuple[Path, Path | None]] = [(job_dir / "output.log", None)]
    for i, e in enumerate(evidence):  # the same index copy_evidence names the copy by
        sources.append((Path(e), dest / "evidence" / f"{i}-{Path(e).name or 'root'}"))
    for p, copy in sources:
        src = p
        try:
            if not p.is_file():
                if copy is None or not copy.is_file():
                    continue
                src = copy
            lines = tail_lines(src)
        except OSError as e:
            notes.append(f"no tail of {p}: {e}")
            continue
        what = f"{p} (the kept copy; the original is gone)" if src is not p else str(p)
        parts.append(f"=== last {len(lines)} lines of {what} ===\n" + "\n".join(lines) + "\n")
    (dest / f"tail-{TAIL_LINES}.txt").write_text(
        "\n".join(parts), encoding="utf-8", errors="backslashreplace"
    )
    return notes


def notify(title: str, body: str) -> str:
    """Show a Windows toast for the signed-in user; returns "ok" or why it failed. Never raises:
    a failed toast must not stop the failure from being recorded."""
    xml = (
        "<toast><visual><binding template='ToastGeneric'>"
        f"<text>{_x(title)}</text><text>{_x(body)}</text>"
        "</binding></visual></toast>"
    )
    b64 = base64.b64encode(xml.encode("utf-8")).decode("ascii")
    script = (
        "$ErrorActionPreference='Stop';"
        "[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,"
        "ContentType=WindowsRuntime];"
        "[void][Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,"
        "ContentType=WindowsRuntime];"
        "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')));"
        "$t=[Windows.UI.Notifications.ToastNotification]::new($x);"
        f"$t.Group='{TOAST_GROUP}';"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{TOAST_AUMID}')"
        ".Show($t)"
    )
    cmd = [
        POWERSHELL,
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
        base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
    ]
    try:
        r = subprocess.run(  # noqa: S603 -- fixed system binary, a script built here
            cmd, capture_output=True, text=True, timeout=60, creationflags=_CREATE_NO_WINDOW
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"toast failed: {type(e).__name__}: {e}"
    if r.returncode != 0:
        return f"toast failed: rc={r.returncode} {(r.stderr or r.stdout).strip()[:300]}"
    return "ok"


def _attempt(notes: list[str], what: str, fn: Any, *args: Any) -> Any:
    """fn(*args), or None after a note naming the failure: one best-effort step of keep_failure
    must not stop the others."""
    try:
        return fn(*args)
    except Exception as e:
        notes.append(f"KEEPING FAILED ({what}): {type(e).__name__}: {e}")
        return None


def _job_kind(spec: object) -> str:
    """The spec's declared kind; a missing, non-string or unknown one is a build (it toasts)."""
    kind = spec.get("kind", DEFAULT_KIND) if isinstance(spec, dict) else DEFAULT_KIND
    return kind if isinstance(kind, str) and kind in START_RAM_FLOOR_GB else DEFAULT_KIND


def keep_failure(
    job_dir: Path,
    spec: object,
    state: str,
    reason: str,
    dest: Path | None = None,
    evidence_notes: list[str] | None = None,
) -> tuple[Path | None, list[str]]:
    """Copy a non-done job's files, its declared evidence and the log tails into a fresh dir under
    FAILED_ROOT, write MANIFEST.txt, then toast. Returns (that dir or None, notes). Never raises:
    every step is best effort, whatever cannot be kept is named in the notes and the toast still
    goes out. evidence_notes is the result of an earlier copy_evidence into dest (an abort copies
    before its cleanup); None means copy the evidence now."""
    notes: list[str] = []
    evidence = _declared_evidence(spec)
    if dest is None:
        dest = _attempt(notes, "failure dir", new_failure_dir, FAILED_ROOT, job_dir.name)
    if dest is not None:
        # The job's own files first: they are the cheapest and the most useful, and the evidence
        # walk below may be long or fail.
        for name in _JOB_FILES:
            if not _attempt(notes, name, (job_dir / name).is_file):
                continue
            if _attempt(notes, name, shutil.copy2, job_dir / name, dest / name) is not None:
                notes.append(f"kept {job_dir / name}")
        if evidence_notes is None:
            result = _attempt(notes, "evidence", copy_evidence, evidence, dest)
            evidence_notes = result[0] if result else []
        notes += evidence_notes
        notes += _attempt(notes, "tails", _write_tails, job_dir, evidence, dest) or []
    where = str(dest) if dest is not None else str(job_dir)
    short = f" ({reason[:160]})" if reason else ""
    body = f"{job_dir.name}: {state}{short}. Logs: {where}"
    kind = _job_kind(spec)
    if kind in TOAST_KINDS:
        toast = _attempt(notes, "toast", notify, "Reclaim background job failed", body)
        notes.append(f"toast: {toast if toast is not None else 'not sent'}")
    else:
        notes.append(f"toast: skipped (kind={kind})")
    if dest is not None:
        text = (
            f"job {job_dir.name} ended {state}: {reason or '-'}\n"
            f"kept {_now().isoformat()} from {job_dir}\n\n" + "\n".join(notes) + "\n"
        )
        # backslashreplace: a lone surrogate in a path must not lose the MANIFEST.
        _attempt(
            notes, "MANIFEST", (dest / "MANIFEST.txt").write_text, text, "utf-8", "backslashreplace"
        )
    return dest, notes


# ---- runner (what the scheduled task executes) ---------------------------------------------------


class Runner:
    def __init__(self, job_dir: Path, cleanup_root: Path = CLEANUP_ROOT) -> None:
        self.dir = job_dir
        self.cleanup_root = cleanup_root
        self.spec: dict[str, Any] = {}
        self.status: dict[str, Any] = {"name": job_dir.name, "state": "starting"}
        self.kill_exit_code = _TASKKILL_EXIT_CODE  # what kill() last gave the child tree
        self.kept: Path | None = None  # the failure dir, once one was made for the evidence
        self.evidence_notes: list[str] | None = None  # set once copy_evidence ran to the end
        self.evidence_complete = False

    def cancel_requested(self) -> str | None:
        """The operator's reason when cancel.request exists, else None. The file's existence is
        the request: an unreadable or malformed one still cancels (with a note), because a
        request that cannot be read must not be ignored."""
        path = self.dir / CANCEL_FILE
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            reason = data.get("reason") if isinstance(data, dict) else None
            return str(reason) if reason else "no reason given"
        except Exception:  # any unreadable shape (RecursionError on deep JSON too) still cancels
            return "request file unreadable"

    def keep_evidence(self) -> bool:
        """Copy the declared evidence now, before an abort's cleanup can remove any of it. True
        only when EVERY declared path was kept in full; the caller must not delete otherwise."""
        if self.evidence_notes is not None:  # already copied
            return self.evidence_complete
        try:
            if self.kept is None:
                self.kept = new_failure_dir(FAILED_ROOT, self.dir.name)
            cleanup = self.spec.get("cleanup", [])
            notes, complete = copy_evidence(
                _declared_evidence(self.spec),
                self.kept,
                cleanup_dirs=[d for d in cleanup if isinstance(d, str)]
                if isinstance(cleanup, list)
                else [],
            )
        except Exception as e:  # finish() retries the copy into the same dir, if there is one
            self.log(f"WARNING: evidence not kept before cleanup: {type(e).__name__}: {e}")
            return False
        self.evidence_notes, self.evidence_complete = notes, complete
        self.log(f"evidence kept in {self.kept}: {len(notes)} notes, complete={complete}")
        with contextlib.suppress(Exception):
            (self.kept / "evidence-notes.txt").write_text(
                "\n".join(notes) + "\n", "utf-8", "backslashreplace"
            )
        return complete

    def log(self, msg: str) -> None:
        # backslashreplace: a lone surrogate in a path must not turn a log line into a crash.
        with (
            contextlib.suppress(OSError),
            (self.dir / "runner.log").open("a", encoding="utf-8", errors="backslashreplace") as f,
        ):
            f.write(f"{_now().isoformat()} {msg}\n")

    def save(self, **fields: Any) -> None:
        """Never raises: a reader holding status.json open (Windows denies the replace) must not
        stop the watchdog. Retries, then logs and carries on; the heartbeat shows the gap."""
        self.status.update(fields, heartbeat=_now().isoformat())
        tmp = self.dir / "status.json.tmp"
        for attempt in range(10):
            try:
                # Unlink first: writing through a link left at this name would overwrite its target.
                tmp.unlink(missing_ok=True)
                tmp.write_text(json.dumps(self.status, indent=1), encoding="utf-8")
                tmp.replace(self.dir / "status.json")
            except OSError as e:
                if attempt == 9:
                    self.log(f"WARNING: status.json not written: {e}")
                time.sleep(0.2)
            else:
                return

    def sample(self) -> tuple[float, dict[str, float]]:
        free: dict[str, float] = {}
        for drive in self.spec["disk_floors"]:
            with contextlib.suppress(OSError):  # unread = missing = a breach (disk_breaches)
                free[drive] = disk_free_gb(drive)
        return free_ram_gb(), free

    def run(self) -> int:
        """Every path ends in finish(): an END line and a terminal state."""
        if (self.dir / "status.json").exists():  # a task re-run must not repeat the job
            self.log("REFUSED: this job already ran (status.json exists)")
            return 1
        try:
            self.spec = json.loads((self.dir / "spec.json").read_text(encoding="utf-8"))
            errs = validate_spec(self.spec, self.dir.parent, self.cleanup_root)
        except Exception as e:  # a bad spec ends in an END line, never a crash
            errs = [f"spec.json unusable: {type(e).__name__}: {e}"]
        if errs:
            return self.finish("error", None, "; ".join(errs))
        try:
            return self._run()
        except Exception as e:  # the END line and status must exist whatever happens
            return self.finish("error", None, f"{type(e).__name__}: {e}")

    def _run(self) -> int:
        s = self.spec
        floors: dict[str, float] = s["disk_floors"]
        self.log(f"runner pid={os.getpid()} spec={json.dumps(s)}")
        self.save(state="waiting", runner_pid=os.getpid())
        ok, start = 0, time.monotonic()
        while ok < 3:
            asked = self.cancel_requested()
            if asked is not None:  # never started: nothing to kill, nothing to clean
                self.log("cancel requested before the job started; the command never ran")
                return self.finish("cancelled", None, f"cancelled by operator: {asked}")
            ram, free = self.sample()
            breaches = disk_breaches(free, floors)
            ok = start_gate_step(ok, ram, s["start_ram_gb"], not breaches)
            self.log(f"gate free_ram={ram:.2f}GB disks={_fmt(free)} breaches={breaches} ok={ok}")
            self.save(free_ram_gb=round(ram, 2))
            if ok >= 3:
                break
            if time.monotonic() - start > s["wait_max_min"] * 60:
                return self.finish("gave_up", None, "start gate never met")
            time.sleep(s["gate_seconds"])

        there = cleanup_dirs_already_there(s["cleanup"])
        if there:
            return self.finish("error", None, "; ".join(there))
        before: dict[str, list[str]] = {d: [] for d in s["cleanup"]}
        self.save(state="running")
        artifacts_before = {f: file_state(f) for f in s.get("expect_files", [])}
        started = time.time()
        with (self.dir / "output.log").open("ab") as out:
            child = subprocess.Popen(  # noqa: S603 -- the command the launching session wrote
                s["command"],
                cwd=s["cwd"],
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                # A hidden console of its own, in its own process group: no Ctrl-C/close event
                # from any other console can reach the job. Suspended, so the Job Object holds
                # the child before it runs: it cannot exit or spawn anything uncontained first.
                creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED,
            )
            job, rc, reason, cancelled = None, -1, "", None
            try:
                job = _job_for(int(child._handle))  # type: ignore[attr-defined]
                self.log(f"started child pid={child.pid} job_object={'yes' if job else 'NO'}")
                self.save(child_pid=child.pid, job_object=bool(job))
                if job is None:  # a dying runner would leave the running job unwatched
                    # The child is still suspended and has run nothing, so no grandchild exists;
                    # the abort path below (kill() + confirmed wait) ends it, no kill here.
                    reason = "could not put the job in a Job Object"
                elif not resume_threads(child.pid):
                    reason = "could not resume the suspended child"
                else:
                    rc, reason, cancelled = self._watch(child, floors)
            except BaseException as e:
                reason = f"watchdog failed: {type(e).__name__}: {e}"
            if cancelled is not None:  # an operator's stop is not an abort: no cleanup below
                self.log(f"CANCEL: requested by operator ({cancelled}); ending the child tree")
                dead = self.kill(child, job)
                self.log("cleanup SKIPPED: cancelled by operator; partial output left in place")
                own = child.returncode
                if dead and own is not None and own != self.kill_exit_code:
                    # The child exited on its own between _watch's poll and the kill (our kill
                    # sets kill_exit_code, so any other code is the child's own): a cancel never
                    # relabels a real outcome, so it is judged like any finished child.
                    self.log(f"the child had already exited rc={own}; judged as usual")
                    state, why = self._judge(own, started, artifacts_before)
                    return self.finish(state, own, why)
                if not dead:
                    # A child that may still be running unwatched is a real problem, not a quiet
                    # stop: it ends `aborted`, which keeps the evidence and toasts.
                    return self.finish(
                        "aborted",
                        None,
                        f"cancel requested ({cancelled}) but the child tree was not confirmed dead",
                    )
                return self.finish("cancelled", None, f"cancelled by operator: {cancelled}")
            if reason:
                self.log(f"ABORT: {reason}")
                dead = self.kill(child, job)
        if not reason:
            state, why = self._judge(rc, started, artifacts_before)
            return self.finish(state, rc, why)
        kept = self.keep_evidence()  # before the cleanup below can delete partial output it names
        if not dead:
            self.log("cleanup SKIPPED: the job is not confirmed dead, so its output may change")
        elif not kept and s["cleanup"]:
            # Deleting files that were not (fully) copied would lose them; leaving them is safe.
            self.log("cleanup SKIPPED: the declared evidence was not kept in full")
            reason += "; cleanup skipped: evidence not kept in full, partial output left in place"
        else:
            try:
                self.cleanup({k: set(v) for k, v in before.items()})
            except Exception as e:  # still an abort: say so, with what failed
                self.log(f"cleanup FAILED: {type(e).__name__}: {e}")
        return self.finish("aborted", None, reason)

    def _judge(
        self, rc: int, started: float, before: dict[str, tuple[int, int] | None]
    ) -> tuple[str, str]:
        """(state, reason) for a child that exited on its own: a nonzero rc fails; rc 0 is done
        only when every declared success check is met, else suspect."""
        if rc != 0:
            return "failed", ""
        output = (self.dir / "output.log").read_bytes().decode("utf-8", errors="replace")
        found, unmet = check_outputs(
            self.spec.get("expect_files", []),
            self.spec.get("expect_lines", []),
            output,
            started,
            before,
        )
        for a in found:
            self.log(
                f"artifact {a['path']} bytes={a['bytes']} mtime={a['mtime']} sha256={a['sha256']}"
            )
        self.save(artifacts=found)
        for u in unmet:
            self.log(f"CHECK FAILED: {u}")
        return ("suspect", "; ".join(unmet)) if unmet else ("done", "")

    def _watch(
        self, child: subprocess.Popen[bytes], floors: dict[str, float]
    ) -> tuple[int, str, str | None]:
        """Sample until the child exits (its rc, "", None), a floor is crossed (-1, the reason,
        None) or the operator asks for a cancel (-1, "", the operator's reason). The request is
        looked for once per sample, so it is noticed within one sample_seconds; a child that
        exits first is judged as usual."""
        s, low = self.spec, 0
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                return child.wait(timeout=s["sample_seconds"]), "", None
            asked = self.cancel_requested()
            if asked is not None:
                own = child.poll()
                if own is not None:  # it exited on its own first: judged as usual, never relabelled
                    return own, "", None
                return -1, "", asked
            ram, free = self.sample()
            low = low_ram_step(low, ram, s["abort_ram_gb"])
            breaches = disk_breaches(free, floors)
            self.log(f"sample free_ram={ram:.2f}GB disks={_fmt(free)} low={low}")
            self.save(free_ram_gb=round(ram, 2))
            if low >= 2:
                return -1, f"free RAM {ram:.2f} GB < {s['abort_ram_gb']} GB for 2 samples", None
            if breaches:
                return -1, f"disk floor crossed on {breaches} ({_fmt(free)})", None

    def kill(self, child: subprocess.Popen[bytes], job: int | None) -> bool:
        """End the child tree; True once the child is confirmed gone. Sets kill_exit_code to the
        code the child gets from the path that ended it (Job Object, else the taskkill fallback)."""
        self.kill_exit_code = _TASKKILL_EXIT_CODE
        if job and ctypes.windll.kernel32.TerminateJobObject(ctypes.c_void_p(job), _KILL_EXIT_CODE):
            self.kill_exit_code = _KILL_EXIT_CODE
        with contextlib.suppress(OSError):  # the wait below decides whether the kill worked
            subprocess.run(  # noqa: S603 -- fixed system binary, our own child's PID
                [TASKKILL, "/PID", str(child.pid), "/T", "/F"],
                capture_output=True,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
        try:
            child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.log("WARNING: child still alive 60 s after the kill")
            return False
        self.log(f"child tree ended (rc={child.returncode})")
        return True

    def cleanup(self, before: dict[str, set[str]]) -> None:
        for d, names in before.items():
            problems = cleanup_dir_problems(Path(d), self.dir.parent, self.cleanup_root)
            if problems:
                self.log(f"REFUSED cleanup of {d}: {problems}")
                continue
            delete, notes = plan_cleanup(Path(d), names, self.cleanup_root)
            for n in notes:
                self.log(n)
            self.log(f"partial output in {d}: {[p.name for p in delete]}")
            for p in delete:
                if p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    p.unlink(missing_ok=True)
                self.log(f"removed {p}" if not p.exists() else f"COULD NOT remove {p}")

    def finish(self, state: str, rc: int | None, reason: str) -> int:
        """Record the end state once. A second call (run() re-finishing after an error escaped
        the first) changes nothing: no overwritten state, no second failure dir or toast."""
        recorded = self.status.get("state")
        if recorded in TERMINAL:
            return 0 if recorded == "done" else 1
        self.save(state=state, rc=rc, reason=reason, ended=_now().isoformat())
        self.log(f"END state={state} rc={rc} reason={reason or '-'}")
        if state not in QUIET_ENDS:  # only genuine failures keep evidence and toast
            try:
                # After the END line, so the kept runner.log and status.json are the final ones.
                dest, notes = keep_failure(
                    self.dir, self.spec, state, reason, self.kept, self.evidence_notes
                )
                fine = ("kept ", "toast: ok", "toast: skipped")
                bad = [n for n in notes if not n.startswith(fine)]
                self.log(f"failure kept in {dest}; {len(notes)} notes; problems: {bad or 'none'}")
                skipped = [n for n in notes if n.startswith("toast: skipped")]
                if skipped:  # the record shows the choice, not a silent absence
                    self.log(f"{skipped[0]}; the failure is in {dest}")
            except Exception as e:  # keep_failure never raises; the end state is recorded anyway
                self.log(f"WARNING: failure not kept: {type(e).__name__}: {e}")
        return 0 if state == "done" else 1


def _fmt(free: dict[str, float]) -> str:
    return ",".join(f"{d}{v:.1f}GB" for d, v in sorted(free.items()))


# ---- launcher -----------------------------------------------------------------------------------

_ESC = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}


# Characters XML 1.0 allows; anything else (a control char, a lone surrogate from a bad path)
# makes the toast's XML unloadable or its UTF-8 encoding raise, so it is replaced first.
_XML_INVALID = re.compile("[^\\t\\n\\r\\x20-\\ud7ff\\ue000-\\ufffd\\U00010000-\\U0010ffff]")


def _x(value: str) -> str:
    return "".join(_ESC.get(c, c) for c in _XML_INVALID.sub("?", value))


def task_xml(name: str, python: str, script: str, job_dir: Path, limit_hours: int) -> str:
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ['USERNAME']}".lstrip("\\")
    now = _now().replace(tzinfo=None)
    end = now + dt.timedelta(hours=limit_hours + 24)
    args = f'"{script}" run "{job_dir}"'
    desc = f"Reclaim detached job {name} (packaging/detached_job.py). Logs: {job_dir}"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{_x(desc)}</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{now.isoformat()}</StartBoundary>
      <EndBoundary>{end.isoformat()}</EndBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{_x(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable>
    <ExecutionTimeLimit>PT{limit_hours}H</ExecutionTimeLimit>
    <DeleteExpiredTaskAfter>P1D</DeleteExpiredTaskAfter>
    <Priority>6</Priority>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{_x(python)}</Command><Arguments>{_x(args)}</Arguments></Exec>
  </Actions>
</Task>
"""


def valid_name(name: str) -> bool:
    """A job name is one path segment: ASCII letters, digits, - and _ (no '..', no separators).
    ASCII only: the name becomes a task name, a dir name and console output."""
    if name.isascii() and name.replace("-", "").replace("_", "").isalnum():
        return True
    _say("error: --name may hold only ASCII letters, digits, - and _", err=True)
    return False


def launch(a: argparse.Namespace) -> int:
    if not a.command:
        _say("error: give the command after --", err=True)
        return 2
    if not valid_name(a.name):
        return 2
    spec = {
        "name": a.name,
        "command": a.command,
        "cwd": a.cwd,
        "kind": a.kind,
        "start_ram_gb": a.start_ram_gb,
        "abort_ram_gb": a.abort_ram_gb,
        "disk_floors": {},
        "cleanup": a.cleanup,
        "wait_max_min": a.wait_max_min,
        "gate_seconds": a.gate_seconds,
        "sample_seconds": a.sample_seconds,
        "limit_hours": a.limit_hours,
        "expect_files": a.expect_file,
        "expect_lines": a.expect_line,
        "evidence": a.evidence,
        "cancel": CANCEL_CAPABILITY,
    }
    if git_bash_conversion_on(dict(os.environ)):
        _say(
            "error: launched from Git Bash with path conversion on, so the command may already "
            "be rewritten (/c -> C:/, /c/a:/c/b -> C:\\a;C:\\b); prefix the launch with "
            "MSYS_NO_PATHCONV=1, or launch from PowerShell",
            err=True,
        )
        return 2
    if not a.expect_file and not a.expect_line:
        _say(
            "error: declare a success check: --expect-file PATH and/or --expect-line TEXT "
            "(rc 0 alone is not success)",
            err=True,
        )
        return 2
    if a.watch is None:
        _say(
            "error: say who learns that the job ended: --watch (stay until then; run this as a "
            "background task, so its completion is the notice) or --no-watch (nobody is told)",
            err=True,
        )
        return 2
    try:
        spec["disk_floors"] = parse_disk_floors(a.disk)
    except ValueError as e:
        _say(f"error: {e}", err=True)
        return 2
    errs = validate_spec(spec, JOBS_ROOT, CLEANUP_ROOT) + cleanup_dirs_already_there(a.cleanup)
    if errs:
        for err in errs:
            _say(f"error: {err}", err=True)
        return 2
    job_dir = JOBS_ROOT / a.name
    if job_dir.exists():
        _say(f"error: {job_dir} exists; pick a new --name", err=True)
        return 2
    sweep_orphans()  # a dead job's failure is recorded by whichever command runs next
    job_dir.mkdir(parents=True)
    (job_dir / "spec.json").write_text(json.dumps(spec, indent=1), encoding="utf-8")
    # The base interpreter's pythonw.exe, not the venv's: the venv launcher starts a console
    # python.exe, and a console lets a Ctrl-C/close event end the runner (0xC000013A, seen in
    # the first proof run). The runner is stdlib-only, so it needs nothing from the venv.
    python = str(Path(sys.base_prefix) / "pythonw.exe")
    xml = task_xml(a.name, python, str(Path(__file__).resolve()), job_dir, a.limit_hours)
    fd, xml_path = tempfile.mkstemp(suffix=".xml", dir=job_dir)
    with os.fdopen(fd, "w", encoding="utf-16") as f:
        f.write(xml)
    task = TASK_PREFIX + a.name
    for cmd in (
        [SCHTASKS, "/Create", "/TN", task, "/XML", xml_path],
        [SCHTASKS, "/Run", "/TN", task],
    ):
        r = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
        if r.returncode != 0:
            _say(f"error: {' '.join(cmd)}: {r.stdout}{r.stderr}", err=True)
            return 1
    _say(f"launched task {task}; logs in {job_dir}")
    return wait(a) if a.watch else 0


def wait(a: argparse.Namespace) -> int:
    """Blocks until the job has ended or is proved dead, then prints how it ended and the last
    lines of its output, and returns what `status` returns. A job that only looks stale (the PC
    slept, a status file mid-replace) gets WAIT_STALE_POLLS polls to come back before 3 is
    returned: a watcher that never returns would be as silent as none."""
    if not valid_name(a.name):
        return 2
    spec = JOBS_ROOT / a.name / "spec.json"
    if not spec.is_file():
        _say(f"no job named {a.name}", err=True)
        return 1
    stale = 0
    while True:
        shown = io.StringIO()
        try:
            with contextlib.redirect_stdout(shown):
                rc = status(a) if spec.is_file() else 3  # 3: the jobs folder went away
        except (OSError, ValueError, KeyError, TypeError) as e:
            rc = 3
            shown.write(f"status unreadable: {e}")
        stale = stale + 1 if rc == 3 else 0
        if rc != 2 and (rc != 3 or stale >= WAIT_STALE_POLLS):
            break
        time.sleep(WAIT_POLL_S)
    _say(shown.getvalue().strip())
    _say(f"job {a.name} {'ended' if rc != 3 else 'stopped reporting'}, status exit {rc}")
    with contextlib.suppress(OSError):
        out = (JOBS_ROOT / a.name / "output.log").read_text(encoding="utf-8", errors="replace")
        _say("\n".join(line[:300] for line in out.splitlines()[-5:]))
    return rc


def _read_status(path: Path) -> Any:
    """status.json, parsed. Windows can refuse the read while the runner is replacing the file (a
    cancel was lost that way in a full test run, 29 Dec 2026), so a refusal is retried for about
    2 s before it is raised."""
    for attempt in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.01 * (attempt + 1))
    raise AssertionError("unreachable")


def status(a: argparse.Namespace) -> int:
    if not valid_name(a.name):
        return 2
    path = JOBS_ROOT / a.name / "status.json"
    if not path.exists():
        spec_path = JOBS_ROOT / a.name / "spec.json"
        if not spec_path.exists():
            _say(f"no job named {a.name}")
            return 1
        age = time.time() - spec_path.stat().st_mtime
        if age > stale_after_s(a.name):
            _say(f"never started: no status.json {round(age)} s after launch")
            return 3
        _say(f"no status yet ({path}); the task may not have started")
        return 2
    try:
        st = _read_status(path)
    except OSError as e:  # 3, not 1: 1 would claim that the job ended without being done
        _say(f"status.json of {a.name} cannot be read ({type(e).__name__}); cannot tell")
        return 3
    except RecursionError:  # absurdly nested JSON: refuse, never a traceback
        _say(f"refusing: status.json of {a.name} is unreadable (nested too deeply)", err=True)
        return 1
    stored = dict(st)  # as read: `record_orphan` compares it with the file again before it writes
    age = (_now() - dt.datetime.fromisoformat(st["heartbeat"])).total_seconds()
    st["heartbeat_age_s"] = round(age)
    live_orphan = False
    if st["state"] not in TERMINAL and age > stale_after_s(a.name):
        st["state"] = "stale"  # the runner stopped sampling: killed, logged off, rebooted
        live_orphan, facts = orphan_verdict(a.name, stored)
        if live_orphan:
            # Proved dead: record it now (state first, then the kept logs and the toast), so the
            # failure is noticed by whoever looks first, not only by `forget`. The next status
            # sees a terminal state and records nothing more.
            if record_orphan(a.name, stored, facts):
                st["state"], st["orphan_proof"] = "orphaned", facts
            else:
                live_orphan = False
                st["orphan_unproven"] = f"proved ({facts}) but could not be recorded"
        else:
            st["orphan_unproven"] = facts
    _say(json.dumps(st, indent=1))
    if live_orphan:
        return 4
    if st["state"] in TERMINAL:
        return 0 if st["state"] == "done" else 1
    return 3 if st["state"] == "stale" else 2


def cancel(a: argparse.Namespace) -> int:
    """Record an operator cancel for a job that has not ended: writes cancel.request (requested
    time, reason, this process's pid) atomically and returns. It ends nothing itself; the job's
    own runner sees the file at its next sample and ends its child tree. Exit 0 recorded, 1
    refused (unknown or already finished job), 2 bad name."""
    if not valid_name(a.name):
        return 2
    job_dir = JOBS_ROOT / a.name
    if not (job_dir / "spec.json").is_file():
        _say(f"refusing: no job named {a.name}", err=True)
        return 1
    try:
        capable = json.loads((job_dir / "spec.json").read_text(encoding="utf-8")).get("cancel")
    except (OSError, ValueError, AttributeError, RecursionError):
        capable = None
    if not capable:
        _say(
            f"refusing: {a.name}: this job's runner predates cancel; it will not see the request",
            err=True,
        )
        return 1
    try:
        state = _read_status(job_dir / "status.json").get("state")
    except FileNotFoundError:
        state = None  # launched, runner not started yet: the start gate will see the request
    except (OSError, ValueError, AttributeError, RecursionError):
        _say(f"refusing: status.json of {a.name} is unreadable; cannot tell if it ended", err=True)
        return 1
    if state in TERMINAL:
        _say(f"refusing: job {a.name} already ended (state={state})", err=True)
        return 1
    request = {
        "requested": _now().isoformat(),
        "reason": a.reason,
        "requested_by_pid": os.getpid(),
    }
    # A name no other call shares (pid + random), so concurrent cancels never collide on it.
    tmp = job_dir / f"{CANCEL_FILE}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_text(json.dumps(request, indent=1), encoding="utf-8")
        for attempt in range(20):
            try:
                tmp.replace(job_dir / CANCEL_FILE)
                break
            except PermissionError:
                # Windows refuses a replace while another cancel's replace of the same target
                # is in flight; that clears in milliseconds, so retry briefly, then give up.
                if attempt == 19:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except OSError as e:
        tmp.unlink(missing_ok=True)
        _say(f"error: could not record the cancel request: {e}", err=True)
        return 1
    _say(
        f"cancel request recorded for {a.name} ({job_dir / CANCEL_FILE}); the job's runner ends"
        " it within one gate or sample period and it will show state=cancelled (or, if the job"
        " finished first, its own end state)"
    )
    return 0


def stale_after_s(name: str) -> float:
    """A live runner saves at least once per gate/sample period; allow 3 periods plus a minute."""
    spec = json.loads((JOBS_ROOT / name / "spec.json").read_text(encoding="utf-8"))
    return 3 * float(max(spec["gate_seconds"], spec["sample_seconds"])) + 60


def pid_alive(pid: int) -> bool | None:
    """Is a process with this pid running? True/False, or None when it cannot be told. Opens a
    query-only handle (PROCESS_QUERY_LIMITED_INFORMATION); it never signals or ends anything. A
    reused pid reads as alive, which is the conservative answer."""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        err = ctypes.GetLastError()
        if err == _ERROR_INVALID_PARAMETER:
            return False
        return True if err == _ERROR_ACCESS_DENIED else None  # denied = it exists
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return None
        return code.value == _STILL_ACTIVE
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))


def task_running(task: str) -> bool | None:
    """True if the scheduled task is Running, False if its status proves it is not, None when the
    query fails or its output cannot be parsed or recognized (never guessed)."""
    try:
        r = subprocess.run(  # noqa: S603 -- fixed system binary, our own task name
            [SCHTASKS, "/Query", "/TN", task, "/FO", "CSV", "/NH", "/V"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            creationflags=_CREATE_NO_WINDOW,
        )
        if r.returncode != 0:
            return None
        rows = [row for row in csv.reader(r.stdout.splitlines()) if row]
    except (OSError, subprocess.SubprocessError, csv.Error, UnicodeError):  # text=True decode
        return None
    # /V columns: HostName, TaskName, Next Run Time, Status, ... ; only our task's own row counts.
    ours = [row for row in rows if len(row) > 3 and row[1].lstrip("\\").lower() == task.lower()]
    if len(ours) != 1:
        return None
    state = ours[0][3].strip().lower()
    if state == "running":
        return True
    return False if state in _TASK_NOT_RUNNING else None


def orphan_verdict(name: str, st: dict[str, Any]) -> tuple[bool, str]:
    """(True, the facts that prove it) only when the stored state is non-terminal, the heartbeat
    is older than stale_after_s, the runner pid is not alive and the task is not Running. Every
    other answer, including any check that cannot be made, is (False, why): fail closed."""
    state = st.get("state")
    if not isinstance(state, str) or state in TERMINAL:
        return False, f"stored state {state!r} is not a non-terminal state"
    try:
        age = (_now() - dt.datetime.fromisoformat(st["heartbeat"])).total_seconds()
        limit = stale_after_s(name)
    except (KeyError, TypeError, ValueError, OSError) as e:
        return False, f"heartbeat or spec unreadable ({type(e).__name__}); cannot tell"
    if age <= limit:
        return False, f"heartbeat is {round(age)} s old, within the {round(limit)} s limit"
    pid = st.get("runner_pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid <= _MAX_PID:
        return False, f"no usable runner_pid in status.json ({pid!r}); cannot tell"
    alive = pid_alive(pid)
    if alive is None:
        return False, f"could not tell whether runner pid {pid} is alive"
    if alive:
        return False, f"runner pid {pid} is alive (a reused pid also counts as alive)"
    running = task_running(TASK_PREFIX + name)
    if running is None:
        return False, f"could not tell whether task {TASK_PREFIX + name} is running"
    if running:
        return False, f"task {TASK_PREFIX + name} is Running"
    return True, (
        f"stored state {state!r} is non-terminal; heartbeat {round(age)} s old (limit"
        f" {round(limit)} s); runner pid {pid} is not alive; task {TASK_PREFIX + name} is not"
        " Running"
    )


_VERIFIED_KEYS = ("state", "heartbeat", "runner_pid")


def _unchanged_since(path: Path, st: dict[str, Any]) -> bool:
    """Re-read status.json and compare the fields the orphan proof rested on with the snapshot.
    A runner that wrote again after the checks began changes at least its heartbeat, so any
    difference, or an unreadable file, means the proof is stale: the caller must not overwrite."""
    try:
        now = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(now, dict) and all(now.get(k) == st.get(k) for k in _VERIFIED_KEYS)


def record_orphan(name: str, st: dict[str, Any], facts: str) -> bool:
    """Write the orphaned job as terminal into status.json (old fields kept, old heartbeat kept as
    evidence) and an END line into runner.log. False, with nothing logged as done, if the status
    write fails: the caller must then not delete the task."""
    job_dir = JOBS_ROOT / name
    ended = _now().isoformat()
    new = {**st, "orphaned_from": st.get("state"), "state": "orphaned", "reason": facts}
    new["ended"] = ended
    tmp = job_dir / "status.json.tmp"
    try:
        tmp.unlink(missing_ok=True)  # as Runner.save: never write through a link at this name
        tmp.write_text(json.dumps(new, indent=1), encoding="utf-8")
        if not _unchanged_since(job_dir / "status.json", st):
            tmp.unlink(missing_ok=True)
            _say(
                "error: status.json changed while the orphan checks ran (the runner may be"
                " alive); not recorded, task not deleted",
                err=True,
            )
            return False
        tmp.replace(job_dir / "status.json")
    except OSError as e:
        _say(f"error: could not record the orphaned state: {e}", err=True)
        return False
    with (
        contextlib.suppress(OSError),
        (job_dir / "runner.log").open("a", encoding="utf-8") as f,
    ):
        f.write(f"{ended} END state=orphaned rc=- reason={facts}\n")
    spec: object = {}
    with contextlib.suppress(OSError, ValueError):
        spec = json.loads((job_dir / "spec.json").read_text(encoding="utf-8"))
    dest, notes = keep_failure(job_dir, spec, "orphaned", facts)
    # stderr: `status` prints its JSON on stdout and calls this too.
    _say(f"failure kept in {dest} ({len(notes)} notes; {notes[-1]})", err=True)
    return True


def sweep_orphans() -> None:
    """Record every job under JOBS_ROOT that is PROVED orphaned (the same proof as `status`), so
    the next `launch` notices a job that died without its runner. Cheap for the usual case: a
    terminal or fresh-heartbeat job is skipped before any process or task query. Never raises:
    a launch must not fail because an old job dir is unreadable."""
    try:
        dirs = sorted(d for d in JOBS_ROOT.iterdir() if d.is_dir())
    except OSError:
        return
    for d in dirs:
        try:
            st = json.loads((d / "status.json").read_text(encoding="utf-8"))
            if not isinstance(st, dict) or st.get("state") in TERMINAL:
                continue
            orphaned, facts = orphan_verdict(d.name, st)
            if orphaned and record_orphan(d.name, st, facts):
                _say(f"recorded job {d.name} as orphaned: {facts}", err=True)
        except FileNotFoundError:  # no status.json: never started, nothing to record
            continue
        except Exception as e:  # unreadable status or spec: leave it for `status`
            _say(f"note: not checked for orphaning: {d.name}: {type(e).__name__}", err=True)


def forget(a: argparse.Namespace) -> int:
    if not valid_name(a.name):
        return 2
    path = JOBS_ROOT / a.name / "status.json"
    try:
        st = _read_status(path) if path.exists() else {}
    except OSError as e:
        _say(
            f"refusing: status.json of {a.name} cannot be read ({type(e).__name__}); cannot tell"
            " if the job ended",
            err=True,
        )
        return 1
    if st.get("state") not in TERMINAL:
        orphaned, facts = orphan_verdict(a.name, st)
        if not orphaned:
            _say(
                f"refusing: job {a.name} is not finished (state={st.get('state')}); not proved"
                f" orphaned: {facts}",
                err=True,
            )
            return 1
        if not record_orphan(a.name, st, facts):
            return 1
        _say(f"job {a.name} recorded as orphaned: {facts}")
    r = subprocess.run(  # noqa: S603 -- fixed system binary, our own task name
        [SCHTASKS, "/Delete", "/TN", TASK_PREFIX + a.name, "/F"],
        capture_output=True,
        text=True,
        check=False,
    )
    _say((r.stdout + r.stderr).strip())
    return r.returncode


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    la = sub.add_parser("launch")
    la.add_argument("--name", required=True)
    la.add_argument("--cwd", default=str(Path.cwd()))
    la.add_argument(
        "--kind",
        choices=sorted(START_RAM_FLOOR_GB),
        default=DEFAULT_KIND,
        help="build/install toast on failure; verify (tests, mutation runs) and soak do not",
    )
    la.add_argument(
        "--watch",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="stay until the job ends (--no-watch: return at once); one of the two is required",
    )
    la.add_argument("--start-ram-gb", type=float, default=8.0)
    la.add_argument("--abort-ram-gb", type=float, default=2.0)
    la.add_argument("--disk", action="append", default=None, help="DRIVE=GB, repeatable")
    la.add_argument("--cleanup", action="append", default=[], help="dir under D:\\reclaim-build")
    la.add_argument("--wait-max-min", type=float, default=600)
    la.add_argument("--gate-seconds", type=float, default=20)
    la.add_argument("--sample-seconds", type=float, default=15)
    la.add_argument("--limit-hours", type=int, default=12)
    la.add_argument("--expect-file", action="append", default=[], help="absolute path, repeatable")
    la.add_argument("--expect-line", action="append", default=[], help="output text, repeatable")
    la.add_argument(
        "--evidence",
        action="append",
        default=[],
        help="absolute file or dir copied to FAILED_ROOT if the job does not end done; repeatable",
    )
    la.add_argument("command", nargs=argparse.REMAINDER)
    for name in ("status", "wait", "forget"):
        sub.add_parser(name).add_argument("name")
    ca = sub.add_parser("cancel")
    ca.add_argument("name")
    ca.add_argument("--reason", default="operator cancel", help="why; recorded in the job's end")
    sub.add_parser("run").add_argument("job_dir")
    a = p.parse_args(argv)
    if a.cmd == "launch":
        if a.command and a.command[0] == "--":
            a.command = a.command[1:]
        if a.disk is None:
            a.disk = ["C:=20", "D:=50"]
        return launch(a)
    if a.cmd == "status":
        return status(a)
    if a.cmd == "wait":
        return wait(a)
    if a.cmd == "forget":
        return forget(a)
    if a.cmd == "cancel":
        return cancel(a)
    return Runner(Path(a.job_dir)).run()


if __name__ == "__main__":
    sys.exit(main())
