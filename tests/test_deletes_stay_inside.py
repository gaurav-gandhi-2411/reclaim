from __future__ import annotations

# The deletes that do not go through `rmtree_reparse_point_safe`'s callers: the cache cleaner, the
# cleanup after a failed move, git's admin folder. Another program swaps a folder at the worst time.
import _winapi
import ctypes
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from test_held_tree_removal import _after_listing, _turn_into_link

import reclaim.executor as executor
import reclaim.regenerable as rg
from reclaim import agent_artifacts

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows/NTFS only")

OLD = time.time() - 60 * 86400


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    (folder / "inner").mkdir(parents=True)
    for path in (folder / "precious.txt", folder / "inner" / "s.txt"):
        path.write_bytes(b"x")
        os.utime(path, (OLD, OLD))
    return folder


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    top = tmp_path / "Temp" / "sess"
    (top / "sub" / "inner").mkdir(parents=True)
    for rel in ("one.txt", "sub/two.txt", "sub/inner/s.txt"):
        (top / rel).write_bytes(b"x")
        os.utime(top / rel, (OLD, OLD))
    return top


def _clean(
    top: Path, tmp_path: Path, when: str = "", then: Callable[[], None] | None = None
) -> rg.RegenerableItemResult:
    """Cleans `top`; `then` runs while the open-handle check looks at the file `when`."""

    def has_open_handle(path: str) -> bool:
        if then is not None and path.endswith(when):
            then()
        return False

    env = rg.RegenerableEnv(
        home=tmp_path,
        local_appdata=tmp_path,
        temp_roots=(tmp_path / "Temp",),
        crash_dump_roots=(),
        has_open_handle=has_open_handle,
        excluded_patterns=("*nothing*",),
    )
    result = rg.RegenerableItemResult(kind="temp", key="k", label="l", status="ok")  # type: ignore[arg-type]
    rg._delete_tree_contents(str(top), env=env, result=result, remove_top=True, enforce_age=True)
    return result


def _untouched(outside: Path) -> bool:
    return (outside / "precious.txt").exists() and (outside / "inner" / "s.txt").exists()


def test_the_cleaner_does_not_enter_a_folder_replaced_by_a_link(
    monkeypatch: pytest.MonkeyPatch, cache: Path, outside: Path, tmp_path: Path
) -> None:
    real, listed = os.scandir, []
    monkeypatch.setattr(os, "scandir", lambda path: (listed.append(str(path)), real(path))[1])

    def swap() -> None:
        (cache / "sub").rename(tmp_path / "aside")
        _winapi.CreateJunction(str(outside), str(cache / "sub"))

    result = _clean(cache, tmp_path, "one.txt", swap)
    assert _untouched(outside)
    assert [path for path in listed if path.endswith("sub")] == []  # it may be an excluded folder
    assert (result.files_removed, result.entries_failed) == (1, 1)


def test_the_cleaner_does_not_enter_a_folder_below_a_replaced_one(
    cache: Path, outside: Path, tmp_path: Path
) -> None:
    def swap() -> None:
        (cache / "sub").rename(tmp_path / "aside")
        _winapi.CreateJunction(str(outside), str(cache / "sub"))

    result = _clean(cache, tmp_path, "two.txt", swap)
    assert _untouched(outside)
    assert result.entries_failed == 1


def test_the_cleaner_does_not_trust_a_listing_of_a_folder_made_a_link_meanwhile(
    monkeypatch: pytest.MonkeyPatch, cache: Path, outside: Path, tmp_path: Path
) -> None:
    sub = cache / "sub"
    shutil.rmtree(sub / "inner")
    (sub / "two.txt").unlink()
    real = os.scandir

    def scandir(path: str) -> object:
        if str(path).endswith("sub"):
            _turn_into_link(sub, outside)
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    result = _clean(cache, tmp_path)
    monkeypatch.undo()
    assert _untouched(outside)
    assert result.entries_failed == 1


def test_the_cleaner_works_below_a_junction_and_lets_go(cache: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    _winapi.CreateJunction(str(tmp_path / "Temp"), str(link))
    count, process = ctypes.c_ulong(), ctypes.c_void_p(-1)
    ctypes.windll.kernel32.GetProcessHandleCount(process, ctypes.byref(count))
    before = count.value
    result = _clean(link / "sess", tmp_path)
    ctypes.windll.kernel32.GetProcessHandleCount(process, ctypes.byref(count))
    assert count.value <= before
    assert (result.files_removed, result.entries_failed) == (3, 0)
    assert not cache.exists()


def test_the_cleanup_of_a_failed_move_stays_in_the_copy(
    monkeypatch: pytest.MonkeyPatch, cache: Path, outside: Path, tmp_path: Path
) -> None:
    dst = tmp_path / "vault" / "item"
    real_copy = shutil.copytree

    def other_drive(src: str, _dst: str) -> None:
        raise OSError(17, "other drive", src, 17)

    def disk_full(*args: object, **kwargs: object) -> None:
        real_copy(*args, **kwargs)  # type: ignore[arg-type]
        _after_listing(patch, dst, swap)  # the next listing is the cleanup's
        raise OSError(112, "disk full")

    def swap() -> None:
        Path(executor.long_path(dst / "sub")).replace(tmp_path / "aside")
        _winapi.CreateJunction(str(outside), str(dst / "sub"))

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", other_drive)
        patch.setattr(shutil, "copytree", disk_full)
        patch.setattr(shutil, "rmtree", None)
        with pytest.raises(OSError, match="disk full"):
            executor._atomic_move(cache, dst, is_dir=True)
    assert _untouched(outside)
    assert (cache / "sub" / "two.txt").exists()
    assert not dst.exists()


def test_the_git_admin_folder_goes_without_what_it_links_to(tmp_path: Path, outside: Path) -> None:
    admin = tmp_path / "repo" / ".git" / "worktrees" / "wt"
    admin.mkdir(parents=True)
    (admin / "HEAD").write_text("ref", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(admin / "link"))
    agent_artifacts._remove_tree(admin)
    assert not admin.exists()
    assert _untouched(outside)
