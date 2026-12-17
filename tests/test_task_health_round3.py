from __future__ import annotations

# Second review round on PR #254: an untrusted record falls back like no record, a record that
# recent exit-0 runs evidently did not write is its own reason, and the endpoint survives a
# failing task-name lookup.
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reclaim import task_health
from reclaim.api import security, task_health_api
from reclaim.api.app import create_app
from reclaim.autoclean_schedule import SchtasksOutcome
from reclaim.config import Config
from reclaim.task_health import RunRecord, WindowsView, evaluate

NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)
OLD_INSTALL = NOW - timedelta(days=30)


def _ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat()


def _win(hours_ago: float, result: int = 0) -> WindowsView:
    return WindowsView(
        registered=True, state="Ready", last_run_time=_ago(hours_ago), last_result=result
    )


def test_a_future_record_does_not_block_the_windows_exit_zero_fallback() -> None:
    future = RunRecord((NOW + timedelta(days=1)).isoformat(), "ok", True)
    verdict = evaluate(future, _win(1.0), first_seen_at=OLD_INSTALL, now=NOW)
    assert not verdict.stale and verdict.last_success_utc == _ago(1.0)


def test_an_old_failed_record_outlived_by_exit_zero_runs_is_record_not_written() -> None:
    old_failure = RunRecord(_ago(72), "low_disk_toast_not_delivered", False)
    verdict = evaluate(old_failure, _win(1.0), first_seen_at=OLD_INSTALL, now=NOW)
    assert verdict.stale and verdict.reason == "record_not_written"


def test_a_failed_record_from_the_latest_run_stays_last_run_failed() -> None:
    latest = RunRecord(_ago(1.0), "measurement_failed", False)
    assert evaluate(latest, _win(1.0), first_seen_at=OLD_INSTALL, now=NOW).reason == (
        "last_run_failed"
    )


def test_record_not_written_needs_more_than_one_interval_plus_slack() -> None:
    record = RunRecord(_ago(10), "failed", False)
    inside = _win(10 - 4.4)  # Windows run 4.4 h after the record: could just be the next run
    outside = _win(10 - 4.6)
    assert evaluate(record, inside, first_seen_at=OLD_INSTALL, now=NOW).reason == "last_run_failed"
    assert evaluate(record, outside, first_seen_at=OLD_INSTALL, now=NOW).reason == (
        "record_not_written"
    )


def _client(tmp_path: Path) -> TestClient:
    app = create_app(
        db_path=tmp_path / "index.sqlite3",
        config=Config(),
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "manifest.jsonl",
        mode_log_path=tmp_path / "mode_log.jsonl",
        first_run_state_path=tmp_path / "first_run_state.json",
        log_path=tmp_path / "reclaim.log",
        anthropic_key_path=tmp_path / "anthropic_key.bin",
        ai_explanation_cache_dir=tmp_path / "ai_explanations",
        host="127.0.0.1",
        port=8768,
    )
    return TestClient(
        app,
        base_url="http://127.0.0.1:8768",
        headers={security.CSRF_HEADER_NAME: app.state.reclaim.csrf_token},
    )


def test_record_not_written_warning_names_the_folder_and_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "data"
    old = datetime.now(UTC) - timedelta(days=3)
    task_health.record_run(
        "disk_check", "measurement_failed", ok=False, directory=directory, now=old
    )
    task_health.record_run("growth_snapshot", "taken", ok=True, directory=directory)
    monkeypatch.setattr(task_health_api, "health_directory", lambda: directory)
    monkeypatch.setattr(
        task_health_api,
        "task_names",
        lambda username=None: {"disk_check": "Disk (t)", "growth_snapshot": "Growth (t)"},
    )
    task_health_api.reset_cache()
    ok = SchtasksOutcome(
        0,
        '{"registered": true, "state": "Ready", "last_result": 0, "next_run_time": null,'
        f' "last_run_time": "{(datetime.now(UTC) - timedelta(hours=1)).isoformat()}"}}',
    )
    monkeypatch.setattr(task_health_api, "query_runner", lambda: lambda script, name: ok)

    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()
    task_health_api.reset_cache()

    disk = body["disk_check"]
    assert disk["stale_reason"] == "record_not_written"
    assert "cannot save its result to" in disk["warning"] and str(directory) in disk["warning"]
    assert "permissions" in disk["warning"]


def test_a_failing_task_name_lookup_keeps_the_always_200_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(username: str | None = None) -> dict[str, str]:
        raise OSError("no user name")

    monkeypatch.setattr(task_health_api, "health_directory", lambda: tmp_path / "data")
    monkeypatch.setattr(task_health_api, "task_names", broken)
    task_health_api.reset_cache()

    response = _client(tmp_path).get("/api/health/scheduled-tasks")

    assert response.status_code == 200
    body = response.json()
    assert body["any_stale"] is True
    for key in ("disk_check", "growth_snapshot"):
        assert body[key]["stale_reason"] == "health_unreadable"
