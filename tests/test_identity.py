from __future__ import annotations

import re
import runpy
import sys
from pathlib import Path

import pytest
from installer_script import installer_script

from reclaim import (
    autoclean_schedule,
    growth_schedule,
    identity,
    notifications,
    task_health,
    tray,
)
from reclaim.identity import CURRENT, Identity

_ROOT = Path(__file__).parent.parent


def test_the_installer_names_are_the_apps_names() -> None:
    committed = (_ROOT / "packaging" / "identity.iss").read_text(encoding="utf-8")
    assert committed == identity.installer_defines(), (
        "run: python -m reclaim.identity packaging/identity.iss"
    )
    text = installer_script()
    for task in (CURRENT.weekly_clean_task, CURRENT.growth_task, CURRENT.disk_check_task):
        assert f"'{task} ('" in text
    for key in (
        rf"Classes\{CURRENT.notify_scheme}\shell\open\command",
        rf"Classes\{CURRENT.digest_scheme}\shell\open\command",
        rf"Classes\AppUserModelId\{CURRENT.toast_sender}",
    ):
        assert f'"Software\\{key}"' in text
    lines = text.splitlines()
    sender = next(ln for ln in lines if ln.startswith("Root:") and CURRENT.toast_sender in ln)
    assert f'ValueName: "DisplayName"; ValueData: "{CURRENT.name}"' in sender
    sign_in = next(ln for ln in lines if ln.startswith("Root:") and r"CurrentVersion\Run" in ln)
    assert f'ValueName: "{CURRENT.name}"' in sign_in


def test_the_installer_takes_its_names_only_from_the_generated_file() -> None:
    script = (_ROOT / "packaging" / "reclaim.iss").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in script.splitlines()]
    code = [ln for ln in lines if not ln.startswith((";", "//"))]
    assert code.count('#include "identity.iss"') == 1
    redefined = re.compile(
        r"#\s*(?:define|undef)\b.*\b"
        r"(?:My(?:App(?:Name|Slug|Exe|Id)|Tray)|AsksFor|TheInstalled)"
    )
    assert [ln for ln in code if redefined.match(ln)] == []
    assert [ln for ln in code if CURRENT.exe_name in ln] == []
    build = (_ROOT / "packaging" / "build_installer.ps1").read_text(encoding="utf-8")
    assert '"--output-filename=$exeName"' in build


def test_the_app_uses_these_names(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert CURRENT.toast_sender == notifications.TOAST_AUMID
    assert CURRENT.digest_scheme == notifications.DIGEST_SCHEME
    assert notifications.SNOOZE_LAUNCH_URI.split(":")[0] == CURRENT.notify_scheme
    assert CURRENT.weekly_clean_task == autoclean_schedule.TASK_NAME_PREFIX
    assert CURRENT.growth_task == growth_schedule.TASK_NAME_PREFIX
    assert CURRENT.disk_check_task == task_health.DISK_CHECK_TASK_PREFIX
    assert autoclean_schedule.EXE_NAME == growth_schedule.EXE_NAME == CURRENT.exe_name
    monkeypatch.setattr(tray, "compiled_exe_dir", lambda: tmp_path)
    argv, _ = tray.DefaultActions.launcher_argv()
    assert argv[0] == str(tmp_path / CURRENT.exe_name)


def test_the_command_in_the_messages_writes_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "identity.iss"
    monkeypatch.setattr(sys, "argv", ["identity", str(target)])
    runpy.run_path(identity.__file__, run_name="__main__")
    assert target.read_bytes().decode("utf-8") == identity.installer_defines()


def test_what_installed_copies_already_use_has_not_changed() -> None:
    """Changing one of these strands a task, a link or a setting of every existing install."""
    today = Identity("Reclaim")
    assert (today.exe_name, today.toast_sender) == ("reclaim.exe", "Reclaim.DiskCleanup")
    assert (today.notify_scheme, today.digest_scheme) == ("reclaim-notify", "reclaim-digest")
    assert today.weekly_clean_task == "Reclaim Weekly Auto-Clean"
    assert today.growth_task == "Reclaim Growth Snapshot"
    assert today.disk_check_task == "Reclaim Disk Space Check"


def test_no_other_module_spells_an_identifier_out() -> None:
    spelled = re.compile(
        r"""(?<![\w`])["'](?:Reclaim (?:Weekly Auto-Clean|Growth Snapshot|Disk Space Check)|"""
        r"""Reclaim\.DiskCleanup|reclaim-(?:notify|digest)[:"']|reclaim\.exe["'])"""
    )
    found = [
        f"{path.name}:{number}"
        for path in sorted((_ROOT / "src" / "reclaim").rglob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if spelled.search(line) and not line.lstrip().startswith("#")
    ]
    assert found == []
