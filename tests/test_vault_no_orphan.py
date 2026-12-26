from __future__ import annotations

# ADR-0047 addendum: a failed vault move leaves no orphan copy in the vault and never loses data.
# Every fixture is a REAL file under pytest's tmp dir (the conftest redirects every profile root);
# every failure is forced by a real held handle (a Python `open` has no FILE_SHARE_DELETE, so the
# OS refuses the rename and the delete) or by a real handle on the vault copy. Nothing mocks the
# filesystem except the one stat-error probe for the completeness check.
import ctypes
import hashlib
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest
from test_delete_postcondition import (
    _apply,
    _candidate,
    _held_open,
    _make_file,
    _present,
    _safety,
    _vault_files,
    _x,
)

import reclaim.executor as executor_module
import reclaim.recovery as recovery_module
from reclaim import cli, fsverify
from reclaim.executor import SourceStillPresentError, read_manifest_entries, restore_batch
from reclaim.recovery import kept_vault_copies

_NAMES = ["a.bin", "held.bin", "sub/b.bin", "sub/deep/c.txt", "d.bin", "e.bin", "f.bin"]


def _make_tree(root: Path, names: list[str] = _NAMES) -> dict[str, str]:
    """Deterministic content (distinct per file); returns {relative path: sha256}."""
    for i, name in enumerate(names):
        _make_file(root / name, 1000 + 37 * i)
        with open(_x(root / name), "wb") as fh:  # noqa: PTH123
            fh.write(bytes([i + 1]) * (1000 + 37 * i))
    return _hashes(root)


def _hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not _present(root):
        return out
    for dirpath, _dirs, files in os.walk(_x(root)):
        for name in files:
            full = os.path.join(dirpath, name)  # noqa: PTH118
            with open(full, "rb") as fh:  # noqa: PTH123
                digest = hashlib.sha256(fh.read()).hexdigest()
            out[os.path.relpath(full, _x(root))] = digest
    return out


def _skip_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executor_module, "_preflight_skip_reason", lambda *a, **k: None)


def _vault_hashes(report_item: Any, tmp_path: Path) -> dict[str, str]:
    """Hashes of every file under the item's vault copy (dir) or of the file itself."""
    vault_path = report_item.vault_path
    if vault_path is None:
        return {}
    if os.path.isdir(_x(vault_path)):  # noqa: PTH112
        return _hashes(vault_path)
    return {".": hashlib.sha256(Path(_x(vault_path)).read_bytes()).hexdigest()}


# --- e4: a held FILE; the late source removal fails ---------------------------------------------


def test_e4_held_file_late_move_leaves_no_vault_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    target = _make_file(tmp_path / "src" / "victim.bin", 20000)
    before = hashlib.sha256(Path(_x(target)).read_bytes()).hexdigest()
    with _held_open(target):
        report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is None and report.bytes_moved == 0
    assert _vault_files(tmp_path) == [], "no orphan copy, not even an empty batch directory"
    assert hashlib.sha256(Path(_x(target)).read_bytes()).hexdigest() == before
    assert [e.phase for e in read_manifest_entries(tmp_path / "manifest.jsonl")] == [
        "intent",
        "aborted",
    ]
    assert kept_vault_copies(tmp_path / "manifest.jsonl") == ()


# --- f5: a held file inside a DIR that stops rmtree at its very first entry ---------------------


def test_f5_held_first_file_in_dir_leaves_no_vault_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    assert len(before) == 7
    with _held_open(top / "sub" / "deep" / "c.txt"):  # rmtree enters sub/deep first: fails at once
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is None
    assert _vault_files(tmp_path) == []
    assert _hashes(top) == before, "the original is intact and byte-identical"
    assert [e.phase for e in read_manifest_entries(tmp_path / "manifest.jsonl")] == [
        "intent",
        "aborted",
    ]


# --- partial source removal: the vault copy is the only copy of the removed files ---------------


def test_partial_source_removal_keeps_vault_copy_and_every_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    with _held_open(top / "held.bin"):  # a.bin goes first, then held.bin stops rmtree midway
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )

    item = report.items[0]
    after_source = _hashes(top)
    assert 0 < len(after_source) < len(before), "the removal really stopped part-way"
    assert item.succeeded is False and item.vault_path is not None
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"]
    union = {**_vault_hashes(item, tmp_path), **after_source}
    assert union == before, "every byte survives in source U vault"
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "differs"


# --- a redundant copy that cannot be removed is listed, never silent ----------------------------


@contextmanager
def _hold_vault_copy_file(holds: list[Any]) -> Iterator[None]:
    try:
        yield
    finally:
        for fh in holds:
            fh.close()


def _copy_then_hold(holds: list[Any], *, raise_still_present: bool) -> Any:
    """A `_atomic_move` stand-in: a real copy into the vault, a REAL handle on one vault file
    (so removing the copy later fails with WinError 32), then either a normal return (source left
    in place: postcondition path) or `SourceStillPresentError` (exception path)."""

    def move(src: Path, dst: Path, *, is_dir: bool, **_k: object) -> None:
        os.makedirs(os.path.dirname(_x(dst)), exist_ok=True)  # noqa: PTH103, PTH120
        if is_dir:
            shutil.copytree(_x(src), _x(dst))
            held = os.path.join(_x(dst), "held.bin")  # noqa: PTH118
        else:
            shutil.copy2(_x(src), _x(dst))
            held = _x(dst)
        holds.append(open(held, "rb"))  # noqa: PTH123, SIM115
        if raise_still_present:
            raise _tagged(SourceStillPresentError("source could not be removed"))

    return move


def _tagged(exc: BaseException) -> BaseException:
    """What the real copy fallback of `_atomic_move` does: the positive "a copy was made" fact."""
    executor_module.mark_vault_copy_made(exc)
    return exc


