from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reclaim import task_health
from reclaim.api import security, task_health_api
from reclaim.api.app import create_app
from reclaim.autoclean_schedule import SchtasksOutcome
from reclaim.branding import PRODUCT_NAME
from reclaim.config import Config, GrowthConfig, NotificationsConfig

_HOST = "127.0.0.1"
_PORT = 8766


def _query_json(last_result: int = 0, hours_ago: float = 1.0) -> str:
    return json.dumps(
        {
            "registered": True,
            "state": "Ready",
            "last_run_time": (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat(),
            "next_run_time": (datetime.now(UTC) + timedelta(hours=3)).isoformat(),
            "last_result": last_result,
        }
    )


class FakePowerShell:
    """Per-task-name canned output; records every call. Never touches Windows."""

    def __init__(self, outputs: dict[str, SchtasksOutcome]) -> None:
        self.outputs = outputs
        self.calls: list[str] = []

    def __call__(self, script: str, name: str) -> SchtasksOutcome:
        self.calls.append(name)
        return self.outputs[name]


def _fixed_names(username: str | None = None) -> dict[task_health.TaskKey, str]:
    return {"disk_check": "Disk (t)", "growth_snapshot": "Growth (t)"}


@pytest.fixture
def health_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    directory = tmp_path / "data"
    monkeypatch.setattr(task_health_api, "health_directory", lambda: directory)
    monkeypatch.setattr(task_health_api, "task_names", _fixed_names)
    task_health_api.reset_cache()
    yield directory
    task_health_api.reset_cache()


def _client(tmp_path: Path, *, alerts: bool = True) -> TestClient:
    app = create_app(
        db_path=tmp_path / "index.sqlite3",
        config=Config(notifications=NotificationsConfig(enabled=alerts)),
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "manifest.jsonl",
        mode_log_path=tmp_path / "mode_log.jsonl",
        first_run_state_path=tmp_path / "first_run_state.json",
        log_path=tmp_path / "reclaim.log",
        anthropic_key_path=tmp_path / "anthropic_key.bin",
        ai_explanation_cache_dir=tmp_path / "ai_explanations",
        host=_HOST,
        port=_PORT,
    )
    return TestClient(
        app,
        base_url=f"http://{_HOST}:{_PORT}",
        headers={security.CSRF_HEADER_NAME: app.state.reclaim.csrf_token},
    )


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakePowerShell) -> None:
    monkeypatch.setattr(task_health_api, "query_runner", lambda: fake)


def _ok_fake(last_result: int = 0) -> FakePowerShell:
    out = SchtasksOutcome(0, _query_json(last_result))
    return FakePowerShell({"Disk (t)": out, "Growth (t)": out})


