from __future__ import annotations

# The per-account Task Scheduler entry that runs `reclaim growth snapshot --scheduled`.
#
# Why its own task: the growth snapshot measured ~147-157 s (a 120 s budgeted directory walk plus
# ~27 s of index aggregate queries outside that budget) while the 80 % low-disk check measures
# 0.83-1.01 s. Sharing one task made the alert inherit the snapshot's duration: build 14's 2-minute
# limit killed every due run before the check ran, and the alert was dead for six weeks. Now the
# alert task stays tiny (PT2M) and this one carries the long limit.
#
# Everything schtasks-related is reused from `autoclean_schedule` (same XML encoding rules, same
# injectable runners that refuse to run for real under pytest, same typed status query); only the
# task definition, the name and the config gate differ. Registered/unregistered at runtime by
# `reclaim growth reconcile-task`, which the installer runs on every install/upgrade.
import contextlib
import getpass
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

import structlog

from reclaim.app_paths import compiled_exe_dir
from reclaim.autoclean_schedule import (
    EXE_NAME,
    NotAnInstalledBuildError,
    PowerShellRunner,
    SchtasksOutcome,
    SchtasksRunner,
    TaskQueryError,
    TaskRegistrationError,
    TaskStatus,
    default_diagnostic_log_path,
    parse_query_json,
    run_powershell,
    run_schtasks,
)
from reclaim.autoclean_schedule import QUERY_SCRIPT as _QUERY_SCRIPT
from reclaim.safety_env import assert_not_real_profile_under_pytest

if TYPE_CHECKING:
    from reclaim.config import Config

logger = structlog.get_logger(__name__)

TASK_NAME_PREFIX = "Reclaim Growth Snapshot"
TASK_ARGUMENTS = "growth snapshot --scheduled"
TASK_DESCRIPTION = (
    "Reclaim: periodic read-only disk growth snapshot (folder sizes into data/growth.sqlite3, "
    "plus the opt-in growth toast). Deletes nothing; see PRIVACY.md."
)

# 30 min after the disk check's 09:00 boundary (packaging/reclaim.iss) so the two 4-hourly tasks
# never start together and the alert check never queues behind the snapshot's disk IO.
_START_BOUNDARY = "2026-01-01T09:30:00"
_REPEAT_INTERVAL = "PT4H"
# Measured: 120 s budgeted walk + ~27 s of index queries = ~150 s. 15 min is only the backstop
# against a hung walk, with ~6x margin.
_EXECUTION_TIME_LIMIT = "PT15M"


def task_name(username: str | None = None) -> str:
    """`Reclaim Growth Snapshot (<username>)`, same per-account shape as the other two tasks."""
    return f"{TASK_NAME_PREFIX} ({username if username is not None else getpass.getuser()})"


def build_task_xml(exe_path: str, workdir: str, task_description: str = TASK_DESCRIPTION) -> bytes:
    """The task definition as the exact bytes `schtasks /create /xml` accepts: UTF-16LE with a
    BOM (a UTF-8 file is rejected). Every interpolated value is XML-escaped."""
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\r\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\r\n'
        "  <RegistrationInfo>\r\n"
        f"    <Description>{escape(task_description)}</Description>\r\n"
        "  </RegistrationInfo>\r\n"
        "  <Triggers>\r\n"
        "    <TimeTrigger>\r\n"
        "      <Repetition>\r\n"
        f"        <Interval>{_REPEAT_INTERVAL}</Interval>\r\n"
        "        <StopAtDurationEnd>false</StopAtDurationEnd>\r\n"
        "      </Repetition>\r\n"
        f"      <StartBoundary>{_START_BOUNDARY}</StartBoundary>\r\n"
        "      <Enabled>true</Enabled>\r\n"
        "    </TimeTrigger>\r\n"
        "  </Triggers>\r\n"
        "  <Principals>\r\n"
        '    <Principal id="Author">\r\n'
        "      <LogonType>InteractiveToken</LogonType>\r\n"
        "    </Principal>\r\n"
        "  </Principals>\r\n"
        "  <Settings>\r\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\r\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\r\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\r\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\r\n"
        f"    <ExecutionTimeLimit>{_EXECUTION_TIME_LIMIT}</ExecutionTimeLimit>\r\n"
        "  </Settings>\r\n"
        '  <Actions Context="Author">\r\n'
        "    <Exec>\r\n"
        f"      <Command>{escape(exe_path)}</Command>\r\n"
        f"      <Arguments>{escape(TASK_ARGUMENTS)}</Arguments>\r\n"
        f"      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>\r\n"
        "    </Exec>\r\n"
        "  </Actions>\r\n"
        "</Task>"
    )
    return b"\xff\xfe" + xml.encode("utf-16-le")


def _resolve_exe(exe_path: Path | None) -> Path:
    # Not autoclean's `resolve_exe_path`: its error text names the weekly auto-clean.
    if exe_path is not None:
        return exe_path
    exe_dir = compiled_exe_dir()
    if exe_dir is None:
        raise NotAnInstalledBuildError(
            "The growth snapshot task can only be scheduled from the installed Reclaim app "
            "(reclaim.exe). This is a source/development run with no executable to schedule."
        )
    return exe_dir / EXE_NAME


