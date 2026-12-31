from __future__ import annotations

# The frozen smoke suite must FAIL when a background task is dead (build 14's disk check was killed
# at its time limit for six weeks while the suite only checked that the task existed). The .ps1
# only runs against an installed build, so these tests pin its key lines the way
# test_installer_disk_task_limit.py pins the .iss: if one is edited away the gate stops gating.
import re
from pathlib import Path

from reclaim import disk_schedule, growth_schedule, task_health
from reclaim.api import task_health_api
from reclaim.branding import PRODUCT_NAME

_ROOT = Path(__file__).parent.parent
_PS1 = (_ROOT / "packaging" / "smoke" / "run_frozen_smoke_suite.ps1").read_text(encoding="utf-8")


def _function_body() -> str:
    start = _PS1.index("function Test-BackgroundTaskRan")
    end = _PS1.index("Test-BackgroundTaskRan -Id '5a-disk-check-ran'")
    return _PS1[start:end]


def test_task_is_matched_by_exact_case_insensitive_name_never_a_wildcard() -> None:
    body = _function_body()
    # -eq: case-insensitive like Task Scheduler (a case-only username difference must still match),
    # and not a wildcard match.
    assert "Where-Object { $_.TaskName -eq $TaskName }" in body
    assert "-ceq" not in body
    assert "-TaskName" not in body  # Get-ScheduledTask -TaskName treats [ * ? as wildcards
    assert "-like" not in body and "-match" not in body


def test_a_missing_task_fails() -> None:
    body = _function_body()
    block = body[body.index("if (-not $task)") :]
    assert "-Result 'FAIL'" in block.split("return")[0]


def test_a_non_zero_last_task_result_fails() -> None:
    body = _function_body()
    block = body[body.index("[uint32]$info.LastTaskResult -ne 0") :].split("return")[0]
    assert "-Result 'FAIL'" in block


def test_a_stale_last_run_fails_against_the_interval_plus_slack() -> None:
    body = _function_body()
    assert "$age -gt $limit" in body
    assert "FromHours($TaskIntervalHours) + [TimeSpan]::FromMinutes($TaskSlackMinutes)" in body
    block = body[body.index("if ($age -gt $limit)") :].split("} else {")[0]
    assert "-Result 'FAIL'" in block


def test_never_run_is_strict_by_default_and_only_blocked_with_the_flag() -> None:
    body = _function_body()
    block = body[body.index("LastRunTime.Year -lt 2000") :].split("return")[0]
    assert "if ($AllowFreshInstall)" in block
    assert block.index("-Result 'BLOCKED'") < block.index("-Result 'FAIL'")
    assert re.search(r"\[switch\]\$AllowFreshInstall\b", _PS1)
    assert "[switch]$AllowFreshInstall = $true" not in _PS1  # default strict


def test_branch_order_is_disabled_then_running_then_never_run_then_result_then_age() -> None:
    """The order IS the semantics: Disabled must fail before the Running pass-through, Running
    must be seen before a non-zero result (0x41301 is not zero), the result before the age."""
    body = _function_body()
    marks = [
        "if (-not $task)",
        "$task.State -eq 'Disabled'",
        "$task.State -eq 'Running'",
        "LastRunTime.Year -lt 2000",
        "[uint32]$info.LastTaskResult -ne 0",
        "$age -lt [TimeSpan]::FromMinutes(-$TaskSlackMinutes)",
        "$age -gt $limit",
    ]
    positions = [body.index(mark) for mark in marks]
    assert positions == sorted(positions), dict(zip(marks, positions, strict=True))


def test_a_last_run_in_the_future_fails() -> None:
    body = _function_body()
    block = body[body.index("$age -lt [TimeSpan]::FromMinutes(-$TaskSlackMinutes)") :].split(
        "return"
    )[0]
    assert "-Result 'FAIL'" in block and "in the future" in block


def test_a_disabled_task_fails() -> None:
    body = _function_body()
    block = body[body.index("$task.State -eq 'Disabled'") :].split("return")[0]
    assert "-Result 'FAIL'" in block


def test_age_comparison_direction_is_older_than_the_limit_fails() -> None:
    body = _function_body()
    assert "$age = (Get-Date) - $info.LastRunTime" in body  # age = now - last run, never reversed
    assert "-lt $limit" not in body and "-ge $limit" not in body


def test_the_checks_are_read_only() -> None:
    body = _function_body()
    for verb in (
        "Start-ScheduledTask",
        "Stop-ScheduledTask",
        "Unregister-ScheduledTask",
        "Register-ScheduledTask",
        "Set-ScheduledTask",
        "Disable-ScheduledTask",
        "schtasks",
        "/run",
    ):
        assert verb not in body, verb


def test_both_checks_exist_and_run_before_check_5_starts_the_disk_task() -> None:
    first = _PS1.index("Test-BackgroundTaskRan -Id '5a-disk-check-ran'")
    second = _PS1.index("Test-BackgroundTaskRan -Id '5b-growth-snapshot-ran'")
    check5_run = _PS1.index("schtasks.exe /run")
    assert first < second < check5_run
    assert 'TaskName "$ProductName Disk Space Check ($env:USERNAME)"' in _PS1
    assert 'TaskName "$ProductName Growth Snapshot ($env:USERNAME)"' in _PS1


def test_the_hardcoded_interval_matches_what_the_tasks_are_registered_with() -> None:
    match = re.search(r"^\$TaskIntervalHours = (\d+)$", _PS1, re.MULTILINE)
    assert match is not None
    assert int(match.group(1)) == int(task_health.INTERVAL_HOURS) == 4
    assert disk_schedule._REPEAT_INTERVAL == "PT4H"
    assert growth_schedule._REPEAT_INTERVAL == "PT4H"


def test_the_ps1_task_names_match_the_apps_own() -> None:
    names = task_health_api.task_names("USER")
    assert names["disk_check"] == f"{PRODUCT_NAME} Disk Space Check (USER)"
    assert names["growth_snapshot"] == f"{PRODUCT_NAME} Growth Snapshot (USER)"
    assert "$ProductName Disk Space Check ($env:USERNAME)" in _PS1
    assert "$ProductName Growth Snapshot ($env:USERNAME)" in _PS1


def test_the_ps1_takes_the_name_from_the_app() -> None:
    """The checks above only see `$ProductName`: here is what it stands for."""
    given = re.findall(r"^ *(?:\[[^\n]*\])?\$ProductName = (.+?),?\r?$", _PS1, re.MULTILINE)
    assert given == ["''", "$Matches[1]"]
    pattern = re.search(r"\$branding -notmatch '([^']+)'", _PS1)
    assert pattern is not None
    branding = (_ROOT / "src" / "reclaim" / "branding.py").read_text(encoding="utf-8")
    found = re.search(pattern.group(1), branding)
    assert found is not None and found.group(1) == PRODUCT_NAME


def test_an_empty_path_or_an_odd_name_stops_the_smoke_suite() -> None:
    assert "[ValidateNotNullOrEmpty()][string]$InstallPath" in _PS1
    assert "[ValidatePattern('^[A-Za-z][A-Za-z0-9]*$')][string]$ProductName" in _PS1
