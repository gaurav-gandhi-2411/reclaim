from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reclaim import autoclean_schedule, disk_schedule
from reclaim.api import security, service
from reclaim.api.app import create_app
from reclaim.autoclean_schedule import SchtasksOutcome
from reclaim.branding import PRODUCT_NAME
from reclaim.config import Config, load_config

_HOST = "127.0.0.1"
_PORT = 8765

_NEXT = "2026-10-04T10:00:00.0000000+05:30"
_QUERY_JSON = json.dumps(
    {
        "registered": True,
        "state": "Ready",
        "last_run_time": "2026-09-27T10:00:01.0000000+05:30",
        "next_run_time": _NEXT,
        "last_result": 0,
    }
)
_EXE = r"C:\Apps\reclaim.exe"


class FakeSchtasks:
    """A tiny in-memory Task Scheduler: create registers, delete removes, query reports."""

    def __init__(self, *, fail_create: bool = False) -> None:
        self.registered = False
        self.owner = _EXE
        self.refuse_delete = False
        self.status_rc = 0
        self.fail_create = fail_create
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> SchtasksOutcome:
        self.calls.append(list(argv))
        verb = argv[0]
        if verb == "/create":
            if self.fail_create:
                return SchtasksOutcome(1, "ERROR: Access is denied.")
            self.registered = True
            return SchtasksOutcome(0, "SUCCESS")
        if verb == "/delete" and self.refuse_delete:
            return SchtasksOutcome(1, "ERROR: Access is denied.")
        if verb == "/delete":
            if not self.registered:
                return SchtasksOutcome(1, "ERROR: The system cannot find the file specified.")
            self.registered = False
            return SchtasksOutcome(0, "SUCCESS")
        raise AssertionError(f"unexpected schtasks call {argv}")

    def query(self, script: str, name: str) -> SchtasksOutcome:
        """The PowerShell typed-query runner seam: who owns the task, or how it is doing."""
        if script == autoclean_schedule.QUERY_SCRIPT and self.status_rc:
            return SchtasksOutcome(self.status_rc, "CIM is down")
        if not self.registered:
            return SchtasksOutcome(0, '{"registered":false}')
        if script != autoclean_schedule.QUERY_SCRIPT:
            body = {"registered": True, "actions": 1, "command": self.owner, "enabled": True}
            return SchtasksOutcome(0, json.dumps(body))
        return SchtasksOutcome(0, _QUERY_JSON)


def _client(tmp_path: Path, config_path: Path) -> TestClient:
    app = create_app(
        db_path=tmp_path / "index.sqlite3",
        config=Config(),
        config_path=config_path,
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "manifest.jsonl",
        mode_log_path=tmp_path / "mode_log.jsonl",
        first_run_state_path=tmp_path / "first_run_state.json",
        log_path=tmp_path / "reclaim.log",
        host=_HOST,
        port=_PORT,
    )
    return TestClient(
        app,
        base_url=f"http://{_HOST}:{_PORT}",
        headers={security.CSRF_HEADER_NAME: app.state.reclaim.csrf_token},
    )


@pytest.fixture
def fake_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeSchtasks:
    fake = FakeSchtasks()
    monkeypatch.setattr(service, "autoclean_schtasks_runner", lambda: fake)
    monkeypatch.setattr(service, "autoclean_query_runner", lambda: fake.query)
    monkeypatch.setattr(service, "autoclean_exe_path", lambda: Path(_EXE))
    monkeypatch.setattr(
        autoclean_schedule, "default_diagnostic_log_path", lambda: tmp_path / "diag.log"
    )
    return fake


def test_get_defaults_to_off_with_no_task(tmp_path: Path, fake_tasks: FakeSchtasks) -> None:
    client = _client(tmp_path, tmp_path / "config.toml")

    body = client.get("/api/settings/autoclean").json()

    assert body["enabled"] is False
    assert body["task_registered"] is False
    assert body["task_name"].startswith(f"{PRODUCT_NAME} Weekly Auto-Clean (")
    assert body["task_state"] is None and body["next_run_time"] is None


def test_enabling_persists_registers_and_reports_task_state(
    tmp_path: Path, fake_tasks: FakeSchtasks
) -> None:
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)

    response = client.post("/api/settings/autoclean", json={"enabled": True})

    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is True and body["task_registered"] is True
    assert body["task_state"] == "Ready"
    assert body["last_result"] == 0
    assert body["next_run_time"] == _NEXT
    assert fake_tasks.registered is True
    assert load_config(config_path).autoclean.enabled is True
    assert client.get("/api/settings/autoclean").json()["enabled"] is True


def test_disabling_unregisters_and_persists(tmp_path: Path, fake_tasks: FakeSchtasks) -> None:
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)
    client.post("/api/settings/autoclean", json={"enabled": True})

    body = client.post("/api/settings/autoclean", json={"enabled": False}).json()

    assert body["enabled"] is False and body["task_registered"] is False
    assert fake_tasks.registered is False
    assert load_config(config_path).autoclean.enabled is False


def test_another_installs_task_is_left_alone_by_the_switch(
    tmp_path: Path, fake_tasks: FakeSchtasks
) -> None:
    other = tmp_path / "Other" / "reclaim.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    fake_tasks.registered, fake_tasks.owner = True, str(other)
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)

    on = client.post("/api/settings/autoclean", json={"enabled": True})
    assert on.status_code == 409 and "another install" in on.json()["detail"]
    assert load_config(config_path).autoclean.enabled is False

    off = client.post("/api/settings/autoclean", json={"enabled": False})
    assert off.status_code == 200
    assert str(other) in off.json()["task_problem"]
    assert fake_tasks.calls == [] and fake_tasks.registered is True


