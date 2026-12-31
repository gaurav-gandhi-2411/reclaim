from __future__ import annotations

# The cleanup after a failed move and the removal of git's admin folder: nothing outside goes.
import _winapi
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
from test_held_tree_removal import _after_listing

import reclaim.executor as executor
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
def source(tmp_path: Path) -> Path:
    top = tmp_path / "Temp" / "sess"
    (top / "sub" / "inner").mkdir(parents=True)
    for rel in ("one.txt", "sub/two.txt", "sub/inner/s.txt"):
        (top / rel).write_bytes(b"x")
        os.utime(top / rel, (OLD, OLD))
    return top


def _untouched(outside: Path) -> bool:
    return (outside / "precious.txt").exists() and (outside / "inner" / "s.txt").exists()


def test_the_cleanup_of_a_failed_move_stays_in_the_copy(
    monkeypatch: pytest.MonkeyPatch, source: Path, outside: Path, tmp_path: Path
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
            executor._atomic_move(source, dst, is_dir=True)
    assert _untouched(outside)
    assert (source / "sub" / "two.txt").exists()
    assert not dst.exists()


def test_the_git_admin_folder_goes_without_what_it_links_to(tmp_path: Path, outside: Path) -> None:
    admin = tmp_path / "repo" / ".git" / "worktrees" / "wt"
    admin.mkdir(parents=True)
    (admin / "HEAD").write_text("ref", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(admin / "link"))
    agent_artifacts._remove_tree(admin)
    assert not admin.exists()
    assert _untouched(outside)
