from __future__ import annotations

# ADR-0047 (P1, 17 Dec 2026): a name ending in a dot or a space, or a path over 260 characters
# (this machine has LongPathsEnabled=0), was left on disk while the item reported "cleaned".
# Every fixture here is REAL (created through `\\?\` paths under pytest's tmp dir; the conftest
# redirects every profile root), and every "still on disk" case is forced either by a real held
# file or by a delete that silently does nothing. Nothing here mocks the filesystem.
import json
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

import reclaim.executor as executor_module
import reclaim.purge as purge_module
import reclaim.regenerable as rg
from reclaim import fsverify
from reclaim.config import Config
from reclaim.deletion_manifest import DeletionManifest
from reclaim.executor import (
    QuarantineManifestEntry,
    SourceStillPresentError,
    append_manifest_entries,
    apply_batch,
    fold_latest_manifest_entries,
    long_path,
    read_manifest_entries,
)
from reclaim.models import Candidate, Tier, Verdict
from reclaim.purge import purge_expired
from reclaim.regenerable import CommandResult, RegenerableEnv, run_regenerable_clean
from reclaim.safety import SafetyValidator

NOW = 2_000_000_000.0
DAY = 86400.0
_ODD_NAMES = ["trail.", "trail ", "trail..", "trail. "]


# --- real-fixture helpers (all I/O through the extended form) ----------------------------------


def _x(path: Path | str) -> str:
    return long_path(Path(path))


def _make_dir(path: Path) -> Path:
    os.makedirs(_x(path), exist_ok=True)  # noqa: PTH103
    return path


def _make_file(path: Path, size: int = 100, *, age_days: float | None = None) -> Path:
    _make_dir(path.parent)
    with open(_x(path), "wb") as fh:  # noqa: PTH123
        fh.write(b"x" * size)
    if age_days is not None:
        stamp = NOW - age_days * DAY
        os.utime(_x(path), (stamp, stamp))
    return path


def _age_tree(root: Path, age_days: float) -> None:
    stamp = NOW - age_days * DAY
    for dirpath, dirnames, filenames in os.walk(_x(root), topdown=False):
        for name in [*dirnames, *filenames]:
            os.utime(os.path.join(dirpath, name), (stamp, stamp))  # noqa: PTH118
    os.utime(_x(root), (stamp, stamp))


def _present(path: Path | str) -> bool:
    try:
        os.lstat(_x(path))
    except FileNotFoundError:
        return False
    return True


def _long_leaf_dir(base: Path, *, segments: int = 14, width: int = 20) -> Path:
    """`base/seg_000_xxx/.../seg_013_xxx`, longer than MAX_PATH; only the `\\?\\` form works."""
    current = base
    for i in range(segments):
        current = current / (f"seg_{i:03d}_" + "x" * width)
    assert len(str(current)) > 260, len(str(current))
    return _make_dir(current)


@contextmanager
def _held_open(path: Path) -> Iterator[None]:
    """A real handle without FILE_SHARE_DELETE (Python's `open` on Windows): delete/rename of
    the file, or of a directory holding it, is refused by the OS while this is open."""
    fh = open(_x(path), "rb")  # noqa: PTH123, SIM115
    try:
        yield
    finally:
        fh.close()


def _noop_unlink(*_a: Any, **_k: Any) -> None:
    return None


# --- fsverify unit tests -----------------------------------------------------------------------


def test_to_extended_keeps_trailing_dot_and_space(tmp_path: Path) -> None:
    for name in _ODD_NAMES:
        assert fsverify.to_extended(tmp_path / name).endswith("\\" + name)
    # os.path.abspath is exactly what strips it: this is why it is not used.
    assert not os.path.abspath(str(tmp_path / "trail.")).endswith(".")  # noqa: PTH100


def test_to_extended_is_idempotent_and_handles_unc() -> None:
    once = fsverify.to_extended("C:\\a\\b")
    assert once == "\\\\?\\C:\\a\\b" and fsverify.to_extended(once) == once
    assert fsverify.to_extended("\\\\host\\share\\x") == "\\\\?\\UNC\\host\\share\\x"
    assert fsverify.to_display("\\\\?\\UNC\\host\\share\\x") == "\\\\host\\share\\x"
    assert fsverify.to_display("\\\\?\\C:\\a\\b.") == "C:\\a\\b."
    assert fsverify.to_display("C:\\a\\b") == "C:\\a\\b"


def test_entry_state_present_absent_and_odd_name(tmp_path: Path) -> None:
    present = _make_file(tmp_path / "odd.")
    assert fsverify.entry_state(present) == "present"
    assert fsverify.still_present(present)
    # A plain `odd` (no dot) is a DIFFERENT name and must not be mistaken for it.
    assert fsverify.entry_state(tmp_path / "odd") == "absent"
    assert fsverify.entry_state(tmp_path / "nope" / "deeper") == "absent"


def test_unknown_state_counts_as_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(_p: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(fsverify.os, "lstat", denied)
    assert fsverify.entry_state(tmp_path / "x") == "unknown"
    assert fsverify.still_present(tmp_path / "x") is True
    with pytest.raises(fsverify.StillPresentAfterDeleteError, match="still_present_after_delete"):
        fsverify.verify_removed(tmp_path / "x", "a test")


# --- executor: apply_batch direct_delete / vault ----------------------------------------------


def _safety() -> SafetyValidator:
    return SafetyValidator(Config())


def _candidate(
    path: Path, *, is_dir: bool = False, size_bytes: int = 100, retention_days: int | None = None
) -> Candidate:
    return Candidate(
        path=path,
        is_dir=is_dir,
        category="test_category",
        category_group="test_group",
        size_bytes=size_bytes,
        tier=Tier.A,
        rationale="test rationale",
        rebuild_instruction=None,
        safety_verdict=Verdict.ELIGIBLE,
        safety_reason_code="TEST_REASON",
        retention_days=retention_days,
        size_guard_exempt=False,
        rebuildable=False,
    )


def _apply(tmp_path: Path, candidates: list[Candidate], **kwargs: Any) -> Any:
    return apply_batch(
        candidates,
        safety=_safety(),
        apply=True,
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "manifest.jsonl",
        **kwargs,
    )


@pytest.mark.parametrize("name", _ODD_NAMES)
def test_executor_direct_delete_removes_odd_named_file(tmp_path: Path, name: str) -> None:
    target = _make_file(tmp_path / "src" / name, 321)
    sibling = _make_file(tmp_path / "src" / name.rstrip(". "), 55)  # a DIFFERENT, plain name

    report = _apply(tmp_path, [_candidate(target, size_bytes=321)])

    assert report.files_succeeded == 1 and report.files_failed == 0
    assert report.bytes_freed == 321
    assert not _present(target), "the odd-named file must really be gone"
    assert _present(sibling), "the plain-named sibling must not be touched"
    assert report.items[0].error is None


def test_executor_direct_delete_removes_dot_dir_with_files(tmp_path: Path) -> None:
    top = tmp_path / "src" / "tree."
    _make_file(top / "a.bin", 100)
    _make_file(top / "sub " / "b.", 200)
    _make_file(top / "sub " / "deeper." / "c ", 300)

    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=600)])

    assert report.files_succeeded == 1 and report.files_failed == 0
    assert report.bytes_freed == 600
    assert not _present(top)


def test_executor_direct_delete_removes_file_over_260_chars(tmp_path: Path) -> None:
    leaf = _long_leaf_dir(tmp_path / "src")
    target = _make_file(leaf / "payload.bin", 777)
    assert len(str(target)) > 260

    report = _apply(tmp_path, [_candidate(target, size_bytes=777)])

    assert report.files_succeeded == 1 and report.bytes_freed == 777
    assert not _present(target)


