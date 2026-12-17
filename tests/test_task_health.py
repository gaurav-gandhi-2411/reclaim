from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reclaim import task_health
from reclaim.task_health import RunRecord, WindowsView, evaluate

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
FRESH_INSTALL = NOW - timedelta(hours=1)
OLD_INSTALL = NOW - timedelta(days=30)


def _ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat()


def _record(hours_ago: float, *, ok: bool = True) -> RunRecord:
    return RunRecord(time_utc=_ago(hours_ago), result="ok" if ok else "failed", ok=ok)


def _win(
    *, last_result: int | None = 0, last_run_hours: float | None = None, state: str = "Ready"
) -> WindowsView:
    return WindowsView(
        registered=True,
        state=state,
        last_run_time=None if last_run_hours is None else _ago(last_run_hours),
        last_result=last_result,
    )


# --- record_run / read_record ------------------------------------------------------------------


def test_record_round_trips_and_overwrites_atomically(tmp_path: Path) -> None:
    assert task_health.record_run(
        "disk_check", "ok", ok=True, percent_used=61.5, directory=tmp_path, now=NOW
    )
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec == RunRecord(NOW.isoformat(), "ok", True, 61.5)
    later = NOW + timedelta(hours=4)
    task_health.record_run(
        "disk_check", "low_disk_toast_sent", ok=True, directory=tmp_path, now=later
    )
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and rec.result == "low_disk_toast_sent" and rec.percent_used is None
    # No temp file is left behind, and the two tasks never share a file.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["disk_check_last_run.json"]
    assert task_health.read_record("growth_snapshot", tmp_path) is None


def test_record_run_never_raises_when_the_directory_is_unwritable(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")  # a file where the directory should be
    assert task_health.record_run("disk_check", "ok", ok=True, directory=blocker) is False


def test_a_replace_failure_leaves_the_previous_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path, now=NOW)

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("simulated kill between write and rename")

    monkeypatch.setattr(Path, "replace", boom)
    assert task_health.record_run("disk_check", "failed", ok=False, directory=tmp_path) is False
    monkeypatch.undo()
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and rec.result == "ok"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["disk_check_last_run.json"]  # no tmp


@pytest.mark.parametrize(
    "text",
    ["", "not json", "[]", '{"time_utc": "nope", "result": "ok", "ok": true}', '{"ok": true}'],
)
def test_read_record_tolerates_garbage(tmp_path: Path, text: str) -> None:
    (tmp_path / "disk_check_last_run.json").write_text(text, encoding="utf-8")
    assert task_health.read_record("disk_check", tmp_path) is None


def test_first_seen_is_written_once_and_never_moves(tmp_path: Path) -> None:
    assert task_health.first_seen(tmp_path, now=NOW) == NOW
    assert task_health.first_seen(tmp_path, now=NOW + timedelta(days=3)) == NOW


def test_first_seen_on_unwritable_dir_answers_now_not_an_exception(tmp_path: Path) -> None:
    blocker = tmp_path / "f"
    blocker.write_text("x", encoding="utf-8")
    assert task_health.first_seen(blocker, now=NOW) == NOW


# --- stale rules -------------------------------------------------------------------------------


def test_recent_success_is_healthy() -> None:
    verdict = evaluate(_record(3), _win(), first_seen_at=OLD_INSTALL, now=NOW)
    assert not verdict.stale and verdict.reason is None


