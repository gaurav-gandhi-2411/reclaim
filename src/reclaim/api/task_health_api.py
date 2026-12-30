from __future__ import annotations

# GET /api/health/scheduled-tasks: is each background task actually running? Combines the
# task's own last-run record with Windows' typed Task Scheduler query (see reclaim.task_health
# for the stale rules). Its own endpoint, not a field on /settings/autoclean: that one is a
# Settings-page detail that answers 409 when the query fails, whereas this one backs an
# always-visible banner and must degrade ("unknown"), never error.
import functools
import getpass
import threading
import time
from collections.abc import Collection
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime
from pathlib import Path

import structlog

from reclaim import autoclean_schedule, growth_schedule, task_health
from reclaim.api.schemas import (
    ScheduledTasksHealthOut,
    TaskHealthOut,
    TaskRunRecordOut,
    TaskWindowsViewOut,
)
from reclaim.branding import PRODUCT_NAME
from reclaim.task_health import TaskKey, WindowsView

logger = structlog.get_logger(__name__)

# Cold `powershell.exe` + the ScheduledTasks module measured ~1-2 s on a normal machine; 8 s is the
# most the dashboard waits before saying "unknown" (the query keeps running in its worker thread
# until the runner's own 60 s timeout, which is harmless: read-only).
QUERY_TIMEOUT_S = 8.0
# The banner is fetched on page load and every few minutes: a short cache keeps rapid reloads from
# spawning PowerShell each time, and a failed query is retried sooner than a good one is refreshed.
CACHE_TTL_OK_S = 60.0
CACHE_TTL_FAILED_S = 15.0

_LABELS: dict[TaskKey, str] = {
    "disk_check": "4-hourly disk check",
    "growth_snapshot": "4-hourly disk growth snapshot",
}

_cache: dict[str, tuple[float, WindowsView | None]] = {}
_cache_lock = threading.RLock()  # re-entrant: a done-callback can run inside the lock
_inflight: dict[str, Future[WindowsView | None]] = {}
# A hung PowerShell query keeps its worker thread until the runner's own 60 s timeout, and the
# executor's threads are joined at interpreter exit, so a hung query can delay app exit by up to
# that long. Accepted: the query is read-only, and a detached pool would leak a PowerShell child.
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="reclaim-task-health")


def reset_cache() -> None:
    with _cache_lock:
        _cache.clear()
        _inflight.clear()


def query_runner() -> autoclean_schedule.PowerShellRunner:
    """Seam for tests: the real PowerShell (ScheduledTasks module) status-query runner."""
    return autoclean_schedule.run_powershell


def health_directory() -> Path:
    """Seam for tests: where the run records live."""
    return task_health.health_dir()


def task_names(username: str | None = None) -> dict[TaskKey, str]:
    user = username if username is not None else getpass.getuser()
    return {
        "disk_check": f"{task_health.DISK_CHECK_TASK_PREFIX} ({user})",
        "growth_snapshot": growth_schedule.task_name(user),
    }


def _query_once(name: str, runner: autoclean_schedule.PowerShellRunner) -> WindowsView | None:
    try:
        outcome = runner(autoclean_schedule.QUERY_SCRIPT, name)
        if outcome.returncode != 0:
            logger.info("task_health.query_failed", returncode=outcome.returncode)
            return None
        status = autoclean_schedule.parse_query_json(name, outcome.output)
    except Exception:  # degrade to "unknown", never an exception into the endpoint
        logger.info("task_health.query_error", exc_info=True)
        return None
    return WindowsView(
        registered=status.registered,
        state=status.state,
        last_run_time=status.last_run_time,
        last_result=status.last_result,
        next_run_time=status.next_run_time,
    )


def _store(name: str, future: Future[WindowsView | None]) -> None:
    """Done-callback: a finished query (even one that outlived its request's time-box) refreshes
    the cache and frees the task's in-flight slot."""
    with _cache_lock:
        if _inflight.get(name) is future:
            del _inflight[name]
        if not future.cancelled():
            _cache[name] = (time.monotonic(), future.result())