def test_a_task_windows_will_not_remove_stays_off_and_the_user_is_told(
    tmp_path: Path, fake_tasks: FakeSchtasks
) -> None:
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)
    assert (
        client.post("/api/settings/autoclean", json={"enabled": True}).json()["task_problem"]
        is None
    )
    fake_tasks.refuse_delete = True

    response = client.post("/api/settings/autoclean", json={"enabled": False})

    assert response.status_code == 200, "off is saved: an error would put the switch back to on"
    body = response.json()
    assert body["enabled"] is False and body["task_registered"] is True
    assert body["task_name"] in body["task_problem"] and "Task Scheduler" in body["task_problem"]
    assert load_config(config_path).autoclean.enabled is False


@pytest.mark.parametrize("raises", [False, True])
def test_a_change_that_worked_is_not_an_error_when_the_status_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_tasks: FakeSchtasks, raises: bool
) -> None:
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)
    fake_tasks.status_rc = 1
    if raises:

        def no_status(_state: object) -> None:
            raise OSError(5, "Access is denied")

        monkeypatch.setattr(service, "autoclean_settings", no_status)

    response = client.post("/api/settings/autoclean", json={"enabled": True})

    assert response.status_code == 200
    # None, not a guess: the page would otherwise state that a task is, or is not, there.
    assert response.json()["enabled"] is True and response.json()["task_registered"] is None
    assert fake_tasks.registered is True
    assert load_config(config_path).autoclean.enabled is True


@pytest.mark.parametrize("name", ["autoclean", "notifications"])
def test_an_owner_on_a_locked_drive_leaves_setting_page_and_task_in_agreement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_tasks: FakeSchtasks, name: str
) -> None:
    """Looking at a locked drive raises OSError. That used to answer 500 after the config was
    written, so the file, the running app and the page disagreed."""
    real = Path.exists

    def exists(path: Path, **kwargs: bool) -> bool:
        if path.drive.upper() == "Q:":
            raise OSError(22, "This drive is locked by BitLocker Drive Encryption", str(path))
        return real(path, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(disk_schedule, "default_diagnostic_log_path", lambda: tmp_path / "d.log")
    fake_tasks.registered, fake_tasks.owner = True, r"Q:\Apps\reclaim.exe"
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)
    url = f"/api/settings/{name}"

    def saved() -> bool:
        return bool(getattr(load_config(config_path), name).enabled)

    before = client.get(url).json()["enabled"]
    on = client.post(url, json={"enabled": True})
    assert on.status_code == 409
    assert saved() is before and client.get(url).json()["enabled"] is before

    off = client.post(url, json={"enabled": False})
    assert off.status_code == 200 and "not available" in off.json()["task_problem"]
    # "may": when Windows does not answer at all, nobody knows whether there is a task.
    assert "may still be in place" in off.json()["task_problem"]
    assert saved() is False and client.get(url).json()["enabled"] is False
    assert fake_tasks.calls == []


def test_a_source_run_can_be_switched_off_and_touches_no_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_tasks: FakeSchtasks
) -> None:
    """It used to delete the installed app's task, which has the same name."""
    monkeypatch.setattr(service, "autoclean_exe_path", lambda: None)
    fake_tasks.registered = True
    client = _client(tmp_path, tmp_path / "config.toml")

    response = client.post("/api/settings/autoclean", json={"enabled": False})

    assert response.status_code == 200 and response.json()["enabled"] is False
    assert fake_tasks.calls == [] and fake_tasks.registered is True


def test_registration_failure_is_409_and_config_is_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_tasks: FakeSchtasks
) -> None:
    fake_tasks.fail_create = True
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)

    response = client.post("/api/settings/autoclean", json={"enabled": True})

    assert response.status_code == 409
    assert "Access is denied" in response.json()["detail"]
    assert load_config(config_path).autoclean.enabled is False, "never 'on' without a task"
    assert client.get("/api/settings/autoclean").json()["enabled"] is False


def test_dev_build_gets_actionable_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_tasks: FakeSchtasks
) -> None:
    # No exe seam: a source run has no reclaim.exe to schedule (compiled_exe_dir() is None).
    monkeypatch.setattr(service, "autoclean_exe_path", lambda: None)
    config_path = tmp_path / "config.toml"
    client = _client(tmp_path, config_path)

    response = client.post("/api/settings/autoclean", json={"enabled": True})

    assert response.status_code == 409
    assert f"installed {PRODUCT_NAME} app" in response.json()["detail"]
    assert fake_tasks.calls == [], "no schtasks call is made for a non-installed build"
    assert not config_path.exists() or load_config(config_path).autoclean.enabled is False


def test_post_requires_csrf_and_rejects_extra_fields(
    tmp_path: Path, fake_tasks: FakeSchtasks
) -> None:
    client = _client(tmp_path, tmp_path / "config.toml")

    assert (
        client.post("/api/settings/autoclean", json={"enabled": True, "exe": "x"}).status_code
        == 422
    )
    client.headers.pop(security.CSRF_HEADER_NAME)
    assert client.post("/api/settings/autoclean", json={"enabled": True}).status_code == 403
    assert fake_tasks.registered is False
