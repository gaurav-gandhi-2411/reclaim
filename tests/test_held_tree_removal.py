from __future__ import annotations

# A permanent delete stays inside its tree, whatever another program does to the tree meanwhile.
import _winapi
import ctypes
import os
import shutil
import stat
import struct
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import reclaim.executor as executor
from reclaim import dirlist
from reclaim.dirlist import is_link
from reclaim.scanner import long_path

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows/NTFS only")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "node_modules"
    (root / "a" / "b").mkdir(parents=True)
    for rel in ("one.js", "a/two.js", "a/b/three.js"):
        (root / rel).write_bytes(b"x")
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    (folder / "sub").mkdir(parents=True)
    (folder / "precious.txt").write_bytes(b"mine")
    (folder / "sub" / "more.txt").write_bytes(b"mine")
    return folder


def _untouched(outside: Path) -> bool:
    return sorted(p.name for p in outside.rglob("*")) == ["more.txt", "precious.txt", "sub"]


class _Listing:
    """What `os.scandir` returns, with a hook for the moment the listing is closed."""

    def __init__(self, real: Iterator[os.DirEntry[str]], then: Callable[[], None]) -> None:
        self._real, self._then = real, then

    def __enter__(self) -> _Listing:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._real.close()  # type: ignore[attr-defined]
        self._then()

    def __iter__(self) -> Iterator[os.DirEntry[str]]:
        return self._real


def _after_listing(
    monkeypatch: pytest.MonkeyPatch, folder: Path, then: Callable[[], None]
) -> list[str]:
    """Runs `then` once, right after `folder` was listed. Returns the listed folders."""
    real, listed = os.scandir, []

    def scandir(path: str) -> _Listing:
        first = path == long_path(folder) and path not in listed
        listed.append(path)
        return _Listing(real(path), then if first else lambda: None)

    monkeypatch.setattr(os, "scandir", scandir)
    return listed


def test_a_folder_replaced_by_a_link_during_the_delete_goes_as_a_link(
    monkeypatch: pytest.MonkeyPatch, tree: Path, outside: Path, tmp_path: Path
) -> None:
    victim, aside = tree / "a" / "b", tmp_path / "aside"

    def swap() -> None:
        victim.rename(aside)
        _winapi.CreateJunction(str(outside), str(victim))

    listed = _after_listing(monkeypatch, victim.parent, swap)
    executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()

    assert _untouched(outside)
    assert (aside / "three.js").exists()
    assert not tree.exists()
    assert long_path(victim) not in listed


def test_no_folder_can_be_moved_away_while_it_is_emptied(
    monkeypatch: pytest.MonkeyPatch, tree: Path, tmp_path: Path
) -> None:
    refused: list[str] = []
    real = os.unlink

    def unlink(path: str) -> None:
        folder = Path(path).parent
        while folder != tmp_path and len(folder.parts) > len(tmp_path.parts):
            try:
                folder.rename(tmp_path / "moved")
            except PermissionError:
                refused.append(folder.name)
            folder = folder.parent
        real(path)

    monkeypatch.setattr(os, "unlink", unlink)
    executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()

    assert not tree.exists() and not (tmp_path / "moved").exists()
    assert sorted(set(refused)) == ["a", "b", "node_modules"]