def _windows_views(
    names: dict[TaskKey, str], runner: autoclean_schedule.PowerShellRunner
) -> dict[TaskKey, WindowsView | None]:
    """Both queries in parallel, time-boxed overall, cached briefly. A miss is None (unknown).
    At most ONE query per task name is ever in flight: a request that finds one still running
    waits on that same future (up to the time-box) instead of queueing another PowerShell run
    behind a hung one; a queued (not yet started) query is cancelled when its box expires."""
    now = time.monotonic()
    views: dict[TaskKey, WindowsView | None] = {}
    pending: dict[TaskKey, Future[WindowsView | None]] = {}
    submitted: list[tuple[str, Future[WindowsView | None]]] = []
    with _cache_lock:
        for key, name in names.items():
            hit = _cache.get(name)
            if hit is not None and now - hit[0] < (
                CACHE_TTL_OK_S if hit[1] is not None else CACHE_TTL_FAILED_S
            ):
                views[key] = hit[1]
                continue
            future = _inflight.get(name)
            if future is None:
                future = _pool.submit(_query_once, name, runner)
                _inflight[name] = future
                submitted.append((name, future))
            pending[key] = future
    for name, future in submitted:  # outside the lock: may run the callback inline
        future.add_done_callback(functools.partial(_store, name))
    deadline = time.monotonic() + QUERY_TIMEOUT_S
    for key, future in pending.items():
        try:
            views[key] = future.result(timeout=max(0.0, deadline - time.monotonic()))
        except (FutureTimeout, CancelledError):
            logger.info("task_health.query_timeout", task=key)
            views[key] = None
            with _cache_lock:
                if future.cancel() and _inflight.get(names[key]) is future:
                    del _inflight[names[key]]
                # Answer "unknown" quickly for a moment; a late result overwrites this.
                _cache[names[key]] = (time.monotonic(), None)
    return views


def _local(utc_iso: str) -> str:
    return datetime.fromisoformat(utc_iso).astimezone().strftime("%Y-%m-%d %H:%M")


def _warning(
    key: TaskKey,
    task_name: str,
    verdict: task_health.Verdict,
    windows: WindowsView | None,
    failed_result: str | None = None,
    directory: Path | None = None,
) -> str:
    label = _LABELS[key]
    since = (
        f"has not completed since {_local(verdict.last_success_utc)}"
        if verdict.last_success_utc
        else "has not completed successfully"
    )
    fix = (
        f' Open Task Scheduler and check "{task_name}", or run the {PRODUCT_NAME} installer again.'
    )
    reason = verdict.reason
    if reason == "not_registered":
        return f"The {label} is not scheduled in Windows, so it never runs.{fix}"
    if reason == "disabled":
        return f'The {label} is disabled in Task Scheduler, so it never runs. Enable "{task_name}".'
    if reason == "windows_result" and windows is not None and windows.last_result is not None:
        code = task_health.describe_windows_result(windows.last_result)
        return f"The {label} {since}. Windows reports result {code}.{fix}"
    if reason == "record_not_written":
        return (
            f"The {label} runs, but cannot save its result to {directory}; check that folder's "
            f"permissions. Its last saved result is a failure.{fix}"
        )
    if reason == "last_run_failed":
        outcome = task_health.result_label(failed_result) if failed_result else "it failed"
        return f"The {label}'s last run did not succeed: {outcome}. {since.capitalize()}.{fix}"
    if reason == "never_ran":
        return f"The {label} has never completed.{fix}"
    return f"The {label} {since}.{fix}"