@pytest.mark.parametrize("is_dir", [True, False])
def test_redundant_copy_that_cannot_be_removed_is_needs_review_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_dir: bool
) -> None:
    raise_still_present = True
    _skip_preflight(monkeypatch)
    if is_dir:
        target = tmp_path / "src" / "folder"
        before = _make_tree(target)
    else:
        target = _make_file(tmp_path / "src" / "held.bin", 5000)
        before = _hashes(target.parent)
    holds: list[Any] = []
    monkeypatch.setattr(
        executor_module,
        "_atomic_move",
        _copy_then_hold(holds, raise_still_present=raise_still_present),
    )
    with _hold_vault_copy_file(holds):
        report = _apply(
            tmp_path, [_candidate(target, is_dir=is_dir, size_bytes=5000, retention_days=30)]
        )

        item = report.items[0]
        assert item.succeeded is False and item.vault_path is not None
        assert item.error is not None
        assert "redundant" in item.error and "could not be removed" in item.error
        assert _present(item.vault_path), "the copy is still there, so something must list it"
        entries = read_manifest_entries(tmp_path / "manifest.jsonl")
        assert [e.phase for e in entries] == ["intent", "needs_review"]
        assert entries[-1].vault_path == item.vault_path
        assert "redundant" in str(entries[-1].model_extra["failure_reason"])  # type: ignore[index]
        kept = kept_vault_copies(tmp_path / "manifest.jsonl")
        assert len(kept) == 1 and kept[0].vault_path == item.vault_path
        assert kept[0].original_state == "matches"
    after = _hashes(target if is_dir else target.parent)
    assert after == before, "the original is untouched"


# --- the removal never leaves the item's own vault destination ----------------------------------


def test_discard_refuses_a_path_outside_the_vault_root(tmp_path: Path) -> None:
    vault_root = _make_file(tmp_path / "vault" / "x.bin", 1).parent
    outside = _make_file(tmp_path / "elsewhere" / "precious.bin", 77)

    problem = executor_module._discard_redundant_vault_copy(outside, vault_root)

    assert problem is not None and "not inside the vault" in problem
    assert _present(outside)
    # The vault root itself is never "inside" itself either.
    assert executor_module._discard_redundant_vault_copy(vault_root, vault_root) is not None
    assert _present(vault_root)


def _make_junction(link: Path, target: Path) -> None:
    result = subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        pytest.skip("could not create an NTFS junction")


def test_discard_never_follows_a_junction_inside_the_copy(tmp_path: Path) -> None:
    vault_root = tmp_path / "vault"
    copy = _make_file(vault_root / "batch" / "item" / "f.bin", 10).parent
    precious = _make_file(tmp_path / "outside" / "precious.bin", 99)
    _make_junction(copy / "link", precious.parent)

    executor_module._discard_redundant_vault_copy(copy, vault_root)

    assert _present(precious), "a junction is removed as an entry; its target is never entered"


def test_a_junction_in_the_source_or_copy_is_never_redundant(tmp_path: Path) -> None:
    src = _make_file(tmp_path / "src" / "f.bin", 10).parent
    copy = _make_file(tmp_path / "copy" / "f.bin", 10).parent
    assert fsverify.copy_is_redundant(src, copy)
    other = _make_file(tmp_path / "other" / "x.bin", 1).parent
    _make_junction(copy / "link", other)
    _make_junction(src / "link", other)

    assert not fsverify.copy_is_redundant(src, copy), "fail closed on a reparse point"
    listing = fsverify.tree_listing(src)
    assert listing is not None and listing["link"][0] == "reparse"


# --- the completeness check itself (unit level, real files) -------------------------------------


def test_copy_is_redundant_requires_same_paths_and_sizes_not_just_counts(tmp_path: Path) -> None:
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    for root in (src, copy):
        _make_file(root / "a.bin", 10)
        _make_file(root / "b.bin", 20)
    assert fsverify.copy_is_redundant(src, copy)

    # Same COUNT, different NAME: the source lost b.bin and gained c.bin.
    os.unlink(_x(src / "b.bin"))  # noqa: PTH108
    _make_file(src / "c.bin", 20)
    assert not fsverify.copy_is_redundant(src, copy)

    # Same count and names, different SIZE.
    os.unlink(_x(src / "c.bin"))  # noqa: PTH108
    _make_file(src / "b.bin", 21)
    assert not fsverify.copy_is_redundant(src, copy)


def test_copy_is_redundant_exact_versus_subset(tmp_path: Path) -> None:
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    _make_file(src / "a.bin", 10)
    _make_file(src / "b.bin", 20)
    _make_file(copy / "a.bin", 10)  # a partial copy: b.bin never arrived
    assert not fsverify.copy_is_redundant(src, copy, exact=True)
    assert fsverify.copy_is_redundant(src, copy, exact=False)
    _make_file(copy / "z.bin", 5)  # the copy holds something the source lacks: never redundant
    assert not fsverify.copy_is_redundant(src, copy, exact=False)


def test_copy_is_redundant_fails_closed_on_a_missing_source_or_copy(tmp_path: Path) -> None:
    copy = _make_file(tmp_path / "copy" / "a.bin", 10).parent
    assert not fsverify.copy_is_redundant(tmp_path / "gone", copy)
    assert not fsverify.copy_is_redundant(copy, tmp_path / "gone")


def test_copy_is_redundant_fails_closed_when_one_entry_cannot_be_statted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    for root in (src, copy):
        _make_file(root / "a.bin", 10)
        _make_file(root / "b.bin", 20)
    assert fsverify.copy_is_redundant(src, copy)

    real_scandir = os.scandir

    class _Entry:
        def __init__(self, entry: os.DirEntry[str]) -> None:
            self._entry = entry
            self.name = entry.name
            self.path = entry.path

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            if self.name == "b.bin" and "\\src\\" in self.path:
                raise PermissionError("denied")
            return self._entry.stat(follow_symlinks=follow_symlinks)

    class _Scan:
        def __init__(self, path: str) -> None:
            self._scan = real_scandir(path)

        def __enter__(self) -> Iterator[_Entry]:
            return (_Entry(e) for e in self._scan.__enter__())

        def __exit__(self, *exc: object) -> None:
            self._scan.__exit__(*exc)

    monkeypatch.setattr(fsverify.os, "scandir", _Scan)
    assert fsverify.tree_listing(src) is None
    assert not fsverify.copy_is_redundant(src, copy), "an unreadable entry means not redundant"


# --- `reclaim recover`: both cases, exit code, nothing deleted ----------------------------------


def _run_recover(tmp_path: Path, *extra: str) -> int:
    return cli.main(
        [
            "recover",
            "--manifest",
            str(tmp_path / "manifest.jsonl"),
            "--vault-dir",
            str(tmp_path / "vault"),
            "--compare-all",  # plain `recover` no longer reads content; these assert the compare
            *extra,
        ]
    )


def _kept_partial_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Path, dict[str, str]]:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    with _held_open(top / "held.bin"):
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )
    return report.items[0], top, before