def _turn_into_link(folder: Path, target: Path) -> None:
    """Makes the existing empty `folder` itself a junction. Needs no delete access to it."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    handle = k32.CreateFileW(str(folder), 0x100, 7, None, 3, 0x02200000, None)
    name = f"\\??\\{target}".encode("utf-16-le")
    paths = struct.pack("<HHHH", 0, len(name), len(name) + 2, 0) + name + b"\0" * 4
    data = struct.pack("<IHH", 0xA0000003, len(paths), 0) + paths
    done = ctypes.c_ulong()
    ok = k32.DeviceIoControl(
        ctypes.c_void_p(handle), 0x900A4, data, len(data), None, 0, ctypes.byref(done), None
    )
    error = ctypes.get_last_error()
    k32.CloseHandle(ctypes.c_void_p(handle))
    if not ok:
        raise ctypes.WinError(error)


def test_a_held_folder_turned_into_a_link_does_not_lead_outside(
    monkeypatch: pytest.MonkeyPatch, tree: Path, outside: Path, tmp_path: Path
) -> None:
    """Emptied by another program after it was listed, then made a link in place: the names listed
    in it exist in the target as well."""
    victim = tree / "a"
    (victim / "two.js").rename(victim / "precious.txt")
    (victim / "b").rename(victim / "sub")

    def swap() -> None:
        for entry in list(victim.iterdir()):
            entry.rename(tmp_path / f"aside-{entry.name}")
        _turn_into_link(victim, outside)

    _after_listing(monkeypatch, victim, swap)
    with pytest.raises(OSError, match="replaced"):
        executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()

    assert _untouched(outside)
    assert (tree / "one.js").exists()


def test_files_of_a_folder_turned_into_a_link_at_the_end_stay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outside: Path
) -> None:
    top = tmp_path / "top"
    top.mkdir()
    (top / "a.txt").write_bytes(b"x")
    (top / "precious.txt").write_bytes(b"x")
    real = os.unlink

    def unlink(path: str) -> None:
        real(path)
        if path.endswith("a.txt"):
            (top / "precious.txt").rename(tmp_path / "aside.txt")
            _turn_into_link(top, outside)

    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(OSError, match="replaced"):
        executor.rmtree_reparse_point_safe(long_path(top))
    monkeypatch.undo()
    assert _untouched(outside)


@pytest.mark.parametrize("blocked", ["a", "a/b", "."])
def test_nothing_is_deleted_while_one_folder_cannot_be_held(
    monkeypatch: pytest.MonkeyPatch, tree: Path, blocked: str
) -> None:
    before = sorted(tree.rglob("*"))
    real, refused = executor.hold_folder, long_path(tree / blocked)

    def hold(path: str) -> int:
        if path == refused:
            raise OSError(None, "in use", path, 32)
        return real(path)

    monkeypatch.setattr(executor, "hold_folder", hold)
    monkeypatch.setattr(executor, "_FOLDER_HOLD_WAITS_S", ())
    with pytest.raises(PermissionError):
        executor.rmtree_reparse_point_safe(long_path(tree))
    assert sorted(tree.rglob("*")) == before


def test_what_a_file_in_use_leaves_behind_is_the_top(tree: Path) -> None:
    """A vault copy that is only partly gone can be restored: keep as much as possible."""
    with (tree / "a" / "b" / "three.js").open("rb"), pytest.raises(PermissionError):
        executor.rmtree_reparse_point_safe(long_path(tree))
    assert len([p for p in tree.rglob("*") if p.is_file()]) == 3


def test_links_deep_names_and_read_only_entries_all_go(tree: Path, outside: Path) -> None:
    _winapi.CreateJunction(str(outside), str(tree / "a" / "link"))
    deep = tree
    for _ in range(20):
        deep = deep / ("d" * 30)
        Path(long_path(deep)).mkdir()
    for folder in (deep, tree / "a"):
        name = long_path(folder) + "\\dot. "
        Path(name).mkdir()
        Path(name + "\\f.").write_bytes(b"x")
    locked = tree / "a" / "two.js"
    for path in (locked, tree / "a" / "b", tree):
        path.chmod(stat.S_IREAD)
    executor.rmtree_reparse_point_safe(long_path(tree))

    assert not tree.exists()
    assert _untouched(outside)


def test_a_failure_is_raised_and_lets_go_of_every_folder(
    monkeypatch: pytest.MonkeyPatch, tree: Path, tmp_path: Path
) -> None:
    real = os.unlink

    def unlink(path: str) -> None:
        if path.endswith("three.js"):
            raise PermissionError(13, "refused")
        real(path)

    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(PermissionError):
        executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()

    assert (tree / "a" / "b" / "three.js").exists()
    tree.rename(tmp_path / "free")  # refused if a folder were still held


def test_a_folder_in_use_for_a_moment_is_waited_for(
    monkeypatch: pytest.MonkeyPatch, tree: Path
) -> None:
    real, tries = executor.hold_folder, []

    def hold(path: str) -> int:
        tries.append(path)
        if len(tries) <= 3:
            raise OSError(None, "in use", path, 32)
        return real(path)

    monkeypatch.setattr(executor, "hold_folder", hold)
    monkeypatch.setattr(executor, "_FOLDER_HOLD_WAITS_S", (0.0, 0.0, 0.0))
    executor.rmtree_reparse_point_safe(long_path(tree))
    assert not tree.exists()


def test_only_what_stands_for_another_folder_is_a_link() -> None:
    assert is_link(0x410, 0xA0000003)  # junction
    assert is_link(0x410, 0xA000000C)  # symlink
    assert not is_link(0x410, 0x9000001A)  # a OneDrive folder
    assert not is_link(0x10, 0xA0000003)


def test_a_link_above_the_folder_pointed_elsewhere_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, tree: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other" / "node_modules"
    shutil.copytree(tree, other)
    link = tmp_path / "link"
    _winapi.CreateJunction(str(tmp_path), str(link))

    def point_elsewhere() -> None:
        link.rmdir()
        _winapi.CreateJunction(str(other.parent), str(link))

    _after_listing(monkeypatch, tree, point_elsewhere)
    executor.rmtree_reparse_point_safe(long_path(link / "node_modules"))
    monkeypatch.undo()

    assert len([p for p in other.rglob("*") if p.is_file()]) == 3
    assert not tree.exists()


def test_a_drive_without_links_can_be_cleaned(monkeypatch: pytest.MonkeyPatch, tree: Path) -> None:
    """FAT answers the question for a link with "invalid parameter"."""
    k32 = dirlist._kernel32()

    class Fat:
        def __getattr__(self, name: str) -> object:
            return getattr(k32, name)

        def GetFileInformationByHandleEx(self, *_args: object) -> int:
            ctypes.set_last_error(self.error)
            return 0

    fat = Fat()
    fat.error = 5
    monkeypatch.setattr(dirlist, "_kernel32", lambda: fat)
    with pytest.raises(PermissionError):
        executor.rmtree_reparse_point_safe(long_path(tree))
    assert (tree / "a" / "b" / "three.js").exists()
    fat.error = 87
    executor.rmtree_reparse_point_safe(long_path(tree))
    assert not tree.exists()


def test_a_folder_that_stays_is_reported(monkeypatch: pytest.MonkeyPatch, tree: Path) -> None:
    def refuse(path: str) -> None:
        raise OSError(None, "not empty", path, 145)

    monkeypatch.setattr(os, "rmdir", refuse)
    with pytest.raises(OSError, match="not empty"):
        executor.rmtree_reparse_point_safe(long_path(tree))


def test_a_failed_listing_lets_go_and_other_errors_are_not_waited_for(
    monkeypatch: pytest.MonkeyPatch, tree: Path, tmp_path: Path
) -> None:
    real, slept = os.scandir, []

    def scandir(path: str) -> object:
        if path.endswith("\\b"):
            raise OSError(None, "cannot list", path, 1392)
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(OSError, match="cannot list"):
        executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()
    (tree / "a" / "b").rename(tree / "a" / "c")  # refused if it were still held

    def gone(path: str) -> int:
        raise FileNotFoundError(2, "gone", path)

    monkeypatch.setattr(executor, "hold_folder", gone)
    monkeypatch.setattr(executor.time, "sleep", slept.append)
    with pytest.raises(FileNotFoundError):
        executor.rmtree_reparse_point_safe(long_path(tree))
    assert slept == []


def test_a_link_outside_is_not_taken_for_one_of_the_tree(
    monkeypatch: pytest.MonkeyPatch, tree: Path, outside: Path, tmp_path: Path
) -> None:
    """A folder is a link for a moment, and its target has a link where the tree had a folder."""
    shutil.rmtree(outside / "sub")
    (tmp_path / "far").mkdir()
    _winapi.CreateJunction(str(tmp_path / "far"), str(outside / "b"))
    victim = tree / "a"

    def swap() -> None:
        for entry in list(victim.iterdir()):
            entry.rename(tmp_path / f"aside-{entry.name}")
        _turn_into_link(victim, outside)

    _after_listing(monkeypatch, victim, swap)
    with pytest.raises(OSError, match="replaced"):
        executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()
    assert (outside / "b").exists()


def test_a_file_that_is_gone_already_does_not_stop_the_delete(
    monkeypatch: pytest.MonkeyPatch, tree: Path
) -> None:
    _after_listing(monkeypatch, tree / "a", (tree / "a" / "two.js").unlink)
    executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()
    assert not tree.exists()


def test_the_top_folder_turned_into_a_link_does_not_lead_outside(
    monkeypatch: pytest.MonkeyPatch, tree: Path, outside: Path, tmp_path: Path
) -> None:
    (outside / "a").mkdir()
    (outside / "a" / "two.js").write_bytes(b"mine")

    def swap() -> None:
        for entry in list(tree.iterdir()):
            entry.rename(tmp_path / f"aside-{entry.name}")
        _turn_into_link(tree, outside)

    _after_listing(monkeypatch, tree, swap)
    with pytest.raises(OSError, match="replaced"):
        executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()
    assert (outside / "a" / "two.js").exists()
    assert (outside / "precious.txt").exists()


def test_a_drive_without_a_letter_has_a_usable_path(
    monkeypatch: pytest.MonkeyPatch, tree: Path
) -> None:
    """Some RAM disks have no path with a drive letter to give."""
    k32 = dirlist._kernel32()

    class NoLetter:
        def __getattr__(self, name: str) -> object:
            return getattr(k32, name)

        def GetFinalPathNameByHandleW(self, *args: int) -> int:
            if not args[3] & 2:
                ctypes.set_last_error(1)
                return 0
            return k32.GetFinalPathNameByHandleW(*args)

    no_letter = NoLetter()
    monkeypatch.setattr(dirlist, "_kernel32", lambda: no_letter)
    handle = dirlist.hold_folder(long_path(tree))
    try:
        place = dirlist.held_location(handle, long_path(tree))
    finally:
        dirlist.release_folder(handle)
    assert place.startswith("\\\\?\\GLOBALROOT\\Device\\")
    assert sorted(entry.name for entry in Path(place).iterdir()) == ["a", "one.js"]


def test_a_link_is_not_removed_through_a_folder_that_became_one_later(
    monkeypatch: pytest.MonkeyPatch, tree: Path, outside: Path, tmp_path: Path
) -> None:
    """`a/b` is a link when it is opened. Then `a` becomes one, and its target has a link `b`."""
    for name in ("far", "near"):
        (tmp_path / name).mkdir()
    _winapi.CreateJunction(str(tmp_path / "far"), str(outside / "b"))
    victim = tree / "a"
    (tree / "0").mkdir()  # listed first, opened last
    real = executor.hold_folder

    def hold(path: str) -> int:
        if path.endswith("\\b"):
            (victim / "b").rename(tmp_path / "aside")
            _winapi.CreateJunction(str(tmp_path / "near"), str(victim / "b"))
        if path.endswith("\\0"):
            (victim / "b").rmdir()
            (victim / "two.js").unlink()
            _turn_into_link(victim, outside)
        return real(path)

    monkeypatch.setattr(executor, "hold_folder", hold)
    with pytest.raises(OSError, match="replaced"):
        executor.rmtree_reparse_point_safe(long_path(tree))
    monkeypatch.undo()
    assert (outside / "b").exists()
