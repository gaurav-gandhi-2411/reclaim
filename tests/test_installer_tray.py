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


def test_setup_stops_for_an_assistant_and_never_ends_its_helper() -> None:
    """`mcp-serve` runs approved deletes and moves itself: ended halfway, a moved folder is missing
    from its place until somebody runs the recovery."""
    body = _procedure("StopForAssistant")
    assert "SELECT * FROM Win32_Process WHERE CommandLine LIKE ''% mcp-serve%''" in body
    same_copy = "if CompareText(ExtractFileDir(Process.ExecutablePath), Here) = 0 then"
    assert f"{same_copy}\n        Result := 'An AI assistant is using" in body
    assert "if VarIsNull(Process.ExecutablePath) then\n        continue;" in body
    setup = _ISS.split("function InitializeUninstall")[0]  # the uninstaller does end the app
    code = "\n".join(ln.split("//")[0] for ln in setup.splitlines()).lower()
    assert not re.search(r"\.terminate|taskkill|terminateprocess", code)


def test_setup_looks_for_an_assistant_before_it_closes_the_tray() -> None:
    body = _procedure("PrepareToInstall")
    look = body.index("  if Result = '' then\n    Result := StopForAssistant(Here);")
    assert look < body.index("  if Result <> '' then") < body.index("PostMessage(")


def test_a_setup_that_gives_up_starts_the_tray_it_closed() -> None:
    body = _procedure("DeinitializeSetup")
    assert "if TrayStopped and not FilesInstalled then" in body and "'tray'" in body
    assert "ExecAsOriginalUser(" in body
    done = "if CurStep = ssPostInstall then\n    FilesInstalled := True;"
    assert done in _procedure("CurStepChanged") and _ISS.count("FilesInstalled := ") == 1


def _procedure(name: str) -> str:
    found = re.search(rf"^(?:procedure|function) {name}\(.*?^end;$", _ISS, re.MULTILINE | re.DOTALL)
    assert found, name
    return found.group(0)