@pytest.mark.parametrize("apply_flag", [[], ["--apply"]])
def test_recover_reports_original_gone_as_the_only_copy_and_deletes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    apply_flag: list[str],
) -> None:
    item, top, before = _kept_partial_dir(tmp_path, monkeypatch)
    shutil.rmtree(_x(top))  # the original is now gone: the vault copy is the ONLY copy
    vault_before = _vault_hashes(item, tmp_path)
    assert vault_before and set(vault_before) <= set(before)

    code = _run_recover(tmp_path, *apply_flag)

    out = capsys.readouterr()
    assert code == 1, "exit 1 is deliberate: a kept copy always needs a person"
    assert "KEPT_VAULT_COPY [missing]" in out.out
    assert "ONLY copy" in out.out and "never delete it blindly" in out.out
    assert "deliberate" in out.err
    assert _vault_hashes(item, tmp_path) == vault_before, "recover deletes nothing"
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "missing"


@pytest.mark.parametrize("apply_flag", [[], ["--apply"]])
def test_recover_reports_original_present_and_identical_as_two_copies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    apply_flag: list[str],
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    holds: list[Any] = []
    monkeypatch.setattr(
        executor_module, "_atomic_move", _copy_then_hold(holds, raise_still_present=True)
    )
    with _hold_vault_copy_file(holds):
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )
    item = report.items[0]
    assert item.vault_path is not None

    code = _run_recover(tmp_path, *apply_flag)

    out = capsys.readouterr()
    assert code == 1
    assert "KEPT_VAULT_COPY [matches]" in out.out
    assert "the vault copy is redundant" in out.out
    assert "delete the VAULT copy, never the original" in out.out
    assert _hashes(top) == before, "recover deletes nothing from the original"
    assert _present(item.vault_path), "recover deletes nothing from the vault"


def test_recover_exits_zero_when_a_failed_move_left_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _skip_preflight(monkeypatch)
    target = _make_file(tmp_path / "src" / "victim.bin", 4000)
    with _held_open(target):
        _apply(tmp_path, [_candidate(target, retention_days=30)])

    assert _run_recover(tmp_path) == 0
    assert "KEPT_VAULT_COPY" not in capsys.readouterr().out


# =================================================================================================
# Data-safety review rework (ADR-0047 addendum). The first version of this fix decided "redundant"
# from kind+size and let the rename and postcondition paths discard. Each test below is a probe of
# that review: base passed it, the first fix lost data. Real files, real held handles, real
# junctions, every root under tmp_path.
# =================================================================================================

_REAL_ATOMIC_MOVE = executor_module._atomic_move
_REAL_REMOVE_AFTER_COPY = executor_module._remove_source_after_copy
_DIFFERENT = b"\xee"


def _name_size(name: str) -> int:
    return 1000 + 37 * _NAMES.index(name)


def _recreate_same_size_other_bytes(root: Path, names: list[str]) -> None:
    """What an app does: the same names at the same sizes, DIFFERENT content."""
    for name in names:
        os.makedirs(os.path.dirname(_x(root / name)), exist_ok=True)  # noqa: PTH103, PTH120
        with open(_x(root / name), "wb") as fh:  # noqa: PTH123
            fh.write(_DIFFERENT * _name_size(name))


def _manifest_phases(tmp_path: Path) -> list[str]:
    return [e.phase for e in read_manifest_entries(tmp_path / "manifest.jsonl")]


# --- p1: a REAL rename into the vault, then the app recreates the source


def test_p1_same_size_recreation_after_a_real_rename_keeps_the_original_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)

    def rename_then_recreate(src: Path, dst: Path, *, is_dir: bool, **kw: Any) -> None:
        _REAL_ATOMIC_MOVE(src, dst, is_dir=is_dir, **kw)
        assert not _present(src), "a real same-volume rename took the source away"
        _recreate_same_size_other_bytes(src, _NAMES)

    monkeypatch.setattr(executor_module, "_atomic_move", rename_then_recreate)
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _vault_hashes(item, tmp_path) == before, "the vault entry IS the original: untouched"
    recreated = _hashes(top)
    assert set(recreated) == set(before) and recreated != before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "differs"


def test_p1_same_size_recreation_after_a_real_rename_keeps_the_original_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    target = _make_file(tmp_path / "src" / "one.bin", 5000)
    with open(_x(target), "wb") as fh:  # noqa: PTH123
        fh.write(bytes(range(256)) * 19 + bytes(136))
    before = hashlib.sha256(Path(_x(target)).read_bytes()).hexdigest()
    size = target.stat().st_size

    def rename_then_recreate(src: Path, dst: Path, *, is_dir: bool, **kw: Any) -> None:
        _REAL_ATOMIC_MOVE(src, dst, is_dir=is_dir, **kw)
        with open(_x(src), "wb") as fh:  # noqa: PTH123
            fh.write(_DIFFERENT * size)

    monkeypatch.setattr(executor_module, "_atomic_move", rename_then_recreate)
    report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert hashlib.sha256(Path(_x(item.vault_path)).read_bytes()).hexdigest() == before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "differs"


