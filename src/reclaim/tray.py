from __future__ import annotations

# ADR-0052: the tray app's controller and entry point. Thin on purpose:
#   - the decisions (icon state, tooltip, menu) are `reclaim.tray_state` (pure);
#   - the state files are read by `reclaim.tray_sources` (read-only);
#   - drawing is `reclaim.tray_win32` (ctypes, imported lazily so tests never create an icon).
# The tray never scans and never deletes. Its menu only (a) opens the dashboard, where the
# existing one-click clean shows its preview and asks for confirmation, and (b) switches the
# existing `[autoclean] enabled` flag off. Import-time rule, pinned by a test: this module and
# its imports never load the scanner, the executor, the purge/regenerable code or the app's
# pydantic Config.
import logging
import socket
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from reclaim import tray_sources
from reclaim.app_paths import compiled_exe_dir, data_root
from reclaim.branding import PRODUCT_NAME
from reclaim.exclusion_guard import (
    ExclusionsNotLoadedError,
    names_in_config,
    refusal_text,
    require_exclusions,
)
from reclaim.identity import CURRENT
from reclaim.safety_env import refuse_real_side_effect_under_pytest
from reclaim.tray_state import (
    ITEM_CLEAN,
    ITEM_DASHBOARD,
    ITEM_PAUSE,
    ITEM_QUIT,
    MenuItem,
    TrayInputs,
    TrayView,
    build_view,
)

# `reclaim serve/dashboard` default (cli._DEFAULT_HOST / _DEFAULT_PORT). The tray does not parse
# a custom --port: a dashboard started on another port is not found and a second one is started.
DASHBOARD_HOST = "127.0.0.1"
DASHBOARD_PORT = CURRENT.dashboard_port

# Refresh cadence: one timer tick every 5 minutes, plus a refresh each time the menu opens.
# The snapshot and weekly tasks write every few hours or days, so nothing finer is useful. There
# is no polling loop and no file watcher: between ticks the process sleeps in GetMessage.
REFRESH_INTERVAL_MS = 5 * 60 * 1000

# A dashboard this tray started needs a moment to answer; a second click in that time must not
# start another one.
DASHBOARD_START_S = 60.0

logger = logging.getLogger(__name__)


class TrayUi(Protocol):
    """The thin UI layer. Tests inject a fake; the real one is `tray_win32.Win32TrayUi`."""

    def show(self, view: TrayView) -> None: ...

    def message(self, title: str, text: str) -> None: ...

    def run(self, controller: TrayController) -> None: ...

    def quit(self) -> None: ...


class TrayActions(Protocol):
    def open_dashboard(self) -> None: ...

    def pause_auto_clean(self) -> None: ...


def _unknown_inputs() -> TrayInputs:
    return TrayInputs(
        disk=None, growth=None, last_clean=None, auto_clean_enabled=None, now=datetime.now(UTC)
    )


class TrayController:
    def __init__(
        self,
        ui: TrayUi,
        actions: TrayActions,
        gather: Callable[[], TrayInputs] = tray_sources.gather_inputs,
        product_name: str = PRODUCT_NAME,
    ) -> None:
        self._ui = ui
        self._actions = actions
        self._gather = gather
        self._product_name = product_name
        self.view: TrayView | None = None

    def refresh(self) -> TrayView:
        """Re-read the state files and push the result to the UI. Never raises: a failing
        gather shows "unknown" and the tray lives on."""
        try:
            inputs = self._gather()
        except Exception:  # deliberately broad: the tray must not die on a bad state file
            logger.warning("tray.gather_failed", exc_info=True)
            inputs = _unknown_inputs()
        view = build_view(inputs, self._product_name)
        if view != self.view:
            self.view = view
            self._ui.show(view)
        return view

    def menu_for_popup(self) -> tuple[MenuItem, ...]:
        """Refreshed just before the menu opens, so it never shows a stale pause state."""
        return self.refresh().menu

    def on_command(self, item_id: str) -> None:
        try:
            if item_id in (ITEM_CLEAN, ITEM_DASHBOARD):
                # One-click clean has no safe non-UI entry point: the dashboard's one-click page
                # is where the preview and the confirmation live. The tray opens the dashboard.
                self._actions.open_dashboard()
            elif item_id == ITEM_PAUSE:
                self._actions.pause_auto_clean()
                self.refresh()
            elif item_id == ITEM_QUIT:
                self._ui.quit()
        except Exception:  # deliberately broad: an action failure must not kill the tray
            logger.warning("tray.action_failed", extra={"item": item_id}, exc_info=True)
            self._say_it_failed(item_id)

    def _say_it_failed(self, item_id: str) -> None:
        """A click that did nothing must say so: "Pause auto-clean" that silently failed would
        leave the user believing the weekly clean is off."""
        text = (
            "Auto-clean could not be paused and is still on. Turn it off in Settings."
            if item_id == ITEM_PAUSE
            else "The dashboard could not be opened. Try the Start Menu shortcut."
        )
        try:
            self._ui.message(self._product_name, text)
        except Exception:
            logger.warning("tray.message_failed", exc_info=True)


