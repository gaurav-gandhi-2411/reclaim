from __future__ import annotations

# ADR-0048, now for Undo too: Windows refuses to move a folder while any program has a file in it
# open. A brief hold (a virus scanner) is waited out. A lasting one leaves the item whole in the
# vault, says so, and the next Undo works. The holds are real open handles, no patched rename.
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from reclaim import executor
from reclaim.config import Config
from reclaim.executor import (
    QuarantineManifestEntry,
    RestoreReport,
    append_manifest_entries,
    restore_batch,
)
from reclaim.models import Tier
from reclaim.rename_hold import RENAME_HOLD_WAITS_S
from reclaim.safety import SafetyValidator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows rename semantics")

KINDS = [("agent_artifacts", "agent_scratch"), ("dev_artifacts", "node_modules")]


def _held(tmp_path: Path, name: str, kind: tuple[str, str]) -> Path:
    """Puts a folder `name` with two files into the vault of `tmp_path`; returns one of them."""
    copy = tmp_path / "vault/batch" / name
    (copy / "sub").mkdir(parents=True)
    (copy / "sub/a.bin").write_bytes(b"a" * 100)
    (copy / "b.bin").write_bytes(b"b" * 100)
    entry = QuarantineManifestEntry(
        batch_id="batch_t",
        original_path=tmp_path / "home" / name,
        size_bytes=200,
        is_dir=True,
        category=kind[1],
        category_group=kind[0],
        rationale="t",
        rebuild_instruction="x",
        tier=Tier.B,
        method="vault",
        vault_path=copy,
        retention_days=30,
        quarantined_at=time.time(),
        retention_until=time.time() + 1e6,
    )
    append_manifest_entries(tmp_path / "vault/m.jsonl", [entry])
    return copy / "sub/a.bin"


def _restore(tmp_path: Path) -> RestoreReport:
    return restore_batch(
        "batch_t",
        manifest_path=tmp_path / "vault/m.jsonl",
        vault_dir=tmp_path / "vault",
        safety=SafetyValidator(Config.model_validate({"safety": {"deny": ["Q:/none/*"]}})),
    )


def _whole(folder: Path) -> bool:
    return (folder / "sub/a.bin").read_bytes() == b"a" * 100 and (
        folder / "b.bin"
    ).read_bytes() == b"b" * 100


@pytest.mark.parametrize("kind", KINDS)
def test_undo_waits_out_a_brief_hold(tmp_path: Path, kind: tuple[str, str]) -> None:
    fh = _held(tmp_path, "one", kind).open("rb")
    timer = threading.Timer(0.3, fh.close)
    timer.start()
    try:
        report = _restore(tmp_path)
    finally:
        timer.join()
        fh.close()
    assert (report.files_succeeded, report.files_failed) == (1, 0)
    assert _whole(tmp_path / "home/one")
    assert not (tmp_path / "vault/batch/one").exists()


@pytest.mark.parametrize("kind", KINDS)
def test_a_lasting_hold_leaves_the_folder_whole_in_the_vault(
    tmp_path: Path, kind: tuple[str, str]
) -> None:
    held = _held(tmp_path, "busy", kind)
    _held(tmp_path, "free", kind)
    with held.open("rb"):
        report = _restore(tmp_path)
        assert _whole(tmp_path / "vault/batch/busy")
        assert not (tmp_path / "home/busy").exists()  # no half copy
    assert (report.files_succeeded, report.files_failed) == (1, 1)  # the other one went back
    assert _whole(tmp_path / "home/free")
    (failed,) = [item for item in report.items if not item.succeeded]
    assert failed.error is not None
    for part in ("still safe in the vault", "restore again", "Windows error"):
        assert part in failed.error

    again = _restore(tmp_path)  # the program is closed: the same Undo now finishes the job
    assert again.files_failed == 0
    assert _whole(tmp_path / "home/busy")
    assert not (tmp_path / "vault/batch/busy").exists()


