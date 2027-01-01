from __future__ import annotations

# The low-disk check's Windows task: registered by the app, following `[notifications] enabled`, and
# left disabled when the user disabled it in Task Scheduler. All runners are injected fakes.
import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from reclaim import cli, disk_schedule, growth_schedule
from reclaim.api import security, service
from reclaim.api.app import create_app
from reclaim.autoclean_schedule import SchtasksOutcome, TaskRegistrationError
from reclaim.branding import PRODUCT_NAME
from reclaim.config import Config, NotificationsConfig, load_config

_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
_EXE = Path(r"C:\Users\A & B\AppData\Local\Programs\Reclaim\reclaim.exe")
_NAME = f"{PRODUCT_NAME} Disk Space Check (alice)"


class Windows:
    """One Task Scheduler entry: schtasks writes it, the owner query reads it."""

    def __init__(self, create_rc: int = 0) -> None:
        self.xml: ET.Element | None = None
        self.calls: list[str] = []
        self.create_rc = create_rc

    def schtasks(self, argv: Sequence[str]) -> SchtasksOutcome:
        self.calls.append(argv[0])
        if argv[0] == "/create" and self.create_rc == 0:
            raw = Path(argv[argv.index("/xml") + 1]).read_bytes()
            self.xml = ET.fromstring(raw.decode("utf-16"))  # noqa: S314 -- our own generated XML
        if argv[0] == "/delete":
            self.xml = None
        return SchtasksOutcome(self.create_rc if argv[0] == "/create" else 0, "output")

    def query(self, _script: str, _name: str) -> SchtasksOutcome:
        if self.xml is None:
            return SchtasksOutcome(0, '{"registered":false}')
        body = {
            "registered": True,
            "actions": 1,
            "command": self.xml.findtext("t:Actions/t:Exec/t:Command", None, _NS),
            "enabled": self.enabled,
        }
        return SchtasksOutcome(0, json.dumps(body))

    @property
    def enabled(self) -> bool:
        assert self.xml is not None
        return self.xml.findtext("t:Settings/t:Enabled", None, _NS) == "true"

    def disable(self) -> None:
        assert self.xml is not None
        node = self.xml.find("t:Settings/t:Enabled", _NS)
        assert node is not None
        node.text = "false"


def _upgrade(windows: Windows, tmp_path: Path, *, alerts: bool) -> str:
    return disk_schedule.reconcile_task(
        Config(notifications=NotificationsConfig(enabled=alerts)),
        exe_path=_EXE,
        username="alice",
        runner=windows.schtasks,
        query_runner=windows.query,
        diag_log_path=tmp_path / "diag.log",
    )


def _switch(windows: Windows, tmp_path: Path, *, on: bool) -> str:
    return disk_schedule.switch(
        on=on,
        exe_path=_EXE,
        username="alice",
        runner=windows.schtasks,
        query_runner=windows.query,
        diag_log_path=tmp_path / "diag.log",
    )


def test_alerts_on_registers_the_task_with_its_trigger(tmp_path: Path) -> None:
    windows = Windows()

    assert "up to date" in _upgrade(windows, tmp_path, alerts=True)

    assert windows.enabled and windows.xml is not None
    assert [t.tag.split("}")[1] for t in windows.xml.findall("t:Triggers/*", _NS)] == [
        "TimeTrigger"
    ]
    assert windows.xml.findtext("t:Actions/t:Exec/t:Command", None, _NS) == str(_EXE)
    assert windows.xml.findtext("t:Actions/t:Exec/t:WorkingDirectory", None, _NS) == str(
        _EXE.parent
    )
    log = (tmp_path / "diag.log").read_text(encoding="utf-8")
    assert f"{PRODUCT_NAME} disk-space check task" in log and _NAME in log


def test_disabled_in_windows_stays_disabled_after_an_upgrade(tmp_path: Path) -> None:
    windows = Windows()
    _upgrade(windows, tmp_path, alerts=True)
    windows.disable()

    for _ in range(2):
        assert "stays disabled" in _upgrade(windows, tmp_path, alerts=True)
        assert windows.enabled is False


def test_alerts_off_means_no_task(tmp_path: Path) -> None:
    windows = Windows()
    assert "not registered" in _upgrade(windows, tmp_path, alerts=False)
    assert windows.calls == []

    _upgrade(windows, tmp_path, alerts=True)
    assert "not registered" in _upgrade(windows, tmp_path, alerts=False)
    assert windows.xml is None


