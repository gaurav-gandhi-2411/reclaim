from __future__ import annotations

# ADR-0047 addendum: a failed vault move leaves no orphan copy in the vault and never loses data.
# Every fixture is a REAL file under pytest's tmp dir (the conftest redirects every profile root);
# every failure is forced by a real held handle (a Python `open` has no FILE_SHARE_DELETE, so the
# OS refuses the rename and the delete) or by a real handle on the vault copy. Nothing mocks the
# filesystem except the one stat-error probe for the completeness check.
import hashlib
import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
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
            raise SourceStillPresentError("source could not be removed")

    return move


@pytest.mark.parametrize("raise_still_present", [True, False])
@pytest.mark.parametrize("is_dir", [True, False])
def test_redundant_copy_that_cannot_be_removed_is_needs_review_with_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_dir: bool, raise_still_present: bool
) -> None:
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
