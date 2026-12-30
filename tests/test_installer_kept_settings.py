from __future__ import annotations

# A new install finds the settings an uninstall kept: they hold the folders the user protected.
# Inno Setup's Pascal cannot run in CI, and a check for a phrase here and there missed most planted
# faults. So each part proved with real installs is pinned as a whole: a change to one fails
# here until the installs were repeated and the new value was put in.
import hashlib
import re
from pathlib import Path

import pytest
from installer_script import installer_script

_PROVED = {
    "HoldsSettings": "89e16fdd91849e06",
    "TakeLaterTime": "02f41e98c4337834",
    "Consider": "92f45d4588fdc43c",
    "KeptFolder": "695870d6e8bfe5ad",
    "DefaultInstallDir": "bcd903334f3ca982",
    "IsNotedFolder": "c70ec960767c5453",
    "NoteKeptFolder": "198de1af72fd6259",
    "InitializeWizard": "3a9e2d2afaf17302",
    "CurUninstallStepChanged": "6ab95c0dab6994de",
    "HoldsProgram": "2ef7ef885f4b55f1",
    "IsThere": "9cd44b9f2673c6c8",
    "DriveIsThere": "f3935d43e5b5009f",
    "InstalledFolder": "e359e65016126752",
    "SameFolder": "991ce08c883b6248",
    "StopForOtherCopy": "35dbd2f3c540769b",
    "StopForOtherProgram": "82ca13b362f8bf27",
    "GoOnWithout": "9ad64d54c6fc129a",
    "EarlierSettingsAreSettled": "e7129481722a868f",
    "ForgetMissingFolder": "7644e438846d7ee5",
    "InitializeSetup": "381d9f50dbab0d37",
    "PrepareToInstall": "1306b4170bfe4662",
    "CurStepChanged": "bcb0d91751cf9923",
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
    assert all("uninsdeletekeyifempty" in ln for ln in entries)


def test_somebody_elses_folder_is_not_taken_for_ours() -> None:
    """A bare `data` folder or a config.toml with a section of the same name is not proof: "also
    delete the data" would then erase another program's files (reviews of 30 Dec 2026)."""
    holds = _part("HoldsSettings")
    assert "DirExists" not in holds and "[" not in holds
    # What it looks for in config.toml has to be in the first line of the file Setup installs.
    looked_for = re.search(r"Pos\('([^']+)', Text\)", holds)
    assert looked_for is not None
    default = Path(__file__).resolve().parents[1] / "packaging" / "config.default.toml"
    assert looked_for[1] in default.read_text("utf-8").splitlines()[0]


def test_an_upgrade_finds_its_folder_and_leaves_the_settings() -> None:
    script = installer_script()
    assert "\nAppId={{B6C1B6C7-6B6A-4E3B-9B7B-2B7E1E7C6A21}\n" in script
    assert "UsePreviousAppDir" not in script  # the default, yes, reads the folder from the AppId
    lines = [ln.strip() for ln in script.splitlines() if not ln.lstrip().startswith((";", "//"))]
    removed = [ln for ln in lines if ln.startswith("Type: ")]
    # A file by its full name or an empty folder; never a pattern, a whole folder or the settings.
    assert not [ln for ln in removed if re.search(r"filesandordirs|\*|config|data", ln)]
    (settings,) = [ln for ln in lines if ln.startswith('Source: "config.default.toml"')]
    assert "onlyifdoesntexist" in settings and "uninsneveruninstall" in settings
