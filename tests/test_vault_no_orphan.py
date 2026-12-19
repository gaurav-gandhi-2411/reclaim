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
    _vault_files,
    _x,
)

import reclaim.executor as executor_module
from reclaim import cli, fsverify
from reclaim.executor import SourceStillPresentError, read_manifest_entries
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
    assert "compare them, then delete one by hand" in out.out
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


def test_atomic_move_does_not_tag_when_the_destination_already_existed(tmp_path: Path) -> None:
    """If something was already at `dst`, what sits there afterwards is not provably OUR copy."""
    held = _make_file(tmp_path / "src" / "h.bin", 100)
    existing = _make_file(tmp_path / "vault" / "b1" / "h.bin", 100)
    assert _present(existing)
    with _held_open(held), pytest.raises(SourceStillPresentError) as copied:
        _REAL_ATOMIC_MOVE(held, existing, is_dir=False)
    assert not executor_module.vault_copy_was_made(copied.value)


def test_vault_copy_was_made_is_false_for_an_untouched_exception() -> None:
    assert not executor_module.vault_copy_was_made(SourceStillPresentError("x"))
    assert not executor_module.vault_copy_was_made(OSError("x"))
