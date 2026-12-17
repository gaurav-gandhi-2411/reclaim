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
# task definition and the name differ. Registered (never deleted) by `reclaim growth
# reconcile-task`, which the installer runs on every install/upgrade, whatever `[growth] enabled`
# says: `growth snapshot --scheduled` itself does no growth IO while growth is off, so turning it
# on later takes effect without a reinstall. Removal is the uninstaller's job
# (`UnregisterGrowthTask` in packaging/reclaim.iss, which has the ownership guard). A task of the
# same name owned by another still-present install is left alone (the installer's BM3 rule).
import contextlib
import getpass
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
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

# 30 min BEFORE the disk check's 09:00 boundary (packaging/reclaim.iss): the snapshot (~150 s) is
# finished and stored when the check runs, so the newest sample is ~0.5 h old and inside the
# growth line's `[growth] max_end_age_h` (1 h). A later start (e.g. 09:30) would make it ~3.5 h old
# at every check and the toast's growth line could never appear. In steady state the two do not
# start together; after sleep/boot/logon StartWhenAvailable can fire both missed runs at once,
# which is harmless: the check never waits on the snapshot (it opens the store read-only with a
# bounded sqlite busy timeout of ~5 s, and any exception just means no growth line).
_START_BOUNDARY = "2026-01-01T08:30:00"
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
    """Registers (or refreshes, `/f`) this install's task. It NEVER deletes.

    `[growth] enabled` is deliberately not a gate: the scheduled command itself does no growth IO
    while growth is off, and a task registered up front means turning growth on later needs no
    reinstall. Exception (the installer's BM3 rule): when a task of this name already exists whose
    <Command> is a different exe that still exists on disk, it belongs to another install and is
    left alone; if the owner cannot be determined the task is not overwritten either (fail
    closed). An owner path that no longer exists is orphaned and does not block.

    Returns a one-line human status. A source/dev run (no exe to schedule) and the skip cases are
    reported, not raised. Real schtasks failures raise `TaskRegistrationError`. The runners
    default to None and are resolved here at call time (not as default arguments) so a test
    can substitute the module-level seams."""
    runner = runner if runner is not None else run_schtasks
    query_runner = query_runner if query_runner is not None else run_powershell
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    try:
        exe = _resolve_exe(exe_path)
    except NotAnInstalledBuildError as exc:
        return f"nothing to do -- {exc}"
    name = task_name(username)
    owner = _registered_command(name, runner, query_runner)
    if owner.state == "unknown":
        message = (
            f"could not tell whether the task '{name}' belongs to another install "
            f"({owner.detail}); not overwriting it."
        )
        record_failure(message, diag_log_path=diag)
        return message
    if owner.state == "registered":
        other = Path(owner.path)
        if os.path.normcase(owner.path) != os.path.normcase(str(exe)) and other.is_file():
            message = f"task '{name}' is owned by another install at {other}; not overwritten."
            record_failure(message, diag_log_path=diag)
            return message
    registered = register_task(exe_path=exe, username=username, runner=runner, diag_log_path=diag)
    note = "" if config.growth.enabled else " Growth is off in config.toml: it does nothing yet."
    return f"growth snapshot task '{registered}' is up to date.{note}"


@dataclass(frozen=True, slots=True)
class _Owner:
    """`state`: "absent" (no such task), "registered" (`path` is its <Command>) or "unknown"."""

    state: str
    path: str = ""
    detail: str = ""


_XML_DECLARATION = re.compile(r"<\?xml[^>]*\?>")


def parse_registered_command(text: str) -> str | None:
    """The <Command> of `schtasks /query /xml` output, or None when it cannot be read.

    schtasks may print the XML as UTF-16 (decoded here as console text, so NULs interleave) or in
    the console code page, with or without a BOM; both are normalised, then a real XML parser
    reads it. The declaration is dropped because the text is already decoded."""
    cleaned = text.replace("\x00", "").lstrip("\ufeff\xff\xfe \t\r\n")
    start = cleaned.find("<")
    if start < 0:
        return None
    cleaned = _XML_DECLARATION.sub("", cleaned[start:], count=1)
    try:
        root = ET.fromstring(cleaned)  # noqa: S314 -- schtasks' own output about our own task
    except ET.ParseError:
        return None
    node = root.find(".//{*}Exec/{*}Command")
    if node is None or not node.text or not node.text.strip():
        return None
    return node.text.strip().strip('"')


def _registered_command(
    name: str, runner: SchtasksRunner, query_runner: PowerShellRunner
) -> _Owner:
    outcome = runner(["/query", "/tn", name, "/xml"])
    if outcome.returncode == 0:
        path = parse_registered_command(outcome.output)
        if path is None:
            return _Owner("unknown", detail="its definition could not be parsed")
        return _Owner("registered", path)
    # A non-zero exit also happens for "no such task"; only the typed query can tell the two
    # apart, and anything it cannot answer is treated as unknown (fail closed).
    try:
        status = parse_query_json(name, query_runner(_QUERY_SCRIPT, name).output)
    except TaskQueryError as exc:
        return _Owner("unknown", detail=f"schtasks exit {outcome.returncode}; {exc}")
    if status.registered:
        return _Owner("unknown", detail=f"schtasks /query exit {outcome.returncode}")
    return _Owner("absent")


def record_failure(message: str, *, diag_log_path: Path | None = None) -> None:
    """Appends a reconcile problem that happened outside any schtasks call (invalid config,
    elevated, not an installed build, an owner we must not overwrite) to the shared diagnostic
    log: the installer's [Run] step is hidden, so stderr is never seen."""
    diag = diag_log_path if diag_log_path is not None else default_diagnostic_log_path()
    _append_diag("reconcile", message, SchtasksOutcome(1, message), diag)
