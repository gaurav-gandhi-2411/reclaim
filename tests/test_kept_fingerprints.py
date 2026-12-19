from __future__ import annotations

# ADR-0047 addendum, hashing cost: a kept vault copy is fingerprinted ONCE when it is kept
# (size, mtime_ns, file ID, SHA-256 per regular file, in a sidecar the `needs_review` manifest line
# names); listing it later reuses a stored hash only while the file's current size + mtime + file
# ID still match, and hashes for real on any mismatch, on an older line without a fingerprint, or
# on an explicit `--verify`. Every fixture is a real file under pytest's tmp dir (the conftest
# redirects every profile root); hashing is counted by wrapping `fsverify._sha256_of`.
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from test_delete_postcondition import _apply, _candidate, _x
from test_vault_no_orphan import (
    _copy_then_hold,
    _hold_vault_copy_file,
    _make_tree,
    _run_recover,
    _skip_preflight,
)

import reclaim.executor as executor_module
from reclaim import fsverify
from reclaim.executor import (
    KEPT_FINGERPRINT_DIRNAME,
    SourceStillPresentError,
    read_manifest_entries,
)
from reclaim.recovery import kept_vault_copies

_N_FILES = 7  # len(test_vault_no_orphan._NAMES)


class _HashCounter:
    def __init__(self) -> None:
        self.calls: list[str] = []


@pytest.fixture
def hash_counter(monkeypatch: pytest.MonkeyPatch) -> _HashCounter:
    counter = _HashCounter()
    real = fsverify._sha256_of

    def counting(path: str) -> str | None:
        counter.calls.append(path)
        return real(path)

    monkeypatch.setattr(fsverify, "_sha256_of", counting)
    return counter


def _copy_then_fail_untagged(src: Path, dst: Path, *, is_dir: bool, **_k: object) -> None:
    """A real whole copy into the vault, then a failure that does NOT carry the "a copy was made"
    tag: `apply_batch` therefore never discards it and keeps all of it (7 files)."""
    os.makedirs(os.path.dirname(_x(dst)), exist_ok=True)  # noqa: PTH103, PTH120
    shutil.copytree(_x(src), _x(dst))
    raise SourceStillPresentError("source could not be removed")