def test_exactly_twelve_hours_is_not_stale_but_a_second_more_is() -> None:
    at_limit = RunRecord((NOW - timedelta(hours=12)).isoformat(), "ok", True)
    over = RunRecord((NOW - timedelta(hours=12, seconds=1)).isoformat(), "ok", True)
    assert not evaluate(at_limit, None, first_seen_at=OLD_INSTALL, now=NOW).stale
    verdict = evaluate(over, None, first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "no_recent_success"


def test_a_failed_record_is_not_a_success() -> None:
    verdict = evaluate(_record(1, ok=False), None, first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "last_run_failed"
    assert verdict.last_success_utc is None


def test_stale_verdict_reports_when_the_last_success_was() -> None:
    older_ok = _record(13)
    verdict = evaluate(older_ok, None, first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.last_success_utc == older_ok.time_utc


def test_fresh_install_with_no_run_yet_does_not_warn() -> None:
    win = _win(last_result=0x41303)
    assert not evaluate(None, win, first_seen_at=FRESH_INSTALL, now=NOW).stale
    assert not evaluate(None, None, first_seen_at=FRESH_INSTALL, now=NOW).stale


def test_old_install_that_never_succeeded_warns() -> None:
    verdict = evaluate(None, _win(last_result=0x41303), first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "never_ran"


def test_windows_last_run_with_result_zero_counts_as_a_success_without_a_record() -> None:
    """An upgrade from a build that wrote no records must not warn while Windows says it works."""
    win = _win(last_result=0, last_run_hours=2)
    verdict = evaluate(None, win, first_seen_at=OLD_INSTALL, now=NOW)
    assert not verdict.stale and verdict.last_success_utc == _ago(2)


def test_newest_success_wins_between_record_and_windows() -> None:
    verdict = evaluate(_record(20), _win(last_run_hours=1), first_seen_at=OLD_INSTALL, now=NOW)
    assert not verdict.stale and verdict.last_success_utc == _ago(1)


@pytest.mark.parametrize("code", [0x41306, 0x1, 0x80070002, 0xC000013A, -1073741510])
def test_a_failing_windows_result_is_stale_even_with_a_fresh_record(code: int) -> None:
    verdict = evaluate(_record(1), _win(last_result=code), first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "windows_result"


@pytest.mark.parametrize("code", [0, 0x41301, 0x41303])
def test_non_failure_windows_results_do_not_by_themselves_warn(code: int) -> None:
    assert not evaluate(
        _record(1), _win(last_result=code), first_seen_at=OLD_INSTALL, now=NOW
    ).stale


def test_unregistered_task_is_stale_immediately_even_on_a_fresh_install() -> None:
    win = WindowsView(registered=False)
    verdict = evaluate(_record(1), win, first_seen_at=FRESH_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "not_registered"


def test_disabled_task_is_stale() -> None:
    verdict = evaluate(_record(1), _win(state="Disabled"), first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "disabled"


def test_query_failure_falls_back_to_the_record_alone() -> None:
    assert not evaluate(_record(2), None, first_seen_at=OLD_INSTALL, now=NOW).stale
    assert evaluate(_record(30), None, first_seen_at=OLD_INSTALL, now=NOW).stale


# --- result-code text --------------------------------------------------------------------------


def test_describe_windows_result_translates_known_codes() -> None:
    assert task_health.describe_windows_result(0x41306).startswith("0x41306 (stopped at its time")
    assert "currently running" in task_health.describe_windows_result(0x41301)
    assert "has not run yet" in task_health.describe_windows_result(0x41303)
    assert task_health.describe_windows_result(1) == "0x1 (the program returned error 1)"


def test_describe_windows_result_handles_sign_extended_and_unknown_codes() -> None:
    assert task_health.describe_windows_result(-2147024894).startswith("0x80070002 (the program")
    assert task_health.describe_windows_result(0x1234) == "0x1234 (the program reported an error)"


def test_result_label_falls_back_to_the_raw_code() -> None:
    assert task_health.result_label("low_disk_toast_sent") == "disk nearly full, alert sent"
    assert task_health.result_label("something_new") == "something_new"


def test_record_file_is_plain_json_with_the_documented_keys(tmp_path: Path) -> None:
    task_health.record_run("growth_snapshot", "taken", ok=True, directory=tmp_path, now=NOW)
    raw = json.loads((tmp_path / "growth_snapshot_last_run.json").read_text(encoding="utf-8"))
    assert set(raw) == {"time_utc", "result", "ok", "percent_used"}
