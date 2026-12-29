from __future__ import annotations

import re
from pathlib import Path

from installer_script import installer_script

from reclaim import identity
from reclaim.identity import CURRENT, Identity

_ROOT = Path(__file__).parent.parent


def test_the_installer_names_are_the_apps_names() -> None:
    committed = (_ROOT / "packaging" / "identity.iss").read_text(encoding="utf-8")
    assert committed == identity.installer_defines(), "run: python -m reclaim.identity"
    text = installer_script()
    for task in (CURRENT.weekly_clean_task, CURRENT.growth_task, CURRENT.disk_check_task):
        assert f"'{task} ('" in text
    for key in (
        rf"Classes\{CURRENT.notify_scheme}\shell\open\command",
        rf"Classes\{CURRENT.digest_scheme}\shell\open\command",
        rf"Classes\AppUserModelId\{CURRENT.toast_sender}",
    ):
        assert f'"Software\\{key}"' in text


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
