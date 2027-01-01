from __future__ import annotations

# A test build of the installer must not reach one entry of the installed app. On 1 Jan 2027 one
# did: it had its own AppId and folder, but Windows knows the sign-in entry, the links, the
# shortcuts, the tasks and the tray by the product's NAME, and the name was still the real one.
# Three things prevent that now: everything follows from the name (identity.py), the compiler
# refuses a name and an AppId that do not belong together, and a test build asks for its account.
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from reclaim.identity import CURRENT, TEST_ACCOUNT, Identity, installer_defines

_ROOT = Path(__file__).parent.parent
_ISCC = Path(r"C:\Program Files\Inno Setup 7\ISCC.exe")
_TEST_NAMES = ("Codename", "Later")
# What a test build may share with the product: both are names of files in the build folder.
_BUILD_FILES = {"OutputBaseFilename=reclaim-setup", "SetupIconFile=reclaim.ico"}
# Files inside a copy's own folder.
_OWN_FILES = re.compile(r"logs\\reclaim\.log|reclaim_index\.sqlite3")


def _seen_by_the_compiler(identity: Identity) -> list[str]:
    """The script's lines without comments, with every value of identity.iss filled in."""
    defines = installer_defines(identity)
    values = dict(re.findall(r'^#define (\w+) "([^"]*)"$', defines, re.MULTILINE))
    text = (_ROOT / "packaging" / "reclaim.iss").read_text("utf-8")
    text = text.replace('#include "identity.iss"', defines)
    for key, value in values.items():
        text = text.replace("{#" + key + "}", value)
    lines = [ln.strip() for ln in text.splitlines()]
    return [ln for ln in lines if ln and not ln.startswith((";", "//", "#"))]


def _entries(identity: Identity) -> set[str]:
    """Everything the installer addresses outside its own folder, in lower case as Windows does."""
    found: set[str] = set()
    for line in _seen_by_the_compiler(identity):
        if line.startswith("Root:"):
            key, name = (
                re.search(r'Subkey: "([^"]*)"', line),
                re.search(r'ValueName: "([^"]*)"', line),
            )
            assert key is not None and name is not None, line
            found.add(f"value {key[1]} :: {name[1]}")
        elif line.startswith("Name: ") and "Filename:" in line:
            found.add("shortcut " + line.split('"')[1])
        elif line.startswith(("AppId=", "AppName=", "DefaultGroupName=")):
            found.add(line)
        found |= {
            f"task {t}" for t in re.findall(r"'([^']*(?:Check|Auto-Clean|Snapshot)[^']*)'", line)
        }
        found |= {f"window {w}" for w in re.findall(r"FindWindowByClassName\('([^']*)'\)", line)}
        found |= {f"program {p}" for p in re.findall(r"/IM ([^ ']+)", line)}
        # Not one that ends in `\`: the name or the AppId is put behind it, and the script does not
        # spell either out (the test after the next one).
        found |= {f"key {k}" for k in re.findall(r"'(Software\\[^']*[^'\\])'", line)}
        found |= {f"folder {f}" for f in re.findall(r"\{autopf\}\\([^'\"]+)", line)}
    return {entry.lower() for entry in found}


def test_the_list_of_entries_covers_the_five_that_were_overwritten() -> None:
    """Otherwise the comparison below could pass because it looks at nothing."""
    real = _entries(CURRENT)
    assert len(real) >= 20
    for entry in (
        r"value software\microsoft\windows\currentversion\run :: reclaim",
        r"value software\classes\reclaim-notify\shell\open\command :: ",
        r"value software\classes\reclaim-digest\shell\open\command :: ",
        r"shortcut {group}\reclaim",
        r"shortcut {group}\uninstall reclaim",
        "appid={{b6c1b6c7-6b6a-4e3b-9b7b-2b7e1e7c6a21}",
        "window diskspacetraywindow",
        "program reclaim.exe",
        "task reclaim disk space check",
    ):
        assert entry in real, entry


@pytest.mark.parametrize("name", _TEST_NAMES)
def test_a_test_build_shares_no_entry_with_the_installed_app(name: str) -> None:
    shared = _entries(CURRENT) & _entries(Identity(name))
    assert shared == set()


@pytest.mark.parametrize("name", _TEST_NAMES)
def test_nothing_of_the_real_app_is_left_in_a_test_build(name: str) -> None:
    """Catches what the list above has no pattern for: a new entry spelled out in the script."""
    traces = re.compile(r"reclaim|DiskSpaceTray|B6C1B6C7", re.IGNORECASE)
    lines = [ln for ln in _seen_by_the_compiler(Identity(name)) if ln not in _BUILD_FILES]
    left = [_OWN_FILES.sub("", ln.replace(TEST_ACCOUNT, "")) for ln in lines]
    assert [ln for ln in left if traces.search(ln)] == []


_ASK_THE_APP = """
import json
from reclaim import autoclean_schedule, cli, growth_schedule, identity, notifications
from reclaim import task_health, tray, tray_win32
from reclaim.api import app
print(json.dumps([
    autoclean_schedule.task_name(), growth_schedule.task_name(),
    task_health.DISK_CHECK_TASK_PREFIX, notifications.TOAST_AUMID, notifications.DIGEST_SCHEME,
    notifications.SNOOZE_LAUNCH_URI, tray_win32.WINDOW_CLASS, tray_win32.MUTEX_NAME,
    autoclean_schedule.EXE_NAME, tray.DASHBOARD_PORT, cli._DEFAULT_PORT, app._DEFAULT_PORT,
]))
"""


