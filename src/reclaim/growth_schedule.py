from __future__ import annotations

# The per-account Task Scheduler entry that runs `reclaim growth snapshot --scheduled`.
#
# Why its own task: the growth snapshot measured ~147-157 s (a 120 s budgeted directory walk plus
# ~27 s of index aggregate queries outside that budget) while the 80 % low-disk check measures
# 0.83-1.01 s with no toast due (a due toast adds a few seconds of read-only growth-line
# lookup). Sharing one task made the alert inherit the snapshot's duration: build 14's 2-minute
# limit killed every due run before the check ran, and the alert was dead for six weeks. Now the
# alert task stays tiny (PT2M) and this one carries the long limit.
#
# Everything schtasks-related is reused from `autoclean_schedule` (same XML encoding rules, same
# injectable runners that refuse to run for real under pytest, same typed status query); only the
# task definition and the name differ. `reclaim growth reconcile-task`, which the installer runs on
# every install/upgrade, makes the task follow `[growth] enabled` (owner decision 28 Dec 2026):
# on = registered, off = not registered. A task the user disabled in Windows stays disabled, and a
# task of the same name owned by another still-present install is left alone (the installer's BM3
# rule). `plan_reconcile` below decides that for every Reclaim task.
import contextlib
import getpass
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Literal
from xml.sax.saxutils import escape

import structlog

from reclaim.app_paths import compiled_exe_dir
from reclaim.autoclean_schedule import (
    EXE_NAME,
    AutoCleanScheduleError,
    NotAnInstalledBuildError,
    PowerShellRunner,
    SchtasksOutcome,
    SchtasksRunner,
    TaskQueryError,
    TaskRegistrationError,
    TaskStatus,
    current_user_id,
    default_diagnostic_log_path,
    parse_query_json,
    run_powershell,
    run_schtasks,
)
from reclaim.autoclean_schedule import QUERY_SCRIPT as _QUERY_SCRIPT
from reclaim.branding import COMMAND_NAME, PRODUCT_NAME
from reclaim.identity import CURRENT
from reclaim.safety_env import assert_not_real_profile_under_pytest

if TYPE_CHECKING:
    from reclaim.config import Config

logger = structlog.get_logger(__name__)

TASK_NAME_PREFIX = CURRENT.growth_task
LABEL = "growth snapshot"  # how messages and the diagnostic log name this task
TASK_ARGUMENTS = "growth snapshot --scheduled"
TASK_DESCRIPTION = (
    f"{PRODUCT_NAME}: periodic read-only disk growth snapshot (folder sizes into "
    f"data/growth.sqlite3, "
    "plus the opt-in growth toast). Deletes nothing; see PRIVACY.md."
)

# 30 min BEFORE the disk check's 09:00 boundary (packaging/reclaim.iss): the snapshot (~150 s) is
# finished and stored when the check runs, so the newest sample is ~0.5 h old and inside the
# growth line's `[growth] max_end_age_h` (1 h). A later start (e.g. 09:30) would make it ~3.5 h old
# at every check and the toast's growth line could never appear. In steady state the two do not
# start together; after sleep/boot/logon StartWhenAvailable can fire both missed runs at once,
# which is harmless: the check never waits on the snapshot (it opens the store read-only with a
# bounded sqlite busy timeout of ~5 s, and any exception just means no growth line).
_START_BOUNDARY = "2026-01-01T08:30:00"
_REPEAT_INTERVAL = "PT4H"
# A missed run is started by StartWhenAvailable about 10 minutes after the PC is back (8 to 10
# min at three boots, Dec 2026), so a shorter session leaves no snapshot. These triggers take
# it 2 minutes after sign-in or unlock (unlock is what follows sleep). The command itself
# stops at once when the last snapshot is younger than `[growth] min_interval_hours`.
_CATCH_UP_DELAY = "PT2M"
# Measured: 120 s budgeted walk + ~27 s of index queries = ~150 s. 15 min is only the backstop
# against a hung walk, with ~6x margin.
_EXECUTION_TIME_LIMIT = "PT15M"


def task_name(username: str | None = None) -> str:
    """`Reclaim Growth Snapshot (<username>)`, same per-account shape as the other two tasks."""
    return per_account_name(TASK_NAME_PREFIX, username)


def per_account_name(prefix: str, username: str | None) -> str:
    return f"{prefix} ({username if username is not None else getpass.getuser()})"