def _open_browser(url: str) -> None:
    refuse_real_side_effect_under_pytest("open a real browser")
    if not webbrowser.open(url):
        raise OSError("no browser could be started")


def _start_dashboard(argv: list[str], cwd: str | None) -> subprocess.Popen[bytes]:
    """`dashboard` opens the browser itself once the server is up. New console, like the Start
    Menu shortcut, so the server can be closed the usual way."""
    refuse_real_side_effect_under_pytest("start a real dashboard process")
    return subprocess.Popen(  # noqa: S603 -- fixed argv, shell=False
        argv, cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE
    )


class DefaultActions:
    def __init__(self, root: Path | None = None) -> None:
        self._root = root if root is not None else data_root()
        self._starting: tuple[subprocess.Popen[bytes], float] | None = None

    @staticmethod
    def dashboard_is_up(host: str = DASHBOARD_HOST, port: int = DASHBOARD_PORT) -> bool:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            return False

    @staticmethod
    def launcher_argv() -> tuple[list[str], str | None]:
        """The same command the Start Menu shortcut runs (`reclaim.exe dashboard`, working
        directory = the install folder); from source, `python -m reclaim.cli dashboard`."""
        exe_dir = compiled_exe_dir()
        if exe_dir is not None:
            return [str(exe_dir / CURRENT.exe_name), "dashboard"], str(exe_dir)
        return [sys.executable, "-m", "reclaim.cli", "dashboard"], None

    def open_dashboard(self) -> None:
        url = f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}"
        if self.dashboard_is_up():
            _open_browser(url)
            return
        if self._starting is not None:
            process, since = self._starting
            if process.poll() is None and time.monotonic() - since < DASHBOARD_START_S:
                return  # it opens the browser itself as soon as it is up
        argv, cwd = self.launcher_argv()
        self._starting = (_start_dashboard(argv, cwd), time.monotonic())

    def pause_auto_clean(self) -> None:
        """Switch `[autoclean] enabled` off through the existing config writer. The weekly task
        re-reads that flag on every run (`--scheduled`), so it does nothing until the user turns
        it back on in the dashboard's Settings. Imported here, not at module level, so the
        resident tray never loads the pydantic Config unless the user clicks this."""
        from reclaim.config import set_autoclean_enabled

        set_autoclean_enabled(self._root / tray_sources.CONFIG_NAME, enabled=False)


def main(argv: list[str] | None = None) -> int:
    """`python -m reclaim.tray` (and the packaged entry point's `tray` argument)."""
    del argv
    if sys.platform != "win32":
        print("tray: Windows only", file=sys.stderr)  # noqa: T201
        return 1
    # ADR-0054: same rule as every command. Stdlib-only read: no config models in this process.
    config_path = data_root() / tray_sources.CONFIG_NAME
    try:
        require_exclusions(names_in_config(config_path), "start the tray")
    except ExclusionsNotLoadedError:
        print(f"tray: {refusal_text(config_path)}", file=sys.stderr)  # noqa: T201
        return 1
    from reclaim.tray_win32 import Win32TrayUi

    ui = Win32TrayUi(refresh_interval_ms=REFRESH_INTERVAL_MS)
    if not ui.acquire_single_instance():
        return 0
    controller = TrayController(ui, DefaultActions())
    ui.run(controller)
    return 0


if __name__ == "__main__":
    sys.exit(main())