def test_healthy_tasks_report_not_stale_with_both_views(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_health.record_run("disk_check", "ok", ok=True, percent_used=61.0, directory=health_dir)
    task_health.record_run("growth_snapshot", "not_due", ok=True, directory=health_dir)
    _install(monkeypatch, _ok_fake())

    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()

    assert body["any_stale"] is False
    disk = body["disk_check"]
    assert disk["stale"] is False and disk["warning"] is None
    assert disk["recorded"]["result"] == "ok"
    assert disk["recorded"]["result_label"] == "disk space is fine"
    assert disk["recorded"]["percent_used"] == 61.0
    assert disk["windows"]["status"] == "ok" and disk["windows"]["last_result"] == 0
    assert disk["windows"]["last_result_text"] == "0x0 (completed successfully)"
    assert body["growth_snapshot"]["recorded"]["result_label"] == "not due yet"


def test_killed_at_time_limit_is_stale_with_the_translated_code(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build-14 shape: Windows says 0x41306, the last record is old."""
    old = datetime.now(UTC) - timedelta(days=40)
    task_health.record_run("disk_check", "ok", ok=True, directory=health_dir, now=old)
    _install(monkeypatch, _ok_fake(last_result=0x41306))

    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()

    assert body["any_stale"] is True
    disk = body["disk_check"]
    assert disk["stale"] and disk["stale_reason"] == "windows_result"
    assert "4-hourly disk check has not completed since" in disk["warning"]
    assert "0x41306 (stopped at its time limit" in disk["warning"]
    assert str(old.year) in disk["warning"]


def test_unregistered_task_warns(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = SchtasksOutcome(0, '{"registered":false}')
    _install(monkeypatch, FakePowerShell({"Disk (t)": gone, "Growth (t)": gone}))

    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()

    assert body["disk_check"]["stale_reason"] == "not_registered"
    assert "not scheduled in Windows" in body["disk_check"]["warning"]
    assert body["growth_snapshot"]["stale"] is True

    task_health_api.reset_cache()
    client = _client(tmp_path, alerts=False)
    body = client.get("/api/health/scheduled-tasks").json()
    assert body["disk_check"]["stale"] is False
    assert body["growth_snapshot"]["stale"] is True

    state = client.app.state.reclaim  # type: ignore[attr-defined]
    state.config = state.config.model_copy(update={"growth": GrowthConfig(enabled=False)})
    task_health_api.reset_cache()
    assert client.get("/api/health/scheduled-tasks").json()["any_stale"] is False


def test_query_failure_degrades_to_unknown_not_an_error(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_health.record_run("disk_check", "ok", ok=True, directory=health_dir)
    task_health.record_run("growth_snapshot", "taken", ok=True, directory=health_dir)
    bad = SchtasksOutcome(1, "powershell exploded")
    garbled = SchtasksOutcome(0, "not json")
    _install(monkeypatch, FakePowerShell({"Disk (t)": bad, "Growth (t)": garbled}))

    response = _client(tmp_path).get("/api/health/scheduled-tasks")

    assert response.status_code == 200
    body = response.json()
    assert body["disk_check"]["windows"] == {
        "status": "unknown",
        "registered": None,
        "state": None,
        "last_run_time": None,
        "last_result": None,
        "last_result_text": None,
        "next_run_time": None,
    }
    assert body["growth_snapshot"]["windows"]["status"] == "unknown"
    assert body["any_stale"] is False  # fresh records; unknown alone is not an alarm


def test_a_runner_that_raises_is_unknown(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(script: str, name: str) -> SchtasksOutcome:
        raise OSError("no powershell")

    monkeypatch.setattr(task_health_api, "query_runner", lambda: boom)
    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()
    assert body["disk_check"]["windows"]["status"] == "unknown"


def test_windows_query_is_cached_briefly(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _ok_fake()
    _install(monkeypatch, fake)
    client = _client(tmp_path)
    client.get("/api/health/scheduled-tasks")
    client.get("/api/health/scheduled-tasks")
    assert sorted(fake.calls) == ["Disk (t)", "Growth (t)"]  # one query each, not two


def test_a_failed_query_is_retried_sooner_than_a_good_one_is_refreshed(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakePowerShell(
        {"Disk (t)": SchtasksOutcome(1, "x"), "Growth (t)": SchtasksOutcome(0, _query_json())}
    )
    _install(monkeypatch, fake)
    client = _client(tmp_path)
    client.get("/api/health/scheduled-tasks")
    real = time.monotonic
    monkeypatch.setattr(task_health_api.time, "monotonic", lambda: real() + 20.0)
    client.get("/api/health/scheduled-tasks")
    assert fake.calls.count("Disk (t)") == 2 and fake.calls.count("Growth (t)") == 1


def test_task_names_match_the_installer_and_growth_schedule_shape() -> None:
    names = task_health_api.task_names("gg")
    assert names["disk_check"] == f"{PRODUCT_NAME} Disk Space Check (gg)"
    assert names["growth_snapshot"] == f"{PRODUCT_NAME} Growth Snapshot (gg)"


@pytest.mark.parametrize(
    "answer",
    ['{"registered":false}', _query_json().replace("Ready", "Disabled")],
    ids=["absent", "disabled"],
)
def test_a_task_whose_feature_is_off_in_the_app_is_not_reported_as_a_fault(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    out = SchtasksOutcome(0, answer)
    _install(monkeypatch, FakePowerShell({"Disk (t)": out, "Growth (t)": out}))

    task_health_api.reset_cache()
    body = task_health_api.build_health(off={"disk_check"})

    assert body.disk_check.stale is False and body.disk_check.warning is None
    assert f"Off in {PRODUCT_NAME}'s settings" in (body.disk_check.note or "")
    assert body.growth_snapshot.stale is True  # on in the app, so a missing task is a fault
    assert body.any_stale is True


def test_a_failing_task_is_still_a_fault_when_its_feature_is_off(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing = SchtasksOutcome(0, _query_json(last_result=1))
    _install(monkeypatch, FakePowerShell({"Disk (t)": failing, "Growth (t)": failing}))

    body = task_health_api.build_health(off={"disk_check", "growth_snapshot"})

    assert body.disk_check.stale_reason == body.growth_snapshot.stale_reason == "windows_result"
