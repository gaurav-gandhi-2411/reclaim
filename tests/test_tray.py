from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from reclaim import tray, tray_sources
from reclaim.safety_env import RealProfileAccessError
from reclaim.tray import DefaultActions, TrayController
from reclaim.tray_state import DiskUsage, TrayInputs, TrayView

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


class FakeUi:
    """Stands in for the Win32 layer: no window, no icon, ever."""

    def __init__(self) -> None:
        self.shown: list[TrayView] = []
        self.quit_called = False
        self.messages: list[str] = []

    def show(self, view: TrayView) -> None:
        self.shown.append(view)

    def run(self, controller: TrayController) -> None:  # pragma: no cover - never used
        raise AssertionError("tests must not run a message loop")

    def quit(self) -> None:
        self.quit_called = True

    def message(self, title: str, text: str) -> None:
        self.messages.append(f"{title}: {text}")


class FakeActions:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def open_dashboard(self) -> None:
        self.calls.append("open_dashboard")
        if self.fail:
            raise OSError("cannot start")

    def pause_auto_clean(self) -> None:
        self.calls.append("pause_auto_clean")
        if self.fail:
            raise OSError("read-only config")


def make_inputs(percent: float = 50, enabled: bool | None = True) -> TrayInputs:
    total = 1000
    return TrayInputs(DiskUsage("C:", total, int(total * percent / 100)), None, None, enabled, NOW)


def controller(
    inputs: list[TrayInputs] | None = None, *, fail: bool = False
) -> tuple[TrayController, FakeUi, FakeActions]:
    ui, actions = FakeUi(), FakeActions(fail=fail)
    queue = list(inputs or [make_inputs()])

    def gather() -> TrayInputs:
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return TrayController(ui, actions, gather, product_name="TestProduct"), ui, actions


def test_refresh_pushes_a_view_and_only_when_it_changed() -> None:
    ctl, ui, _ = controller([make_inputs(50), make_inputs(50), make_inputs(95)])
    ctl.refresh()
    ctl.refresh()  # identical state: the icon is not touched again
    assert len(ui.shown) == 1
    ctl.refresh()
    assert [v.icon for v in ui.shown] == ["ok", "critical"]


def test_a_failing_gather_shows_unknown_and_never_raises() -> None:
    ui, actions = FakeUi(), FakeActions()

    def broken() -> TrayInputs:
        raise RuntimeError("state file exploded")

    view = TrayController(ui, actions, broken, product_name="TestProduct").refresh()
    assert view.icon == "unknown"
    assert ui.shown == [view]


def test_menu_for_popup_refreshes_first() -> None:
    ctl, _, _ = controller([make_inputs(enabled=True), make_inputs(enabled=False)])
    assert ctl.menu_for_popup()[3].enabled is True
    assert ctl.menu_for_popup()[3].enabled is False  # a pause done elsewhere is seen at once


def test_clean_and_dashboard_both_open_the_dashboard_and_nothing_else() -> None:
    ctl, ui, actions = controller()
    ctl.on_command("clean")
    ctl.on_command("dashboard")
    assert actions.calls == ["open_dashboard", "open_dashboard"]
    assert not ui.quit_called


def test_pause_calls_the_action_then_refreshes() -> None:
    ctl, ui, actions = controller([make_inputs(enabled=True), make_inputs(enabled=False)])
    ctl.refresh()
    ctl.on_command("pause")
    assert actions.calls == ["pause_auto_clean"]
    assert "Auto-clean is off" in ui.shown[-1].tooltip


def test_quit_and_unknown_commands() -> None:
    ctl, ui, actions = controller()
    ctl.on_command("not-an-item")
    ctl.on_command("last_clean")  # the informational row has no action
    assert actions.calls == []
    ctl.on_command("quit")
    assert ui.quit_called


def test_an_action_failure_is_contained() -> None:
    ctl, ui, actions = controller(fail=True)
    ctl.on_command("dashboard")
    ctl.on_command("pause")
    assert actions.calls == ["open_dashboard", "pause_auto_clean"]  # tried, failed, tray alive
    # and said: a silent failure to pause would leave the weekly clean running unnoticed
    assert len(ui.messages) == 2
    assert ui.messages[1].startswith("TestProduct: Auto-clean could not be paused and is still on")


def test_default_pause_switches_the_autoclean_flag_off_in_the_given_root(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[autoclean]\nenabled = true\n", encoding="utf-8")
    DefaultActions(tmp_path).pause_auto_clean()
    assert tray_sources.read_config_flags(config).auto_clean_enabled is False


def test_open_dashboard_reuses_a_running_server(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(DefaultActions, "dashboard_is_up", staticmethod(lambda *a, **k: True))
    monkeypatch.setattr(tray, "_open_browser", opened.append)
    monkeypatch.setattr(tray, "_start_dashboard", lambda *_a: pytest.fail("spawned"))
    DefaultActions(Path()).open_dashboard()
    assert opened == [f"http://{tray.DASHBOARD_HOST}:{tray.DASHBOARD_PORT}"]


def test_open_dashboard_starts_the_launcher_when_no_server_is_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[list[str]] = []
    monkeypatch.setattr(DefaultActions, "dashboard_is_up", staticmethod(lambda *a, **k: False))
    monkeypatch.setattr(tray, "_open_browser", lambda *_a: pytest.fail("no server to open"))

    class Started:
        code: int | None = None

        def poll(self) -> int | None:
            return self.code

    def start(argv: list[str], _cwd: str | None) -> Started:
        spawned.append(argv)
        return process

    process = Started()
    monkeypatch.setattr(tray, "_start_dashboard", start)
    actions = DefaultActions(Path())
    actions.open_dashboard()
    assert spawned and spawned[0][-1] == "dashboard"
    actions.open_dashboard()  # still starting: the second click must not start another one
    assert len(spawned) == 1
    process.code = 1  # it died: a new click starts it again
    actions.open_dashboard()
    assert len(spawned) == 2
    monkeypatch.setattr(tray, "DASHBOARD_START_S", 0.0)  # hung for too long: also again
    process.code = None
    actions.open_dashboard()
    assert len(spawned) == 3


def test_a_test_can_never_start_a_real_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tray.subprocess, "Popen", lambda *a, **k: pytest.fail("spawned"))
    with pytest.raises(RealProfileAccessError, match="dashboard"):
        tray._start_dashboard(["x"], None)
    monkeypatch.setattr(tray.webbrowser, "open", lambda *_a: pytest.fail("opened"))
    with pytest.raises(RealProfileAccessError, match="browser"):
        tray._open_browser("http://127.0.0.1:1")


def test_the_tray_never_loads_the_scanner_or_any_deletion_module() -> None:
    """A fresh interpreter imports the tray (not its Win32 layer) and lists what got loaded."""
    src = Path(tray.__file__).resolve().parents[1]
    code = (
        f"import sys; sys.path.insert(0, {str(src)!r});"
        "import sys, reclaim.tray, reclaim.tray_state, reclaim.tray_sources, reclaim.tray_icons;"
        "bad = ['reclaim.scanner','reclaim.executor','reclaim.purge','reclaim.regenerable',"
        "'reclaim.growth','reclaim.config','reclaim.detectors','reclaim.dedup','reclaim.index',"
        "'reclaim.cli','reclaim.api','reclaim.tray_win32','pydantic','send2trash'];"
        "print(sorted(m for m in bad if m in sys.modules))"
    )
    out = subprocess.run(  # noqa: S603 -- fixed argv: this interpreter, a literal -c string
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]", out.stdout + out.stderr
