from __future__ import annotations

# ADR-0052: the installer starts the tray at sign-in, ends it for an upgrade, and takes the entry
# away again on uninstall. The behaviour itself is checked on a real install (RELEASE_RUNBOOK).
import re
from pathlib import Path

from installer_script import installer_script

from reclaim import tray_win32

_ISS = installer_script()


def test_the_tray_starts_at_sign_in_for_this_user_and_is_removed_with_the_app() -> None:
    lines = [ln for ln in _ISS.splitlines() if "CurrentVersion\\Run" in ln]
    assert len(lines) == 1
    assert lines[0].startswith("Root: HKCU;")
    assert 'ValueData: """{app}\\{#MyAppExeName}"" tray"' in lines[0]
    assert "uninsdeletevalue" in lines[0]  # the value only: the key belongs to Windows
    assert "uninsdeletekey" not in lines[0]


def test_an_upgrade_closes_the_window_the_tray_really_has() -> None:
    names = re.findall(r"FindWindowByClassName\('([^']+)'\)", _ISS)
    assert set(names) == {tray_win32.WINDOW_CLASS}
    assert f"PostMessage(Wnd, {tray_win32._WM_CLOSE}, 0, 0)" in _ISS


def test_the_tray_is_started_again_only_after_an_upgrade_that_stopped_it() -> None:
    runs = [ln for ln in _ISS.splitlines() if 'Parameters: "tray"' in ln]
    assert len(runs) == 1
    assert "Check: TrayWasStopped" in runs[0] and "nowait" in runs[0]


def test_the_exe_opens_no_console_window() -> None:
    build = Path(__file__).parent.parent / "packaging" / "build_installer.ps1"
    assert '"--windows-console-mode=attach"' in build.read_text(encoding="utf-8")


def test_an_upgrade_ends_only_the_assistants_helper_of_this_copy() -> None:
    """Anything else that runs may be cleaning: Windows asks the user about that."""
    body = _procedure("EndAssistantHelpers")
    assert "CommandLine LIKE ''% mcp-serve%''" in body
    check = "CompareText(ExtractFileDir(Process.ExecutablePath), Here) <> 0"
    assert body.index(check) < body.index("Process.Terminate()")
    assert body.count("Terminate(") == 1 and "taskkill" not in body
    assert "EndAssistantHelpers(Here);" in _procedure("PrepareToInstall")


def test_a_setup_that_gives_up_starts_the_tray_it_closed() -> None:
    body = _procedure("DeinitializeSetup")
    assert "if TrayStopped and not FilesInstalled then" in body and "'tray'" in body
    assert "FilesInstalled := True;" in _procedure("CurStepChanged")


def _procedure(name: str) -> str:
    found = re.search(rf"^(?:procedure|function) {name}\(.*?^end;$", _ISS, re.MULTILINE | re.DOTALL)
    assert found, name
    return found.group(0)
