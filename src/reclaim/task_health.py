from __future__ import annotations

# "A dead background task must be impossible to miss." Build 14's 4-hourly disk check was killed
# by its own time limit on every run for six weeks and nothing in the app, the logs or the smoke
# suite said so. Two independent signals now exist, and the dashboard shows both:
#
#   1. The task itself records every run's outcome (`record_run`, called by `check-disk-space`
#      and `growth snapshot --scheduled`). A run killed mid-way never reaches the write, so the
#      PREVIOUS record stays and its age exposes the gap.
#   2. Windows' own view (registered? last result?) from the typed query in `autoclean_schedule`.
#
# This module is the pure half (record IO + the stale rules + result-code text); the Windows
# query, its time-box and cache live in `reclaim.api.service`.
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import structlog

from reclaim.app_paths import data_root
from reclaim.identity import CURRENT
from reclaim.safety_env import assert_not_real_profile_under_pytest

logger = structlog.get_logger(__name__)

TaskKey = Literal["disk_check", "growth_snapshot"]

DISK_CHECK_TASK_PREFIX = CURRENT.disk_check_task

# Both tasks repeat every 4 h (iss trigger / growth_schedule._REPEAT_INTERVAL). The disk check's
# limit is the owner's: warn when no successful run for more than 12 h = three missed intervals,
# alarms at once (that is exactly the failure that hid the alert). The snapshot uses the same
# 12 h: its own
# interval + limit is only 4 h + 15 min, but a laptop asleep overnight misses runs on both tasks
# alike and StartWhenAvailable catches up on wake, so a tighter threshold would only add noise.
STALE_AFTER_HOURS = 12.0
INTERVAL_HOURS = 4.0

_RECORD_FILES: dict[TaskKey, str] = {
    "disk_check": "disk_check_last_run.json",
    "growth_snapshot": "growth_snapshot_last_run.json",
}
FIRST_SEEN_FILE = "task_health_first_seen.json"

# Clock sanity. Nothing real predates 2000; a stored time more than 10 min ahead of now (a clock
# change, a corrupt file) is untrustworthy: a future "last success" would otherwise hide a dead
# task for as long as the clock gap lasts.
_EARLIEST_YEAR = 2000
FUTURE_SKEW = timedelta(minutes=10)
# Windows' "last run, result 0" counts as a success on top of the app's own record only when it is
# newer than the latest record by more than this. The record is written at the very end of a run,
# so it normally lags the process exit by < 1 s; 5 min leaves ample room for ordering/clock slop
# while still meaning "a run happened that the record does not account for".
WINDOWS_RUN_NEWER_TOLERANCE = timedelta(minutes=5)
# A FAILED record that Windows exit-0 runs have outlived by more than one interval + slack was
# evidently not written by those runs: the check runs but cannot save its result (permissions).
RECORD_LAG_LIMIT = timedelta(hours=4.5)
# Bounded retry for the Windows sharing violations a dashboard read can cause on the replace (and
# a replace can cause on a read): 5 x 0.1 s = at most ~0.4 s, so the check itself stays fast.
_IO_RETRIES = 5
_IO_RETRY_SLEEP_S = 0.1

# Windows Task Scheduler LastTaskResult values that are states, not failures. 0x41300 ("ready to
# run") is deliberately NOT here: as a LAST result it means the task is in a state that is not the
# outcome of a completed run, which is worth a look, not silence.
_RESULT_OK = 0
_RESULT_RUNNING = 0x41301
_RESULT_NOT_YET_RUN = 0x41303
_NOT_FAILURES = frozenset({_RESULT_OK, _RESULT_RUNNING, _RESULT_NOT_YET_RUN})

_RESULT_TEXT: dict[int, str] = {
    0x0: "completed successfully",
    0x1: "the program returned error 1",
    0x41300: "ready to run",
    0x41301: "currently running",
    0x41302: "the task is disabled",
    0x41303: "has not run yet",
    0x41304: "no more runs are scheduled",
    0x41305: "the task is not scheduled",
    0x41306: "stopped at its time limit or ended by the user",
    0x41307: "the task has no valid triggers",
    0x80070002: "the program file was not found",
    0x8007010B: "the task's working directory was not found",
    0x800710E0: "Windows refused to run the task",
    0xC000013A: "the program was interrupted",
}

_RESULT_LABELS: dict[str, str] = {
    "ok": "disk space is fine",
    "low_disk_toast_sent": "disk nearly full, alert sent",
    "low_disk_toast_not_delivered": "disk nearly full, but Windows did not show the alert",
    "measurement_failed": "could not measure the disk",
    "config_invalid": "settings file could not be read",
    "taken": "snapshot taken",
    "partial": "snapshot taken, but the PC was too busy to read the dependency folders",
    "not_due": "not due yet",
    "disabled": "disk growth tracking is off",
    "failed": "snapshot failed",
    "notifications_off": "low-disk alerts are turned off",
}