def test_executor_direct_delete_removes_tree_crossing_260_chars(tmp_path: Path) -> None:
    top = tmp_path / "src" / "tree"
    leaf = _long_leaf_dir(top)
    _make_file(top / "short.bin", 10)
    _make_file(leaf / "deep.bin", 20)

    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=30)])

    assert report.files_succeeded == 1 and report.bytes_freed == 30
    assert not _present(top)


@pytest.mark.parametrize("name", ["gone.", "gone "])
def test_executor_silent_noop_delete_is_failed_never_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    target = _make_file(tmp_path / "src" / name, 100)
    monkeypatch.setattr(executor_module, "unlink_clear_readonly", _noop_unlink)

    report = _apply(tmp_path, [_candidate(target)])

    item = report.items[0]
    assert item.succeeded is False and item.postcondition_verification_failed is True
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert report.files_failed == 1 and report.files_succeeded == 0
    assert report.bytes_freed == 0 and report.category_breakdown == {}
    assert _present(target)
    # Manifest: never a "done" entry for it; the intent is closed as aborted, with the reason.
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "aborted"]
    assert "still_present_after_delete" in str(entries[-1].model_extra["failure_reason"])
    assert list(fold_latest_manifest_entries(tmp_path / "manifest.jsonl")) == []


def test_executor_silent_noop_tree_delete_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    top = tmp_path / "src" / "tree."
    _make_file(top / "a.bin", 100)
    monkeypatch.setattr(executor_module, "rmtree_reparse_point_safe", _noop_unlink)

    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=100)])

    assert report.items[0].succeeded is False and report.bytes_freed == 0
    assert report.items[0].postcondition_verification_failed is True
    assert _present(top / "a.bin")


def test_executor_held_file_is_never_reported_cleaned(tmp_path: Path) -> None:
    target = _make_file(tmp_path / "src" / "held.", 100)
    with _held_open(target):
        report = _apply(tmp_path, [_candidate(target)])
    assert report.files_succeeded == 0 and report.bytes_freed == 0
    assert report.items[0].succeeded is False
    assert _present(target)


def test_executor_held_file_with_preflight_bypassed_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if the in-use probe is blind (antivirus, a handle opened a moment later), the real
    sharing violation surfaces as a failed item, not a cleaned one."""
    monkeypatch.setattr(executor_module, "_preflight_skip_reason", lambda *a, **k: None)
    target = _make_file(tmp_path / "src" / "held ", 100)
    with _held_open(target):
        report = _apply(tmp_path, [_candidate(target)])
    assert report.items[0].succeeded is False and report.bytes_freed == 0
    assert report.items[0].error  # the OS error text, not None
    assert _present(target)


def test_executor_vault_moves_odd_name_and_long_path(tmp_path: Path) -> None:
    odd = _make_file(tmp_path / "src" / "v.", 10)
    leaf = _long_leaf_dir(tmp_path / "src2")
    deep = _make_file(leaf / "v ", 20)

    report = _apply(
        tmp_path, [_candidate(odd, retention_days=30), _candidate(deep, retention_days=30)]
    )

    assert report.files_succeeded == 2 and report.files_failed == 0
    for item in report.items:
        assert item.vault_path is not None and _present(item.vault_path)
        assert not _present(item.path)


def test_vault_move_that_did_nothing_is_failed_not_vaulted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _make_file(tmp_path / "src" / "stay.", 100)
    monkeypatch.setattr(executor_module, "_atomic_move", _noop_unlink)

    report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is None
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert _present(target)
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "aborted"]
    assert list(fold_latest_manifest_entries(tmp_path / "manifest.jsonl")) == []


def test_vault_copy_kept_and_flagged_when_source_still_present_after_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move that RETURNED while the source is still there (postcondition path): the item
    FAILS, the vault entry is KEPT (after a rename it would BE the original, and a return proves
    no copy was made), and the manifest says `needs_review` -- never a `done` entry that claims
    it was moved (ADR-0047 addendum: this path never discards, same as before it)."""
    target = _make_file(tmp_path / "src" / "both ", 100)

    def copy_only(src: Path, dst: Path, **_k: object) -> None:
        os.makedirs(os.path.dirname(_x(dst)), exist_ok=True)  # noqa: PTH103, PTH120
        with open(_x(src), "rb") as fin, open(_x(dst), "wb") as fout:  # noqa: PTH123
            fout.write(fin.read())

    monkeypatch.setattr(executor_module, "_atomic_move", copy_only)

    report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and report.bytes_moved == 0 and report.bytes_freed == 0
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert item.vault_path is not None and _present(item.vault_path), "vault copy must be kept"
    assert _present(target)
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"]
    assert entries[-1].vault_path == item.vault_path
    assert list(fold_latest_manifest_entries(tmp_path / "manifest.jsonl")) == []


def _vault_files(tmp_path: Path) -> list[str]:
    """Every file or directory left anywhere under the test vault (empty list = no debris)."""
    vault = tmp_path / "vault"
    if not _present(vault):
        return []
    return sorted(
        os.path.join(d, n)  # noqa: PTH118
        for d, dirs, files in os.walk(_x(vault))
        for n in [*dirs, *files]
    )


def _apply_partial_dir_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Path, Path]:
    """A dir whose late source removal fails part-way: `free.bin` (sorts first) is removed, then
    the held `held ` stops `rmtree`. Returns (report, source dir, held file)."""
    monkeypatch.setattr(executor_module, "_preflight_skip_reason", lambda *a, **k: None)
    top = tmp_path / "src" / "dir."
    held = _make_file(top / "held ", 40)
    _make_file(top / "free.bin", 60)
    with _held_open(held):
        report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=100, retention_days=30)])
    return report, top, held


def test_copy_fallback_source_held_removes_redundant_vault_copy_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real hold: the OS refuses the rename and the source delete (handle without
    FILE_SHARE_DELETE), so the copy fallback copies and then cannot remove the source. The
    source is still whole, so the vault copy is a pure duplicate: removed, plain failure."""
    monkeypatch.setattr(executor_module, "_preflight_skip_reason", lambda *a, **k: None)
    target = _make_file(tmp_path / "src" / "av.", 100)
    with _held_open(target):
        report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and report.bytes_moved == 0
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert item.vault_path is None and _vault_files(tmp_path) == []
    assert _present(target)
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "aborted"]


def test_copy_fallback_dir_with_held_file_keeps_full_vault_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executor_module, "_preflight_skip_reason", lambda *a, **k: None)
    top = tmp_path / "src" / "dir."
    held = _make_file(top / "held ", 40)
    _make_file(top / "free.bin", 60)
    with _held_open(held):
        report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=100, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and report.bytes_moved == 0
    assert item.vault_path is not None
    assert _present(item.vault_path / "held ") and _present(item.vault_path / "free.bin")
    assert _present(held), "the held source file is still there"
    assert read_manifest_entries(tmp_path / "manifest.jsonl")[-1].phase == "needs_review"


def _force_copy_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same-volume rename 'unusable' (e.g. cross-volume vault): `_atomic_move` must copy."""

    def refuse(_src: str, _dst: str) -> None:
        raise OSError("rename refused")

    monkeypatch.setattr(executor_module.os, "rename", refuse)