def _task_out(
    key: TaskKey,
    task_name: str,
    windows: WindowsView | None,
    *,
    directory: Path,
    first_seen_at: datetime,
    now: datetime,
    off: bool,
) -> TaskHealthOut:
    record = task_health.read_record(key, directory)
    verdict = task_health.evaluate(record, windows, first_seen_at=first_seen_at, now=now)
    # Turned off in the app: no task, or a disabled one, is what was asked for, not a fault.
    not_needed = off and verdict.reason in ("not_registered", "disabled")
    if not_needed:
        verdict = task_health.Verdict(False, None, verdict.last_success_utc, False)
    if windows is None:
        win_out = TaskWindowsViewOut(status="unknown")
    else:
        win_out = TaskWindowsViewOut(
            status="ok",
            registered=windows.registered,
            state=windows.state,
            last_run_time=windows.last_run_time,
            last_result=windows.last_result,
            last_result_text=(
                None
                if windows.last_result is None
                else task_health.describe_windows_result(windows.last_result)
            ),
            next_run_time=windows.next_run_time,
        )
    return TaskHealthOut(
        key=key,
        label=_LABELS[key],
        task_name=task_name,
        interval_hours=task_health.INTERVAL_HOURS,
        stale_after_hours=task_health.STALE_AFTER_HOURS,
        stale=verdict.stale,
        stale_reason=verdict.reason,
        warning=(
            _warning(key, task_name, verdict, windows, record.result if record else None, directory)
            if verdict.stale
            else None
        ),
        note=(
            f"Off in {PRODUCT_NAME}'s settings, so it is not scheduled."
            if not_needed
            else "Running now: it is catching up."
            if verdict.running
            else None
        ),
        last_success_utc=verdict.last_success_utc,
        recorded=(
            None
            if record is None
            else TaskRunRecordOut(
                time_utc=record.time_utc,
                result=record.result,
                result_label=task_health.result_label(record.result),
                ok=record.ok,
                percent_used=record.percent_used,
            )
        ),
        windows=win_out,
    )


def _unreadable(key: TaskKey, task_name: str) -> TaskHealthOut:
    """Evaluation itself broke (an unforeseen bad input): fail VISIBLE as stale, never as an
    error response and never as a silent "healthy"."""
    return TaskHealthOut(
        key=key,
        label=_LABELS[key],
        task_name=task_name,
        interval_hours=task_health.INTERVAL_HOURS,
        stale_after_hours=task_health.STALE_AFTER_HOURS,
        stale=True,
        stale_reason="health_unreadable",
        warning=(
            f"The status of the {_LABELS[key]} could not be read, so it cannot be confirmed to "
            f"be running. Restart {PRODUCT_NAME}; if this stays, run the {PRODUCT_NAME} "
            f"installer again."
        ),
        windows=TaskWindowsViewOut(status="unknown"),
    )


def build_health(
    *, now: datetime | None = None, off: Collection[TaskKey] = ()
) -> ScheduledTasksHealthOut:
    """Always returns: a Windows-side problem is "unknown", unreadable record files are "no
    record", and any other failure while evaluating one task makes that task `health_unreadable`
    (stale), never an exception. `off`: the tasks whose feature is off in the app's settings."""
    current = now if now is not None else datetime.now(UTC)
    directory = health_directory()
    try:
        names = task_names()
        views = _windows_views(names, query_runner())
    except Exception:  # e.g. getpass.getuser() failing: keep the always-200 contract, visibly
        logger.warning("task_health.setup_failed", exc_info=True)
        fallback: dict[TaskKey, str] = {
            "disk_check": task_health.DISK_CHECK_TASK_PREFIX,
            "growth_snapshot": growth_schedule.TASK_NAME_PREFIX,
        }
        disk, growth = (
            _unreadable("disk_check", fallback["disk_check"]),
            _unreadable("growth_snapshot", fallback["growth_snapshot"]),
        )
        return ScheduledTasksHealthOut(
            checked_at=current.isoformat(), any_stale=True, disk_check=disk, growth_snapshot=growth
        )
    try:
        seen = task_health.first_seen(directory, now=current)
    except Exception:  # first_seen is meant never to raise; belt and braces for the endpoint
        logger.warning("task_health.first_seen_failed", exc_info=True)
        seen = current
    outs: dict[TaskKey, TaskHealthOut] = {}
    for key in ("disk_check", "growth_snapshot"):
        try:
            outs[key] = _task_out(
                key,
                names[key],
                views[key],
                directory=directory,
                first_seen_at=seen,
                now=current,
                off=key in off,
            )
        except Exception:
            logger.warning("task_health.evaluation_failed", task=key, exc_info=True)
            outs[key] = _unreadable(key, names[key])
    return ScheduledTasksHealthOut(
        checked_at=current.isoformat(),
        any_stale=outs["disk_check"].stale or outs["growth_snapshot"].stale,
        disk_check=outs["disk_check"],
        growth_snapshot=outs["growth_snapshot"],
    )