@dataclass(frozen=True, slots=True)
class RunRecord:
    time_utc: str  # ISO-8601 with offset
    result: str
    ok: bool
    percent_used: float | None = None


@dataclass(frozen=True, slots=True)
class WindowsView:
    """What the typed Task Scheduler query said (a subset of `autoclean_schedule.TaskStatus`)."""

    registered: bool
    state: str | None = None
    last_run_time: str | None = None
    last_result: int | None = None
    next_run_time: str | None = None


@dataclass(frozen=True, slots=True)
class Verdict:
    stale: bool
    # Machine code: not_registered | disabled | windows_result | last_run_failed |
    # record_not_written |
    # no_recent_success | never_ran | health_unreadable (the API, when evaluation itself broke)
    reason: str | None
    last_success_utc: str | None
    # The task is executing right now (it is catching up): never stale while it does.
    running: bool = False


def health_dir() -> Path:
    """Where the records live: next to `notification_state.json` and `growth.sqlite3`."""
    return data_root() / "data"


def record_path(key: TaskKey, directory: Path | None = None) -> Path:
    return (directory if directory is not None else health_dir()) / _RECORD_FILES[key]


def result_label(result: str) -> str:
    """Plain-language text for a recorded result code (unknown codes shown as recorded)."""
    return _RESULT_LABELS.get(result, result)


def describe_windows_result(code: int) -> str:
    """`0x00041306 (stopped at its time limit ...)`; LastTaskResult is a uint32 that the query may
    deliver sign-extended, so mask before formatting."""
    unsigned = code & 0xFFFFFFFF
    text = _RESULT_TEXT.get(unsigned, "the program reported an error")
    return f"0x{unsigned:X} ({text})"


def _atomic_write(path: Path, text: str) -> None:
    """Unique temp file in the same directory + replace, so a reader (or a kill mid-write) never
    sees a half-written file and two writers never share a temp name. The temp file is removed
    when anything fails, and the replace is retried briefly (Windows refuses it while a reader
    has the target open). Raises OSError; callers contain it.

    Not `tempfile.mkstemp`: on Windows it takes a folder that refuses new files for a name that is
    taken, and tries two billion others."""
    assert_not_real_profile_under_pytest(path, operation="write a task-health file")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    replaced = False
    try:
        with tmp.open("x", encoding="utf-8") as fh:
            fh.write(text)
        for attempt in range(_IO_RETRIES):
            try:
                tmp.replace(path)
            except OSError:
                if attempt == _IO_RETRIES - 1:
                    raise
                time.sleep(_IO_RETRY_SLEEP_S)
            else:
                replaced = True
                break
    finally:
        if not replaced:
            tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> object:
    """Parsed JSON; retries briefly on PermissionError (a writer's replace in flight). A missing
    file raises FileNotFoundError at once."""
    for attempt in range(_IO_RETRIES):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            if attempt == _IO_RETRIES - 1:
                raise
            time.sleep(_IO_RETRY_SLEEP_S / 2)
    raise AssertionError("unreachable")  # pragma: no cover