def test_copy_fallback_silent_noop_file_delete_keeps_vault_copy_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _make_file(tmp_path / "src" / "quiet.", 100)
    _force_copy_fallback(monkeypatch)
    monkeypatch.setattr(executor_module, "unlink_clear_readonly", _noop_unlink)

    report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and report.bytes_moved == 0
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert item.vault_path is not None and _present(item.vault_path)
    assert _present(target)
    assert read_manifest_entries(tmp_path / "manifest.jsonl")[-1].phase == "needs_review"


def test_copy_fallback_silent_noop_tree_delete_keeps_vault_copy_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    top = tmp_path / "src" / "tree."
    _make_file(top / "a ", 100)
    _force_copy_fallback(monkeypatch)
    monkeypatch.setattr(executor_module, "rmtree_reparse_point_safe", _noop_unlink)

    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=100, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and report.bytes_moved == 0
    assert item.vault_path is not None and _present(item.vault_path / "a ")
    assert _present(top / "a ")
    assert read_manifest_entries(tmp_path / "manifest.jsonl")[-1].phase == "needs_review"


@pytest.mark.parametrize("is_dir", [False, True])
def test_atomic_move_raises_when_source_removal_silently_does_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_dir: bool
) -> None:
    """The move itself (used by apply AND restore) refuses to return normally while the source
    is still there; the destination copy is kept."""
    src = tmp_path / "src" / "moved."
    if is_dir:
        _make_file(src / "f ", 10)
    else:
        _make_file(src, 10)
    dst = tmp_path / "vault" / "b" / "moved."
    _force_copy_fallback(monkeypatch)
    monkeypatch.setattr(executor_module, "unlink_clear_readonly", _noop_unlink)
    monkeypatch.setattr(executor_module, "rmtree_reparse_point_safe", _noop_unlink)

    with pytest.raises(SourceStillPresentError, match="still_present_after_delete"):
        executor_module._atomic_move(src, dst, is_dir=is_dir)

    assert _present(src) and _present(dst)


def test_source_still_present_error_is_an_oserror() -> None:
    assert issubclass(SourceStillPresentError, OSError)


# --- executor: synchronous purge of a guard-downgraded item ------------------------------------


def test_synchronous_purge_that_leaves_the_vault_copy_is_not_purged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _make_file(tmp_path / "src" / "big.", 100)
    real = executor_module.unlink_clear_readonly
    calls: list[str] = []

    def noop_for_vault(path: str) -> None:
        calls.append(path)
        if "vault" in path:
            return None
        real(path)

    monkeypatch.setattr(executor_module, "unlink_clear_readonly", noop_for_vault)

    report = _apply(
        tmp_path,
        [_candidate(target, size_bytes=100)],  # retention None: guard-downgrade to vault, purge
        direct_delete_size_guard_bytes=10,
        direct_delete_size_guard_retention_days=0,
    )

    item = report.items[0]
    assert item.synchronously_purged is False
    assert report.bytes_synchronously_purged == 0
    assert item.vault_path is not None and _present(item.vault_path)


# --- regenerable (auto-clean / one-click) -------------------------------------------------------


def _no_command(_argv: object, _timeout: float, _env: object) -> CommandResult:
    return CommandResult(0, "", "")


def _regen_env(tmp_path: Path, **overrides: object) -> tuple[RegenerableEnv, Path]:
    home = tmp_path / "home"
    local = home / "AppData" / "Local"
    temp = local / "Temp"
    crash = local / "CrashDumps"
    for directory in (home, local, temp, crash):
        directory.mkdir(parents=True, exist_ok=True)
    values: dict[str, Any] = {
        "home": home,
        "local_appdata": local,
        "temp_roots": (temp,),
        "crash_dump_roots": (crash,),
        "now": lambda: NOW,
        "running_process_names": lambda: frozenset(),
        "which": lambda _name: None,
        "run_command": _no_command,
        "has_open_handle": lambda _p: False,
    }
    values.update(overrides)
    return RegenerableEnv(**values), temp


def _clean(
    env: RegenerableEnv, tmp_path: Path
) -> tuple[rg.RegenerableReport, list[dict[str, Any]]]:
    audit = tmp_path / "audit" / "audit.jsonl"
    report = run_regenerable_clean(env, apply=True, audit_log_path=audit)
    assert report.manifest_name is not None
    lines = (audit.parent / "deletion_manifests" / report.manifest_name).read_text(encoding="utf-8")
    return report, [json.loads(line) for line in lines.splitlines()]


def _temp_item(report: rg.RegenerableReport) -> rg.RegenerableItemResult:
    return next(i for i in report.items if i.key == "temp0")


@pytest.mark.parametrize("name", _ODD_NAMES)
def test_regenerable_removes_odd_named_file_and_reports_it(tmp_path: Path, name: str) -> None:
    env, temp = _regen_env(tmp_path)
    target = _make_file(temp / name, 1234, age_days=30)
    fresh_sibling = _make_file(temp / name.rstrip(". "), 55, age_days=1)  # plain name, too new

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "cleaned" and item.entries_failed == 0
    assert item.bytes_removed == 1234 and item.files_removed == 1
    assert not _present(target)
    assert _present(fresh_sibling), "a different (plain) name must never be deleted"
    deleted = [e for e in lines if e.get("kind") == "file"]
    assert [e["path"] for e in deleted] == [str(target)]  # plain path, never the \\?\ form
    assert lines[-1]["files_deleted"] == 1 and lines[-1]["entries_failed"] == 0


def test_regenerable_removes_dot_dir_with_files(tmp_path: Path) -> None:
    env, temp = _regen_env(tmp_path)
    top = temp / "tree."
    _make_file(top / "a.bin", 100)
    _make_file(top / "sub " / "b.", 200)
    _make_file(top / "sub " / "deeper." / "c ", 300)
    _age_tree(top, 30)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "cleaned" and item.files_removed == 3 and item.bytes_removed == 600
    assert item.entries_failed == 0
    assert not _present(top)
    dirs = {e["path"] for e in lines if e.get("kind") == "dir"}
    assert str(top) in dirs and str(top / "sub " / "deeper.") in dirs


def test_regenerable_removes_file_and_tree_over_260_chars(tmp_path: Path) -> None:
    env, temp = _regen_env(tmp_path)
    top = temp / "tree"
    leaf = _long_leaf_dir(top)
    _make_file(leaf / "deep.bin", 500)
    _make_file(top / "near.bin", 5)
    _age_tree(top, 30)
    single_leaf = _long_leaf_dir(temp / "other")
    single = _make_file(single_leaf / "one.bin", 70, age_days=30)
    _age_tree(temp / "other", 30)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "cleaned" and item.entries_failed == 0
    assert item.files_removed == 3 and item.bytes_removed == 575
    assert not _present(top) and not _present(single) and not _present(temp / "other")
    assert lines[-1]["files_deleted"] == 3 and lines[-1]["bytes_deleted"] == 575