def build_task_xml(
    exe_path: str,
    workdir: str,
    task_description: str = TASK_DESCRIPTION,
    user_id: str | None = None,
    *,
    enabled: bool = True,
) -> bytes:
    """The task definition as the exact bytes `schtasks /create /xml` accepts: UTF-16LE with a
    BOM (a UTF-8 file is rejected). Every interpolated value is XML-escaped. The sign-in and
    unlock triggers name this account: without a UserId they mean every account, which needs
    admin rights."""
    user = escape(user_id if user_id is not None else current_user_id())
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
        "    <LogonTrigger>\r\n"
        "      <Enabled>true</Enabled>\r\n"
        f"      <UserId>{user}</UserId>\r\n"
        f"      <Delay>{_CATCH_UP_DELAY}</Delay>\r\n"
        "    </LogonTrigger>\r\n"
        "    <SessionStateChangeTrigger>\r\n"
        "      <Enabled>true</Enabled>\r\n"
        "      <StateChange>SessionUnlock</StateChange>\r\n"
        f"      <UserId>{user}</UserId>\r\n"
        f"      <Delay>{_CATCH_UP_DELAY}</Delay>\r\n"
        "    </SessionStateChangeTrigger>\r\n"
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


def resolve_exe(exe_path: Path | None) -> Path:
    # Not autoclean's `resolve_exe_path`: its error text names the weekly auto-clean.
    if exe_path is not None:
        return exe_path
    exe_dir = compiled_exe_dir()
    if exe_dir is None:
        raise NotAnInstalledBuildError(
            f"Background tasks can only be scheduled from the installed {PRODUCT_NAME} app "
            f"({COMMAND_NAME}.exe). This is a source/development run with no executable to "
            f"schedule."
        )
    return exe_dir / EXE_NAME


