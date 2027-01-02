from __future__ import annotations

# Every identifier Windows knows this app by, derived from the one name in `branding.py`. The
# installer reads the same values from packaging/identity.iss, which is generated from here
# (`python -m reclaim.identity packaging/identity.iss`); tests/test_identity.py fails when the
# two differ.
#
# NOT here, on purpose: names inside the user's data (index and log file names, `.reclaim-*`
# suffixes, the vault's folders) and the install folder. Files on users' disks carry them.
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from reclaim.branding import PRODUCT_NAME

# The product that is installed on users' PCs. Any other name is a test build.
_REAL_NAME = "Reclaim"
_REAL_APP_ID = "B6C1B6C7-6B6A-4E3B-9B7B-2B7E1E7C6A21"
# A test build is installed in this Windows account and refuses every other one.
TEST_ACCOUNT = "ReclaimSmokeTest"
# All accounts of a PC share 127.0.0.1, so another account does not keep two copies apart.
REAL_PORT = 8420
_TEST_PORTS = range(8430, 8530)


@dataclass(frozen=True, slots=True)
class Identity:
    name: str

    def __post_init__(self) -> None:
        # Windows ignores case, and a trailing space in most places: such a name would be a
        # test build that addresses the entries of the installed app.
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", self.name) or (
            self.name.lower() == _REAL_NAME.lower() and self.name != _REAL_NAME
        ):
            raise ValueError(f"not a usable product name: {self.name!r}")

    @property
    def slug(self) -> str:
        return self.name.lower()

    @property
    def exe_name(self) -> str:
        return f"{self.slug}.exe"

    # Task names get " (<account>)" appended: all accounts share one Task Scheduler folder.
    @property
    def weekly_clean_task(self) -> str:
        return f"{self.name} Weekly Auto-Clean"

    @property
    def growth_task(self) -> str:
        return f"{self.name} Growth Snapshot"

    @property
    def disk_check_task(self) -> str:
        return f"{self.name} Disk Space Check"

    @property
    def toast_sender(self) -> str:
        """The AppUserModelID notifications come from."""
        return f"{self.name}.DiskCleanup"

    @property
    def notify_scheme(self) -> str:
        return f"{self.slug}-notify"

    @property
    def digest_scheme(self) -> str:
        return f"{self.slug}-digest"

    # From here on: what a name of its own did not separate. On 1 Jan 2027 a test installer with its
    # own AppId and folder, but the real name, overwrote the sign-in entry, both links and the
    # shortcuts of the installed app. So nothing of this is chosen: it follows from the name.
    @property
    def is_real(self) -> bool:
        return self.name == _REAL_NAME

    @property
    def app_id(self) -> str:
        """The GUID Windows' list of installed apps knows a copy by."""
        if self.is_real:
            return _REAL_APP_ID
        import uuid  # the installed app, which starts at sign-in, never gets here

        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{self.slug}.test-build.invalid")).upper()

    # Setup closes the tray through its window, and there is one tray per session.
    @property
    def tray_window_class(self) -> str:
        return "DiskSpaceTrayWindow" if self.is_real else f"{self.name}TestTrayWindow"

    @property
    def tray_mutex(self) -> str:
        return "Local\\DiskSpaceTraySingleton" if self.is_real else f"Local\\{self.name}TestTray"

    @property
    def dashboard_port(self) -> int:
        """A test build's own one: from its name, so that two of them seldom share it either."""
        if self.is_real:
            return REAL_PORT
        import hashlib

        digest = hashlib.sha256(self.slug.encode()).digest()
        return _TEST_PORTS[int.from_bytes(digest[:4], "big") % len(_TEST_PORTS)]

    def may_listen_on(self, port: int) -> bool:
        """Not a test build on the port of the installed app: that one's tray and links would open
        it, and an installed app that starts later would find its port taken."""
        return self.is_real or port != REAL_PORT


CURRENT = Identity(PRODUCT_NAME)


# Inno Setup calls it beside the script's own InitializeSetup; both have to agree. A test build asks
# for its account before it reads or writes anything. The last line leaves [Code] again: a comment
# of the script that follows would be read as Pascal.
_TEST_BUILD_CODE = f"""
[Code]
<event('InitializeSetup')>
function TestBuildIsInItsAccount(): Boolean;
begin
  Result := CompareText(GetUserNameString, '{TEST_ACCOUNT}') = 0;
  if Result then Exit;
  Log('This is a test build, and this is not its Windows account. Nothing was changed.');
  if not WizardSilent then
    MsgBox('This is a test build. It installs only in the Windows account ' +
      '{TEST_ACCOUNT}. Nothing was changed.', mbCriticalError, MB_OK);
end;

[Setup]
#define AsksForTheTestAccount
"""


def installer_defines(current: Identity = CURRENT) -> str:
    return (
        "; Generated by `python -m reclaim.identity` from src/reclaim/branding.py. Do not edit.\n"
        f'#define MyAppName "{current.name}"\n'
        f'#define MyAppSlug "{current.slug}"\n'
        f'#define MyAppExeName "{current.exe_name}"\n'
        f'#define MyAppId "{{{{{current.app_id}}}"\n'
        f'#define MyTrayWindowClass "{current.tray_window_class}"\n'
        f'#define MyDashboardPort "{current.dashboard_port}"\n'
        + ("" if current.is_real else _TEST_BUILD_CODE)
    )


def write_installer_defines(target: Path) -> None:
    """Not left to a shell redirect: Windows PowerShell's `>` writes UTF-16."""
    from reclaim.safety_env import assert_not_real_profile_under_pytest

    assert_not_real_profile_under_pytest(target, operation="write the installer names")
    target.write_text(installer_defines(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    write_installer_defines(Path(sys.argv[1]))