def test_a_rename_that_returns_with_the_source_back_never_discards_even_if_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Design A: on the postcondition path nothing is discarded, however identical it looks."""
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)

    def rename_then_restore_identical(src: Path, dst: Path, *, is_dir: bool, **kw: Any) -> None:
        _REAL_ATOMIC_MOVE(src, dst, is_dir=is_dir, **kw)
        shutil.copytree(_x(dst), _x(src))

    monkeypatch.setattr(executor_module, "_atomic_move", rename_then_restore_identical)
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _vault_hashes(item, tmp_path) == before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


# --- p2: a partial removal, then the app recreates a removed file at the same size ----------------


def test_p2_partial_removal_then_same_size_recreation_keeps_the_removed_files_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    # Two files, so the removal takes exactly a.bin and then stops at the held one: the source is
    # whole again (same names, same sizes) once a.bin is recreated, the review's exact probe.
    before = _make_tree(top, ["a.bin", "held.bin"])

    def remove_then_recreate(src: Path, dst: Path, long_src: str, *, is_dir: bool) -> None:
        try:
            _REAL_REMOVE_AFTER_COPY(src, dst, long_src, is_dir=is_dir)
        except SourceStillPresentError:
            assert not _present(top / "a.bin"), "the removal really took a.bin first"
            _recreate_same_size_other_bytes(top, ["a.bin"])
            raise

    monkeypatch.setattr(executor_module, "_remove_source_after_copy", remove_then_recreate)
    with _held_open(top / "held.bin"):
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None, "the copy is kept"
    vault = _vault_hashes(item, tmp_path)
    assert vault == before, "a.bin's ORIGINAL bytes survive in the vault copy"
    assert _hashes(top)["a.bin"] != before["a.bin"]
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


def test_p2_file_rewritten_in_place_at_the_same_size_keeps_the_vault_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    target = _make_file(tmp_path / "src" / "one.bin", 5000)
    with open(_x(target), "wb") as fh:  # noqa: PTH123
        fh.write(bytes(range(256)) * 19 + bytes(136))
    before = hashlib.sha256(Path(_x(target)).read_bytes()).hexdigest()

    def rewrite_then_remove(src: Path, dst: Path, long_src: str, *, is_dir: bool) -> None:
        with open(long_src, "r+b") as fh:  # noqa: PTH123 -- the held handle shares write access
            fh.write(_DIFFERENT * 5000)
        _REAL_REMOVE_AFTER_COPY(src, dst, long_src, is_dir=is_dir)

    monkeypatch.setattr(executor_module, "_remove_source_after_copy", rewrite_then_remove)
    with _held_open(target):
        report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert hashlib.sha256(Path(_x(item.vault_path)).read_bytes()).hexdigest() == before
    assert hashlib.sha256(Path(_x(target)).read_bytes()).hexdigest() != before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


# --- p8: a transient "unknown" of the vault entry


def test_p8_unknown_vault_entry_after_partial_removal_is_needs_review_and_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    unknown = {"on": False}
    real_state = executor_module.entry_state

    def flaky_state(path: Any) -> Any:
        if unknown["on"] and "\\vault\\" in os.fspath(path):
            return "unknown"
        return real_state(path)

    def remove_then_go_unknown(src: Path, dst: Path, long_src: str, *, is_dir: bool) -> None:
        try:
            _REAL_REMOVE_AFTER_COPY(src, dst, long_src, is_dir=is_dir)
        except SourceStillPresentError:
            unknown["on"] = True
            raise

    monkeypatch.setattr(executor_module, "entry_state", flaky_state)
    monkeypatch.setattr(executor_module, "_remove_source_after_copy", remove_then_go_unknown)
    with _held_open(top / "held.bin"):
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )
    unknown["on"] = False

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"], "never `aborted`"
    assert entries[-1].vault_path == item.vault_path
    assert {**_vault_hashes(item, tmp_path), **_hashes(top)} == before
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].vault_path == item.vault_path

    assert _run_recover(tmp_path) == 1
    assert "KEPT_VAULT_COPY" in capsys.readouterr().out


# --- the "a copy was made" fact comes from `_atomic_move`, never from inference


def test_untagged_failure_never_discards_even_when_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    monkeypatch.setattr(
        executor_module,
        "_atomic_move",
        _copy_then_raise(SourceStillPresentError("not tagged: no positive copy fact")),
    )
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _vault_hashes(item, tmp_path) == before and _hashes(top) == before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


def _copy_then_raise(
    exc: BaseException,
    *,
    only: list[str] | None = None,
    after: Any = None,
) -> Any:
    """A `_atomic_move` stand-in: a real copy (all of the item, or just `only` for a copy that
    failed midway) into the vault, an optional change to the source, then `exc`."""

    def move(src: Path, dst: Path, *, is_dir: bool, **_k: object) -> None:
        os.makedirs(os.path.dirname(_x(dst)), exist_ok=True)  # noqa: PTH103, PTH120
        if not is_dir:
            shutil.copy2(_x(src), _x(dst))
        elif only is None:
            shutil.copytree(_x(src), _x(dst))
        else:
            for name in only:
                os.makedirs(os.path.dirname(_x(dst / name)), exist_ok=True)  # noqa: PTH103, PTH120
                shutil.copy2(_x(src / name), _x(dst / name))
        if after is not None:
            after(src)
        raise exc

    return move


def test_exact_mode_keeps_a_copy_when_the_source_gained_a_file_at_apply_batch_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills "exact=False always": after a VERIFIED-whole copy the source holds a file the copy
    lacks, so the pair is not the same tree and nothing is discarded."""
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    monkeypatch.setattr(
        executor_module,
        "_atomic_move",
        _copy_then_raise(
            _tagged(SourceStillPresentError("removal failed")),
            after=lambda src: _make_file(src / "gained.bin", 5),
        ),
    )
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _vault_hashes(item, tmp_path) == before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