def test_the_settings_switch_adds_enables_and_removes_the_task(tmp_path: Path) -> None:
    windows = Windows()
    _switch(windows, tmp_path, on=True)
    windows.disable()
    _switch(windows, tmp_path, on=True)  # an explicit choice in the app
    assert windows.enabled is True
    _switch(windows, tmp_path, on=False)
    assert windows.xml is None


def test_the_switch_never_touches_another_installs_task(tmp_path: Path) -> None:
    other = tmp_path / "Other" / "reclaim.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    windows = Windows()
    windows.xml = ET.fromstring(  # noqa: S314 -- our own generated XML
        disk_schedule.build_task_xml(str(other), str(other.parent)).decode("utf-16")
    )

    with pytest.raises(TaskRegistrationError, match="another install"):
        _switch(windows, tmp_path, on=True)
    told = _switch(windows, tmp_path, on=False)

    assert windows.calls == []
    assert "off in this app" in told and str(other) in told


def test_cli_reconcile_registers_and_never_runs_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    windows = Windows()
    monkeypatch.setattr(disk_schedule, "run_schtasks", windows.schtasks)
    monkeypatch.setattr(disk_schedule, "run_powershell", windows.query)
    monkeypatch.setattr(growth_schedule, "compiled_exe_dir", lambda: _EXE.parent)
    monkeypatch.setattr(
        growth_schedule, "default_diagnostic_log_path", lambda: tmp_path / "diag.log"
    )
    config = tmp_path / "config.toml"
    config.write_text("[notifications]\nenabled = true\n", encoding="utf-8")
    state = tmp_path / "state" / "s.json"

    argv = ["check-disk-space", "--config", str(config), "--state", str(state), "--reconcile-task"]
    assert cli.main(argv) == 0

    assert windows.calls == ["/create"]
    assert "disk-space check task" in capsys.readouterr().out
    assert not state.parent.exists()  # the check itself records its run there


@pytest.mark.parametrize("create_rc", [0, 1])
def test_the_api_setting_and_the_task_go_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, create_rc: int
) -> None:
    windows = Windows(create_rc)
    monkeypatch.setattr(service, "autoclean_exe_path", lambda: _EXE)
    monkeypatch.setattr(service, "autoclean_schtasks_runner", lambda: windows.schtasks)
    monkeypatch.setattr(service, "autoclean_query_runner", lambda: windows.query)
    monkeypatch.setattr(disk_schedule, "default_diagnostic_log_path", lambda: tmp_path / "d.log")
    config_path = tmp_path / "config.toml"
    config_path.write_text("[notifications]\nenabled = false\n", encoding="utf-8")
    app = create_app(config=Config(), db_path=tmp_path / "i.db", config_path=config_path)
    state = app.state.reclaim

    if create_rc:
        client = TestClient(
            app,
            base_url="http://127.0.0.1:8420",
            headers={security.CSRF_HEADER_NAME: state.csrf_token},
        )
        response = client.post("/api/settings/notifications", json={"enabled": True})
        assert response.status_code == 409 and "Could not register" in response.text
        assert load_config(config_path).notifications.enabled is False
        assert service.notifications_settings(state).enabled is False
        return
    assert service.update_notifications_setting(state, enabled=True).enabled is True
    assert windows.enabled is True
    off = service.update_notifications_setting(state, enabled=False)
    assert (off.enabled, off.task_problem) == (False, None)
    assert windows.xml is None

    # A task that cannot be removed is harmless (the check does nothing): off stays off, and the
    # user is told which task is still there.
    service.update_notifications_setting(state, enabled=True)
    monkeypatch.setattr(windows, "schtasks", lambda _argv: SchtasksOutcome(1, "denied"))
    kept = service.update_notifications_setting(state, enabled=False)
    assert kept.enabled is False
    assert disk_schedule.task_name() in str(kept.task_problem)
    assert "Task Scheduler" in str(kept.task_problem)
    assert load_config(config_path).notifications.enabled is False
    assert service.notifications_settings(state).enabled is False


def test_a_definition_that_cannot_be_written_is_a_registration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(**_k: object) -> tuple[int, str]:
        raise OSError(28, "No space left on device")

    windows = Windows()
    monkeypatch.setattr(growth_schedule.tempfile, "mkstemp", full)
    with pytest.raises(TaskRegistrationError, match="No space left"):
        _switch(windows, tmp_path, on=True)
    assert windows.xml is None
