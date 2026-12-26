"""A third party (virus scanner, indexer) briefly holding a file under a folder makes Windows
refuse the folder's rename with ERROR_ACCESS_DENIED; seen on this machine gone within ~50 ms
(ADR-0048). `relocate._rename`
waits such a hold out; one that persists still fails, so a real in-use folder is never hidden.

The hold here is deterministic: a real open handle without FILE_SHARE_DELETE (the Python default),
released from a thread at a chosen moment. No injected errors, no patched os.rename."""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from test_relocate import (  # type: ignore[import-not-found]
    Env,
    _exists,
    _is_link,
    _make_tree,
    _manifest,
    _rename_settled,
    _write,
)

from reclaim import relocate
from reclaim.scanner import long_path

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
    """A missing source / existing target is raised by the FIRST attempt that meets it. The folder
    here was just written, so a scanner may hold it for the first attempt (winerror 5, rightly
    waited out): the assertion is therefore "every wait follows a hold and nothing is tried after
    the 2/183", not "no waits at all", which failed 6 times in 25 local runs for exactly that."""
    events: list[object] = []
    real_once = relocate._rename_once

    def once(src: str, dst: str) -> None:
        try:
            real_once(src, dst)
        except OSError as exc:
            events.append(getattr(exc, "winerror", None))
            raise

    monkeypatch.setattr(relocate, "_rename_once", once)
    monkeypatch.setattr(relocate.time, "sleep", lambda s: events.append(("sleep", s)))
    held = (relocate._ERROR_ACCESS_DENIED, relocate._ERROR_SHARING_VIOLATION)

    with pytest.raises(FileNotFoundError):
        relocate._rename(str(tmp_path / "nope"), str(tmp_path / "x"))
    folder, _ = _folder_with_file(tmp_path)
    (tmp_path / "taken").mkdir()
    with pytest.raises(FileExistsError):
        relocate._rename(str(folder), str(tmp_path / "taken"))

    errors = [e for e in events if not isinstance(e, tuple)]
    assert [e for e in errors if e not in held] == [2, 183]
    for i, event in enumerate(events):
        if isinstance(event, tuple):  # a wait: only ever right after a hold
            assert events[i - 1] in held
        elif event not in held:  # a 2/183: raised at once, nothing after it in that call
            assert i + 1 == len(events) or not isinstance(events[i + 1], tuple)
    assert (tmp_path / "taken").is_dir()
    assert list((tmp_path / "taken").iterdir()) == []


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
        with pytest.raises(OSError, match=r"WinError (32|5)") as info:
            relocate._create_junction(str(tmp_path / "link"), str(target))
    finally:
        for handle in handles:
            relocate._kernel32.CloseHandle(handle)
    # The error raised is the open's own, not the cleanup's: the refused rmdir rides along as
    # a note instead of replacing it.
    assert any("could not be removed either" in n for n in getattr(info.value, "__notes__", []))
    # While held the cleanup rmdir is refused too, which leaves the empty plain folder the
    # journal's recovery already knows (test_relocate_review_b1): never a half-made junction.
    assert not relocate._is_reparse(str(tmp_path / "link"))
    assert list((tmp_path / "link").iterdir()) == []


def test_rename_back_waits_out_a_hold_once_not_once_per_try(tmp_path: Path) -> None:
    """`_rename_back` used to retry `_rename` (which already waits out a hold) 5 times, so a
    persistent hold left the folder renamed for ~8.6 s (data-safety pass on #261). The hold is
    now waited out once: the error comes after about the hold window, and nothing moved."""
    folder, held = _folder_with_file(tmp_path)
    window = sum(relocate._RENAME_HOLD_WAITS_S)
    started = time.monotonic()
    with held.open("rb"), pytest.raises(OSError) as info:
        relocate._rename_back(str(folder), str(tmp_path / "back"))
    elapsed = time.monotonic() - started
    assert relocate._is_hold(info.value)
    # Lower bound with slack for Windows' ~15.6 ms timer (1.55 s of sleeps measured 1.547 s once);
    # the upper bound is the point: not the 5x-multiplied ~8.6 s.
    assert 0.8 * window <= elapsed < window + 1.0
    assert folder.is_dir()
    assert not (tmp_path / "back").exists()


