from __future__ import annotations

# The per-account Task Scheduler entry that runs `reclaim check-disk-space` every 4 hours.
#
# Until 28 Dec 2026 the installer's own script registered it on every install, whatever the app's
# "Low disk space alert" setting said, and switched it back on when the user had disabled it in
# Windows. Now it follows the setting like the other two tasks (`growth_schedule.plan_reconcile`):
# the installer runs `check-disk-space --reconcile-task`, and the Settings switch adds or removes
# the task directly. The installer still removes it on uninstall and removes the old task name that
# every account shared ("Reclaim Disk Space Check" with no user name).
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

from reclaim import growth_schedule, task_health
from reclaim.autoclean_schedule import (
    PowerShellRunner,
    SchtasksRunner,
    TaskRegistrationError,
    default_diagnostic_log_path,
    run_powershell,
    run_schtasks,
)

if TYPE_CHECKING:
    from reclaim.config import Config

LABEL = "disk-space check"
TASK_ARGUMENTS = "check-disk-space"
_DESCRIPTION = (
    "Reclaim: periodic disk-space threshold check (fires a toast if crossed; see PRIVACY.md)."
)
# 30 min after the growth snapshot's 08:30, see `growth_schedule._START_BOUNDARY`. Task Scheduler
# computes the next run from this past date plus N intervals; it never replays missed runs.
_START_BOUNDARY = "2026-01-01T09:00:00"
_REPEAT_INTERVAL = "PT4H"
# The check measured 0.83-1.01 s with no toast due (installed build 14, 3 runs, 17 Dec 2026); a due
# toast adds a few seconds. Keep it short and alone: when it shared a task with the ~150 s growth
# snapshot, this limit killed every due run and the alert was dead for six weeks.
_EXECUTION_TIME_LIMIT = "PT2M"


def task_name(username: str | None = None) -> str:
    """`Reclaim Disk Space Check (<username>)`: Task Scheduler names are shared by all accounts."""
    return growth_schedule.per_account_name(task_health.DISK_CHECK_TASK_PREFIX, username)


def build_task_xml(exe_path: str, workdir: str, *, enabled: bool = True) -> bytes:
    """The definition as `schtasks /create /xml` needs it: UTF-16LE with a BOM, values escaped.
    Runs only while this user is signed in, never elevated, in the install folder so the app's
    relative config.toml and data/ paths resolve."""
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\r\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\r\n'
        "  <RegistrationInfo>\r\n"
        f"    <Description>{escape(_DESCRIPTION)}</Description>\r\n"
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
        f"    <Enabled>{str(enabled).lower()}</Enabled>\r\n"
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


def reconcile_task(
    config: Config,
    *,
    exe_path: Path | None = None,
    username: str | None = None,
    runner: SchtasksRunner | None = None,
    query_runner: PowerShellRunner | None = None,
    diag_log_path: Path | None = None,
) -> str:
    """Install/upgrade: makes the task follow `[notifications] enabled`. Same contract as
    `growth_schedule.reconcile_task`."""
    return growth_schedule.follow_setting(
        LABEL,
        task_name(username),
        build_task_xml,
        wanted=config.notifications.enabled,
        off_text="low-disk alerts are off in config.toml",
        exe_path=exe_path,
        runner=runner if runner is not None else run_schtasks,
        query_runner=query_runner if query_runner is not None else run_powershell,
        diag_log_path=diag_log_path,
    )


def switch(
    *,
    on: bool,
    exe_path: Path | None = None,
    username: str | None = None,
    runner: SchtasksRunner | None = None,
    query_runner: PowerShellRunner | None = None,
    diag_log_path: Path | None = None,
) -> None:
    """The Settings switch. Turning alerts on is an explicit choice, so it also enables a task
    that was disabled in Windows. Another install's task is never touched: turning on then raises
    `TaskRegistrationError` with the reason. Raises `NotAnInstalledBuildError` on a source run."""
    exe = growth_schedule.resolve_exe(exe_path)
    name = task_name(username)
    runner = runner if runner is not None else run_schtasks
    query_runner = query_runner if query_runner is not None else run_powershell
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    plan = growth_schedule.plan_reconcile(
        name, exe, wanted=on, runner=runner, query_runner=query_runner
    )
    if plan.action == "register":
        xml = build_task_xml(str(exe), str(exe.parent))
        growth_schedule.create_task(LABEL, name, xml, runner=runner, diag=diag)
    elif plan.action == "remove":
        growth_schedule.delete_task(
            LABEL, name, runner=runner, query_runner=query_runner, diag=diag
        )
    elif plan.action == "leave":
        growth_schedule.record_failure(plan.message, diag_log_path=diag, label=LABEL)
        if on:
            raise TaskRegistrationError(
                f"Low-disk alerts could not be turned on: {plan.message}", returncode=1, output=""
            )
