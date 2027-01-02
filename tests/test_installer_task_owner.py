from __future__ import annotations

# The uninstaller removes a scheduled task only when it runs this copy's program.
# Inno Setup's Pascal cannot run in CI, and a check for a phrase here and there missed most planted
# faults. So each part proved with real installs is pinned as a whole: a change to one fails
# here until the installs were repeated and the new value was put in.
import hashlib
import re
from pathlib import Path

import pytest
import test_installer_kept_settings
from installer_script import installer_script

_PROVED = {
    "GetRegisteredTaskCommandPath": "0f75cfb230deb52b",
    "UnregisterDiskSpaceTask": "9ea628769b286416",
    "UnregisterAutoCleanTask": "6a2d445e5c3d0247",
    "UnregisterGrowthTask": "c5a6241c201ab8a1",
    "GetDiskSpaceTaskName": "03855afb3fca9ced",
    "RemoveLegacyDiskSpaceTask": "e0f61934a8e63a68",
    "TrayWasStopped": "c689ef595610742f",
    "EndRunningApp": "faf1628f06138f87",
    "AppDirHasLeftoverFiles": "d47e7b63bd2af06a",
}
# Compiled, and read by tests, but not yet run in a real uninstall: that needs a second Windows
# account. Move it up once the uninstaller has said no there and yes to the account it belongs to.
_NOT_YET_RUN = {"InitializeUninstall": "704d021f0fb5795c"}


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
        "the uninstall cases (folders with other letters, another copy's tasks) "
        f"with a test installer (own AppId, made-up name), then set this value to {now!r}."
    )


@pytest.mark.parametrize("name", list(_NOT_YET_RUN))
def test_this_part_is_the_one_that_was_reviewed(name: str) -> None:
    assert hashlib.sha256(_part(name).encode("utf-8")).hexdigest()[:16] == _NOT_YET_RUN[name]


def test_every_part_of_the_script_is_pinned() -> None:
    """A new part, or one that no list names, could erase the data or end another program without
    any test noticing (planted faults, 31 Dec 2026)."""
    code = installer_script().split("\n[Code]\n")[1]
    names = re.findall(r"^\s*(?:procedure|function)\s+(\w+)", code, re.IGNORECASE | re.MULTILINE)
    pinned = [*_PROVED, *_NOT_YET_RUN, *test_installer_kept_settings._PROVED]
    assert sorted(names) == sorted(pinned)
    consts = [ln.strip() for ln in code.splitlines() if re.match(r"\s*\w+ = '", ln)]
    assert consts == ["LegacyDiskSpaceTaskName = 'Reclaim Disk Space Check';"]


def test_the_record_is_looked_up_where_setup_writes_it() -> None:
    """Under another key nobody could uninstall: no account would seem to have a copy."""
    script = installer_script()
    (app_id,) = re.findall(r"^AppId=(.*)$", script, re.MULTILINE)
    assert app_id.startswith("{{") and app_id.endswith("}")
    lookup = " ".join(_part("InstalledFolder").split())
    assert (
        "RegQueryStringValue(HKEY_CURRENT_USER, "
        "'Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\' + "
        f"ExpandConstant('{app_id}') + '_is1', 'Inno Setup: App Path', Result)"
    ) in lookup


def test_the_script_as_a_whole_is_the_one_that_was_proved() -> None:
    """The pins above see parts by name. Code behind a comment, a second `[Code]`, a `[Run]` after
    it or an `#include` got past them, two of them erasing the data folder (planted, 31 Dec 2026).
    After a change that the parts above do not need new installs for, only renew this value."""
    script = (Path(__file__).parent.parent / "packaging" / "reclaim.iss").read_text("utf-8")
    lines = [ln.strip() for ln in script.splitlines()]
    # Inno joins such a line with the next one: a comment would swallow the line after it.
    assert [ln for ln in lines if ln.endswith("\\")] == []
    version = re.compile(r'#define MyAppVersion "[\d.]+"')  # more on that line can add a section
    kept = [
        ln for ln in lines if ln and ln[0] != ";" and ln[:2] != "//" if not version.fullmatch(ln)
    ]
    now = hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()[:16]
    assert now == "bf38343e42550f0b", f"the installer script changed: {now!r}"


def test_the_app_is_ended_only_after_the_user_has_confirmed() -> None:
    """`InitializeUninstall` runs before the question: "No" closed the tray and cut off a clean."""
    code = "\n".join(line.split("//")[0] for line in installer_script().splitlines())
    # Since 2 Jan 2027 there is one again: it only looks and says no.
    before = _part("InitializeUninstall")
    does = re.compile(r"Exec|Delete|DelTree|Write|PostMessage|EndRunningApp|Unregister|Rename")
    assert does.search(before) is None
    assert code.count("taskkill") == 1 and "taskkill" in _part("EndRunningApp")
    step = _part("CurUninstallStepChanged")
    assert code.count("EndRunningApp();") == 2  # its own line and this one
    assert step.index("= usUninstall then") < step.index("EndRunningApp();")
    assert step.index("EndRunningApp();") < step.index("UnregisterDiskSpaceTask();")


def test_another_accounts_copy_is_not_uninstalled() -> None:
    """Its unins000.exe can be started from any account that can read the folder. The record of a
    copy is in the account that installed it, so without one for this folder: no."""
    part = _part("InitializeUninstall")
    assert "Here := RemoveBackslashUnlessRoot(ExpandConstant('{app}'));" in part
    answer = "Result := (InstalledFolder() <> '') and SameFolder(InstalledFolder(), Here);"
    assert part.count("Result") == 2 and answer in part  # set once, asked once
    assert "HKEY_CURRENT_USER" in _part("InstalledFolder")
    assert "if not UninstallSilent then" in part  # a silent one must not wait for an answer


def test_the_data_goes_only_after_a_yes_that_is_not_the_default() -> None:
    """Says so without a pinned value, which somebody could simply renew."""
    code = "\n".join(line.split("//")[0] for line in installer_script().splitlines())
    assert code.count("DelTree(") == 1
    step = _part("CurUninstallStepChanged")
    silent, question = step.index("UninstallSilent"), step.index("MB_DEFBUTTON2")
    assert silent < question < step.index("IDYES") < step.index("DelTree(")
    # An uninstall that asks nothing must not get as far as the question.
    assert re.search(r"if UninstallSilent then\s+(?:begin\s+)?Exit;", step)


def test_no_task_is_deleted_without_an_owner() -> None:
    assert "= ''" not in "".join(_part(name) for name in _PROVED if name.startswith("Unregister"))
