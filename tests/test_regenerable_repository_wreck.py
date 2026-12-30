from __future__ import annotations

# Windows' own Temp cleaning (Storage Sense) deletes the ordinary files of an old repository and
# leaves its folders and git's read-only objects. Such a wreck is not a repository any more, yet the
# folder named `.git` kept it in %TEMP% for ever: 6,861 of them on 30 Dec 2026.
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from reclaim import regenerable as rg
from tests.test_regenerable import DAY, NOW, FakeMachine, _age_dirs, _item, _write

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Temp")

OBJECT = "ab/" + "c" * 38


@pytest.fixture
def machine(tmp_path: Path) -> FakeMachine:
    return FakeMachine(tmp_path)


def _wreck(top: Path, *, age_days: float = 40.0) -> Path:
    """What Storage Sense leaves of `<top>/work`, cloned from `<top>/remote.git`."""
    for rel in ("work/.git/refs/heads", "work/.git/hooks", "work/app", "remote.git/refs/heads"):
        (top / rel).mkdir(parents=True)
    for repo in ("work/.git", "remote.git"):
        obj = _write(top / repo / "objects" / OBJECT, 60, age_days=age_days)
        obj.chmod(stat.S_IREAD)
    _write(top / "remote.git/objects/pack" / f"pack-{'d' * 40}.idx", 9, age_days=age_days)
    _age_dirs(top, age_days)
    return top


def _clean(machine: FakeMachine, **env: object) -> rg.RegenerableItemResult:
    report = rg.run_regenerable_clean(machine.env(**env), apply=True, audit_log_path=None)
    return _item(report, "temp0")


def test_a_wreck_goes_after_thirty_days(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "vignore-1")
    result = _clean(machine)
    assert not top.exists()
    assert (result.status, result.files_removed, result.entries_failed) == ("cleaned", 3, 0)


@pytest.mark.parametrize(("age_days", "gone"), [(8, False), (29.99, False), (30.01, True)])
def test_a_wreck_waits_longer_than_other_old_files(
    machine: FakeMachine, age_days: float, gone: bool
) -> None:
    top = _wreck(machine.temp / "w", age_days=age_days)
    result = _clean(machine)
    assert top.exists() is not gone
    assert ("remains of a git repo" in result.detail) is not gone


def test_one_folder_that_changed_lately_keeps_the_wreck(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    recent = NOW - 3 * DAY
    os.utime(top / "work" / "app", (recent, recent))
    assert _clean(machine).files_removed == 0
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


@pytest.mark.parametrize(
    "extra",
    [
        "work/.git/HEAD",
        "work/.git/config",
        "work/.git/index",
        "work/.git/packed-refs",
        "work/.git/refs/heads/main",
        "work/.git/logs/refs/heads/main",
        "work/app/page.tsx",
        "notes.txt",
        "work/.git/objects/ab/notes.txt",
        "work/.venv/pyvenv.cfg",
        "other/.git",
    ],
)
def test_any_other_file_keeps_everything(machine: FakeMachine, extra: str) -> None:
    top = _wreck(machine.temp / "w")
    _write(top / extra, 5, age_days=400)
    _age_dirs(top, 400)
    before = sorted(top.rglob("*"))
    result = _clean(machine)
    assert sorted(top.rglob("*")) == before
    assert "for review: w" in result.detail


def test_a_second_guarded_folder_keeps_the_wreck(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    (top / "node_modules" / "left-pad").mkdir(parents=True)
    _age_dirs(top, 400)
    assert "for review: w" in _clean(machine).detail
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


def test_a_link_keeps_the_wreck_and_its_target(machine: FakeMachine, tmp_path: Path) -> None:
    import _winapi

    kept = _write(tmp_path / "elsewhere" / "keep.txt", 5, age_days=400)
    top = _wreck(machine.temp / "w")
    _winapi.CreateJunction(str(kept.parent), str(top / "work" / "link"))
    result = _clean(machine, now=lambda: NOW + 5000 * DAY)  # the link itself is new
    assert kept.exists() and (top / "work" / "link").exists()
    assert "for review: w" in result.detail


def test_a_git_folder_that_is_a_link_is_not_a_wreck(machine: FakeMachine, tmp_path: Path) -> None:
    import _winapi

    (tmp_path / "elsewhere").mkdir()
    top = machine.temp / "w"
    _write(top / "objects" / OBJECT, 5)
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(top / ".git"))
    assert not rg._is_wrecked_git_dir(str(top / ".git"))
    assert "for review: w" in _clean(machine, now=lambda: NOW + 5000 * DAY).detail
    assert (top / ".git").exists()


def test_a_folder_that_cannot_be_read_keeps_the_wreck(
    machine: FakeMachine, monkeypatch: pytest.MonkeyPatch
) -> None:
    top = _wreck(machine.temp / "w")
    real = os.scandir

    def refuse(path: object) -> object:
        if str(path).endswith("\\work\\app"):
            raise PermissionError(5, "Access is denied")
        return real(path)  # type: ignore[call-overload]

    monkeypatch.setattr(os, "scandir", refuse)
    assert _clean(machine).files_removed == 0
    assert (top / "work" / ".git" / "objects" / OBJECT).exists()


def test_an_open_object_is_left(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    held = top / "work" / ".git" / "objects" / OBJECT
    machine.locked.add(str(held))
    assert _clean(machine).files_skipped_in_use == 1
    assert held.exists()


def test_an_excluded_name_inside_keeps_the_wreck(machine: FakeMachine) -> None:
    top = _wreck(machine.temp / "w")
    (top / "work" / "my-secret-project").mkdir()
    _age_dirs(top, 40)
    before = sorted(top.rglob("*"))
    _clean(machine, excluded_patterns=("**/my-secret-project*", "**/my-secret-project*/**"))
    assert sorted(top.rglob("*")) == before


@pytest.mark.parametrize("name", [".git", ".venv", "node_modules", "site-packages"])
def test_empty_folders_alone_go_after_seven_days(machine: FakeMachine, name: str) -> None:
    top = machine.temp / "shell"
    (top / name / "a" / "b").mkdir(parents=True)
    _age_dirs(top, 8)
    _clean(machine)
    assert not top.exists()


def test_a_real_repository_is_kept_until_windows_wrecks_it(
    machine: FakeMachine, tmp_path: Path
) -> None:
    # The real git, not a hand-made imitation: every file it writes, and which ones are read-only.
    top = machine.temp / "real"
    repo = top / "repo"
    repo.mkdir(parents=True)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    (repo / "a.txt").write_text("a", encoding="utf-8")
    for args in (["init", "-q"], ["add", "a.txt"], ["commit", "-q", "-m", "a"], ["gc", "-q"]):
        subprocess.run([*git, *args], check=True)  # noqa: S603 -- fixed arguments
    (repo / "b.txt").write_text("b", encoding="utf-8")
    for args in (["add", "b.txt"], ["commit", "-q", "-m", "b"]):
        subprocess.run([*git, *args], check=True)  # noqa: S603
    later: dict[str, object] = {"now": lambda: NOW + 5000 * DAY}

    before = sorted(top.rglob("*"))
    assert "for review: real" in _clean(machine, **later).detail
    assert sorted(top.rglob("*")) == before

    for path in before:
        if path.is_file() and path.stat().st_mode & stat.S_IWRITE:
            path.unlink()
    assert any(p.is_file() for p in top.rglob("*")), "git's own objects are read-only"
    _clean(machine, **later)
    assert not top.exists()
