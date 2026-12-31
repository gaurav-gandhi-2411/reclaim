from __future__ import annotations

# Review round on PR #254: the app's record is authoritative about a run's outcome, hostile clock /
# time inputs never raise, future times never hide a dead task, Running is not stale, and the
# atomic write cleans up and retries.
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reclaim import task_health
from reclaim.task_health import RunRecord, WindowsView, evaluate

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
OLD_INSTALL = NOW - timedelta(days=30)
FRESH_INSTALL = NOW - timedelta(hours=1)


def _ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat()


def _rec(hours_ago: float, result: str = "ok", *, ok: bool = True) -> RunRecord:
    return RunRecord(_ago(hours_ago), result, ok)


def _win(last_run_hours: float | None, last_result: int = 0, state: str = "Ready") -> WindowsView:
    return WindowsView(
        registered=True,
        state=state,
        last_run_time=None if last_run_hours is None else _ago(last_run_hours),
        last_result=last_result,
    )


# --- 1: Windows' result 0 must not paper over a recorded failure --------------------------------


@pytest.mark.parametrize("result", ["low_disk_toast_not_delivered", "measurement_failed"])
def test_a_run_that_fails_but_exits_zero_is_stale_even_though_windows_says_0(result: str) -> None:
    verdict = evaluate(_rec(1, result, ok=False), _win(1.0), first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "last_run_failed"


def test_a_failed_record_with_a_newer_windows_zero_run_is_still_failed() -> None:
    """Windows' newer exit-0 run is no proof the check worked: only an ok record is."""
    verdict = evaluate(
        _rec(3, "measurement_failed", ok=False), _win(1.0), first_seen_at=OLD_INSTALL, now=NOW
    )
    assert verdict.stale and verdict.reason == "last_run_failed"
    assert verdict.last_success_utc is None


def test_failed_record_without_a_windows_view_is_stale_too() -> None:
    verdict = evaluate(_rec(1, "failed", ok=False), None, first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "last_run_failed"


def test_windows_zero_run_counts_only_when_newer_than_an_ok_record_by_the_tolerance() -> None:
    record = _rec(10)
    inside = _win(10 - 4 / 60)  # 4 min after the record: the record write lagging the exit
    outside = _win(10 - 6 / 60)  # 6 min after: a run the record does not account for
    assert evaluate(record, inside, first_seen_at=OLD_INSTALL, now=NOW).last_success_utc == (
        record.time_utc
    )
    assert evaluate(record, outside, first_seen_at=OLD_INSTALL, now=NOW).last_success_utc == (
        _ago(10 - 6 / 60)
    )


def test_no_record_at_all_still_trusts_windows_zero_for_upgrades() -> None:
    verdict = evaluate(None, _win(2.0), first_seen_at=OLD_INSTALL, now=NOW)
    assert not verdict.stale and verdict.last_success_utc == _ago(2.0)


def test_a_healthy_record_stays_healthy_with_windows_zero() -> None:
    assert not evaluate(_rec(1), _win(1.0), first_seen_at=OLD_INSTALL, now=NOW).stale


# --- 3: future times are untrustworthy ----------------------------------------------------------


def test_a_future_ok_record_is_not_a_success_and_does_not_hide_a_dead_task() -> None:
    future = RunRecord((NOW + timedelta(days=30)).isoformat(), "ok", True)
    verdict = evaluate(future, None, first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "never_ran" and verdict.last_success_utc is None


def test_a_record_within_the_skew_is_still_trusted() -> None:
    near = RunRecord((NOW + timedelta(minutes=5)).isoformat(), "ok", True)
    assert not evaluate(near, None, first_seen_at=OLD_INSTALL, now=NOW).stale


def test_a_future_failed_record_is_ignored_not_trusted_as_evidence() -> None:
    future = RunRecord((NOW + timedelta(days=1)).isoformat(), "failed", False)
    assert not evaluate(future, None, first_seen_at=FRESH_INSTALL, now=NOW).stale


def test_future_first_seen_is_reset_to_now_and_rewritten(tmp_path: Path) -> None:
    (tmp_path / task_health.FIRST_SEEN_FILE).write_text(
        '{"time_utc": "2099-01-01T00:00:00+00:00"}', encoding="utf-8"
    )
    assert task_health.first_seen(tmp_path, now=NOW) == NOW
    assert task_health.first_seen(tmp_path, now=NOW + timedelta(hours=1)) == NOW  # rewritten


# --- 2: hostile time values never raise ---------------------------------------------------------

_BAD_TIMES = [
    "0001-01-01T00:00:00+01:00",
    "9999-12-31T23:59:59-01:00",
    "2026-12-17T12:00:00",  # naive
    "1999-12-31T23:59:59+00:00",  # before 2000
    "garbage",
    "",
    12345,
    None,
]


@pytest.mark.parametrize("bad", _BAD_TIMES)
def test_read_record_rejects_bad_times(tmp_path: Path, bad: object) -> None:
    import json

    (tmp_path / "disk_check_last_run.json").write_text(
        json.dumps({"time_utc": bad, "result": "ok", "ok": True}), encoding="utf-8"
    )
    assert task_health.read_record("disk_check", tmp_path) is None


@pytest.mark.parametrize("bad", _BAD_TIMES)
def test_first_seen_rewrites_bad_values(tmp_path: Path, bad: object) -> None:
    import json

    (tmp_path / task_health.FIRST_SEEN_FILE).write_text(
        json.dumps({"time_utc": bad}), encoding="utf-8"
    )
    assert task_health.first_seen(tmp_path, now=NOW) == NOW
    assert task_health.first_seen(tmp_path, now=NOW + timedelta(days=1)) == NOW


def test_evaluate_survives_an_unparseable_windows_time() -> None:
    win = WindowsView(registered=True, state="Ready", last_run_time="bad", last_result=0)
    assert evaluate(_rec(1), win, first_seen_at=OLD_INSTALL, now=NOW).stale is False


# --- 5: Running is not stale --------------------------------------------------------------------


def test_a_running_task_with_an_old_success_is_not_stale_but_flagged_running() -> None:
    verdict = evaluate(
        _rec(40),
        _win(1.0, last_result=0x41301, state="Running"),
        first_seen_at=OLD_INSTALL,
        now=NOW,
    )
    assert not verdict.stale and verdict.running


def test_running_does_not_excuse_a_disabled_or_unregistered_task() -> None:
    disabled = _win(1.0, state="Disabled")
    assert evaluate(_rec(40), disabled, first_seen_at=OLD_INSTALL, now=NOW).reason == "disabled"
    gone = WindowsView(registered=False)
    assert evaluate(_rec(40), gone, first_seen_at=OLD_INSTALL, now=NOW).reason == "not_registered"


# --- 6: the atomic write ------------------------------------------------------------------------


def test_replace_is_retried_then_succeeds_and_leaves_no_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_replace = Path.replace
    calls: list[int] = []

    def flaky(self: Path, target: Path) -> Path:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("target open in a reader")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    monkeypatch.setattr(task_health.time, "sleep", lambda _s: None)
    assert task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path, now=NOW)
    assert len(calls) == 3
    assert sorted(p.name for p in tmp_path.iterdir()) == ["disk_check_last_run.json"]


def test_the_retry_budget_is_bounded_and_the_tmp_file_is_removed_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    def boom(self: Path, target: Path) -> Path:
        raise PermissionError("always open")

    monkeypatch.setattr(Path, "replace", boom)
    monkeypatch.setattr(task_health.time, "sleep", sleeps.append)
    assert not task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path)
    assert sum(sleeps) <= 0.5
    assert list(tmp_path.iterdir()) == []  # the unique tmp file did not leak


def test_concurrent_writers_never_share_a_tmp_name(tmp_path: Path) -> None:
    seen: set[str] = set()
    real = Path.replace

    def spy(self: Path, target: Path) -> Path:
        seen.add(self.name)
        return real(self, target)

    import unittest.mock as mock

    with mock.patch.object(Path, "replace", spy):
        task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path)
        task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path)
    assert len(seen) == 2


def test_a_folder_that_refuses_new_files_is_asked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`tempfile.mkstemp` would go on for hours, and whoever waits for the write with it."""
    asked: list[str] = []

    def refuse(self: Path, mode: str = "r", *_a: object, **_k: object) -> object:
        asked.append(f"{self.name} {mode}")
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "open", refuse)
    assert not task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path)
    assert len(asked) == 1 and asked[0].endswith(".tmp x")


def test_read_retries_a_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path, now=NOW)
    real_read = Path.read_text
    attempts: list[int] = []

    def flaky(self: Path, *a: object, **k: object) -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionError("writer replacing")
        return real_read(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", flaky)
    monkeypatch.setattr(task_health.time, "sleep", lambda _s: None)
    assert task_health.read_record("disk_check", tmp_path) is not None
    assert len(attempts) == 2


def test_describe_still_lists_ready_to_run_as_text_only() -> None:
    """0x41300 is deliberately a failure-class LAST result (see _NOT_FAILURES), but readable."""
    assert "ready to run" in task_health.describe_windows_result(0x41300)
    assert 0x41300 not in task_health._NOT_FAILURES
