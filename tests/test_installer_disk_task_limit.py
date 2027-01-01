from __future__ import annotations

# The installer's disk-space task ("Reclaim Disk Space Check (<user>)") runs `check-disk-space`,
# which does only the low-disk check and its toast: measured 0.83-1.01 s (installed build 14,
# snapshot not due, 3 runs, 17 Dec 2026). It once also ran the growth snapshot (~150 s) under a
# 2-minute limit, so Task Scheduler killed every due run (0x41306) before the check ran and the
# alert was dead for six weeks. The snapshot now has its own task (growth_schedule.py, PT15M); this
# gate pins the alert task's limit to a short value so the two can never be merged back unnoticed.
import re

from installer_script import installer_script

from reclaim import disk_schedule, growth_schedule
from reclaim.config import GrowthConfig

_EXPECTED_LIMIT = "PT2M"


def _disk_task_xml() -> str:
    return disk_schedule.build_task_xml(r"C:\R\reclaim.exe", r"C:\R").decode("utf-16")


def _iso_duration_seconds(value: str) -> int:
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    assert match and any(match.groups()), f"unparseable ISO 8601 duration: {value!r}"
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def test_disk_space_task_limit_is_two_minutes() -> None:
    limits = re.findall(r"<ExecutionTimeLimit>([^<]+)</ExecutionTimeLimit>", _disk_task_xml())
    assert limits == [_EXPECTED_LIMIT], f"expected the one disk task limit, found {limits}"


def test_disk_space_task_command_never_includes_the_snapshot() -> None:
    assert "<Arguments>check-disk-space</Arguments>" in _disk_task_xml()


def test_the_installer_leaves_registration_to_the_app() -> None:
    # Its own registration switched a task the user had disabled back on (28 Dec 2026).
    text = installer_script()
    assert "schtasks.exe /create" not in text and "<Task " not in text
    runs = re.findall(r'Parameters: "([^"]*reconcile-task)"; (.*)', text)
    assert [command for command, _ in runs] == [
        "auto-clean --reconcile-task",
        "growth reconcile-task",
        "check-disk-space --reconcile-task",
    ]
    assert len({flags for _, flags in runs}) == 1


def test_growth_task_limit_exceeds_the_snapshot_budget_with_real_margin() -> None:
    # The snapshot's ~27 s of index queries sit outside `budget_seconds`; 5 min covers them 10x.
    limit = _iso_duration_seconds(growth_schedule._EXECUTION_TIME_LIMIT)
    budget = GrowthConfig().budget_seconds
    assert limit >= budget + 5 * 60


def test_iso_duration_parser() -> None:
    assert _iso_duration_seconds("PT10M") == 600
    assert _iso_duration_seconds("PT90S") == 90
    assert _iso_duration_seconds("PT1H30M") == 5400


def _procedure(name: str) -> str:
    text = installer_script()
    found = re.search(rf"^procedure {name}\(.*?^end;", text, re.MULTILINE | re.DOTALL)
    assert found is not None, name
    return found.group(0)


def test_the_uninstaller_removes_the_disk_task_only_when_it_is_its_own() -> None:
    body = _procedure("UnregisterDiskSpaceTask")
    guard = "if CompareText(CurrentOwnerPath, ThisExePath) = 0 then"
    # CompareText: the app registers its resolved path, whose case can differ from {app}.
    assert body.index(guard) < body.index("/delete /tn \"' + TaskName")
    assert "UnregisterDiskSpaceTask();" in _procedure("CurUninstallStepChanged")


def test_an_install_removes_the_old_task_name_every_account_shared() -> None:
    assert "RemoveLegacyDiskSpaceTask();" in _procedure("CurStepChanged")
    assert "RemoveLegacyDiskSpaceTask();" in _procedure("UnregisterDiskSpaceTask")
    body = _procedure("RemoveLegacyDiskSpaceTask")
    # Its own, or a program that is gone; never one of another copy that is there.
    assert body.index("CompareText(Owner, ") < body.index("not FileExists(XmlUnescape(Owner))")
    assert body.index(" then") < body.index("/delete /tn \"' + LegacyDiskSpaceTaskName")
