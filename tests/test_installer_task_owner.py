from __future__ import annotations

# The uninstaller removes a scheduled task only when it runs this copy's program.
# Inno Setup's Pascal cannot run in CI, and a check for a phrase here and there missed most planted
# faults. So each part proved with real installs is pinned as a whole: a change to one fails
# here until the installs were repeated and the new value was put in.
import hashlib
import re

import pytest
from installer_script import installer_script

_PROVED = {
    "GetRegisteredTaskCommandPath": "0f75cfb230deb52b",
    "UnregisterDiskSpaceTask": "55c4067a60adddf6",
    "UnregisterAutoCleanTask": "38662cccba01b141",
    "UnregisterGrowthTask": "f02cf2e4f7fde55b",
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
        "the uninstall cases (folders with other letters, another copy's tasks) "
        f"with a test installer (own AppId, made-up name), then set this value to {now!r}."
    )