def test_a_batch_behind_one_busy_program_does_not_wait_for_every_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []
    monkeypatch.setattr(executor.time, "sleep", waited.append)
    monkeypatch.setattr(executor, "_RESTORE_HOLD_BUDGET_S", 2 * sum(RENAME_HOLD_WAITS_S) + 0.01)
    handles = [_held(tmp_path, f"n{n}", KINDS[0]).open("rb") for n in range(5)]
    try:
        report = _restore(tmp_path)
    finally:
        for fh in handles:
            fh.close()
    assert report.files_failed == 5
    assert waited == list(RENAME_HOLD_WAITS_S) * 2
    assert all(_whole(tmp_path / f"vault/batch/n{n}") for n in range(5))


def test_something_at_the_old_place_is_not_waited_for_or_overwritten(tmp_path: Path) -> None:
    _held(tmp_path, "taken", KINDS[0])
    (tmp_path / "home/taken").mkdir(parents=True)
    (tmp_path / "home/taken/new.txt").write_bytes(b"new")
    start = time.monotonic()
    report = _restore(tmp_path)
    assert time.monotonic() - start < sum(RENAME_HOLD_WAITS_S)
    assert report.files_failed == 1
    assert (tmp_path / "home/taken/new.txt").read_bytes() == b"new"
    assert _whole(tmp_path / "vault/batch/taken")


def _refuse(
    times: int, code: int, during: Callable[[], None] = lambda: None
) -> Callable[..., None]:
    """An `os.rename` that is refused with a Windows error `times` times, then the real one."""
    real, left = os.rename, [times]

    def rename(src: str, dst: str) -> None:
        if left[0] > 0:
            left[0] -= 1
            during()
            raise OSError(None, "refused", src, code)
        real(src, dst)

    return rename


def test_waits_that_end_well_count_towards_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []
    monkeypatch.setattr(executor.time, "sleep", waited.append)
    monkeypatch.setattr(executor, "_RESTORE_HOLD_BUDGET_S", 0.12)
    for n in range(4):
        _held(tmp_path, f"n{n}", KINDS[0])
    calls: dict[str, int] = {}
    real = os.rename

    def once(src: str, dst: str) -> None:
        calls[src] = calls.get(src, 0) + 1
        if calls[src] == 1:
            raise OSError(None, "refused", src, 5)
        real(src, dst)

    monkeypatch.setattr(executor.os, "rename", once)
    report = _restore(tmp_path)
    assert (report.files_succeeded, report.files_failed) == (2, 2)
    assert waited == [0.05, 0.05]


def test_something_that_appears_at_the_old_place_while_waiting_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _held(tmp_path, "one", KINDS[1])
    new = tmp_path / "home/one"

    def appear() -> None:
        new.mkdir(parents=True, exist_ok=True)
        (new / "new.txt").write_bytes(b"new")

    monkeypatch.setattr(executor.os, "rename", _refuse(1, 5, appear))
    report = _restore(tmp_path)
    assert report.files_failed == 1
    assert [x.name for x in new.iterdir()] == ["new.txt"]
    assert _whole(tmp_path / "vault/batch/one")


def test_it_never_says_safe_in_the_vault_when_the_vault_copy_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _held(tmp_path, "one", KINDS[0])
    monkeypatch.setattr(executor, "_RESTORE_HOLD_BUDGET_S", 0.0)
    real = os.rename

    def moved_but_raised(src: str, dst: str) -> None:
        real(src, dst)
        raise OSError(None, "refused", src, 5)

    monkeypatch.setattr(executor.os, "rename", moved_but_raised)
    (item,) = _restore(tmp_path).items
    assert item.error is not None and "safe in the vault" not in item.error
    assert _whole(tmp_path / "home/one")  # nothing cleaned it up


@pytest.mark.parametrize("held", [False, True])
def test_a_vault_on_another_drive_still_restores_by_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """winerror 17 (not the same drive) is no hold: no waiting, the copy path as before."""
    copy = _held(tmp_path, "one", KINDS[1])
    fh = copy.open("rb") if held else None
    monkeypatch.setattr(executor.os, "rename", _refuse(99, 17))
    try:
        (item,) = _restore(tmp_path).items
    finally:
        if fh is not None:
            fh.close()
    assert _whole(tmp_path / "home/one")
    if held:  # copied, but the vault copy could not be removed: both exist, and it says so
        assert not item.succeeded
        assert item.error is not None and "still safe in the vault" not in item.error
    else:
        assert item.succeeded
        assert not (tmp_path / "vault/batch/one").exists()