def _append_diag(
    label: str, action: str, command: str, outcome: SchtasksOutcome, diag_log_path: Path
) -> None:
    """Appends to the shared `task_registration_diagnostic.log` (autoclean's own writer stamps its
    entries as the weekly auto-clean, which would mislabel these)."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    assert_not_real_profile_under_pytest(diag_log_path, operation="append to the diagnostic log")
    try:
        diag_log_path.parent.mkdir(parents=True, exist_ok=True)
        with diag_log_path.open("a", encoding="utf-8") as fh:
            fh.write(
                f"{PRODUCT_NAME} {label} task -- {stamp}Z\n"
                f"ACTION: {action} ({command})\n"
                f"EXIT CODE: {outcome.returncode}\n"
                f"Captured output:\n{outcome.output}\n\n"
            )
    except OSError:
        logger.warning("growth_schedule.diag_write_failed", path=str(diag_log_path))


def _run_logged(
    label: str, action: str, argv: list[str], runner: SchtasksRunner, diag_log_path: Path
) -> SchtasksOutcome:
    outcome = runner(argv)
    logger.info(
        "growth_schedule.schtasks", task=label, action=action, returncode=outcome.returncode
    )
    _append_diag(label, action, f"schtasks {' '.join(argv)}", outcome, diag_log_path)
    return outcome


def register_task(
    *,
    exe_path: Path | None = None,
    username: str | None = None,
    runner: SchtasksRunner = run_schtasks,
    diag_log_path: Path | None = None,
    enabled: bool = True,
) -> str:
    """Creates (or overwrites, `/f`) this account's snapshot task. Returns the task name.
    Raises `NotAnInstalledBuildError` (dev run, no explicit exe) or `TaskRegistrationError`."""
    exe = resolve_exe(exe_path)
    name = task_name(username)
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    xml_bytes = build_task_xml(str(exe), str(exe.parent), enabled=enabled)
    create_task(LABEL, name, xml_bytes, runner=runner, diag=diag)
    return name


def create_task(
    label: str, name: str, xml_bytes: bytes, *, runner: SchtasksRunner, diag: Path
) -> None:
    """Creates or overwrites the task `name`; raises `TaskRegistrationError`, also when the
    definition cannot be written to the temp folder."""
    assert_not_real_profile_under_pytest(tempfile.gettempdir(), operation="write the task XML")
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="reclaim_task_")
        with os.fdopen(fd, "wb") as fh:
            fh.write(xml_bytes)
        argv = ["/create", "/tn", name, "/xml", tmp, "/f"]
        outcome = _run_logged(label, "create", argv, runner, diag)
    except OSError as exc:
        raise TaskRegistrationError(
            f"Could not write the {label} task definition: {exc}", returncode=-1, output=str(exc)
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            Path(tmp).unlink()
    if outcome.returncode != 0:
        raise TaskRegistrationError(
            f"Could not register the {label} task (schtasks exit "
            f"{outcome.returncode}): {outcome.output.strip()[:300]}. Details: {diag}",
            returncode=outcome.returncode,
            output=outcome.output,
        )


def query_task(
    *,
    username: str | None = None,
    runner: PowerShellRunner = run_powershell,
    diag_log_path: Path | None = None,
) -> TaskStatus:
    """Typed, locale-independent status (autoclean's query script and parser, this task's name).
    Not registered = `registered=False`; a failed/garbled query raises `TaskQueryError`."""
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    return _query(LABEL, task_name(username), runner=runner, diag=diag)


def _query(label: str, name: str, *, runner: PowerShellRunner, diag: Path) -> TaskStatus:
    outcome = runner(_QUERY_SCRIPT, name)
    logger.info("growth_schedule.query", returncode=outcome.returncode)
    if outcome.returncode != 0:
        _append_diag(label, "query", "powershell Get-ScheduledTask", outcome, diag)
        raise TaskQueryError(
            f"Could not query the {label} task (powershell exit "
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
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    name = task_name(username)
    return delete_task(LABEL, name, runner=runner, query_runner=query_runner, diag=diag)


def delete_task(
    label: str, name: str, *, runner: SchtasksRunner, query_runner: PowerShellRunner, diag: Path
) -> bool:
    outcome = _run_logged(label, "delete", ["/delete", "/tn", name, "/f"], runner, diag)
    if outcome.returncode == 0:
        return True
    if not _query(label, name, runner=query_runner, diag=diag).registered:
        return False
    raise TaskRegistrationError(
        f"Could not remove the {label} task (schtasks exit {outcome.returncode}): "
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
    """Makes this install's task follow `[growth] enabled`, as `plan_reconcile` decides.

    Returns a one-line human status. A source/dev run (no exe to schedule) and the skip cases are
    reported, not raised. Real schtasks failures raise `TaskRegistrationError`. The runners
    default to None and are resolved here at call time (not as default arguments) so a test
    can substitute the module-level seams."""
    return follow_setting(
        LABEL,
        task_name(username),
        build_task_xml,
        wanted=config.growth.enabled,
        off_text="growth is off in config.toml",
        exe_path=exe_path,
        runner=runner if runner is not None else run_schtasks,
        query_runner=query_runner if query_runner is not None else run_powershell,
        diag_log_path=diag_log_path,
    )


def follow_setting(
    label: str,
    name: str,
    build_xml: Callable[..., bytes],
    *,
    wanted: bool,
    off_text: str,
    exe_path: Path | None,
    runner: SchtasksRunner,
    query_runner: PowerShellRunner,
    diag_log_path: Path | None,
) -> str:
    """Carries out `plan_reconcile` for one task; returns the one-line status."""
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    try:
        exe = resolve_exe(exe_path)
    except NotAnInstalledBuildError as exc:
        return f"nothing to do -- {exc}"
    plan = plan_reconcile(name, exe, wanted=wanted, runner=runner, query_runner=query_runner)
    if plan.action == "leave":
        record_failure(plan.message, diag_log_path=diag, label=label)
        return plan.message
    if plan.action == "remove":
        delete_task(label, name, runner=runner, query_runner=query_runner, diag=diag)
    if plan.action in ("remove", "nothing"):
        return f"{off_text}, so the task '{name}' is not registered."
    xml = build_xml(str(exe), str(exe.parent), enabled=plan.enabled)
    create_task(label, name, xml, runner=runner, diag=diag)
    return f"{label} task '{name}' is up to date{plan.note}."


def switch_task(
    label: str,
    name: str,
    build_xml: Callable[..., bytes],
    *,
    on: bool,
    exe: Path,
    runner: SchtasksRunner,
    query_runner: PowerShellRunner,
    diag: Path,
) -> str:
    """A switch in Settings, for any of the tasks. Turning it on is an explicit choice, so it also
    enables a task that was disabled in Windows. Another install's task is never touched.

    On: raises `TaskRegistrationError` with the reason when there is no task afterwards. Off: the
    setting alone already stops the work (every scheduled command reads it first), so a task that
    stays is no failure, but the user is told: returns what to say, "" when all is well."""
    try:
        plan = plan_reconcile(name, exe, wanted=on, runner=runner, query_runner=query_runner)
    except OSError as exc:
        plan = Plan("leave", message=f"could not look at the task '{name}' ({exc}).")
    if plan.action == "leave":
        record_failure(plan.message, diag_log_path=diag, label=label)
        if on:
            raise TaskRegistrationError(
                f"The {label} could not be turned on: {plan.message}", returncode=1, output=""
            )
        return (
            f"It is off in this app, but a Windows task may still be in place: {plan.message} "
            "Unless another install uses it, you can delete it in Task Scheduler."
        )
    if plan.action == "register":
        try:
            xml = build_xml(str(exe), str(exe.parent))
            create_task(label, name, xml, runner=runner, diag=diag)
        except OSError as exc:
            raise TaskRegistrationError(
                f"The {label} could not be turned on: {exc}", returncode=1, output=""
            ) from exc
    elif plan.action == "remove":
        try:
            delete_task(label, name, runner=runner, query_runner=query_runner, diag=diag)
        except (AutoCleanScheduleError, OSError):
            logger.warning("growth_schedule.task_not_removed", label=label, exc_info=True)
            return (
                f"It is off, but Windows did not remove the scheduled task '{name}'. The task does "
                "nothing while this is off. To remove it, open Task Scheduler and delete it there."
            )
    return ""


@dataclass(frozen=True, slots=True)
class Plan:
    """What an install or upgrade does with one task. "nothing": not wanted and not there."""

    action: Literal["register", "remove", "nothing", "leave"]
    enabled: bool = True
    message: str = ""

    @property
    def note(self) -> str:
        return "" if self.enabled else " and stays disabled, as set in Task Scheduler"


def plan_reconcile(
    name: str,
    exe: Path,
    *,
    wanted: bool,
    runner: SchtasksRunner,
    query_runner: PowerShellRunner,
) -> Plan:
    """The one rule for every Reclaim task on install/upgrade (owner decision 28 Dec 2026).

    `wanted` is the app's own setting: off = the task goes, on = it is registered with the current
    definition, and stays disabled if the user disabled it in Windows. A task whose <Command> is a
    different exe that still exists belongs to another install and is left alone (the installer's
    BM3 rule); an owner path that no longer exists is orphaned and does not block. If the task
    cannot be read it is left as it is: overwriting could enable what the user disabled. Only
    when schtasks itself finds no such task is there nothing to protect, so a PC where PowerShell
    does not run still gets its tasks on a first install."""
    owner = _registered_command(name, query_runner)
    if owner.state == "unknown" and runner(["/query", "/tn", name]).returncode == 1:
        owner = _Owner("absent")
    if owner.state == "absent":
        return Plan("register" if wanted else "nothing")
    if owner.state == "unknown":
        return Plan(
            "leave",
            message=f"could not tell whether the task '{name}' belongs to another install or was "
            f"disabled in Windows ({owner.detail}); not overwriting it.",
        )
    if not _same_exe(owner.path, exe):
        other = Path(owner.path)
        try:
            present = other.is_file()
        except OSError:  # e.g. a share that drops the connection: handled as unseen below
            present = False
        if present:
            return Plan(
                "leave",
                message=f"task '{name}' is owned by another install at {other}; not overwritten.",
            )
        # "Not a file" proves an orphan only on a local drive that is there: an owner on a
        # network share, or on a drive letter that is disconnected right now, may be a present
        # install we just cannot see. Fail closed.
        anchor = PureWindowsPath(owner.path).anchor
        try:
            drive_there = not anchor.startswith("\\\\") and Path(anchor).exists()
        except OSError:  # e.g. a drive locked by BitLocker
            drive_there = False
        if not drive_there:
            return Plan(
                "leave",
                message=f"could not tell whether the task '{name}' belongs to another install "
                f"(its owner {other} is on a network share or a drive that is not available); "
                "not overwriting it.",
            )
    return Plan("register", enabled=owner.enabled) if wanted else Plan("remove")


@dataclass(frozen=True, slots=True)
class _Owner:
    """`state`: "absent" (no such task), "registered" (`path` is its one action's command) or
    "unknown" (cannot tell: never overwrite)."""

    state: str
    path: str = ""
    detail: str = ""
    enabled: bool = True


# Typed owner lookup, same pattern as autoclean's QUERY_SCRIPT: UTF-8 stdout (schtasks text is
# decoded with the OEM code page, which turns `José` into `JosΘ` and made a present install look
# orphaned), the task name via the RECLAIM_TASK_NAME environment variable (never interpolated),
# `-eq` instead of -TaskName (wildcards); `-eq` because Task Scheduler names are case-insensitive
# and `schtasks /create /f` would replace a task differing only in case, so a case-sensitive match
# would call it "absent" and skip the owner check. `actions` lets the caller refuse anything but
# exactly one action. Progress records are silenced (Windows PowerShell 5.1 can write a CLIXML
# progress record to redirected stderr on the module's first import, which the runner appends to
# the JSON), and an empty root folder is "absent", not an error. ONLY that "not found" error is
# tolerated: -ErrorAction SilentlyContinue alone also swallows real query failures (a review
# showed a WildcardPatternException swallowed the same way), which would read as "absent" and
# overwrite another install's task; any other collected error exits 3, so the caller fails closed.
_OWNER_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "$ProgressPreference = 'SilentlyContinue'; "
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
    "$n = $env:RECLAIM_TASK_NAME; "
    "$all = Get-ScheduledTask -TaskPath '\\' -ErrorAction SilentlyContinue -ErrorVariable ev; "
    "$bad = @($ev | Where-Object { "
    "[string]$_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound_TaskPath*' }); "
    "if ($bad.Count -gt 0) { [Console]::Error.WriteLine([string]$bad[0]); exit 3 }; "
    "$t = $all | Where-Object { $_.TaskName -eq $n } | Select-Object -First 1; "
    "if (-not $t) { '{\"registered\":false}'; exit 0 }; "
    "$a = @($t.Actions); "
    "$c = $null; if ($a.Count -ge 1) { $c = [string]$a[0].Execute }; "
    "[ordered]@{ registered = $true; actions = $a.Count; command = $c; "
    # Settings.Enabled, not State: a task disabled while it runs still says Running.
    "enabled = [bool]$t.Settings.Enabled } "
    "| ConvertTo-Json -Compress"
)
_UNREADABLE_CHARS = ("?", "\ufffd")  # a code-page-mangled path: its existence check proves nothing


def _parse_owner(text: str) -> _Owner:
    try:
        data = json.loads(text.strip().lstrip("\ufeff"))
    except ValueError:
        return _Owner("unknown", detail="the owner query output was not JSON")
    if not isinstance(data, dict) or not isinstance(data.get("registered"), bool):
        return _Owner("unknown", detail="the owner query output had the wrong shape")
    if not data["registered"]:
        return _Owner("absent")
    actions = data.get("actions")
    command = data.get("command")
    if isinstance(actions, bool) or actions != 1:
        return _Owner("unknown", detail=f"the task has {actions!r} actions, expected exactly 1")
    if not isinstance(command, str) or not command.strip():
        return _Owner("unknown", detail="the task's command is missing")
    # The extended-length prefix is a legitimate spelling of our own exe, and its `?` is not the
    # code-page damage the check below looks for; strip it first (`\\?\UNC\...` stays and fails).
    path = command.strip().strip('"').removeprefix("\\\\?\\")
    if any(ch in path for ch in _UNREADABLE_CHARS):
        return _Owner("unknown", detail="the task's command path is not readable text")
    # This code always registers an absolute, resolved path. Anything else (an environment
    # variable like %LOCALAPPDATA%, a relative path) was written by something else, and its
    # existence check would wrongly report a present install as gone: fail closed.
    if "%" in path or not PureWindowsPath(path).is_absolute():
        return _Owner("unknown", detail="the task's command is not a plain absolute path")
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        return _Owner("unknown", detail="the task does not say whether it is enabled")
    return _Owner("registered", path, enabled=enabled)


def _registered_command(name: str, query_runner: PowerShellRunner) -> _Owner:
    outcome = query_runner(_OWNER_SCRIPT, name)
    if outcome.returncode != 0:
        return _Owner("unknown", detail=f"powershell exit {outcome.returncode}")
    return _parse_owner(outcome.output)


def _same_exe(owner: str, exe: Path) -> bool:
    """True when `owner` is this install's exe under any spelling: case, 8.3 short names, a
    `\\\\?\\` prefix or a junction. `samefile` needs both to exist; otherwise compare normalised
    text (an owner that does not exist is then an orphan, handled by the caller)."""
    try:
        return Path(owner).samefile(exe)
    except OSError:
        return os.path.normcase(os.path.normpath(owner)) == os.path.normcase(
            os.path.normpath(str(exe))
        )


def record_failure(message: str, *, diag_log_path: Path | None = None, label: str = LABEL) -> None:
    """Appends a reconcile problem that happened outside any schtasks call (invalid config,
    elevated, not an installed build, an owner we must not overwrite) to the shared diagnostic
    log: the installer's [Run] step is hidden, so stderr is never seen."""
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    _append_diag(label, "reconcile", message, SchtasksOutcome(1, message), diag)
