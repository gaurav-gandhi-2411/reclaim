from __future__ import annotations

# GET /api/health/scheduled-tasks: is each background task actually running? Combines the
# task's own last-run record with Windows' typed Task Scheduler query (see reclaim.task_health
# for the stale rules). Its own endpoint, not a field on /settings/autoclean: that one is a
# Settings-page detail that answers 409 when the query fails, whereas this one backs an
# always-visible banner and must degrade ("unknown"), never error.
import getpass
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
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
_cache_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="reclaim-task-health")


def reset_cache() -> None:
    with _cache_lock:
        _cache.clear()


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


def _windows_views(
    names: dict[TaskKey, str], runner: autoclean_schedule.PowerShellRunner
) -> dict[TaskKey, WindowsView | None]:
    """Both queries in parallel, time-boxed overall, cached briefly. A miss is None (unknown)."""
    now = time.monotonic()
    views: dict[TaskKey, WindowsView | None] = {}
    pending: dict[TaskKey, Future[WindowsView | None]] = {}
    with _cache_lock:
        for key, name in names.items():
            hit = _cache.get(name)
            if hit is not None:
                age = now - hit[0]
                if age < (CACHE_TTL_OK_S if hit[1] is not None else CACHE_TTL_FAILED_S):
                    views[key] = hit[1]
    for key, name in names.items():
        if key not in views:
            pending[key] = _pool.submit(_query_once, name, runner)
    deadline = time.monotonic() + QUERY_TIMEOUT_S
    for key, future in pending.items():
        try:
            view = future.result(timeout=max(0.0, deadline - time.monotonic()))
        except FutureTimeout:
            logger.info("task_health.query_timeout", task=key)
            view = None
        views[key] = view
        with _cache_lock:
            _cache[names[key]] = (time.monotonic(), view)
    return views


def _local(utc_iso: str) -> str:
    return datetime.fromisoformat(utc_iso).astimezone().strftime("%Y-%m-%d %H:%M")


def _warning(
    key: TaskKey, task_name: str, verdict: task_health.Verdict, windows: WindowsView | None
) -> str:
    label = _LABELS[key]
    since = (
        f"has not completed since {_local(verdict.last_success_utc)}"
        if verdict.last_success_utc
        else "has not completed successfully"
    )
    fix = f' Open Task Scheduler and check "{task_name}", or run the Reclaim installer again.'
    reason = verdict.reason
    if reason == "not_registered":
        return f"The {label} is not scheduled in Windows, so it never runs.{fix}"
    if reason == "disabled":
        return f'The {label} is disabled in Task Scheduler, so it never runs. Enable "{task_name}".'
    if reason == "windows_result" and windows is not None and windows.last_result is not None:
        code = task_health.describe_windows_result(windows.last_result)
        return f"The {label} {since}. Windows reports result {code}.{fix}"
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
) -> TaskHealthOut:
    record = task_health.read_record(key, directory)
    verdict = task_health.evaluate(record, windows, first_seen_at=first_seen_at, now=now)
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
        warning=_warning(key, task_name, verdict, windows) if verdict.stale else None,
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


def build_health(*, now: datetime | None = None) -> ScheduledTasksHealthOut:
    """Never raises for a Windows-side problem (that is "unknown"); the record files are read
    leniently too."""
    current = now if now is not None else datetime.now(UTC)
    directory = health_directory()
    names = task_names()
    views = _windows_views(names, query_runner())
    seen = task_health.first_seen(directory, now=current)
    disk = _task_out(
        "disk_check",
        names["disk_check"],
        views["disk_check"],
        directory=directory,
        first_seen_at=seen,
        now=current,
    )
    growth = _task_out(
        "growth_snapshot",
        names["growth_snapshot"],
        views["growth_snapshot"],
        directory=directory,
        first_seen_at=seen,
        now=current,
    )
    return ScheduledTasksHealthOut(
        checked_at=current.isoformat(),
        any_stale=disk.stale or growth.stale,
        disk_check=disk,
        growth_snapshot=growth,
    )