def _names_in_the_app(tmp_path: Path, name: str) -> list[object]:
    """A copy of the program with one line changed, the way a test build is made."""
    src = tmp_path / name / "src"
    shutil.copytree(
        _ROOT / "src" / "reclaim",
        src / "reclaim",
        ignore=shutil.ignore_patterns("__pycache__", "models", "static"),
    )
    branding = src / "reclaim" / "branding.py"
    text, changed = re.subn(
        r'^PRODUCT_NAME = ".*"$',
        f'PRODUCT_NAME = "{name}"',
        branding.read_text("utf-8"),
        flags=re.M,
    )
    assert changed == 1
    branding.write_text(text, "utf-8")
    done = subprocess.run(  # noqa: S603 -- this Python, our own text
        [sys.executable, "-B", "-c", _ASK_THE_APP],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    answer: list[object] = json.loads(done.stdout.splitlines()[-1])
    return answer


def test_a_test_build_of_the_app_shares_no_name_either(tmp_path: Path) -> None:
    real = _names_in_the_app(tmp_path, CURRENT.name)
    test = _names_in_the_app(tmp_path, "Codename")
    assert [(a, b) for a, b in zip(real, test, strict=True) if a == b] == []
    assert real[6:8] == ["DiskSpaceTrayWindow", "Local\\DiskSpaceTraySingleton"]
    assert real[9:] == [8420, 8420, 8420]


def test_the_real_values_are_the_ones_installed_copies_use() -> None:
    """Another AppId: an update would become a second copy. Another window: it stays open."""
    real = Identity("Reclaim")
    assert real.app_id == "B6C1B6C7-6B6A-4E3B-9B7B-2B7E1E7C6A21"
    assert real.tray_window_class == "DiskSpaceTrayWindow"
    assert "[Code]" not in installer_defines(real)
    ids = {Identity(name).app_id for name in (*_TEST_NAMES, "reclaim", "Reclaim2")}
    assert len(ids) == 4 and real.app_id not in ids


def test_the_hashes_in_the_script_are_those_of_the_real_name_and_id() -> None:
    script = (_ROOT / "packaging" / "reclaim.iss").read_text("utf-8")
    real = Identity("Reclaim")
    assert re.findall(r'GetSHA256OfString\((\w+)\) == "(\w{64})"', script) == [
        ("MyAppName", hashlib.sha256(real.name.encode()).hexdigest()),
        ("MyAppId", hashlib.sha256(f"{{{{{real.app_id}}}".encode()).hexdigest()),
    ]
    assert re.search(r"^AppId=\{#MyAppId\}$", script, re.MULTILINE)


def test_a_test_build_asks_for_its_account_first() -> None:
    lines = _seen_by_the_compiler(Identity("Codename"))
    event = lines.index("<event('InitializeSetup')>")
    assert lines[event + 3] == f"Result := CompareText(GetUserNameString, '{TEST_ACCOUNT}') = 0;"


def _compile(tmp_path: Path, script: str, generated: str) -> subprocess.CompletedProcess[str]:
    """Compiles without writing an installer (`/O-`), and runs nothing."""
    packaging = tmp_path / "packaging"
    dist = packaging / "build" / "entry_point.dist"
    dist.mkdir(parents=True)
    (dist / "placeholder.txt").write_text("x", "utf-8")
    for source in (_ROOT / "packaging").iterdir():
        if source.is_file():
            shutil.copy(source, packaging / source.name)
    for name in ("LICENSE", "NOTICE", "NOTICES.md"):
        shutil.copy(_ROOT / name, tmp_path / name)
    (packaging / "reclaim.iss").write_text(script, "utf-8")
    (packaging / "identity.iss").write_text(generated, "utf-8")
    return subprocess.run(  # noqa: S603 -- a fixed program, our own file
        [str(_ISCC), "/O-", "/Q", str(packaging / "reclaim.iss")],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


@pytest.mark.skipif(not _ISCC.is_file(), reason="Inno Setup 7 is not installed here")
@pytest.mark.parametrize(
    ("case", "compiles"),
    [("real", True), ("test build", True), ("1 January", False), ("other name, real id", False)],
)
def test_the_compiler_refuses_a_name_with_another_id(
    tmp_path: Path, case: str, compiles: bool
) -> None:
    script = (_ROOT / "packaging" / "reclaim.iss").read_text("utf-8")
    real, test = installer_defines(CURRENT), installer_defines(Identity("Codename"))
    if case == "1 January":
        # That tool gave the script an AppId of its own and replaced the name in the script's text,
        # but not in the generated file the name comes from.
        script = script.replace("Reclaim", "Codename")
        generated = real.replace(CURRENT.app_id, Identity("Codename").app_id)
    elif case == "other name, real id":
        generated = test.replace(Identity("Codename").app_id, CURRENT.app_id)
    else:
        generated = real if case == "real" else test
    done = _compile(tmp_path, script, generated)
    output = done.stdout + done.stderr
    assert (done.returncode == 0) is compiles, output
    if not compiles:
        assert "do not belong together" in output
