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
    "HoldsSettings": "124a2b4b15cb9f08",
    "TakeLaterTime": "02f41e98c4337834",
    "Consider": "92f45d4588fdc43c",
    "KeptFolder": "695870d6e8bfe5ad",
    "DefaultInstallDir": "bcd903334f3ca982",
    "IsNotedFolder": "c70ec960767c5453",
    "NoteKeptFolder": "198de1af72fd6259",
    "InitializeWizard": "1fbe41e8dfe84b5f",
    "CurUninstallStepChanged": "f8abb4f44dbea0f9",
    "HoldsProgram": "2ef7ef885f4b55f1",
    "IsThere": "9cd44b9f2673c6c8",
    "DriveIsThere": "f3935d43e5b5009f",
    "InstalledFolder": "fb9143cdeffef150",
    "SameFolder": "991ce08c883b6248",
    "StopForOtherCopy": "35dbd2f3c540769b",
    "StopForOtherProgram": "cafc55e110af8d99",
    "GoOnWithout": "387482790e3004c8",
    "EarlierSettingsAreSettled": "b017f2aa0fdf0953",
    "ForgetMissingFolder": "b018d917b32f16a2",
    "IsEmpty": "642db0f540e23631",
    "UsualFolderWithSettings": "afcce11ed613df77",
    "OtherPlace": "d7175077b4e37c58",
    "ShowFolderHint": "b1e86aa16b757ff1",
    "InitializeSetup": "381d9f50dbab0d37",
    "StopForAssistant": "99bc1d7b808b8551",
    "DeinitializeSetup": "96e657ad9d3d0077",
    "PrepareToInstall": "b0fb203d6ba5e50b",
    "CurStepChanged": "62f28d866191d3c8",
    "XmlEscape": "441cbc80ea801383",
    "XmlUnescape": "cb2f839b5a7dc07e",
    "IsFaithfulAsciiPath": "93dcbe4397f4e417",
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
    assert not re.search(r"\\(?:data|config\.toml)'\) (?:or|;)", holds)
    # What it looks for has to be what Setup installs: its mark and its settings.
    packaging = Path(__file__).resolve().parents[1] / "packaging"
    assert "FileExists(Data + 'made-by-setup.txt')" in holds
    assert (packaging / "made-by-setup.txt").is_file()
    looked_for = re.search(r"Pos\('(default [^']+)', Text\)", holds)
    assert looked_for is not None
    default = (packaging / "config.default.toml").read_text("utf-8")
    assert looked_for[1] in default.splitlines()[0]
    assert "\n[exclusions]" in default and "project_names" in default


def test_what_setup_installs_runs_and_removes_is_what_was_proved() -> None:
    """Everything before [Code] but the comments and defines: one line there can erase the user's
    settings (a [Run] or [InstallDelete] entry), send an upgrade elsewhere, or skip a page."""
    head = installer_script().split("\n[Code]\n")[0]
    lines = [ln for ln in head.splitlines() if ln and not ln.startswith((";", "#define"))]
    now = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]
    assert now == "5f217566e1e03cfc", (
        "The declarative part of packaging/reclaim.iss changed. Check that no entry touches "
        f"config.toml or data, repeat the install cases, then set this value to {now!r}."
    )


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