def test_regenerable_silent_noop_unlink_is_failed_and_not_in_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, temp = _regen_env(tmp_path)
    target = _make_file(temp / "stuck.", 100, age_days=30)
    monkeypatch.setattr(rg.os, "unlink", _noop_unlink)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed", item
    assert item.bytes_removed == 0 and item.files_removed == 0 and report.bytes_removed == 0
    assert item.entries_failed == 1 and report.entries_failed == 1
    assert item.failed_paths and item.failed_paths[0].startswith(f"{target} :: ")
    assert "still_present_after_delete" in item.failed_paths[0]
    assert _present(target)
    assert [e for e in lines if e.get("kind") in ("file", "dir")] == []
    failed = [e for e in lines if e.get("kind") == "failed"]
    assert len(failed) == 1 and failed[0]["path"] == str(target)
    assert failed[0]["entry_kind"] == "file" and "still_present_after_delete" in failed[0]["reason"]
    footer = lines[-1]
    assert footer["files_deleted"] == 0 and footer["bytes_deleted"] == 0
    assert footer["entries_failed"] == 1
    audit_rows = [
        json.loads(row)
        for row in (tmp_path / "audit" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    row = next(r for r in audit_rows if r.get("key") == "temp0")
    assert row["status"] == "failed" and row["entries_failed"] == 1
    assert audit_rows[-1]["entries_failed"] == 1


def test_regenerable_partial_when_only_some_deletes_take_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, temp = _regen_env(tmp_path)
    top = temp / "mixed"
    keep = _make_file(top / "keep.", 100)
    drop = _make_file(top / "drop.", 200)
    _age_tree(top, 30)
    real_unlink = os.unlink

    def selective(path: str, *a: Any, **k: Any) -> None:
        if str(path).removeprefix("\\\\?\\") == str(keep):
            return None  # silently does nothing
        real_unlink(path, *a, **k)

    monkeypatch.setattr(rg.os, "unlink", selective)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "partial"
    assert item.files_removed == 1 and item.bytes_removed == 200 and item.entries_failed == 1
    assert _present(keep) and not _present(drop) and _present(top)
    listed = {e["path"] for e in lines if e.get("kind") == "file"}
    assert listed == {str(drop)}


def test_regenerable_unlink_not_found_while_present_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delete that answers 'not found' for an entry that IS there must not read as 'already
    gone' (what a plain-path unlink of `x.` effectively said)."""
    env, temp = _regen_env(tmp_path)
    target = _make_file(temp / "ghost.", 100, age_days=30)

    def not_found(path: str, *a: Any, **k: Any) -> None:
        raise FileNotFoundError(path)

    monkeypatch.setattr(rg.os, "unlink", not_found)

    report, _lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed" and item.entries_failed == 1 and item.bytes_removed == 0
    assert _present(target)


def test_regenerable_probed_held_file_is_skipped_never_cleaned(tmp_path: Path) -> None:
    """The pre-delete handle probe says in use: nothing was attempted, so it is a skip."""
    held_name = "held "
    env, temp = _regen_env(tmp_path, has_open_handle=lambda p: p.endswith(held_name))
    target = _make_file(temp / held_name, 100, age_days=30)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status != "cleaned"
    assert item.bytes_removed == 0 and item.files_removed == 0
    assert item.files_skipped_in_use == 1 and item.entries_failed == 0
    assert _present(target)
    assert [e for e in lines if e.get("kind") in ("file", "dir")] == []


def test_regenerable_held_file_the_probe_missed_is_failed_never_cleaned(tmp_path: Path) -> None:
    """The probe reports free but the OS refuses the delete (WinError 32): ATTEMPTED and left in
    place, so FAILED with the OS error in the reason, not a skip."""
    env, temp = _regen_env(tmp_path)
    target = _make_file(temp / "held ", 100, age_days=30)
    with _held_open(target):
        report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed" and item.entries_failed == 1
    assert item.bytes_removed == 0 and item.files_removed == 0 and item.files_skipped_in_use == 0
    assert _present(target)
    failed = [e for e in lines if e.get("kind") == "failed"]
    assert len(failed) == 1 and "os error 32" in failed[0]["reason"]
    assert [e for e in lines if e.get("kind") in ("file", "dir")] == []


def test_regenerable_mixed_tree_deleted_plus_held_is_partial_not_cleaned(tmp_path: Path) -> None:
    """N1: a.bin deleted, b.bin held open past the probe -> partial, entries_failed=1, and only
    a.bin is counted and manifested."""
    env, temp = _regen_env(tmp_path)
    top = temp / "mixed"
    _make_file(top / "a.bin", 100)
    held = _make_file(top / "b.bin", 200)
    _age_tree(top, 30)
    with _held_open(held):
        report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "partial"
    assert item.entries_failed == 1 and item.files_removed == 1 and item.bytes_removed == 100
    assert item.files_skipped_in_use == 0
    assert not _present(top / "a.bin") and _present(held)
    deleted = [e for e in lines if e.get("kind") == "file"]
    assert [Path(e["path"]).name for e in deleted] == ["a.bin"]
    assert [Path(e["path"]).name for e in lines if e.get("kind") == "failed"] == ["b.bin"]


def test_regenerable_directory_that_will_not_go_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, temp = _regen_env(tmp_path)
    top = temp / "dir."
    _make_file(top / "a.bin", 100)
    _age_tree(top, 30)
    monkeypatch.setattr(rg.os, "rmdir", _noop_unlink)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "partial" and item.files_removed == 1 and item.entries_failed == 1
    assert _present(top)
    assert [e["path"] for e in lines if e.get("kind") == "dir"] == []
    failed = [e for e in lines if e.get("kind") == "failed"]
    assert failed and failed[0]["entry_kind"] == "dir" and failed[0]["path"] == str(top)


def test_regenerable_exclusion_inside_a_dot_dir_is_honoured(tmp_path: Path) -> None:
    """The subtree-exclusion check was skipped for `x.` (a plain lstat reported it missing)."""
    env, temp = _regen_env(tmp_path, excluded_patterns=("*keepme*",))
    top = temp / "proj."
    precious = _make_file(top / "keepme.txt", 10)
    other = _make_file(top / "other.bin", 20)
    _age_tree(top, 30)

    report, _lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.excluded, "the excluded entry must be reported"
    assert _present(precious) and _present(other), "nothing under an excluded tree is touched"
    assert report.entries_failed == 0


def test_regenerable_pytest_temp_removes_odd_names_and_checks_by_exact_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "home" / "AppData" / "Local" / "Temp" / "pytest-of-someone"
    base = root / "pytest-9"
    _make_file(base / "case." / "out ", 100)
    _age_tree(base, 30)
    env, _temp = _regen_env(tmp_path, pytest_temp_roots=(root,), pytest_temp_mode="delete")

    report, _ = _clean(env, tmp_path)
    item = next(i for i in report.items if i.kind == "pytest_temp")
    assert item.status == "cleaned" and item.entries_failed == 0
    assert not _present(base)


def test_regenerable_pytest_temp_with_noop_delete_is_not_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "home" / "AppData" / "Local" / "Temp" / "pytest-of-someone"
    base = root / "pytest-9"
    target = _make_file(base / "out.", 100)
    _age_tree(base, 30)
    env, _temp = _regen_env(tmp_path, pytest_temp_roots=(root,), pytest_temp_mode="delete")
    monkeypatch.setattr(rg.os, "unlink", _noop_unlink)

    report, _ = _clean(env, tmp_path)
    item = next(i for i in report.items if i.kind == "pytest_temp")
    assert item.status != "cleaned" and item.bytes_removed == 0
    assert _present(target) and _present(base)


# --- deletion manifest unit --------------------------------------------------------------------


def test_manifest_record_failed_is_its_own_kind_and_footer_counts_it(tmp_path: Path) -> None:
    manifest = DeletionManifest(tmp_path / "m", "abcdef012345", started_at=NOW, trigger="test")
    victim = _make_file(tmp_path / "v.", 9)
    manifest.record_failed(str(victim), os.lstat(_x(victim)), "temp0", "file", "still_present")
    manifest.record_failed(str(tmp_path / "d."), None, "temp0", "dir", "cannot_list_directory")
    manifest.close(NOW + 1)

    lines = [
        json.loads(line)
        for line in (tmp_path / "m" / "abcdef012345.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [e["kind"] for e in lines[1:-1]] == ["failed", "failed"]
    assert lines[1]["entry_kind"] == "file" and lines[1]["size"] == 9
    assert "size" not in lines[2] and lines[2]["entry_kind"] == "dir"
    footer = lines[-1]
    assert footer["entries_failed"] == 2
    assert footer["files_deleted"] == 0 and footer["dirs_deleted"] == 0
    assert footer["bytes_deleted"] == 0


# --- purge --------------------------------------------------------------------------------------


def _vault_entry(
    tmp_path: Path, vault_path: Path, *, is_dir: bool = False, size_bytes: int = 100
) -> QuarantineManifestEntry:
    return QuarantineManifestEntry(
        batch_id="batch_test",
        original_path=tmp_path / "orig_gone.bin",
        size_bytes=size_bytes,
        is_dir=is_dir,
        category="old_installer",
        category_group="old_installers",
        rationale="test",
        rebuild_instruction=None,
        tier=Tier.A,
        method="vault",
        vault_path=vault_path,
        retention_days=30,
        quarantined_at=NOW - 40 * DAY,
        retention_until=NOW - 10 * DAY,
    )


def _purge(tmp_path: Path) -> Any:
    return purge_expired(
        apply=True,
        manifest_path=tmp_path / "manifest.jsonl",
        vault_dir=tmp_path / "vault",
        safety=_safety(),
        now=NOW,
    )


@pytest.mark.parametrize("name", ["abc_item.", "abc_item "])
def test_purge_removes_odd_named_vault_file(tmp_path: Path, name: str) -> None:
    vault_file = _make_file(tmp_path / "vault" / "batch_test" / name, 42)
    append_manifest_entries(
        tmp_path / "manifest.jsonl", [_vault_entry(tmp_path, vault_file, size_bytes=42)]
    )

    report = _purge(tmp_path)

    assert report.files_succeeded == 1 and report.bytes_freed == 42
    assert not _present(vault_file)


def test_purge_removes_dot_dir_and_long_path_vault_items(tmp_path: Path) -> None:
    vault_dir_item = tmp_path / "vault" / "batch_test" / "abc_tree."
    _make_file(vault_dir_item / "f ", 10)
    leaf = _long_leaf_dir(tmp_path / "vault" / "batch_test2")
    deep = _make_file(leaf / "x.bin", 20)
    append_manifest_entries(
        tmp_path / "manifest.jsonl",
        [
            _vault_entry(tmp_path, vault_dir_item, is_dir=True, size_bytes=10),
            _vault_entry(tmp_path, deep, size_bytes=20).model_copy(
                update={"original_path": tmp_path / "orig2"}
            ),
        ],
    )

    report = _purge(tmp_path)

    assert report.files_succeeded == 2 and report.bytes_freed == 30
    assert not _present(vault_dir_item) and not _present(deep)


def test_purge_silent_noop_delete_is_failed_never_purged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_file = _make_file(tmp_path / "vault" / "batch_test" / "abc_stuck.", 42)
    append_manifest_entries(
        tmp_path / "manifest.jsonl", [_vault_entry(tmp_path, vault_file, size_bytes=42)]
    )
    monkeypatch.setattr(purge_module, "unlink_clear_readonly", _noop_unlink)

    report = _purge(tmp_path)

    item = report.items[0]
    assert item.succeeded is False and report.bytes_freed == 0 and report.files_succeeded == 0
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert _present(vault_file)
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["done", "intent", "aborted"]
    last = entries[-1]
    assert last.phase == "aborted" and last.purged is False
    assert "still_present_after_delete" in str(last.model_extra["failure_reason"])
    latest = list(fold_latest_manifest_entries(tmp_path / "manifest.jsonl"))
    assert latest and all(e.purged is False for e in latest)


def test_purge_silent_noop_tree_delete_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "vault" / "batch_test" / "abc_tree."
    _make_file(tree / "f", 10)
    append_manifest_entries(
        tmp_path / "manifest.jsonl", [_vault_entry(tmp_path, tree, is_dir=True, size_bytes=10)]
    )
    monkeypatch.setattr(purge_module, "rmtree_reparse_point_safe", _noop_unlink)

    report = _purge(tmp_path)

    assert report.items[0].succeeded is False and report.bytes_freed == 0
    assert _present(tree / "f")


def test_purge_held_vault_file_is_failed_by_the_os(tmp_path: Path) -> None:
    vault_file = _make_file(tmp_path / "vault" / "batch_test" / "abc_held ", 42)
    append_manifest_entries(
        tmp_path / "manifest.jsonl", [_vault_entry(tmp_path, vault_file, size_bytes=42)]
    )
    with _held_open(vault_file):
        report = _purge(tmp_path)
    assert report.items[0].succeeded is False and report.bytes_freed == 0
    assert _present(vault_file)


# --- review round (PR #259): F1 Recycle Bin identity, F2 polarity, F3 kept copies, F7 -----------


def _recycler(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replaces `send2trash.send2trash` (the real one is never called): records the exact string
    it would receive and removes that entry via the extended path, like a working recycler."""
    calls: list[str] = []

    def fake(path: str) -> None:
        calls.append(path)
        os.unlink(_x(path))  # noqa: PTH108

    monkeypatch.setattr(executor_module.send2trash, "send2trash", fake)
    return calls


def _recycle(tmp_path: Path, candidate: Candidate) -> Any:
    return apply_batch(
        [candidate],
        safety=_safety(),
        apply=True,
        method="recycle_bin",
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "manifest.jsonl",
    )


@pytest.mark.parametrize(
    ("target_name", "sibling_name"), [("foo.", "foo"), ("bar ", "bar"), ("baz.. ", "baz")]
)
def test_recycle_bin_refuses_a_name_whose_plain_form_is_another_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str, sibling_name: str
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / target_name, 10)
    sibling = _make_file(tmp_path / "src" / sibling_name, 20)

    report = _recycle(tmp_path, _candidate(target, retention_days=30))

    item = report.items[0]
    assert calls == [], "send2trash must never be called for an ambiguous name"
    assert item.succeeded is False and report.bytes_freed == 0 and report.bytes_moved == 0
    assert item.error is not None and item.error.startswith("recycle_bin_unsupported_path")
    assert "vault" in item.error
    assert _present(sibling) and _present(target)
    assert [e.phase for e in read_manifest_entries(tmp_path / "manifest.jsonl")] == [
        "intent",
        "aborted",
    ]


def test_recycle_bin_refuses_a_trailing_space_name_whose_plain_form_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / "lonely ", 10)
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [] and report.items[0].succeeded is False
    assert report.items[0].error.startswith("recycle_bin_unsupported_path")  # type: ignore[union-attr]
    assert _present(target)


def test_recycle_bin_refuses_a_path_over_260_chars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(_long_leaf_dir(tmp_path / "src") / "deep.bin", 10)
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [] and report.items[0].succeeded is False
    assert report.items[0].error.startswith("recycle_bin_unsupported_path")  # type: ignore[union-attr]
    assert _present(target)


def test_recycle_bin_length_limit_applies_even_when_the_plain_path_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With LongPathsEnabled=1 the plain lstat of a long path succeeds and the identity matches;
    the explicit MAX_PATH limit must still refuse (send2trash is not long-path safe)."""
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / "plain.txt", 10)
    monkeypatch.setattr(executor_module, "_MAX_PLAIN_PATH_CHARS", len(str(target)) - 1)
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [] and report.items[0].succeeded is False
    assert _present(target)


def test_recycle_bin_still_receives_a_normal_plain_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / "plain.txt", 10)
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [str(target)]
    assert report.items[0].succeeded is True and not _present(target)


def _unreadable_lstat(monkeypatch: pytest.MonkeyPatch, marker: str) -> None:
    """`os.lstat` raises PermissionError for any path containing `marker` (state unknowable)."""
    real = os.lstat

    def lstat(path: Any, *a: Any, **k: Any) -> Any:
        if marker in os.fspath(path):
            raise PermissionError("denied")
        return real(path, *a, **k)

    monkeypatch.setattr(os, "lstat", lstat)


def test_postcondition_unreadable_source_counts_as_still_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Source polarity: 'gone' only on a definitive not-found."""
    _unreadable_lstat(monkeypatch, "srcmark")
    message = executor_module._verify_apply_postcondition(
        tmp_path / "srcmark", item_method="direct_delete", vault_path=None
    )
    assert message is not None and message.startswith("still_present_after_delete")


def test_postcondition_unreadable_vault_copy_does_not_count_as_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vault polarity (F2): the copy exists only on a definitive positive lstat."""
    vault_copy = _make_file(tmp_path / "vaultmark" / "copy.bin", 10)
    _unreadable_lstat(monkeypatch, "vaultmark")
    message = executor_module._verify_apply_postcondition(
        tmp_path / "gone.bin", item_method="vault", vault_path=vault_copy
    )
    assert message is not None and "neither at its original location" in message


def test_unreadable_vault_copy_is_recorded_needs_review_not_aborted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0047 addendum (review finding 3): an UNKNOWN state of the vault entry (an lstat error)
    may hide the only copy of a removed file, so it is recorded `needs_review` with its
    vault_path, never `aborted`. It is still not LISTED while unreadable: `kept_vault_copies`
    re-checks existence (see test_recover_does_not_list_a_kept_copy_that_is_gone_or_unreadable)."""
    target = _make_file(tmp_path / "src" / "both ", 100)

    def copy_only(src: Path, dst: Path, **_k: object) -> None:
        os.makedirs(os.path.dirname(_x(dst)), exist_ok=True)  # noqa: PTH103, PTH120
        with open(_x(src), "rb") as fin, open(_x(dst), "wb") as fout:  # noqa: PTH123
            fout.write(fin.read())

    monkeypatch.setattr(executor_module, "_atomic_move", copy_only)
    _unreadable_lstat(monkeypatch, "vault")

    report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and item.vault_path is not None
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"]
    assert entries[-1].vault_path == item.vault_path


def test_copy_fallback_unreadable_source_after_noop_delete_is_still_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _make_file(tmp_path / "src" / "quiet.", 100)
    _force_copy_fallback(monkeypatch)
    monkeypatch.setattr(executor_module, "unlink_clear_readonly", _noop_unlink)
    real = os.lstat

    def lstat(path: Any, *a: Any, **k: Any) -> Any:  # only the SOURCE becomes unreadable
        if os.fspath(path).endswith("\\src\\quiet."):
            raise PermissionError("denied")
        return real(path, *a, **k)

    dst = tmp_path / "vault" / "b" / "quiet."
    monkeypatch.setattr(os, "lstat", lstat)
    with pytest.raises(SourceStillPresentError):
        executor_module._atomic_move(target, dst, is_dir=False)


def _unlink_then_unreadable(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The real unlink runs; afterwards `os.lstat` of `name` is unreadable (state unknowable)."""
    state = {"after": False}
    real_unlink = os.unlink
    real_lstat = os.lstat

    def unlink(path: Any, *a: Any, **k: Any) -> None:
        real_unlink(path, *a, **k)
        if os.fspath(path).endswith(name):
            state["after"] = True

    def lstat(path: Any, *a: Any, **k: Any) -> Any:
        if state["after"] and os.fspath(path).endswith(name):
            raise PermissionError("denied")
        return real_lstat(path, *a, **k)

    monkeypatch.setattr(os, "unlink", unlink)
    monkeypatch.setattr(os, "lstat", lstat)


def test_regenerable_unreadable_entry_after_delete_is_failed_not_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, temp = _regen_env(tmp_path)
    _make_file(temp / "unknowable.", 100, age_days=30)
    _unlink_then_unreadable(monkeypatch, "unknowable.")

    report, _ = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed" and item.bytes_removed == 0 and item.entries_failed == 1


def test_purge_unreadable_vault_entry_after_delete_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault_file = _make_file(tmp_path / "vault" / "batch_test" / "abc_unknowable.", 42)
    append_manifest_entries(
        tmp_path / "manifest.jsonl", [_vault_entry(tmp_path, vault_file, size_bytes=42)]
    )
    _unlink_then_unreadable(monkeypatch, "abc_unknowable.")

    report = _purge(tmp_path)

    assert report.items[0].succeeded is False and report.bytes_freed == 0


def test_source_removal_that_raises_after_removing_is_a_completed_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F3 edge: the delete raised but the source is gone and the copy was verified: the move
    completed, so the item is vaulted (with its vault_path), not an aborted item with no path."""
    target = _make_file(tmp_path / "src" / "late.", 100)
    _force_copy_fallback(monkeypatch)

    def remove_then_raise(path: str) -> None:
        os.unlink(path)  # noqa: PTH108
        raise PermissionError("antivirus noise after the delete")

    monkeypatch.setattr(executor_module, "unlink_clear_readonly", remove_then_raise)

    report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is True and item.vault_path is not None and _present(item.vault_path)
    assert not _present(target)
    assert read_manifest_entries(tmp_path / "manifest.jsonl")[-1].phase == "done"


def test_recover_lists_a_kept_vault_copy_with_path_and_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from reclaim import cli
    from reclaim.recovery import compute_reconciliation

    report, target, _held = _apply_partial_dir_held(tmp_path, monkeypatch)
    kept_path = report.items[0].vault_path
    assert kept_path is not None

    preview = compute_reconciliation(tmp_path / "manifest.jsonl", tmp_path / "vault")
    assert len(preview.kept_copies) == 1
    kept = preview.kept_copies[0]
    assert kept.vault_path == kept_path and kept.original_path == target
    assert kept.reason.startswith("still_present_after_delete")
    assert kept.original_state == "differs"

    code = cli.main(
        [
            "recover",
            "--manifest",
            str(tmp_path / "manifest.jsonl"),
            "--vault-dir",
            str(tmp_path / "vault"),
        ]
    )
    out = capsys.readouterr()
    assert code == 1
    assert "KEPT_VAULT_COPY" in out.out and str(kept_path) in out.out
    assert "never auto-purged" in out.err
    # Never offered to purge or restore: both read only `done` entries.
    assert list(fold_latest_manifest_entries(tmp_path / "manifest.jsonl")) == []


def test_recover_does_not_list_a_kept_copy_that_is_gone_or_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reclaim.recovery import kept_vault_copies

    report, _target, _held = _apply_partial_dir_held(tmp_path, monkeypatch)
    kept_path = report.items[0].vault_path
    assert kept_path is not None
    manifest = tmp_path / "manifest.jsonl"
    assert len(kept_vault_copies(manifest)) == 1

    _unreadable_lstat(monkeypatch, "vault")
    assert kept_vault_copies(manifest) == (), "an unknowable copy is not claimed to exist"
    monkeypatch.undo()
    shutil.rmtree(_x(kept_path))  # test-owned fixture under tmp_path
    assert kept_vault_copies(manifest) == ()


# --- F7: regenerable surviving mutants ----------------------------------------------------------


def _link_env(tmp_path: Path) -> tuple[RegenerableEnv, Path, Path]:
    import subprocess
    import time

    env, temp = _regen_env(tmp_path, now=lambda: time.time() + 30 * DAY)
    outside = tmp_path / "precious"
    keep = _make_file(outside / "keep.txt", 50)
    link = temp / "link"
    result = subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],  # noqa: S607
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        pytest.skip("could not create an NTFS junction")
    return env, link, keep


def test_regenerable_junction_that_is_not_really_removed_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, link, keep = _link_env(tmp_path)
    monkeypatch.setattr(rg.os, "rmdir", _noop_unlink)  # the removal "succeeds" and does nothing

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed" and item.entries_failed == 1
    assert _present(link) and _present(keep), "the junction stays and its target is untouched"
    assert [e for e in lines if e.get("link")] == [], "never listed as a deleted link"
    assert lines[-1]["links_deleted"] == 0 and lines[-1]["entries_failed"] == 1


def test_regenerable_junction_whose_removal_raises_is_failed_not_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, link, keep = _link_env(tmp_path)

    def refuse(_path: str, *a: Any, **k: Any) -> None:
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(rg.os, "rmdir", refuse)

    report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed" and item.entries_failed == 1
    assert item.files_skipped_in_use == 0
    assert _present(link) and _present(keep)
    failed = next(e for e in lines if e.get("kind") == "failed")
    assert "os error 5" in failed["reason"]


def test_regenerable_junction_is_removed_and_listed_when_it_really_goes(tmp_path: Path) -> None:
    env, link, keep = _link_env(tmp_path)
    report, lines = _clean(env, tmp_path)
    assert _temp_item(report).entries_failed == 0
    assert not _present(link) and _present(keep)
    assert lines[-1]["links_deleted"] == 1


def test_regenerable_empty_directory_whose_rmdir_raises_is_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, temp = _regen_env(tmp_path)
    empty = _make_dir(temp / "empty.")
    os.utime(_x(empty), (NOW - 30 * DAY, NOW - 30 * DAY))

    def refuse(_path: str, *a: Any, **k: Any) -> None:
        raise PermissionError("in use as a working directory")

    monkeypatch.setattr(rg.os, "rmdir", refuse)

    report, _ = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "failed" and item.entries_failed == 1
    assert _present(empty)


def test_regenerable_nonempty_directory_whose_rmdir_raises_is_explained_not_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory kept because a file inside was skipped (probe: in use) is already accounted
    for as that skip."""
    env, temp = _regen_env(tmp_path, has_open_handle=lambda p: p.endswith("held.bin"))
    held = _make_file(temp / "d" / "held.bin", 10, age_days=30)
    os.utime(_x(temp / "d"), (NOW - 30 * DAY, NOW - 30 * DAY))
    report, _ = _clean(env, tmp_path)
    item = _temp_item(report)
    assert item.entries_failed == 0 and item.files_skipped_in_use == 1
    assert _present(held)


# --- review round 3 (PR #259): N2 dot segments, N3 API kept copies, M1 length boundary -----------


def test_to_extended_collapses_dot_segments_and_keeps_trailing_dots_and_spaces() -> None:
    prefix = "\\\\?\\"
    assert fsverify.to_extended("C:\\a\\b.\\..\\c") == prefix + "C:\\a\\c"
    assert fsverify.to_extended("C:\\a\\x.\\y ") == prefix + "C:\\a\\x.\\y "
    assert fsverify.to_extended("C:\\a\\.\\foo.") == prefix + "C:\\a\\foo."
    assert fsverify.to_extended("C:\\a\\..\\foo ") == prefix + "C:\\foo "
    assert fsverify.to_extended("C:/a/./b../c") == prefix + "C:\\a\\b..\\c"
    assert fsverify.to_extended("C:\\a\\...\\b") == prefix + "C:\\a\\...\\b"
    assert fsverify.to_extended("\\\\srv\\share\\a\\..\\b.") == prefix + "UNC\\srv\\share\\b."


def test_to_extended_leaves_an_already_prefixed_path_untouched() -> None:
    text = "\\\\?\\C:\\a\\..\\b."
    assert fsverify.to_extended(text) == text


@pytest.mark.parametrize("text", ["C:\\..\\a", "C:\\a\\..\\..\\b", "\\\\srv\\share\\..\\x"])
def test_to_extended_refuses_dotdot_above_the_root(text: str) -> None:
    with pytest.raises(fsverify.PathEscapesRootError):
        fsverify.to_extended(text)


def test_regenerable_root_containing_dotdot_is_cleaned(tmp_path: Path) -> None:
    env, temp = _regen_env(tmp_path)
    old = _make_file(temp / "old.bin", 300, age_days=30)
    indirect = tmp_path / "zzz" / ".." / temp.relative_to(tmp_path)
    assert ".." in indirect.parts
    env = _with_roots(env, indirect)

    report, _ = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status == "cleaned" and item.bytes_removed == 300
    assert not _present(old)


def _with_roots(env: RegenerableEnv, root: Path) -> RegenerableEnv:
    import dataclasses

    return dataclasses.replace(env, temp_roots=(root,))


def test_api_recovery_status_surfaces_a_kept_vault_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_manifest_schema_versioning import _make_test_api_client

    report, target, _held = _apply_partial_dir_held(tmp_path, monkeypatch)
    kept_path = report.items[0].vault_path
    assert kept_path is not None
    client = _make_test_api_client(tmp_path, manifest_path=tmp_path / "manifest.jsonl")

    body = client.get("/api/recovery/status").json()

    assert body["pending"] == [] and body["has_needs_review"] is True
    assert len(body["kept_copies"]) == 1
    assert body["kept_copies"][0]["vault_path"] == str(kept_path)
    assert body["kept_copies"][0]["original_path"] == str(target)
    assert body["kept_copies"][0]["reason"].startswith("still_present_after_delete")
    assert body["kept_copies"][0]["original_state"] == "not_compared"


def test_api_recovery_status_has_no_kept_copies_on_a_clean_manifest(tmp_path: Path) -> None:
    from test_manifest_schema_versioning import _make_test_api_client

    (tmp_path / "manifest.jsonl").write_text("", encoding="utf-8")
    client = _make_test_api_client(tmp_path, manifest_path=tmp_path / "manifest.jsonl")
    body = client.get("/api/recovery/status").json()
    assert body["kept_copies"] == [] and body["has_needs_review"] is False


def _path_of_length(base: Path, length: int) -> Path:
    """`base/<name>` whose plain string is exactly `length` characters."""
    pad = length - len(str(base)) - 1
    assert 1 < pad <= 255
    return base / ("p" * pad)


def _lstat_without_the_260_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Models LongPathsEnabled=1: the plain-path lstat of a long path succeeds, so only the
    explicit length gate can refuse."""
    real = os.lstat
    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: real(_x(p) if len(str(p)) > 259 else p))


def test_recycle_bin_accepts_a_plain_path_of_exactly_259_chars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(_path_of_length(tmp_path / "src", 259), 10)
    assert len(str(target)) == 259
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [str(target)] and report.items[0].succeeded is True


def test_recycle_bin_refuses_a_plain_path_of_exactly_260_chars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(_path_of_length(tmp_path / "src", 260), 10)
    assert len(str(target)) == 260
    _lstat_without_the_260_limit(monkeypatch)
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [] and report.items[0].succeeded is False
    assert report.items[0].error.startswith("recycle_bin_unsupported_path")  # type: ignore[union-attr]


# --- round 4 (PR #259): S1 junctioned roots, S2 hardlink twin ------------------------------------


def _junction_to(link: Path, target: Path) -> None:
    """A real NTFS junction. The target is the PLAIN path: an extended-form target makes a
    dangling junction, so the junction is asserted to resolve."""
    import _winapi

    _make_dir(link.parent)
    _winapi.CreateJunction(str(target), _x(link))
    names = sorted(p.name for p in Path(_x(link)).iterdir())
    assert names and names == sorted(p.name for p in Path(_x(target)).iterdir()), (
        "junction does not resolve to its target"
    )


def _outside(tmp_path: Path) -> tuple[Path, Path]:
    outside = tmp_path / "outside"
    keep = _make_file(outside / "keep.bin", 100, age_days=90)
    _make_file(outside / "sub" / "deep.bin", 100, age_days=90)
    return outside, keep


def test_browser_cache_dir_that_is_a_junction_is_refused_and_its_target_survives(
    tmp_path: Path,
) -> None:
    env, _temp = _regen_env(tmp_path)
    outside, keep = _outside(tmp_path)
    profile = env.local_appdata / "Google" / "Chrome" / "User Data" / "Default"
    _make_dir(profile)
    _junction_to(profile / "Cache", outside)

    report, _lines = _clean(env, tmp_path)

    item = next(i for i in report.items if i.key == "chrome")
    assert _present(keep) and _present(outside / "sub" / "deep.bin")
    assert item.status == "skipped_not_present" and item.status != "nothing_to_clean"
    assert rg.REPARSE_ROOT_REASON in item.detail and "Cache" in item.detail
    assert item.files_removed == 0 and item.bytes_removed == 0


def test_browser_junctioned_cache_does_not_stop_a_real_sibling_cache_being_cleaned(
    tmp_path: Path,
) -> None:
    env, _temp = _regen_env(tmp_path)
    outside, keep = _outside(tmp_path)
    profile = env.local_appdata / "Google" / "Chrome" / "User Data" / "Default"
    _junction_to(profile / "Cache", outside)
    real = _make_file(profile / "Code Cache" / "js" / "x.bin", 50, age_days=30)

    report, _lines = _clean(env, tmp_path)

    item = next(i for i in report.items if i.key == "chrome")
    assert _present(keep) and not _present(real)
    assert item.files_removed == 1 and rg.REPARSE_ROOT_REASON in item.detail


def test_browser_dry_run_does_not_measure_through_a_junctioned_cache(tmp_path: Path) -> None:
    env, _temp = _regen_env(tmp_path)
    outside, keep = _outside(tmp_path)
    profile = env.local_appdata / "Google" / "Chrome" / "User Data" / "Default"
    _junction_to(profile / "Cache", outside)
    report = run_regenerable_clean(env, apply=False, audit_log_path=tmp_path / "audit" / "a.jsonl")
    item = next(i for i in report.items if i.key == "chrome")
    assert item.bytes_removed == 0 and _present(keep)


@pytest.mark.parametrize("tier", ["temp0", "crash0"])
def test_junctioned_temp_or_crash_root_is_skipped_whole_and_its_target_survives(
    tmp_path: Path, tier: str
) -> None:
    env, _temp = _regen_env(tmp_path)
    outside, keep = _outside(tmp_path)
    link = tmp_path / "rootlink"
    _junction_to(link, outside)
    env = _with_roots(env, link) if tier == "temp0" else _with_crash_roots(env, link)

    report, _lines = _clean(env, tmp_path)

    item = next(i for i in report.items if i.key == tier)
    assert _present(keep) and _present(outside / "sub" / "deep.bin")
    assert item.status == "skipped_not_present" and item.status != "nothing_to_clean"
    assert rg.REPARSE_ROOT_REASON in item.detail
    assert item.files_removed == 0 and item.bytes_removed == 0


def _with_crash_roots(env: RegenerableEnv, root: Path) -> RegenerableEnv:
    import dataclasses

    return dataclasses.replace(env, crash_dump_roots=(root,))


def test_junctioned_pytest_temp_root_is_refused_and_its_target_survives(tmp_path: Path) -> None:
    import dataclasses

    env, _temp = _regen_env(tmp_path)
    outside, keep = _outside(tmp_path)
    _make_file(outside / "pytest-1" / "f.bin", 10, age_days=90)
    link = tmp_path / "pytest-of-link"
    _junction_to(link, outside)
    env = dataclasses.replace(env, pytest_temp_roots=(link,), pytest_temp_mode="delete")

    report, _lines = _clean(env, tmp_path)

    item = next(i for i in report.items if i.key == "pytest0")
    assert _present(keep) and _present(outside / "pytest-1" / "f.bin")
    assert item.status == "skipped_not_present" and "not a plain directory" in item.detail


def test_delete_tree_contents_backstop_refuses_a_junction_top_directly(tmp_path: Path) -> None:
    """Whatever a tier does, `_delete_tree_contents` itself never descends a junction top."""
    env, _temp = _regen_env(tmp_path)
    outside, keep = _outside(tmp_path)
    link = tmp_path / "toplink"
    _junction_to(link, outside)
    result = rg.RegenerableItemResult("browser_cache", "k", "label", "nothing_to_clean")

    rg._delete_tree_contents(str(link), env=env, result=result, remove_top=False)

    assert _present(keep) and _present(outside / "sub" / "deep.bin")
    assert result.entries_failed == 1 and result.files_removed == 0
    assert rg.REPARSE_ROOT_REASON in result.failed_paths[0]


def test_browser_real_cache_directory_is_still_cleaned(tmp_path: Path) -> None:
    """Control: the refusal is only for a reparse root, never for a plain cache directory."""
    env, _temp = _regen_env(tmp_path)
    profile = env.local_appdata / "Google" / "Chrome" / "User Data" / "Default"
    target = _make_file(profile / "Cache" / "a" / "x.bin", 70, age_days=30)
    report, _lines = _clean(env, tmp_path)
    item = next(i for i in report.items if i.key == "chrome")
    assert item.status == "cleaned" and item.bytes_removed == 70 and not _present(target)


def test_recycle_bin_refuses_a_hardlink_twin_whose_name_ends_in_a_dot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2: `foo.` and `foo` are one inode, so the identity matches, but Win32 would recycle the
    `foo` name and leave `foo.`."""
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / "foo.", 10)
    twin = tmp_path / "src" / "foo"
    os.link(_x(target), _x(twin))
    assert os.lstat(_x(target)).st_ino == os.lstat(_x(twin)).st_ino

    report = _recycle(tmp_path, _candidate(target, retention_days=30))

    assert calls == [], "send2trash must never be called for a dot-ending name"
    assert report.items[0].succeeded is False
    assert report.items[0].error.startswith("recycle_bin_unsupported_path")  # type: ignore[union-attr]
    assert _present(target) and _present(twin)


def test_recycle_bin_refuses_a_hardlink_twin_whose_name_ends_in_a_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / "bar ", 10)
    os.link(_x(target), _x(tmp_path / "src" / "bar"))
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [] and report.items[0].succeeded is False
    assert _present(target)


def test_recycle_bin_refuses_when_the_plain_name_is_a_different_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The (st_dev, st_ino) comparison still matters for names that do not end in dot/space:
    here the plain lstat is forced to answer for another file."""
    calls = _recycler(monkeypatch)
    target = _make_file(tmp_path / "src" / "real.txt", 10)
    other = _make_file(tmp_path / "src" / "other.txt", 20)
    real = os.lstat

    def lstat(p: Any, *a: Any, **k: Any) -> Any:
        if os.fspath(p) == str(target):
            return real(_x(other))
        return real(p, *a, **k)

    monkeypatch.setattr(os, "lstat", lstat)
    report = _recycle(tmp_path, _candidate(target, retention_days=30))
    assert calls == [] and report.items[0].succeeded is False
    assert _present(target) and _present(other)
