from __future__ import annotations

# A permanent delete stays inside its tree, whatever another program does to the tree meanwhile.
import _winapi
import os
import stat
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

import reclaim.executor as executor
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


def test_what_a_folder_listed_as_a_link_is_not_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outside: Path
) -> None:
    """An empty folder can become a link between the first look and the listing."""
    top = tmp_path / "empty"
    top.mkdir()
    real, looks = os.scandir, iter([False, True])
    monkeypatch.setattr(executor, "held_is_link", lambda _handle, _path: next(looks))
    monkeypatch.setattr(os, "scandir", lambda _path: real(outside))
    executor._remove_held_tree(long_path(top))
    monkeypatch.undo()

    assert _untouched(outside)
    assert not top.exists()


def test_links_deep_names_and_read_only_entries_all_go(tree: Path, outside: Path) -> None:
    _winapi.CreateJunction(str(outside), str(tree / "a" / "link"))
    deep = tree
    for _ in range(12):
        deep = deep / ("d" * 30)
        Path(long_path(deep)).mkdir()
    for folder in (deep, tree / "a"):
        name = long_path(folder) + "\\dot. "
        Path(name).mkdir()
        Path(name + "\\f.").write_bytes(b"x")
    locked = tree / "a" / "two.js"
    locked.chmod(stat.S_IREAD)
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