def test_rename_back_still_retries_an_error_that_is_not_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[str] = []

    def once(src: str, dst: str) -> None:
        attempts.append(src)
        if len(attempts) < 3:
            raise OSError(22, "transient")  # no winerror: not a hold
        Path(src).rename(dst)

    monkeypatch.setattr(relocate, "_rename_once", once)
    monkeypatch.setattr(relocate.time, "sleep", lambda _s: None)
    folder, _ = _folder_with_file(tmp_path)
    relocate._rename_back(str(folder), str(tmp_path / "back"))
    assert len(attempts) == 3
    assert (tmp_path / "back" / "sub" / "held.bin").is_file()


class _OpenFailsWith:
    """`relocate._kernel32` whose CreateFileW fails with a chosen Win32 error; everything else is
    the real kernel32. Windows gives no way to make a just-made folder's open fail with, say,
    ERROR_FILE_NOT_FOUND on demand, so this one test injects the error code."""

    def __init__(self, real: object, code: int) -> None:
        self._real = real
        self._code = code
        self.calls = 0

    def CreateFileW(self, *_args: object) -> int:
        self.calls += 1
        ctypes.set_last_error(self._code)
        return relocate._INVALID_HANDLE  # type: ignore[no-any-return]

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


@pytest.mark.parametrize("code", [2, 3, 1314])
def test_a_junction_open_failing_for_another_reason_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """Only a hold (5/32) is waited out: any other failure of the open raises at once, with its
    own code, and the empty folder is removed."""
    fake = _OpenFailsWith(relocate._kernel32, code)
    monkeypatch.setattr(relocate, "_kernel32", fake)
    sleeps: list[float] = []
    monkeypatch.setattr(relocate.time, "sleep", sleeps.append)
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(OSError) as info:
        relocate._create_junction(str(tmp_path / "link"), str(target))
    assert info.value.winerror == code
    assert fake.calls == 1
    assert sleeps == []
    assert not (tmp_path / "link").exists()


