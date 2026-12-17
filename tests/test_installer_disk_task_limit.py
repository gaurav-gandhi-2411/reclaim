from __future__ import annotations

# The installer's disk-space task ("Reclaim Disk Space Check (<user>)") runs `check-disk-space`,
# which does only the low-disk check and its toast: measured 0.83-1.01 s (installed build 14,
# snapshot not due, 3 runs, 17 Dec 2026). It once also ran the growth snapshot (~150 s) under a
# 2-minute limit, so Task Scheduler killed every due run (0x41306) before the check ran and the
# alert was dead for six weeks. The snapshot now has its own task (growth_schedule.py, PT15M); this
# gate pins the alert task's limit to a short value so the two can never be merged back unnoticed.
import re
from pathlib import Path

from reclaim import growth_schedule
from reclaim.config import GrowthConfig

_ISS = Path(__file__).parent.parent / "packaging" / "reclaim.iss"
_EXPECTED_LIMIT = "PT2M"


def _iso_duration_seconds(value: str) -> int:
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    assert match and any(match.groups()), f"unparseable ISO 8601 duration: {value!r}"
    hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def test_disk_space_task_limit_is_two_minutes() -> None:
    text = _ISS.read_text(encoding="utf-8")
    limits = re.findall(r"<ExecutionTimeLimit>([^<]+)</ExecutionTimeLimit>", text)
    assert limits == [_EXPECTED_LIMIT], f"expected the one disk task limit, found {limits}"


def test_disk_space_task_command_never_includes_the_snapshot() -> None:
    text = _ISS.read_text(encoding="utf-8")
    assert "<Arguments>check-disk-space</Arguments>" in text


def test_growth_task_limit_exceeds_the_snapshot_budget_with_real_margin() -> None:
    # The snapshot's ~27 s of index queries sit outside `budget_seconds`; 5 min covers them 10x.
    limit = _iso_duration_seconds(growth_schedule._EXECUTION_TIME_LIMIT)
    budget = GrowthConfig().budget_seconds
    assert limit >= budget + 5 * 60


def test_iso_duration_parser() -> None:
    assert _iso_duration_seconds("PT10M") == 600
    assert _iso_duration_seconds("PT90S") == 90
    assert _iso_duration_seconds("PT1H30M") == 5400
