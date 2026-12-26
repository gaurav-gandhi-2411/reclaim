from __future__ import annotations

import ctypes
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

if os.name != "nt":
    pytest.skip("the Win32 tray layer", allow_module_level=True)

from reclaim import tray, tray_win32
from reclaim.safety_env import RealProfileAccessError
from reclaim.tray_state import MenuItem, TrayView

# The Win32 layer, driven through its window procedure with stand-ins for every call that would
# reach the desktop: no window, no icon, no menu is ever created here.

HWND = 77
ADD, MODIFY, DELETE = 0, 1, 2


class FakeShell:
    """Shell_NotifyIconW as Windows behaves: MODIFY fails for an icon that was never added."""

    def __init__(self) -> None:
        self.taskbar_ready = True
        self.present = False
        self.calls: list[int] = []
        self.infos: list[tuple[str, str]] = []
        self.tips: list[str] = []

    def Shell_NotifyIconW(self, message: int, pointer: object) -> int:
        data = ctypes.cast(pointer, ctypes.POINTER(tray_win32._NotifyIconData)).contents  # type: ignore[arg-type]
        self.calls.append(message)
        self.tips.append(data.szTip)
        if data.uFlags & tray_win32._NIF_INFO:
            self.infos.append((data.szInfoTitle, data.szInfo))
        if message == ADD:
            self.present = self.taskbar_ready
            return int(self.present)
        was = self.present and self.taskbar_ready
        if message == DELETE:
            self.present = False
        return int(was)


class FakeUser32:
    def __init__(self) -> None:
        self.timers: dict[int, int] = {}
        self.menu: list[str] = []
        self.choose = 0
        self.posted: list[int] = []

    def __getattr__(self, name: str) -> object:
        return lambda *a, **k: 1  # GetCursorPos, SetForegroundWindow, DestroyMenu, ...

    def SetTimer(self, _hwnd: int, timer: int, ms: int, _cb: object) -> int:
        self.timers[timer] = ms
        return timer

    def KillTimer(self, _hwnd: int, timer: int) -> int:
        self.timers.pop(timer, None)
        return 1

    def AppendMenuW(self, _m: int, _flags: int, command: int, label: str) -> int:
        self.menu.append(f"{command}={label}")
        return 1

    def TrackPopupMenuEx(self, *_a: object) -> int:
        return self.choose

    def PostMessageW(self, _hwnd: int, message: int, *_a: object) -> int:
        self.posted.append(message)
        return 1


class Controller:
    items = (MenuItem("one", "One"), MenuItem("two", "Two"), MenuItem("three", "Three"))

    def __init__(self, ui: tray_win32.Win32TrayUi) -> None:
        self.ui = ui
        self.refreshed = 0
        self.commands: list[str] = []

    def refresh(self) -> None:
        self.refreshed += 1

    def menu_for_popup(self) -> tuple[MenuItem, ...]:
        return self.items

    def on_command(self, item_id: str) -> None:
        self.commands.append(item_id)


World = SimpleNamespace


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    ui = tray_win32.Win32TrayUi(refresh_interval_ms=300_000)
    shell, user = FakeShell(), FakeUser32()
    monkeypatch.setattr(tray_win32, "_shell32", shell)
    monkeypatch.setattr(tray_win32, "_user32", user)
    monkeypatch.setattr(ui, "_icon_handle", lambda _state: 5)
    controller = Controller(ui)
    ui._controller = controller  # type: ignore[assignment]
    ui._hwnd = HWND
    return World(ui=ui, shell=shell, user=user, controller=controller)


def _send(world: World, message: int, wparam: int = 0, lparam: int = 0) -> int:
    return int(world.ui._window_proc(HWND, message, wparam, lparam))


def test_a_test_can_never_put_a_real_icon_in_the_notification_area() -> None:
    ui = tray_win32.Win32TrayUi(refresh_interval_ms=1)
    with pytest.raises(RealProfileAccessError, match="notification area"):
        ui.run(Controller(ui))  # type: ignore[arg-type]


def test_the_window_is_top_level_so_it_receives_the_taskbar_broadcast(
    monkeypatch: pytest.MonkeyPatch, world: World
) -> None:
    """Explorer's "a new taskbar exists" is a broadcast: a message-only window never gets it, and
    the icon stayed gone after every Explorer restart."""
    monkeypatch.setattr(tray_win32, "refuse_real_side_effect_under_pytest", lambda _what: None)
    created: list[tuple[object, ...]] = []
    user = world.user
    user.CreateWindowExW = lambda *a: created.append(a) or HWND
    user.GetMessageW = lambda *_a: 0  # leave the loop at once
    world.ui.run(world.controller)
    (args,) = created
    assert args[8] is None  # hWndParent: HWND_MESSAGE (-3) would make it message-only
    assert args[0] == tray_win32._WS_EX_TOOLWINDOW and args[3] == 0  # hidden, not in Alt+Tab
    assert user.timers == {tray_win32._TIMER_ID: 300_000}


