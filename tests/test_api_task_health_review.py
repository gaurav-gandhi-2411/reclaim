from __future__ import annotations

# Review round on PR #254: the endpoint always answers 200, a hung query is time-boxed without
# queueing more PowerShell runs, a recorded failure is not hidden by Windows' result 0, and a
# task that is running right now is not alarmed.
import json
import threading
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
from reclaim.config import Config

_HOST = "127.0.0.1"
_PORT = 8767


def _query_json(last_result: int = 0, hours_ago: float = 1.0, state: str = "Ready") -> str:
    return json.dumps(
        {
            "registered": True,
            "state": state,
            "last_run_time": (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat(),
            "next_run_time": (datetime.now(UTC) + timedelta(hours=3)).isoformat(),
            "last_result": last_result,
        }
    )


def _names(username: str | None = None) -> dict[task_health.TaskKey, str]:
    return {"disk_check": "Disk (t)", "growth_snapshot": "Growth (t)"}


@pytest.fixture
def health_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    directory = tmp_path / "data"
    monkeypatch.setattr(task_health_api, "health_directory", lambda: directory)
    monkeypatch.setattr(task_health_api, "task_names", _names)
    task_health_api.reset_cache()
    yield directory
    task_health_api.reset_cache()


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
        host=_HOST,
        port=_PORT,
    )
    return TestClient(
        app,
        base_url=f"http://{_HOST}:{_PORT}",
        headers={security.CSRF_HEADER_NAME: app.state.reclaim.csrf_token},
    )


def _runner(output: str) -> object:
    return lambda script, name: SchtasksOutcome(0, output)


def _use(monkeypatch: pytest.MonkeyPatch, runner: object) -> None:
    monkeypatch.setattr(task_health_api, "query_runner", lambda: runner)


# --- 1 ------------------------------------------------------------------------------------------