def _aware_utc(value: object) -> datetime | None:
    """`value` as an aware UTC datetime, or None when it is not an ISO string, is naive, predates
    2000 or cannot be expressed in UTC (e.g. year 1 / 9999 with an offset)."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return None
        utc = parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return utc if utc.year >= _EARLIEST_YEAR else None


def record_run(
    key: TaskKey,
    result: str,
    *,
    ok: bool,
    percent_used: float | None = None,
    directory: Path | None = None,
    now: datetime | None = None,
) -> bool:
    """Durably records one run's outcome. NEVER raises: a failed write must not stop the alert
    (or the snapshot) that called it. Atomic (temp file + replace) so a reader never sees a
    half-written file. Returns whether the record was written."""
    path = record_path(key, directory)
    stamp = (now if now is not None else datetime.now(UTC)).isoformat()
    payload = {"time_utc": stamp, "result": result, "ok": ok, "percent_used": percent_used}
    try:
        _atomic_write(path, json.dumps(payload))
    except Exception:  # deliberately broad: the contract is "never raises into the check"
        logger.warning("task_health.record_failed", path=str(path), exc_info=True)
        return False
    return True


def read_record(key: TaskKey, directory: Path | None = None) -> RunRecord | None:
    """The last recorded run, or None when missing/unreadable/foreign-shaped, or when its time is
    not a sane aware timestamp (see `_aware_utc`). Never raises. The time is normalised to UTC.
    A time in the FUTURE is still returned; `evaluate` refuses to trust it."""
    path = record_path(key, directory)
    try:
        raw = _read_json(path)
        if not isinstance(raw, dict):
            return None
        when = _aware_utc(raw.get("time_utc"))
        result, ok = raw.get("result"), raw.get("ok")
        if when is None or not isinstance(result, str) or not isinstance(ok, bool):
            return None
        percent = raw.get("percent_used")
        if not isinstance(percent, int | float) or isinstance(percent, bool):
            percent = None
        return RunRecord(when.isoformat(), result, ok, None if percent is None else float(percent))
    except (OSError, ValueError):
        return None


def first_seen(directory: Path | None = None, *, now: datetime | None = None) -> datetime:
    """When this app first evaluated task health (a stand-in for install age, which Windows'
    task query does not expose). Written once on first call; if it cannot be written or read the
    answer is `now`, i.e. a fresh install never warns "never ran" on a broken data dir. A stored
    value that is naive, pre-2000 or in the future (clock change) is rewritten with `now`."""
    current = now if now is not None else datetime.now(UTC)
    path = (directory if directory is not None else health_dir()) / FIRST_SEEN_FILE
    try:
        raw = _read_json(path)
        stored = _aware_utc(raw.get("time_utc")) if isinstance(raw, dict) else None
        if stored is not None and stored <= current + FUTURE_SKEW:
            return stored
    except (OSError, ValueError):
        pass
    try:
        _atomic_write(path, json.dumps({"time_utc": current.isoformat()}))
    except Exception:
        logger.warning("task_health.first_seen_write_failed", path=str(path), exc_info=True)
    return current


def evaluate(
    record: RunRecord | None,
    windows: WindowsView | None,
    *,
    first_seen_at: datetime,
    now: datetime | None = None,
) -> Verdict:
    """The stale rules. `windows` is None when the Windows query failed (unknown: the verdict
    then rests on the app's own record alone).

    The app's own record is authoritative about a run's OUTCOME (a check can exit 0 while failing
    to measure the disk or to deliver its alert). A success is the latest `ok` record, plus
    Windows' last run time when its result was 0 and either there is no record at all (an upgrade
    from a build that wrote none) or that run is newer than the record by more than
    `WINDOWS_RUN_NEWER_TOLERANCE` and the record is not a failure. A record dated more than
    `FUTURE_SKEW` ahead of now is untrusted: never a success, never failure evidence.

    Stale when, in this order: not registered; disabled; (running now: never stale, it is catching
    up); Windows' last result is a real failure (anything but 0 / running / not yet run); the
    latest record is a failure; no success known for MORE than `STALE_AFTER_HOURS` (exactly 12 h is
    not stale). With no success evidence at all (fresh install) it is stale only once the app has
    been observing for more than 12 h (`first_seen_at`)."""
    current = now if now is not None else datetime.now(UTC)
    rec_time = _aware_utc(record.time_utc) if record is not None else None
    trusted = record is not None and rec_time is not None and rec_time <= current + FUTURE_SKEW

    successes: list[datetime] = []
    if trusted and record is not None and record.ok and rec_time is not None:
        successes.append(rec_time)
    win_time = _aware_utc(windows.last_run_time) if windows is not None else None
    windows_ran_ok = windows is not None and windows.last_result == _RESULT_OK
    if windows_ran_ok and win_time is not None:
        newer_than_record = (
            trusted
            and record is not None
            and record.ok
            and rec_time is not None
            and win_time - rec_time > WINDOWS_RUN_NEWER_TOLERANCE
        )
        if not trusted or newer_than_record:  # an untrusted record is as good as none
            successes.append(win_time)
    last_success = max(successes) if successes else None
    last_success_utc = last_success.isoformat() if last_success else None

    def verdict(reason: str | None, *, running: bool = False) -> Verdict:
        return Verdict(reason is not None, reason, last_success_utc, running)

    if windows is not None and not windows.registered:
        return verdict("not_registered")
    if windows is not None and windows.state == "Disabled":
        return verdict("disabled")
    if windows is not None and windows.state == "Running":
        return verdict(None, running=True)
    if (
        windows is not None
        and windows.last_result is not None
        and (windows.last_result & 0xFFFFFFFF) not in _NOT_FAILURES
    ):
        return verdict("windows_result")
    if trusted and record is not None and not record.ok:
        unwritten = (
            windows_ran_ok
            and win_time is not None
            and rec_time is not None
            and win_time - rec_time > RECORD_LAG_LIMIT
        )
        return verdict("record_not_written" if unwritten else "last_run_failed")
    limit_s = STALE_AFTER_HOURS * 3600.0
    if last_success is not None:
        return verdict(
            "no_recent_success" if (current - last_success).total_seconds() > limit_s else None
        )
    if (current - first_seen_at).total_seconds() > limit_s:
        return verdict("never_ran")
    return verdict(None)