def _hold_file(path: Path) -> int:
    """Open one file with share mode 0: until it is closed, Windows refuses to rename any folder
    above it. A real handle, not an injected error."""
    handle = relocate._kernel32.CreateFileW(long_path(path), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    return int(handle)


def _release(handles: list[int]) -> None:
    while handles:
        relocate._kernel32.CloseHandle(handles.pop())


@pytest.fixture
def held_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    e = Env(tmp_path)
    d_key = relocate._key(e.d)
    monkeypatch.setattr(
        relocate, "_volume_serial", lambda p: 2 if relocate._key(p).startswith(d_key) else 1
    )
    monkeypatch.setattr(relocate, "_RENAME_HOLD_WAITS_S", (0.05, 0.1))
    _make_tree(e.source)
    return e


def test_a_hold_that_outlasts_the_window_rolls_the_move_back_whole(held_env: Env) -> None:
    """The copy is verified, then a program opens a file and keeps it open past every retry:
    the move is rolled back completely, says so, and the same move works once it lets go."""
    e, handles = held_env, []
    before = _manifest(e.source)

    def hold(name: str) -> None:
        if name == "after_verify":
            handles.append(_hold_file(e.source / "sub" / "b.txt"))

    try:
        with pytest.raises(relocate.RelocateError, match=r"rolled back.*in(to)? use"):
            e.move(checkpoint=hold)
        assert handles, "the hold was never taken: the test proved nothing"
        assert relocate.Journal.load(e.journal_path()).stage == relocate.Stage.ROLLED_BACK
        assert not _is_link(e.source) and not _exists(e.target)
        assert not _exists(str(e.source) + relocate.MOVED_SUFFIX)
        assert not _exists(str(e.source) + relocate.PROBE_SUFFIX)
    finally:
        _release(handles)
    assert _manifest(e.source) == before
    e.move()
    assert _is_link(e.source) and _manifest(e.target) == before


def test_a_hold_at_the_last_rename_of_a_rollback_keeps_the_folder_reachable(
    held_env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The junction is already gone when the restored folder cannot be renamed into place: the
    junction comes back, nothing changes on either side, and a second rollback finishes."""
    e, handles = held_env, []
    e.move()
    _write(e.source / "new.txt", b"written after the move")
    before, old = _manifest(e.target), _manifest(str(e.source) + relocate.MOVED_SUFFIX)
    real = relocate._repair_from_old_copy

    def repair(journal: relocate.Journal, restore: str) -> list[str]:
        out = real(journal, restore)
        handles.append(_hold_file(Path(restore) / "sub" / "b.txt"))
        return out

    try:
        with monkeypatch.context() as m:
            m.setattr(relocate, "_repair_from_old_copy", repair)
            with pytest.raises(relocate.RelocateError, match="nothing is lost"):
                relocate.rollback(e.journal_path())
        assert handles, "the hold was never taken: the test proved nothing"
        assert _is_link(e.source) and _manifest(e.target) == before
        assert _manifest(str(e.source) + relocate.MOVED_SUFFIX) == old
    finally:
        _release(handles)
    relocate.rollback(e.journal_path())
    assert not _is_link(e.source) and _manifest(e.source) == before


def test_the_tests_own_rename_waits_for_a_hold_and_still_raises_a_real_error(
    tmp_path: Path,
) -> None:
    folder, held = _folder_with_file(tmp_path)
    fh = held.open("rb")
    timer = threading.Timer(0.3, fh.close)
    timer.start()
    try:
        _rename_settled(str(folder), str(tmp_path / "moved"))
    finally:
        timer.join()
        fh.close()
    assert (tmp_path / "moved" / "sub" / "held.bin").is_file()
    start = time.monotonic()
    with pytest.raises(FileNotFoundError):
        _rename_settled(str(folder), str(tmp_path / "again"))
    assert time.monotonic() - start < 5
    with (tmp_path / "moved" / "sub" / "held.bin").open("rb"), pytest.raises(PermissionError):
        _rename_settled(str(tmp_path / "moved"), str(tmp_path / "x"), timeout_s=0.2)


def test_saving_the_journal_waits_out_a_brief_hold(tmp_path: Path) -> None:
    """A busy machine failed five moves here: a scanner held the journal for a moment and the save
    gave up at once, which rolled the whole move back."""
    path = tmp_path / "relocate-abc.json"
    path.write_text("old")
    tmp = tmp_path / "relocate-abc.json.tmp"
    tmp.write_text("new")
    fh = path.open("rb")  # Python opens without delete sharing, as the scanner did
    timer = threading.Timer(0.3, fh.close)
    timer.start()
    try:
        relocate._replace_file(str(tmp), str(path))
    finally:
        timer.join()
        fh.close()
    assert path.read_text() == "new" and not tmp.exists()


def test_a_journal_that_stays_held_is_reported_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relocate, "_RENAME_HOLD_WAITS_S", (0.01, 0.02))
    path = tmp_path / "relocate-abc.json"
    path.write_text("old")
    tmp = tmp_path / "relocate-abc.json.tmp"
    tmp.write_text("new")
    with path.open("rb"), pytest.raises(OSError) as info:
        relocate._replace_file(str(tmp), str(path))
    assert info.value.winerror in (5, 32)
    assert path.read_text() == "old"


def test_a_missing_temp_file_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    monkeypatch.setattr(relocate.time, "sleep", waits.append)
    with pytest.raises(FileNotFoundError):
        relocate._replace_file(str(tmp_path / "none.tmp"), str(tmp_path / "x.json"))
    assert waits == []