def test_the_icon_comes_back_after_an_explorer_restart(world: World) -> None:
    world.ui.show(TrayView("ok", "tip", ()))
    assert world.shell.present
    world.shell.present = False  # Explorer died and took the icon with it
    world.shell.calls.clear()
    assert _send(world, world.ui._taskbar_created) == 0
    assert world.shell.present and world.shell.calls == [ADD]


def test_an_icon_refused_at_sign_in_is_tried_again_soon(world: World) -> None:
    world.shell.taskbar_ready = False  # the taskbar does not exist yet
    world.ui.show(TrayView("ok", "tip", ()))
    assert not world.shell.present
    assert world.user.timers == {tray_win32._RETRY_TIMER_ID: tray_win32._ADD_RETRY_MS}
    _send(world, tray_win32._WM_TIMER, tray_win32._RETRY_TIMER_ID)
    assert not world.shell.present and world.user.timers
    world.shell.taskbar_ready = True
    _send(world, tray_win32._WM_TIMER, tray_win32._RETRY_TIMER_ID)
    assert world.shell.present and world.user.timers == {}
    assert world.controller.refreshed == 0  # the retry reads no state file


def test_a_lost_icon_is_put_back_by_the_regular_timer_even_when_nothing_changed(
    world: World,
) -> None:
    world.ui.show(TrayView("ok", "tip", ()))
    world.shell.present = False  # gone without an announcement
    _send(world, tray_win32._WM_TIMER, tray_win32._TIMER_ID)
    assert world.shell.present and world.controller.refreshed == 1


@pytest.mark.parametrize(
    "event", [tray_win32._WM_LBUTTONUP, tray_win32._WM_RBUTTONUP, tray_win32._WM_CONTEXTMENU]
)
def test_the_chosen_menu_row_is_the_one_that_runs(world: World, event: int) -> None:
    world.user.choose = 2
    _send(world, tray_win32._WM_TRAY, 0, event)
    assert world.user.menu == ["1=One", "2=Two", "3=Three"]
    assert world.controller.commands == ["two"]


def test_closing_the_menu_or_double_clicking_runs_nothing(world: World) -> None:
    _send(world, tray_win32._WM_TRAY, 0, tray_win32._WM_LBUTTONUP)  # choose = 0: dismissed
    _send(world, tray_win32._WM_TRAY, 0, 0x0203)  # WM_LBUTTONDBLCLK
    assert world.controller.commands == []


def test_quit_removes_the_icon(world: World) -> None:
    world.ui.show(TrayView("ok", "tip", ()))
    world.ui.quit()
    assert world.user.posted == [tray_win32._WM_CLOSE]
    _send(world, tray_win32._WM_DESTROY)
    assert not world.shell.present and world.shell.calls[-1] == DELETE
    world.ui.show(TrayView("warn", "late", ()))  # a late refresh must not bring it back
    assert world.shell.calls[-1] == DELETE


def test_a_failure_message_is_shown_as_a_notification(world: World) -> None:
    world.ui.show(TrayView("ok", "tip", ()))
    world.ui.message("Product", "It could not be paused.")
    assert world.shell.infos == [("Product", "It could not be paused.")]


@pytest.mark.parametrize(("first", "runs"), [(True, 1), (False, 0)])
def test_only_the_first_tray_of_a_session_shows_an_icon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: bool, runs: int
) -> None:
    ran: list[object] = []

    class Ui:
        def __init__(self, **_kw: object) -> None: ...

        def acquire_single_instance(self) -> bool:
            return first

        def run(self, controller: object) -> None:
            ran.append(controller)

    monkeypatch.setattr(tray_win32, "Win32TrayUi", Ui)
    monkeypatch.setattr(tray, "require_exclusions", lambda *_a: None)
    monkeypatch.setattr(tray, "data_root", lambda: tmp_path)
    assert tray.main() == 0
    assert len(ran) == runs


def test_the_second_instance_is_recognised(monkeypatch: pytest.MonkeyPatch) -> None:
    # a mutex name of this test's own: the real one may belong to the user's running tray
    monkeypatch.setattr(tray_win32, "MUTEX_NAME", f"Local\\TrayTest{os.getpid()}")
    one = tray_win32.Win32TrayUi(refresh_interval_ms=1)
    two = tray_win32.Win32TrayUi(refresh_interval_ms=1)
    assert one.acquire_single_instance() is True
    assert two.acquire_single_instance() is False