def test_a_recorded_failure_is_stale_with_a_sentence_naming_it_despite_windows_zero(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_health.record_run(
        "disk_check", "low_disk_toast_not_delivered", ok=False, directory=health_dir
    )
    task_health.record_run("growth_snapshot", "taken", ok=True, directory=health_dir)
    _use(monkeypatch, _runner(_query_json()))

    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()

    disk = body["disk_check"]
    assert disk["stale"] and disk["stale_reason"] == "last_run_failed"
    assert "last run did not succeed" in disk["warning"]
    assert "Windows did not show the alert" in disk["warning"]
    assert body["growth_snapshot"]["stale"] is False


# --- 2: bad inputs never turn into a non-200 ----------------------------------------------------


@pytest.mark.parametrize(
    "bad_time", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00", "2026-01-01T00:00:00"]
)
def test_hostile_record_and_first_seen_times_still_answer_200(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch, bad_time: str
) -> None:
    health_dir.mkdir(parents=True)
    for name in ("disk_check_last_run.json", "growth_snapshot_last_run.json"):
        (health_dir / name).write_text(
            json.dumps({"time_utc": bad_time, "result": "ok", "ok": True}), encoding="utf-8"
        )
    (health_dir / task_health.FIRST_SEEN_FILE).write_text(
        json.dumps({"time_utc": bad_time}), encoding="utf-8"
    )
    _use(monkeypatch, _runner(_query_json()))

    response = _client(tmp_path).get("/api/health/scheduled-tasks")

    assert response.status_code == 200
    assert response.json()["disk_check"]["recorded"] is None


def test_an_unforeseen_evaluation_failure_is_a_visible_stale_task_not_a_500(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _runner(_query_json()))
    real = task_health.evaluate

    def flaky(record: object, windows: object, **kw: object) -> task_health.Verdict:
        if kw.get("first_seen_at") is not None and getattr(windows, "last_result", 0) == 0:
            raise TypeError("naive vs aware")
        return real(record, windows, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(task_health, "evaluate", flaky)

    response = _client(tmp_path).get("/api/health/scheduled-tasks")

    assert response.status_code == 200
    body = response.json()
    assert body["any_stale"] is True
    for key in ("disk_check", "growth_snapshot"):
        assert body[key]["stale"] and body[key]["stale_reason"] == "health_unreadable"
        assert body[key]["windows"]["status"] == "unknown"
        assert "could not be read" in body[key]["warning"]


# --- 4 / 12: at most one in-flight query per task, nothing left running -------------------------


def test_a_hung_query_is_time_boxed_and_never_queued_again(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    calls: list[str] = []

    def hang(script: str, name: str) -> SchtasksOutcome:
        calls.append(name)
        release.wait(timeout=10)
        return SchtasksOutcome(0, _query_json())

    monkeypatch.setattr(task_health_api, "QUERY_TIMEOUT_S", 0.05)
    monkeypatch.setattr(task_health_api, "CACHE_TTL_FAILED_S", 0.0)  # every request is a miss
    _use(monkeypatch, hang)
    client = _client(tmp_path)
    try:
        started = time.monotonic()
        for _ in range(10):
            body = client.get("/api/health/scheduled-tasks").json()
            assert body["disk_check"]["windows"]["status"] == "unknown"
        assert time.monotonic() - started < 3.0
        assert sorted(calls) == ["Disk (t)", "Growth (t)"]  # one per task, not 10 x 2
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while task_health_api._inflight and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not task_health_api._inflight

    # Finished: the next miss queries again.
    task_health_api.reset_cache()
    client.get("/api/health/scheduled-tasks")
    assert len(calls) == 4


def test_a_late_result_refreshes_the_cache(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    calls: list[str] = []

    def slow(script: str, name: str) -> SchtasksOutcome:
        calls.append(name)
        release.wait(timeout=10)
        return SchtasksOutcome(0, _query_json())

    monkeypatch.setattr(task_health_api, "QUERY_TIMEOUT_S", 0.05)
    _use(monkeypatch, slow)
    client = _client(tmp_path)
    try:
        assert (
            client.get("/api/health/scheduled-tasks").json()["disk_check"]["windows"]["status"]
            == "unknown"
        )
    finally:
        release.set()
    deadline = time.monotonic() + 5
    while task_health_api._inflight and time.monotonic() < deadline:
        time.sleep(0.01)
    # The late success replaced the failure entry in the cache itself: the next request makes NO
    # new runner call (TTL untouched) and already sees real Windows data.
    calls_before = len(calls)
    body = client.get("/api/health/scheduled-tasks").json()
    assert len(calls) == calls_before
    assert body["disk_check"]["windows"]["status"] == "ok"


def test_a_second_request_during_a_hung_query_answers_unknown_without_waiting(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def hang(script: str, name: str) -> SchtasksOutcome:
        release.wait(timeout=10)
        return SchtasksOutcome(0, _query_json())

    monkeypatch.setattr(task_health_api, "QUERY_TIMEOUT_S", 1.0)
    _use(monkeypatch, hang)
    client = _client(tmp_path)
    try:
        client.get("/api/health/scheduled-tasks")  # waits out the whole time-box
        started = time.monotonic()
        body = client.get("/api/health/scheduled-tasks").json()
        assert time.monotonic() - started < 0.5, "must not wait the time-box again"
        assert body["disk_check"]["windows"]["status"] == "unknown"
    finally:
        release.set()


# --- 5 ------------------------------------------------------------------------------------------


def test_a_running_task_is_not_stale_and_says_so(
    tmp_path: Path, health_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = datetime.now(UTC) - timedelta(days=3)
    task_health.record_run("disk_check", "ok", ok=True, directory=health_dir, now=old)
    task_health.record_run("growth_snapshot", "taken", ok=True, directory=health_dir)
    _use(monkeypatch, _runner(_query_json(last_result=0x41301, state="Running")))

    body = _client(tmp_path).get("/api/health/scheduled-tasks").json()

    disk = body["disk_check"]
    assert disk["stale"] is False and disk["warning"] is None
    assert disk["note"] == "Running now: it is catching up."
    assert body["any_stale"] is False
