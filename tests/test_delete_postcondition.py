from __future__ import annotations

# ADR-0047 (P1, 17 Dec 2026): a name ending in a dot or a space, or a path over 260 characters
# (this machine has LongPathsEnabled=0), was left on disk while the item reported "cleaned".
# Every fixture here is REAL (created through `\\?\` paths under pytest's tmp dir; the conftest
# redirects every profile root), and every "still on disk" case is forced either by a real held
# file or by a delete that silently does nothing. Nothing here mocks the filesystem.
import json
import os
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
    """A copy that landed in the vault next to a source that is still there (a move that copied
    but could not delete): the item FAILS, the vault copy is KEPT, and the manifest says
    `needs_review` -- never a `done` entry that claims it was moved."""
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


def test_copy_fallback_source_held_keeps_vault_copy_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real hold: the OS refuses the rename and the source delete (handle without
    FILE_SHARE_DELETE), so the copy fallback copies and then cannot remove the source."""
    monkeypatch.setattr(executor_module, "_preflight_skip_reason", lambda *a, **k: None)
    target = _make_file(tmp_path / "src" / "av.", 100)
    with _held_open(target):
        report = _apply(tmp_path, [_candidate(target, retention_days=30)])

    item = report.items[0]
    assert item.succeeded is False and report.bytes_moved == 0
    assert item.error is not None and item.error.startswith("still_present_after_delete")
    assert item.vault_path is not None and _present(item.vault_path)
    assert _present(target)
    entries = read_manifest_entries(tmp_path / "manifest.jsonl")
    assert [e.phase for e in entries] == ["intent", "needs_review"]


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


def test_regenerable_held_file_is_skipped_never_cleaned(tmp_path: Path) -> None:
    env, temp = _regen_env(tmp_path)
    target = _make_file(temp / "held ", 100, age_days=30)
    with _held_open(target):
        report, lines = _clean(env, tmp_path)

    item = _temp_item(report)
    assert item.status != "cleaned"
    assert item.bytes_removed == 0 and item.files_removed == 0
    assert item.files_skipped_in_use == 1
    assert _present(target)
    assert [e for e in lines if e.get("kind") in ("file", "dir")] == []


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