def test_subset_mode_discards_a_partial_copy_of_a_whole_source_at_apply_batch_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills "exact always": a copy that failed midway (cleanup incomplete) leaves SOME files; the
    source is whole, every vault file is byte-identical to it, so the debris is removed."""
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    monkeypatch.setattr(
        executor_module,
        "_atomic_move",
        _copy_then_raise(
            _tagged(OSError("disk full midway")), only=["a.bin", "sub/b.bin", "sub/deep/c.txt"]
        ),
    )
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is None
    assert _vault_files(tmp_path) == [], "no orphan, not even an empty batch directory"
    assert _hashes(top) == before
    assert _manifest_phases(tmp_path) == ["intent", "aborted"]


def test_subset_mode_still_keeps_a_partial_copy_whose_file_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    _make_tree(top)

    def change_a(src: Path) -> None:
        _recreate_same_size_other_bytes(src, ["a.bin"])

    monkeypatch.setattr(
        executor_module,
        "_atomic_move",
        _copy_then_raise(_tagged(OSError("midway")), only=["a.bin"], after=change_a),
    )
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


# --- a source root that is a junction is never compared as if it were the tree --------------------


def test_a_junction_as_the_source_root_is_never_redundant(tmp_path: Path) -> None:
    real = _make_file(tmp_path / "real" / "a.bin", 10).parent
    copy = _make_file(tmp_path / "copy" / "a.bin", 10).parent
    assert fsverify.copy_is_redundant(real, copy)
    link = tmp_path / "link"
    _make_junction(link, real)

    listing = fsverify.tree_listing(link)
    assert listing is not None and listing["."][0] == "reparse", "not entered, not read through"
    assert not fsverify.copy_is_redundant(link, copy)
    assert not fsverify.copy_is_redundant(copy, link)


def test_a_junction_source_root_keeps_the_vault_copy_at_apply_batch_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    real = tmp_path / "real"
    before = _make_tree(real)
    link = tmp_path / "src" / "link"
    os.makedirs(_x(link.parent), exist_ok=True)  # noqa: PTH103
    _make_junction(link, real)
    monkeypatch.setattr(
        executor_module,
        "_atomic_move",
        _copy_then_raise(_tagged(SourceStillPresentError("removal failed"))),
    )
    report = _apply(tmp_path, [_candidate(link, is_dir=True, size_bytes=9000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None, "kept: never judged redundant"
    assert _vault_hashes(item, tmp_path) == before and _hashes(real) == before
    assert _manifest_phases(tmp_path) == ["intent", "needs_review"]


# --- a batch parent shared with an already-vaulted sibling


def test_discarding_a_redundant_copy_never_touches_a_vaulted_sibling_in_the_same_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    sibling = _make_file(tmp_path / "src" / "sibling.bin", 3000)
    with open(_x(sibling), "wb") as fh:  # noqa: PTH123
        fh.write(bytes(range(256)) * 11 + bytes(184))
    sibling_hash = hashlib.sha256(Path(_x(sibling)).read_bytes()).hexdigest()
    held = _make_file(tmp_path / "src" / "held.bin", 4000)
    with _held_open(held):
        report = _apply(
            tmp_path,
            [_candidate(sibling, retention_days=30), _candidate(held, retention_days=30)],
        )

    sib_item, held_item = report.items
    assert sib_item.succeeded is True and sib_item.vault_path is not None
    assert held_item.succeeded is False and held_item.vault_path is None
    assert hashlib.sha256(Path(_x(sib_item.vault_path)).read_bytes()).hexdigest() == sibling_hash
    assert _vault_files(tmp_path) == sorted(
        [os.path.dirname(_x(sib_item.vault_path)), _x(sib_item.vault_path)]  # noqa: PTH120
    ), "only the sibling's copy and the shared batch directory remain"


# --- content, not size


def test_equal_sizes_with_different_content_is_not_redundant(tmp_path: Path) -> None:
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    for root in (src, copy):
        _make_file(root / "a.bin", 10)
        _make_file(root / "sub" / "b.bin", 20)
    assert fsverify.copy_is_redundant(src, copy)
    with open(_x(copy / "sub" / "b.bin"), "wb") as fh:  # noqa: PTH123
        fh.write(b"x" * 19 + b"y")  # one byte differs, same size
    assert not fsverify.copy_is_redundant(src, copy, exact=True)
    assert not fsverify.copy_is_redundant(src, copy, exact=False)


def test_a_difference_beyond_the_first_hash_chunk_is_found(tmp_path: Path) -> None:
    big = 3 * 1024 * 1024 + 5
    for root in ("src", "copy"):
        _make_file(tmp_path / root / "big.bin", big)
    assert fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")
    with open(_x(tmp_path / "copy" / "big.bin"), "r+b") as fh:  # noqa: PTH123
        fh.seek(big - 1)
        fh.write(b"y")
    assert not fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")


def test_a_kind_mismatch_is_not_redundant(tmp_path: Path) -> None:
    _make_file(tmp_path / "src" / "x", 10)
    _make_file(tmp_path / "copy" / "x" / "inner.bin", 10)
    assert not fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy", exact=False)


def test_empty_directories_are_compared_by_structure(tmp_path: Path) -> None:
    for root in ("src", "copy"):
        _make_file(tmp_path / root / "a.bin", 10)
        os.makedirs(_x(tmp_path / root / "empty"), exist_ok=True)  # noqa: PTH103
    assert fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")
    os.rmdir(_x(tmp_path / "src" / "empty"))  # noqa: PTH106
    assert not fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy", exact=False)


_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
_k32.CreateFileW.restype = wintypes.HANDLE
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_INVALID_HANDLE = wintypes.HANDLE(-1).value


@contextmanager
def _held_exclusively(path: Path) -> Iterator[None]:
    """A real handle with share mode 0: nobody else can open the file, not even to read it."""
    handle = _k32.CreateFileW(_x(path), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, _INVALID_HANDLE), ctypes.get_last_error()
    try:
        yield
    finally:
        _k32.CloseHandle(handle)


def test_an_unreadable_file_on_either_side_means_not_redundant(tmp_path: Path) -> None:
    for root in ("src", "copy"):
        _make_file(tmp_path / root / "a.bin", 10)
        _make_file(tmp_path / root / "b.bin", 20)
    assert fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")
    with _held_exclusively(tmp_path / "src" / "b.bin"):
        assert not fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")
    with _held_exclusively(tmp_path / "copy" / "a.bin"):
        assert not fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")
    assert fsverify.copy_is_redundant(tmp_path / "src", tmp_path / "copy")


# --- recovery: "matches" means content-identical


def test_recovery_matches_requires_identical_content_not_equal_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    _make_tree(top)
    holds: list[Any] = []
    monkeypatch.setattr(
        executor_module, "_atomic_move", _copy_then_hold(holds, raise_still_present=True)
    )
    with _hold_vault_copy_file(holds):
        _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])
        manifest = tmp_path / "manifest.jsonl"
        kept = kept_vault_copies(manifest)
        assert len(kept) == 1 and kept[0].original_state == "matches"

        # The held vault file is all that is left of the copy (the rest was removed as identical).
        _recreate_same_size_other_bytes(top, ["held.bin"])  # same size, other bytes

        kept = kept_vault_copies(manifest)
        assert len(kept) == 1 and kept[0].original_state == "differs"


# --- the positive "a copy was made" fact: where `_atomic_move` does and does not give it


def test_atomic_move_tags_a_failed_copy_fallback_but_not_a_refused_rename(tmp_path: Path) -> None:
    held = _make_file(tmp_path / "src" / "h.bin", 100)
    with _held_open(held):
        with pytest.raises(SourceStillPresentError) as copied:
            _REAL_ATOMIC_MOVE(held, tmp_path / "vault" / "b1" / "h.bin", is_dir=False)
        assert executor_module.vault_copy_was_made(copied.value)

        with pytest.raises(OSError) as refused:
            _REAL_ATOMIC_MOVE(
                held, tmp_path / "vault" / "b2" / "h.bin", is_dir=False, allow_copy_fallback=False
            )
        assert not executor_module.vault_copy_was_made(refused.value)


def test_atomic_move_does_not_copy_onto_or_tag_a_destination_that_already_existed(
    tmp_path: Path,
) -> None:
    """If something was already at `dst`, it is not ours: no copy onto it, no cleanup of it, no
    tag; the rename's own error is what the caller sees (ADR-0047 addendum, second review)."""
    held = _make_file(tmp_path / "src" / "h.bin", 100)
    existing = _make_file(tmp_path / "vault" / "b1" / "h.bin", 100)
    with open(_x(existing), "wb") as fh:  # noqa: PTH123
        fh.write(b"PRE-EXISTING")
    with _held_open(held), pytest.raises(OSError) as refused:
        _REAL_ATOMIC_MOVE(held, existing, is_dir=False)
    assert not isinstance(refused.value, SourceStillPresentError)
    assert not executor_module.vault_copy_was_made(refused.value)
    assert Path(_x(existing)).read_bytes() == b"PRE-EXISTING"


