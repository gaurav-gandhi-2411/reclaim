from __future__ import annotations

# A new install finds the settings an uninstall kept: they hold the folders the user protected.
# Inno Setup's Pascal cannot run in CI, and a check for a phrase here and there missed most planted
# faults. So each part proved with real installs is pinned as a whole: a change to one fails
# here until the installs were repeated and the new value was put in.
import hashlib
import re

import pytest
from installer_script import installer_script

_PROVED = {
    "HoldsSettings": "65d11f539fdae185",
    "TakeLaterTime": "02f41e98c4337834",
    "Consider": "92f45d4588fdc43c",
    "KeptFolder": "695870d6e8bfe5ad",
    "DefaultInstallDir": "bcd903334f3ca982",
    "IsNotedFolder": "c70ec960767c5453",
    "NoteKeptFolder": "198de1af72fd6259",
    "InitializeWizard": "b8d8d576b19bacca",
    "CurUninstallStepChanged": "74892278037cf41a",
}


def _part(name: str) -> str:
    found = re.search(
        rf"^(?:procedure|function) {name}\b.*?^end;",
        installer_script(),
        re.DOTALL | re.MULTILINE,
    )
    assert found is not None, name
    return found.group(0)


@pytest.mark.parametrize("name", list(_PROVED))
def test_this_part_is_the_one_that_was_proved_with_real_installs(name: str) -> None:
    now = hashlib.sha256(_part(name).encode("utf-8")).hexdigest()[:16]
    assert now == _PROVED[name], (
        f"{name} in packaging/reclaim.iss changed. Repeat "
        "the install, uninstall and reinstall cases "
        f"with a test installer (own AppId, made-up name), then set this value to {now!r}."
    )


def test_the_folder_and_the_note_are_wired_in() -> None:
    script = installer_script()
    assert "\nDefaultDirName={code:DefaultInstallDir}\n" in script
    entries = [ln for ln in script.splitlines() if ln.startswith("Root:") and '"KeptFolder"' in ln]
    assert entries
    # Only the note about the folder that is installed into goes; another drive may be back later.
    assert all("deletevalue" in ln and "Check: IsNotedFolder(" in ln for ln in entries)


def test_somebody_elses_folder_is_not_taken_for_ours() -> None:
    """A bare `data` folder or any config.toml is not proof: "also delete the data" after an install
    there would erase another program's files (found by a review, 30 Dec 2026)."""
    holds = _part("HoldsSettings")
    assert "DirExists" not in holds
    assert "'\\data\\logs\\reclaim.log'" in holds and "[exclusions]" in holds