@pytest.fixture
def kept_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A real kept copy: a whole 7-file vault copy of a 7-file tree, original untouched.
    Returns (original dir, vault copy dir)."""
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / "folder"
    _make_tree(top)
    monkeypatch.setattr(executor_module, "_atomic_move", _copy_then_fail_untagged)
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])
    vault = report.items[0].vault_path
    assert vault is not None
    return top, vault


def _manifest(tmp_path: Path) -> Path:
    return tmp_path / "manifest.jsonl"


def _sidecar(tmp_path: Path) -> Path:
    last = read_manifest_entries(_manifest(tmp_path))[-1]
    name = (last.model_extra or {})["fingerprint_sidecar"]
    return tmp_path / KEPT_FINGERPRINT_DIRNAME / name


def _states(tmp_path: Path, **kw: bool) -> list[str]:
    return [k.original_state for k in kept_vault_copies(_manifest(tmp_path), **kw)]


def test_keeping_a_copy_records_one_fingerprint_per_file_and_hashes_each_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hash_counter: _HashCounter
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
    # The settle comparison read all 7 files on both sides (14 reads) before discarding the
    # identical ones; only held.bin could not be removed. The keep-time pass reuses those reads for
    # the 7 source files and the 1 remaining vault file: nothing is read a second time.
    assert len(hash_counter.calls) == 2 * _N_FILES
    payload = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))
    assert payload["version"] == 1 and payload["streams_clean"] == {"vault": True, "source": True}
    assert list(payload["vault"]) == ["held.bin"] and len(payload["source"]) == _N_FILES
    for side in ("vault", "source"):
        for size, mtime_ns, _dev, ino, digest in payload[side].values():
            assert size > 0 and mtime_ns > 0 and ino != 0 and len(digest) == 64


def test_keeping_a_whole_copy_fingerprints_both_sides_in_full(
    tmp_path: Path, kept_copy: tuple[Path, Path]
) -> None:
    payload = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))
    assert len(payload["vault"]) == len(payload["source"]) == _N_FILES
    assert {k: v[4] for k, v in payload["vault"].items()} == {
        k: v[4] for k, v in payload["source"].items()
    }, "identical content: identical hashes"


def test_an_unchanged_load_does_not_hash_at_all(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    assert _states(tmp_path) == ["matches"]
    assert hash_counter.calls == [], "first listing after the keep reads no file"
    assert _states(tmp_path) == ["matches"]
    assert hash_counter.calls == [], "second listing reads no file either"
    # Control: the counter does see reads, so the zero above is not a broken probe.
    assert _states(tmp_path, verify=True) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES


def test_verify_forces_a_full_rehash_through_the_api_and_the_cli(
    tmp_path: Path,
    kept_copy: tuple[Path, Path],
    hash_counter: _HashCounter,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run_recover(tmp_path) == 1
    assert hash_counter.calls == []
    assert _run_recover(tmp_path, "--verify") == 1
    assert len(hash_counter.calls) == 2 * _N_FILES
    assert "KEPT_VAULT_COPY [matches]" in capsys.readouterr().out


def _rewrite_same_size_other_bytes(path: Path, *, mtime_shift_ns: int) -> None:
    size = os.stat(_x(path)).st_size  # noqa: PTH116
    before = os.stat(_x(path))  # noqa: PTH116
    with open(_x(path), "wb") as fh:  # noqa: PTH123
        fh.write(b"\xee" * size)
    # A real change moves mtime; the shift makes sure of it on a coarse clock.
    os.utime(_x(path), ns=(before.st_atime_ns, before.st_mtime_ns + mtime_shift_ns))


@pytest.mark.parametrize("side", ["vault", "original"])
def test_a_file_modified_after_the_keep_is_rehashed_and_reported_differs(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter, side: str
) -> None:
    top, vault = kept_copy
    _rewrite_same_size_other_bytes(
        (vault if side == "vault" else top) / "a.bin", mtime_shift_ns=5_000_000_000
    )
    assert _states(tmp_path) == ["differs"], "never `matches` on a stale fingerprint"
    assert any(call.endswith("a.bin") for call in hash_counter.calls), "the file was re-hashed"
    # Only the changed file (and its counterpart) is read: the other six are still trusted.
    assert len(hash_counter.calls) < 2 * _N_FILES


@pytest.mark.parametrize("side", ["vault", "original"])
def test_a_replaced_file_with_a_forged_mtime_but_another_file_id_is_rehashed(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter, side: str
) -> None:
    top, vault = kept_copy
    target = (vault if side == "vault" else top) / "a.bin"
    recorded = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))["vault"]["a.bin"]
    _size, mtime_ns, _dev, ino, _digest = recorded
    original_stat = os.stat(_x(target))  # noqa: PTH116
    replacement = target.with_name("a.bin.new")
    with open(_x(replacement), "wb") as fh:  # noqa: PTH123
        fh.write(b"\xee" * original_stat.st_size)  # same size, other bytes
    os.replace(_x(replacement), _x(target))  # another file behind the same name  # noqa: PTH105
    os.utime(_x(target), ns=(original_stat.st_atime_ns, mtime_ns))  # forged mtime
    forged = os.stat(_x(target))  # noqa: PTH116
    assert forged.st_size == original_stat.st_size and forged.st_mtime_ns == mtime_ns
    assert forged.st_ino != 0
    assert forged.st_ino != original_stat.st_ino, "premise: the replacement has its own file ID"
    if side == "vault":
        assert forged.st_ino != ino

    assert _states(tmp_path) == ["differs"]
    assert any(call.endswith("a.bin") for call in hash_counter.calls)


def test_an_older_manifest_line_without_a_fingerprint_still_lists_by_full_comparison(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    _top, vault = kept_copy
    manifest = _manifest(tmp_path)
    lines = []
    for raw in manifest.read_text(encoding="utf-8").splitlines():
        record = json.loads(raw)
        record.pop("fingerprint_sidecar", None)  # what a line written before this change holds
        lines.append(json.dumps(record))
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES, "no fingerprint: everything is hashed"
    assert not ((json.loads(lines[-1])).get("fingerprint_sidecar")), (
        "premise: the line really has no fingerprint"
    )

    # ...and the full comparison still catches a difference.
    _rewrite_same_size_other_bytes(vault / "a.bin", mtime_shift_ns=5_000_000_000)
    assert _states(tmp_path) == ["differs"]


@pytest.mark.parametrize("damage", ["missing", "garbage", "other_paths", "bad_item", "traversal"])
def test_an_unusable_fingerprint_sidecar_means_full_comparison_never_a_match_by_default(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter, damage: str
) -> None:
    sidecar = _sidecar(tmp_path)
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    if damage == "missing":
        sidecar.unlink()
    elif damage == "garbage":
        sidecar.write_text("{not json", encoding="utf-8")
    elif damage == "other_paths":
        payload["vault_path"] = "somewhere\\else"
        sidecar.write_text(json.dumps(payload), encoding="utf-8")
    elif damage == "bad_item":
        payload["vault"] = {rel: ["x", 1, 2, 3, "nope"] for rel in payload["vault"]}
        payload["source"] = {rel: [1] for rel in payload["source"]}
        sidecar.write_text(json.dumps(payload), encoding="utf-8")
    else:
        manifest = _manifest(tmp_path)
        lines = manifest.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[-1])
        record["fingerprint_sidecar"] = "..\\manifest.jsonl"
        manifest.write_text("\n".join([*lines[:-1], json.dumps(record)]) + "\n", encoding="utf-8")

    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES


def test_a_missing_file_fingerprint_hashes_that_file_only(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    sidecar = _sidecar(tmp_path)
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    del payload["vault"]["d.bin"]
    sidecar.write_text(json.dumps(payload), encoding="utf-8")

    assert _states(tmp_path) == ["matches"]
    assert [Path(c).name for c in hash_counter.calls] == ["d.bin"], "only the unrecorded file"


def test_a_zero_file_index_is_never_trusted() -> None:
    fp = fsverify.FileFingerprint(10, 5, 1, 0, "a" * 64)
    st = os.stat_result((0o100644, 0, 1, 1, 0, 0, 10, 0, 0, 0))
    assert not fp.matches(st)
    assert fsverify.FileFingerprint.from_json([10, 5, 1, 2, "a" * 64]) is not None
    for bad in (
        None,
        [1],
        [10, 5, 1, 2, "short"],
        ["10", 5, 1, 2, "a" * 64],
        [True, 5, 1, 2, "a" * 64],
    ):
        assert fsverify.FileFingerprint.from_json(bad) is None


def test_a_vault_copy_with_no_original_is_still_missing_and_reads_nothing(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    top, _vault = kept_copy
    shutil.rmtree(_x(top))
    assert _states(tmp_path) == ["missing"]
    assert hash_counter.calls == []