def test_vault_copy_was_made_is_false_for_an_untouched_exception() -> None:
    assert not executor_module.vault_copy_was_made(SourceStillPresentError("x"))
    assert not executor_module.vault_copy_was_made(OSError("x"))


# =================================================================================================
# Second data-safety review (ADR-0047 addendum): alternate data streams, a rename that raised after
# moving, the unknown branches. Real files, real streams, real renames; every root under tmp_path.
# =================================================================================================

_DEFAULT = "::$DATA"


def _ads_write(path: Path, stream: str, data: bytes) -> None:
    with open(_x(path) + ":" + stream, "wb") as fh:  # noqa: PTH123
        fh.write(data)


def _ads_read(path: Path | str, stream: str) -> bytes | None:
    try:
        with open(_x(path) + ":" + stream, "rb") as fh:  # noqa: PTH123
            return fh.read()
    except OSError:
        return None


def _force_xdev(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every `os.rename` fail like a cross-volume move, so the copy fallback runs."""

    def refuse(*_a: Any, **_k: Any) -> None:
        raise OSError(18, "The system cannot move the file to a different disk drive")

    monkeypatch.setattr(executor_module.os, "rename", refuse)


def _vault_file_list(tmp_path: Path) -> list[str]:
    return [p for p in _vault_files(tmp_path) if os.path.isfile(p)]  # noqa: PTH113


def test_stream_names_distinguish_default_only_from_alternate_streams(tmp_path: Path) -> None:
    """The measured behaviour the ADS rule rests on: a plain file lists only the default stream,
    a plain directory has no streams (ERROR_HANDLE_EOF on the first call), a stream on a file or
    a directory is listed by name, a missing entry cannot be enumerated."""
    plain = _make_file(tmp_path / "plain.bin", 10)
    with_ads = _make_file(tmp_path / "ads.bin", 10)
    _ads_write(with_ads, "secret", b"y")
    plain_dir = tmp_path / "plain_dir"
    plain_dir.mkdir()
    ads_dir = tmp_path / "ads_dir"
    ads_dir.mkdir()
    _ads_write(ads_dir, "dstream", b"z")

    assert fsverify.stream_names(_x(plain)) == [_DEFAULT]
    assert fsverify.stream_names(_x(with_ads)) == [_DEFAULT, ":secret:$DATA"]
    assert fsverify.stream_names(_x(plain_dir)) == []
    assert fsverify.stream_names(_x(ads_dir)) == [":dstream:$DATA"]
    assert fsverify.stream_names(_x(tmp_path / "missing")) is None
    assert fsverify.has_only_the_default_stream(_x(plain))
    assert fsverify.has_only_the_default_stream(_x(plain_dir))
    assert not fsverify.has_only_the_default_stream(_x(with_ads))
    assert not fsverify.has_only_the_default_stream(_x(ads_dir))
    assert not fsverify.has_only_the_default_stream(_x(tmp_path / "missing"))


def test_identical_default_stream_only_trees_are_still_redundant(tmp_path: Path) -> None:
    """The ADS rule must not turn the e4/f5 outcome (an identical orphan copy is discarded)
    into a keep: files whose only stream is the default one stay redundant."""
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    _make_tree(src)
    shutil.copytree(_x(src), _x(copy))
    assert fsverify.copy_is_redundant(src, copy)
    assert fsverify.copy_is_redundant(src / "a.bin", copy / "a.bin")


@pytest.mark.parametrize("on", ["copy", "source"])
def test_an_alternate_stream_on_either_side_of_a_file_is_never_redundant(
    tmp_path: Path, on: str
) -> None:
    src = _make_file(tmp_path / "s" / "a.bin", 100)
    copy = tmp_path / "v" / "a.bin"
    copy.parent.mkdir()
    shutil.copyfile(_x(src), _x(copy))
    assert fsverify.copy_is_redundant(src, copy)
    _ads_write(copy if on == "copy" else src, "only_here", b"X" * 64)
    assert not fsverify.copy_is_redundant(src, copy)
    assert not fsverify.copy_is_redundant(src, copy, exact=False)


@pytest.mark.parametrize("on", ["copy", "source"])
@pytest.mark.parametrize("where", ["root", "subdir", "file"])
def test_an_alternate_stream_on_a_directory_entry_is_never_redundant(
    tmp_path: Path, on: str, where: str
) -> None:
    """Directories carry streams too: on the root, on a sub-directory, on a file inside."""
    src = tmp_path / "src"
    copy = tmp_path / "copy"
    _make_tree(src)
    shutil.copytree(_x(src), _x(copy))
    assert fsverify.copy_is_redundant(src, copy)
    side = copy if on == "copy" else src
    target = {"root": side, "subdir": side / "sub", "file": side / "a.bin"}[where]
    _ads_write(target, "Zone.Identifier", b"[ZoneTransfer]\r\nZoneId=3\r\n")
    assert not fsverify.copy_is_redundant(src, copy)


def test_a_stream_enumeration_error_means_not_redundant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "s" / "a.bin"
    _make_file(src, 100)
    copy = tmp_path / "v" / "a.bin"
    copy.parent.mkdir()
    shutil.copyfile(_x(src), _x(copy))
    assert fsverify.copy_is_redundant(src, copy)

    monkeypatch.setattr(fsverify, "stream_names", lambda _p: None)
    assert not fsverify.copy_is_redundant(src, copy)


def test_n1a_ads_only_in_the_vault_copy_of_a_file_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copy fallback copies the stream (CopyFile2); the removal deletes the source and an app
    recreates it with the same default-stream bytes but without the stream. The vault copy holds
    the only copy of the stream bytes and must not be discarded."""
    _skip_preflight(monkeypatch)
    target = _make_file(tmp_path / "src" / "doc.bin", 0)
    Path(_x(target)).write_bytes(b"MAIN" * 250)
    _ads_write(target, "secret", b"ADS-ONLY-USER-BYTES")

    def remove_then_recreate(src: Path, dst: Path, long_src: str, *, is_dir: bool) -> None:
        os.remove(long_src)  # noqa: PTH107
        Path(long_src).write_bytes(b"MAIN" * 250)  # same default stream, no ADS
        raise SourceStillPresentError("removal raced with a recreation")

    _force_xdev(monkeypatch)
    monkeypatch.setattr(executor_module, "_remove_source_after_copy", remove_then_recreate)
    report = _apply(tmp_path, [_candidate(target, size_bytes=1000, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _ads_read(item.vault_path, "secret") == b"ADS-ONLY-USER-BYTES"
    assert [e.phase for e in read_manifest_entries(tmp_path / "manifest.jsonl")] == [
        "intent",
        "needs_review",
    ]
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "differs"


def test_n1b_ads_only_in_the_vault_copy_of_a_directory_file_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    _make_tree(top, ["a.bin", "b.bin"])
    _ads_write(top / "a.bin", "Zone.Identifier", b"[ZoneTransfer]\r\nZoneId=3\r\nUSER-ADS")

    def remove_partially(src: Path, dst: Path, long_src: str, *, is_dir: bool) -> None:
        a = os.path.join(long_src, "a.bin")  # noqa: PTH118
        content = Path(a).read_bytes()
        os.remove(a)  # noqa: PTH107
        Path(a).write_bytes(content)  # identical default stream, stream gone
        raise SourceStillPresentError("stopped at b.bin")

    _force_xdev(monkeypatch)
    monkeypatch.setattr(executor_module, "_remove_source_after_copy", remove_partially)
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=2037, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    vault_a = Path(_x(item.vault_path)) / "a.bin"
    assert _ads_read(vault_a, "Zone.Identifier") is not None, "the stream bytes survive"
    assert [e.phase for e in read_manifest_entries(tmp_path / "manifest.jsonl")] == [
        "intent",
        "needs_review",
    ]


def test_n9_recovery_never_says_matches_when_only_the_vault_copy_has_a_stream(
    tmp_path: Path,
) -> None:
    src = _make_file(tmp_path / "s" / "a.bin", 100)
    copy = tmp_path / "v" / "a.bin"
    copy.parent.mkdir()
    shutil.copyfile(_x(src), _x(copy))
    assert recovery_module._kept_original_state(src, copy) == "matches"
    _ads_write(copy, "only_here", b"X" * 64)
    assert recovery_module._kept_original_state(src, copy) == "differs"


def test_m16_recovery_maps_an_unreadable_original_to_unknown_never_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An original whose state cannot be read is "unknown" even though (here) it is in fact
    identical to the copy: a read error is never read as "matches"."""
    src = _make_file(tmp_path / "s" / "a.bin", 100)
    copy = tmp_path / "v" / "a.bin"
    copy.parent.mkdir()
    shutil.copyfile(_x(src), _x(copy))
    assert recovery_module._kept_original_state(src, copy) == "matches"

    monkeypatch.setattr(recovery_module, "entry_state", lambda _p: "unknown")
    assert recovery_module._kept_original_state(src, copy) == "unknown"


def test_m12_an_unknown_destination_before_the_copy_is_never_copied_onto_or_tagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pre-copy state of `dst` is "unknown" (an lstat error): the fallback must not run, so
    nothing is copied, nothing is tagged, and the rename's own error is what propagates."""
    held = _make_file(tmp_path / "src" / "h.bin", 100)
    dst = tmp_path / "vault" / "b1" / "h.bin"
    real_entry_state = executor_module.entry_state

    def unknown_for_the_destination(path: str) -> fsverify.EntryState:
        return "unknown" if "vault" in path else real_entry_state(path)

    monkeypatch.setattr(executor_module, "entry_state", unknown_for_the_destination)
    with _held_open(held), pytest.raises(OSError) as refused:
        _REAL_ATOMIC_MOVE(held, dst, is_dir=False)
    assert not isinstance(refused.value, SourceStillPresentError)
    assert not executor_module.vault_copy_was_made(refused.value)
    assert not _present(dst), "nothing was copied into the unknown destination"
    assert _present(held)


def _rename_then_raise(real_rename: Any, after: Any = None) -> Any:
    """A real rename that succeeds and THEN raises (an SMB redirector reporting an error after
    the move); `after(src)` runs between the rename and the raise."""

    def rename(src: Any, dst: Any, *_a: Any, **_k: Any) -> None:
        # A scanner (Defender, the indexer) can hold a freshly written file for a moment and
        # make the REAL rename of its directory fail once; retry so this test always exercises
        # "the rename moved the entry and then raised", never a plain refused rename.
        for attempt in range(40):
            try:
                real_rename(src, dst)
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.05)
            else:
                break
        if after is not None:
            after(src)
        raise OSError(59, "An unexpected network error occurred")

    return rename


def test_n2_dir_a_rename_that_moved_then_raised_never_loses_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    before = _make_tree(top)
    with monkeypatch.context() as scoped:
        scoped.setattr(executor_module.os, "rename", _rename_then_raise(os.rename))
        report = _apply(
            tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)]
        )

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert _hashes(item.vault_path) == before, "the original sits intact in the vault"
    assert not _present(top)
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"]
    assert entries[-1].vault_path == item.vault_path
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "missing"
    assert _run_recover(tmp_path) == 1
    out = capsys.readouterr().out
    assert "KEPT_VAULT_COPY [missing]" in out and "ONLY copy" in out


def test_n2c_file_recreated_between_the_rename_and_the_fallback_keeps_the_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The rename moved the file and raised; an app recreated the source before the fallback
    ran. The fallback must not copy the new bytes over the original in the vault."""
    _skip_preflight(monkeypatch)
    target = _make_file(tmp_path / "src" / "f.bin", 0)
    Path(_x(target)).write_bytes(b"ORIGINAL" * 100)

    def recreate(src: Any) -> None:
        Path(src).write_bytes(b"NEWBYTES" * 100)

    with monkeypatch.context() as scoped:
        scoped.setattr(executor_module.os, "rename", _rename_then_raise(os.rename, after=recreate))
        report = _apply(tmp_path, [_candidate(target, size_bytes=800, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    assert Path(_x(item.vault_path)).read_bytes() == b"ORIGINAL" * 100
    assert Path(_x(target)).read_bytes() == b"NEWBYTES" * 100
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"]
    kept = kept_vault_copies(tmp_path / "manifest.jsonl")
    assert len(kept) == 1 and kept[0].original_state == "differs"
    assert _run_recover(tmp_path) == 1
    assert "KEPT_VAULT_COPY [differs]" in capsys.readouterr().out


def test_a_refused_rename_never_removes_a_destination_this_call_did_not_create(
    tmp_path: Path,
) -> None:
    """Structural: the cleanup after a refused rename (no copy fallback allowed) only ever
    removes what this call created. A pre-existing destination survives it."""
    held = _make_file(tmp_path / "src" / "h.bin", 100)
    existing = _make_file(tmp_path / "vault" / "b1" / "h.bin", 5)
    with open(_x(existing), "wb") as fh:  # noqa: PTH123
        fh.write(b"PRE-EXISTING")
    with _held_open(held), pytest.raises(OSError):
        _REAL_ATOMIC_MOVE(held, existing, is_dir=False, allow_copy_fallback=False)
    assert Path(_x(existing)).read_bytes() == b"PRE-EXISTING"


def _raise_cross_volume(*_a: Any, **_k: Any) -> None:
    raise OSError(17, "simulated cross-volume rename")


def _snapshot(path: Path, *, is_dir: bool) -> Any:
    if is_dir:
        return _hashes(path)
    return hashlib.sha256(Path(_x(path)).read_bytes()).hexdigest()


def test_a_directory_that_appeared_at_a_directory_destination_is_never_merged_or_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Directory twin of the file test below. `dst` is a directory that shows up after the
    absent check: the exclusive `os.mkdir` must fail, not merge into it (`makedirs(exist_ok=True)`
    would copy the source in and the cleanup would then remove the lot)."""
    src = _make_file(tmp_path / "src" / "tree" / "a.bin", 100).parent
    dst = tmp_path / "vault" / "b1" / "tree"
    precious = _make_file(dst / "precious.bin", 5)
    with open(_x(precious), "wb") as fh:  # noqa: PTH123
        fh.write(b"PRE-EXISTING")
    monkeypatch.setattr(executor_module, "entry_state", lambda _p: "absent")  # a stale check
    monkeypatch.setattr(executor_module.os, "rename", _raise_cross_volume)
    with pytest.raises(OSError) as refused:
        _REAL_ATOMIC_MOVE(src, dst, is_dir=True)
    monkeypatch.undo()
    assert not executor_module.vault_copy_was_made(refused.value)
    assert Path(_x(precious)).read_bytes() == b"PRE-EXISTING"
    assert not _present(dst / "a.bin"), "the source was merged into a directory that is not ours"
    assert _present(src / "a.bin"), "the source is untouched"


def test_a_copy_that_fails_midway_with_a_truncated_file_leaves_no_vault_debris(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only `_atomic_move`'s own copy-failure cleanup can remove a TRUNCATED partial file (the
    subset discard compares content and keeps it), so skipping that cleanup leaves debris."""
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "tree"
    for name in ("a.bin", "b.bin", "c.bin"):
        _make_file(top / name, 4000)
    real_copytree = shutil.copytree
    calls = {"n": 0}

    def truncating_copy2(s: Any, d: Any, *a: Any, **k: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            with open(d, "wb") as fh:  # noqa: PTH123
                fh.write(b"partial")
            raise OSError(112, "There is not enough space on the disk (simulated)")
        return shutil.copy2(s, d, *a, **k)

    monkeypatch.setattr(executor_module.os, "rename", _raise_cross_volume)
    monkeypatch.setattr(
        executor_module.shutil,
        "copytree",
        lambda s, d, *a, **k: real_copytree(s, d, *a, copy_function=truncating_copy2, **k),
    )
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=12000, retention_days=30)])
    monkeypatch.undo()
    assert _manifest_phases(tmp_path) == ["intent", "aborted"]
    assert _vault_files(tmp_path) == []
    assert report.items[0].vault_path is None
    assert all(_present(top / name) for name in ("a.bin", "b.bin", "c.bin"))


@pytest.mark.parametrize("rename_fails", [False, True], ids=["same_volume", "copy_fallback"])
@pytest.mark.parametrize("is_dir", [False, True], ids=["file", "dir"])
def test_restore_never_overwrites_an_occupant_that_appears_after_its_precheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_dir: bool, rename_fails: bool
) -> None:
    """The original path is free at restore's pre-check and occupied by the time of the move.
    The occupant and the vault copy must both survive and the restore must not be `done`
    (on the base it overwrote a file and recorded `done`, or `rmtree`d a directory)."""
    _skip_preflight(monkeypatch)
    item = tmp_path / "src" / "item"
    if is_dir:
        _make_file(item / "a.bin", 700)
        _make_file(item / "sub" / "b.bin", 700)
    else:
        _make_file(item, 700)
    vaulted_before = _snapshot(item, is_dir=is_dir)
    report = _apply(tmp_path, [_candidate(item, is_dir=is_dir, size_bytes=700, retention_days=30)])
    assert report.items[0].succeeded, report.items[0].error
    vault_path = report.items[0].vault_path
    assert vault_path is not None

    occupant = b"OCCUPANT" * 10
    occupant_path = item / "occupant.bin" if is_dir else item
    real_rename = os.rename

    def rename(a: Any, b: Any, *x: Any, **k: Any) -> None:
        if not _present(occupant_path):  # the occupant appears after the restore pre-check
            os.makedirs(os.path.dirname(_x(occupant_path)), exist_ok=True)  # noqa: PTH103, PTH120
            with open(_x(occupant_path), "wb") as fh:  # noqa: PTH123
                fh.write(occupant)
        if rename_fails:
            raise OSError(17, "simulated cross-volume rename")
        real_rename(a, b, *x, **k)

    monkeypatch.setattr(executor_module.os, "rename", rename)
    restored = restore_batch(
        report.batch_id,
        manifest_path=tmp_path / "manifest.jsonl",
        vault_dir=tmp_path / "vault",
        safety=_safety(),
    )
    monkeypatch.setattr(executor_module.os, "rename", real_rename)

    assert Path(_x(occupant_path)).read_bytes() == occupant, "the occupant was overwritten"
    if is_dir:
        names = sorted(p.name for p in Path(_x(item)).iterdir())
        assert names == ["occupant.bin"], "the occupant tree was changed"
    assert _snapshot(vault_path, is_dir=is_dir) == vaulted_before, "the vault copy was damaged"
    assert not restored.items[0].succeeded
    assert "done" not in _manifest_phases(tmp_path)[2:], "the restore was recorded as done"


def test_a_file_that_appeared_at_the_destination_is_never_cleaned_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if `dst` shows up between the absent check and the copy, the exclusive creation
    fails and the cleanup (gated on "ours") leaves it alone."""
    held = _make_file(tmp_path / "src" / "h.bin", 100)
    existing = _make_file(tmp_path / "vault" / "b1" / "h.bin", 5)
    with open(_x(existing), "wb") as fh:  # noqa: PTH123
        fh.write(b"PRE-EXISTING")
    monkeypatch.setattr(executor_module, "entry_state", lambda _p: "absent")  # a stale check
    with _held_open(held), pytest.raises(OSError) as refused:
        _REAL_ATOMIC_MOVE(held, existing, is_dir=False)
    assert not isinstance(refused.value, SourceStillPresentError)
    assert not executor_module.vault_copy_was_made(refused.value)
    assert Path(_x(existing)).read_bytes() == b"PRE-EXISTING"
