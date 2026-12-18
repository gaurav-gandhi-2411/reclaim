"""A third party (virus scanner, indexer) briefly holding a file under a folder makes Windows
refuse the folder's rename with ERROR_ACCESS_DENIED; seen on this machine gone within ~50 ms
(ADR-0048). `relocate._rename`
waits such a hold out; one that persists still fails, so a real in-use folder is never hidden.

The hold here is deterministic: a real open handle without FILE_SHARE_DELETE (the Python default),
released from a thread at a chosen moment. No injected errors, no patched os.rename."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from reclaim import relocate

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows rename semantics")


def _folder_with_file(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "data"
    (folder / "sub").mkdir(parents=True)
    held = folder / "sub" / "held.bin"
    held.write_bytes(b"x" * 16)
    return folder, held


def test_the_hold_really_blocks_a_rename_with_access_denied(tmp_path: Path) -> None:
    """Pins the premise the retry rests on: with a file open under it, a folder rename fails
    with winerror 5 (not only 32), so that is the code the retry must cover."""
    folder, held = _folder_with_file(tmp_path)
    with held.open("rb"), pytest.raises(OSError) as info:
        folder.rename(tmp_path / "moved")
    assert info.value.winerror in (relocate._ERROR_ACCESS_DENIED, relocate._ERROR_SHARING_VIOLATION)
    folder.rename(tmp_path / "moved")  # released: the same rename now works


def test_rename_waits_out_a_brief_hold(tmp_path: Path) -> None:
    folder, held = _folder_with_file(tmp_path)
    moved = tmp_path / "moved"
    fh = held.open("rb")
    timer = threading.Timer(0.3, fh.close)
    timer.start()
    try:
        start = time.monotonic()
        relocate._rename(str(folder), str(moved))
        waited = time.monotonic() - start
    finally:
        timer.join()
        fh.close()
    assert moved.is_dir() and not folder.exists()
    assert (moved / "sub" / "held.bin").read_bytes() == b"x" * 16  # nothing lost
    assert 0.25 <= waited < sum(relocate._RENAME_HOLD_WAITS_S), waited  # it really waited


def test_a_persistent_hold_still_fails_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry must not hide a real failure: a folder still held after the last wait is
    refused with the original OSError, untouched."""
    monkeypatch.setattr(relocate, "_RENAME_HOLD_WAITS_S", (0.01, 0.02))
    folder, held = _folder_with_file(tmp_path)
    moved = tmp_path / "moved"
    with held.open("rb"):
        with pytest.raises(OSError) as info:
            relocate._rename(str(folder), str(moved))
        assert info.value.winerror in (5, 32)
    assert held.read_bytes() == b"x" * 16 and not moved.exists()


def test_probe_reports_in_use_only_when_the_hold_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, held = _folder_with_file(tmp_path)
    monkeypatch.setattr(relocate, "_RENAME_HOLD_WAITS_S", (0.05, 0.1, 0.2, 0.4))
    fh = held.open("rb")
    timer = threading.Timer(0.15, fh.close)
    timer.start()
    try:
        relocate.probe(str(folder))  # brief hold: no InUseError
    finally:
        timer.join()
        fh.close()
    assert folder.is_dir() and not Path(str(folder) + relocate.PROBE_SUFFIX).exists()

    monkeypatch.setattr(relocate, "_RENAME_HOLD_WAITS_S", (0.01, 0.02))
    with held.open("rb"), pytest.raises(relocate.InUseError):
        relocate.probe(str(folder))  # persistent hold: still refused, loudly
    assert folder.is_dir() and not Path(str(folder) + relocate.PROBE_SUFFIX).exists()


def test_a_missing_source_or_existing_target_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(relocate.time, "sleep", sleeps.append)
    with pytest.raises(FileNotFoundError):
        relocate._rename(str(tmp_path / "nope"), str(tmp_path / "x"))
    folder, _ = _folder_with_file(tmp_path)
    (tmp_path / "taken").mkdir()
    with pytest.raises(FileExistsError):
        relocate._rename(str(folder), str(tmp_path / "taken"))
    assert sleeps == []


def _hold_after_mkdir(monkeypatch: pytest.MonkeyPatch, release_after_s: float | None) -> list[int]:
    """Right after `_create_junction` makes its folder, open it exclusively (share mode 0), the
    way a scanner looking at a new folder does; release it after `release_after_s` (the caller
    closes the returned handles when None). A real handle, not an injected error."""
    real_mkdir = os.mkdir
    handles: list[int] = []

    def mkdir(path: str, *a: object, **k: object) -> None:
        real_mkdir(path, *a, **k)  # type: ignore[arg-type]
        handle = relocate._kernel32.CreateFileW(
            path, 0x80000000, 0, None, 3, relocate._FILE_FLAG_BACKUP_SEMANTICS, None
        )
        assert handle not in (None, relocate._INVALID_HANDLE)
        if release_after_s is None:
            handles.append(handle)
        else:
            threading.Timer(release_after_s, relocate._kernel32.CloseHandle, [handle]).start()

    monkeypatch.setattr(relocate.os, "mkdir", mkdir)
    return handles


def test_a_junction_waits_out_a_brief_hold_on_its_new_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "f.txt").write_text("kept")
    _hold_after_mkdir(monkeypatch, 0.3)
    relocate._create_junction(str(tmp_path / "link"), str(target))
    assert (tmp_path / "link" / "f.txt").read_text() == "kept"
    assert relocate._is_reparse(str(tmp_path / "link"))


def test_a_junction_still_fails_on_a_persistent_hold_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relocate, "_RENAME_HOLD_WAITS_S", (0.01, 0.02))
    target = tmp_path / "target"
    target.mkdir()
    handles = _hold_after_mkdir(monkeypatch, None)
    try:
        with pytest.raises(OSError, match=r"WinError (32|5)"):
            relocate._create_junction(str(tmp_path / "link"), str(target))
    finally:
        for handle in handles:
            relocate._kernel32.CloseHandle(handle)
    # While held the cleanup rmdir is refused too, which leaves the empty plain folder the
    # journal's recovery already knows (test_relocate_review_b1): never a half-made junction.
    assert not relocate._is_reparse(str(tmp_path / "link"))
    assert list((tmp_path / "link").iterdir()) == []