def _append_diag(action: str, command: str, outcome: SchtasksOutcome, diag_log_path: Path) -> None:
    """Appends to the shared `task_registration_diagnostic.log` (autoclean's own writer stamps its
    entries as the weekly auto-clean, which would mislabel these)."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    assert_not_real_profile_under_pytest(diag_log_path, operation="append to the diagnostic log")
    try:
        diag_log_path.parent.mkdir(parents=True, exist_ok=True)
        with diag_log_path.open("a", encoding="utf-8") as fh:
            fh.write(
                f"Reclaim growth snapshot task -- {stamp}Z\n"
                f"ACTION: {action} ({command})\n"
                f"EXIT CODE: {outcome.returncode}\n"
                f"Captured output:\n{outcome.output}\n\n"
            )
    except OSError:
        logger.warning("growth_schedule.diag_write_failed", path=str(diag_log_path))


def _run_logged(
    action: str, argv: list[str], runner: SchtasksRunner, diag_log_path: Path
) -> SchtasksOutcome:
    outcome = runner(argv)
    logger.info("growth_schedule.schtasks", action=action, returncode=outcome.returncode)
    _append_diag(action, f"schtasks {' '.join(argv)}", outcome, diag_log_path)
    return outcome


def register_task(
    *,
    exe_path: Path | None = None,
    username: str | None = None,
    runner: SchtasksRunner = run_schtasks,
    diag_log_path: Path | None = None,
) -> str:
    """Creates (or overwrites, `/f`) this account's snapshot task. Returns the task name.
    Raises `NotAnInstalledBuildError` (dev run, no explicit exe) or `TaskRegistrationError`."""
    exe = _resolve_exe(exe_path)
    name = task_name(username)
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    xml_bytes = build_task_xml(str(exe), str(exe.parent))
    assert_not_real_profile_under_pytest(tempfile.gettempdir(), operation="write the task XML")
    fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="reclaim_growth_task_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(xml_bytes)
        outcome = _run_logged("create", ["/create", "/tn", name, "/xml", tmp, "/f"], runner, diag)
    finally:
        with contextlib.suppress(OSError):
            Path(tmp).unlink()
    if outcome.returncode != 0:
        raise TaskRegistrationError(
            f"Could not register the growth snapshot task (schtasks exit "
            f"{outcome.returncode}): {outcome.output.strip()[:300]}. Details: {diag}",
            returncode=outcome.returncode,
            output=outcome.output,
        )
    return name


def query_task(
    *,
    username: str | None = None,
    runner: PowerShellRunner = run_powershell,
    diag_log_path: Path | None = None,
) -> TaskStatus:
    """Typed, locale-independent status (autoclean's query script and parser, this task's name).
    Not registered = `registered=False`; a failed/garbled query raises `TaskQueryError`."""
    name = task_name(username)
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    outcome = runner(_QUERY_SCRIPT, name)
    logger.info("growth_schedule.query", returncode=outcome.returncode)
    if outcome.returncode != 0:
        _append_diag("query", "powershell Get-ScheduledTask", outcome, diag)
        raise TaskQueryError(
            f"Could not query the growth snapshot task (powershell exit "
            f"{outcome.returncode}): {outcome.output.strip()[:300]}. Details: {diag}"
        )
    return parse_query_json(name, outcome.output)


def unregister_task(
    *,
    username: str | None = None,
    runner: SchtasksRunner = run_schtasks,
    query_runner: PowerShellRunner = run_powershell,
    diag_log_path: Path | None = None,
) -> bool:
    """Deletes this account's task. Idempotent: False when there was nothing to delete, True when
    removed; raises `TaskRegistrationError` if it exists but cannot be removed."""
    name = task_name(username)
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    outcome = _run_logged("delete", ["/delete", "/tn", name, "/f"], runner, diag)
    if outcome.returncode == 0:
        return True
    if not query_task(username=username, runner=query_runner, diag_log_path=diag).registered:
        return False
    raise TaskRegistrationError(
        f"Could not remove the growth snapshot task (schtasks exit {outcome.returncode}): "
        f"{outcome.output.strip()[:300]}. Details: {diag}",
        returncode=outcome.returncode,
        output=outcome.output,
    )


def reconcile_task(
    config: Config,
    *,
    exe_path: Path | None = None,
    username: str | None = None,
    runner: SchtasksRunner | None = None,
    query_runner: PowerShellRunner | None = None,
    diag_log_path: Path | None = None,
) -> str:
    """Makes the task match `[growth] enabled`: registered when true, absent when false.

    Returns a one-line human status. A source/dev run (no exe to schedule) is reported, not
    raised. Real schtasks failures raise `TaskRegistrationError`/`TaskQueryError`. The runners
    default to None and are resolved here at call time (not as default arguments) so a test
    can substitute the module-level seams."""
    runner = runner if runner is not None else run_schtasks
    query_runner = query_runner if query_runner is not None else run_powershell
    if config.growth.enabled:
        try:
            name = register_task(
                exe_path=exe_path, username=username, runner=runner, diag_log_path=diag_log_path
            )
        except NotAnInstalledBuildError as exc:
            return f"nothing to do -- {exc}"
        return f"growth snapshot task '{name}' is up to date."
    removed = unregister_task(
        username=username, runner=runner, query_runner=query_runner, diag_log_path=diag_log_path
    )
    name = task_name(username)
    if removed:
        return f"growth is off in config.toml; removed the growth snapshot task '{name}'."
    return "growth is off in config.toml; no growth snapshot task to remove."
