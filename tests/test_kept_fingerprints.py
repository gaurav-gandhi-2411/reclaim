from __future__ import annotations

# ADR-0047 addendum, hashing cost: a kept vault copy is fingerprinted ONCE when it is kept
# (size, mtime_ns, file ID, SHA-256 per regular file, in a sidecar the `needs_review` manifest line
# names); listing it later reuses a stored hash only while the file's current size + mtime + file
# ID still match, and hashes for real on any mismatch, on an older line without a fingerprint, or
# on an explicit `--verify`. Every fixture is a real file under pytest's tmp dir (the conftest
# redirects every profile root); hashing is counted by wrapping `fsverify._sha256_of`.
import ctypes
import hashlib
import json
import mmap
import os
import shutil
import time
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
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


def _keep_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "folder"
) -> tuple[Path, Path]:
    _skip_preflight(monkeypatch)
    top = tmp_path / "src" / name
    _make_tree(top)
    monkeypatch.setattr(executor_module, "_atomic_move", _copy_then_fail_untagged)
    report = _apply(tmp_path, [_candidate(top, is_dir=True, size_bytes=9000, retention_days=30)])
    vault = report.items[0].vault_path
    assert vault is not None
    return top, vault


@pytest.fixture
def needs_usn(tmp_path: Path) -> None:
    """Skip where this volume gives no USN (FAT/exFAT, no change journal): there every listing
    re-hashes by design, so the "no hashing" assertions cannot hold; the fail-closed tests below
    do not need it."""
    probe = tmp_path / "usn-probe.bin"
    probe.write_bytes(b"x")
    if fsverify.file_usn(_x(probe)) is None:
        pytest.skip("this volume reports no USN for a new file")


@pytest.fixture
def kept_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, needs_usn: None
) -> tuple[Path, Path]:
    """A real kept copy: a whole 7-file vault copy of a 7-file tree, original untouched.
    Returns (original dir, vault copy dir)."""
    return _keep_a_copy(tmp_path, monkeypatch)


def _manifest(tmp_path: Path) -> Path:
    return tmp_path / "manifest.jsonl"


def _sidecar(tmp_path: Path) -> Path:
    last = read_manifest_entries(_manifest(tmp_path))[-1]
    name = (last.model_extra or {})["fingerprint_sidecar"]
    return tmp_path / KEPT_FINGERPRINT_DIRNAME / name


def _states(tmp_path: Path, **kw: bool) -> list[str]:
    return [k.original_state for k in kept_vault_copies(_manifest(tmp_path), **kw)]


def test_keeping_a_copy_records_one_fingerprint_per_file_and_hashes_each_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hash_counter: _HashCounter, needs_usn: None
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
    assert payload["version"] == 2 and payload["streams_clean"] == {"vault": True, "source": True}
    assert list(payload["vault"]) == ["held.bin"] and len(payload["source"]) == _N_FILES
    for side in ("vault", "source"):
        for size, mtime_ns, _dev, ino, usn, digest in payload[side].values():
            assert size > 0 and mtime_ns > 0 and ino != 0 and usn > 0 and len(digest) == 64


def test_keeping_a_whole_copy_fingerprints_both_sides_in_full(
    tmp_path: Path, kept_copy: tuple[Path, Path]
) -> None:
    payload = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))
    assert len(payload["vault"]) == len(payload["source"]) == _N_FILES
    assert {k: v[5] for k, v in payload["vault"].items()} == {
        k: v[5] for k, v in payload["source"].items()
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
    _size, mtime_ns, _dev, ino, _usn, _digest = recorded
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


def _write_sidecar(tmp_path: Path, data: str | bytes, *, resign: bool = True) -> None:
    """Replace the sidecar's bytes and (by default) re-record its digest on the manifest line, so
    the damage under test is what the reader sees, not just a digest mismatch."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    _sidecar(tmp_path).write_bytes(raw)
    if resign:
        _set_manifest_field(tmp_path, "fingerprint_sha256", hashlib.sha256(raw).hexdigest())


def _set_manifest_field(tmp_path: Path, key: str, value: str | None) -> None:
    manifest = _manifest(tmp_path)
    lines = manifest.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[-1])
    record[key] = value
    manifest.write_text("\n".join([*lines[:-1], json.dumps(record)]) + "\n", encoding="utf-8")


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "garbage",
        "other_paths",
        "bad_item",
        "traversal",
        "version",
        "old_5_field_item",
        "case_variant_keys",
    ],
)
def test_an_unusable_fingerprint_sidecar_means_full_comparison_never_a_match_by_default(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter, damage: str
) -> None:
    sidecar = _sidecar(tmp_path)
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    if damage == "missing":
        sidecar.unlink()
    elif damage == "garbage":
        _write_sidecar(tmp_path, "{not json")
    elif damage == "other_paths":
        payload["vault_path"] = "somewhere\\else"
        _write_sidecar(tmp_path, json.dumps(payload))
    elif damage == "bad_item":
        payload["vault"] = {rel: ["x", 1, 2, 3, 4, "nope"] for rel in payload["vault"]}
        payload["source"] = {rel: [1] for rel in payload["source"]}
        _write_sidecar(tmp_path, json.dumps(payload))
    elif damage == "version":
        # M9: a well-formed, correctly signed sidecar of another format version is never used.
        payload["version"] = 1
        _write_sidecar(tmp_path, json.dumps(payload))
    elif damage == "case_variant_keys":
        # A fingerprint is looked up by the exact relative path, never by a case-folded one.
        for side in ("vault", "source"):
            payload[side] = {rel.upper(): v for rel, v in payload[side].items()}
        _write_sidecar(tmp_path, json.dumps(payload))
    elif damage == "old_5_field_item":
        # What the previous commit wrote (no USN): item shape rejected, file hashed.
        for side in ("vault", "source"):
            payload[side] = {rel: [*v[:4], v[5]] for rel, v in payload[side].items()}
        _write_sidecar(tmp_path, json.dumps(payload))
    else:
        # M8: a traversal name that WOULD parse as a valid, correctly signed sidecar one level up.
        good = sidecar.read_bytes()
        (tmp_path / "elsewhere.json").write_bytes(good)
        _set_manifest_field(tmp_path, "fingerprint_sidecar", "..\\elsewhere.json")

    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES


def test_a_sidecar_whose_digest_does_not_match_the_manifest_line_is_not_used(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    payload = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))
    payload["source"]["a.bin"][5] = "f" * 64  # a forged hash: still a perfectly well-formed file
    _write_sidecar(tmp_path, json.dumps(payload), resign=False)
    assert _states(tmp_path) == ["matches"], "full comparison: the real files are identical"
    assert len(hash_counter.calls) == 2 * _N_FILES
    hash_counter.calls.clear()

    _set_manifest_field(tmp_path, "fingerprint_sha256", "0" * 64)  # a wrong digest recorded
    _write_sidecar(tmp_path, _sidecar(tmp_path).read_bytes(), resign=False)
    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES

    # A line with no digest at all (what the previous commit wrote) is not trusted either.
    _set_manifest_field(tmp_path, "fingerprint_sha256", None)
    hash_counter.calls.clear()
    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES


def test_the_sidecar_is_written_atomically_before_the_manifest_line(
    tmp_path: Path, kept_copy: tuple[Path, Path]
) -> None:
    sidecar = _sidecar(tmp_path)
    assert sorted(p.name for p in sidecar.parent.iterdir()) == [sidecar.name], "no tmp left over"
    record = json.loads(_manifest(tmp_path).read_text(encoding="utf-8").splitlines()[-1])
    assert record["fingerprint_sha256"] == hashlib.sha256(sidecar.read_bytes()).hexdigest()


def test_a_missing_file_fingerprint_hashes_that_file_only(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    payload = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))
    del payload["vault"]["d.bin"]
    _write_sidecar(tmp_path, json.dumps(payload))

    assert _states(tmp_path) == ["matches"]
    assert [Path(c).name for c in hash_counter.calls] == ["d.bin"], "only the unrecorded file"


def _stat_like(**over: int) -> Any:
    """A stand-in for an lstat result that carries exactly the fields `matches` reads (a real
    `os.stat_result` built from a tuple has `st_mtime_ns` None, which made the old zero-index test
    pass for the wrong reason)."""
    fields = {
        "st_mode": 0o100644,
        "st_size": 10,
        "st_mtime_ns": 5,
        "st_dev": 1,
        "st_ino": 2,
        **over,
    }
    return SimpleNamespace(**fields)


def test_a_zero_file_index_is_never_trusted() -> None:
    fp = fsverify.FileFingerprint(10, 5, 1, 0, 77, "a" * 64)
    assert not fp.matches(_stat_like(st_ino=0), 77), "only the zero index differs from the control"
    control = fsverify.FileFingerprint(10, 5, 1, 2, 77, "a" * 64)
    assert control.matches(_stat_like(), 77), "control: every other field equal, index real"
    assert fsverify.FileFingerprint.from_json([10, 5, 1, 2, 77, "a" * 64]) is not None
    for bad in (
        None,
        [1],
        [10, 5, 1, 2, 77, "short"],
        ["10", 5, 1, 2, 77, "a" * 64],
        [True, 5, 1, 2, 77, "a" * 64],
        [10, 5, 1, 2, 0, "a" * 64],  # no USN recorded: never a fingerprint
        [10, 5, 1, 2, "a" * 64],  # the 5-field shape of the previous commit
    ):
        assert fsverify.FileFingerprint.from_json(bad) is None


@pytest.mark.parametrize(
    ("change", "usn"),
    [
        ({"st_size": 11}, 77),
        ({"st_mtime_ns": 6}, 77),
        ({"st_dev": 9}, 77),  # M3: the volume serial is part of the file ID
        ({"st_ino": 3}, 77),
        ({}, 78),  # only the USN moved
        ({}, None),  # USN unavailable now
        ({}, 0),  # USN 0 now: "trusted" would be the mutant
        ({"st_mode": 0o040755}, 77),  # no longer a regular file
    ],
)
def test_matches_needs_every_field_equal_and_the_usn_available(
    change: dict[str, int], usn: int | None
) -> None:
    fp = fsverify.FileFingerprint(10, 5, 1, 2, 77, "a" * 64)
    assert fp.matches(_stat_like(), 77)
    assert not fp.matches(_stat_like(**change), usn)


def test_a_stored_usn_of_zero_is_never_trusted() -> None:
    fp = fsverify.FileFingerprint(10, 5, 1, 2, 0, "a" * 64)  # hand-built: a zero USN on both sides
    assert not fp.matches(_stat_like(), 0)
    assert not fp.matches(_stat_like(), None)


def test_a_vault_copy_with_no_original_is_still_missing_and_reads_nothing(
    tmp_path: Path, kept_copy: tuple[Path, Path], hash_counter: _HashCounter
) -> None:
    top, _vault = kept_copy
    shutil.rmtree(_x(top))
    assert _states(tmp_path) == ["missing"]
    assert hash_counter.calls == []


# --- F1 (third review): writes that change neither size, mtime nor file ID ----------------------
# Each scenario changes a.bin's CONTENT on one side. Base c688f36 hashed everything (`differs`);
# the previous fingerprint commit trusted the stored hash and said `matches`, after which the CLI
# tells the user to delete the vault copy. With the USN in the fingerprint it must say `differs`.

_BAD = b"\xee"


def _scn_inplace_then_utime(f: Path) -> None:
    st = os.lstat(_x(f))
    with open(_x(f), "r+b") as fh:  # noqa: PTH123
        fh.write(_BAD * st.st_size)
    os.utime(_x(f), ns=(st.st_atime_ns, st.st_mtime_ns))


def _scn_mmap_write(f: Path) -> None:
    time.sleep(1.2)  # the reviewer's probe: let a lazy timestamp update show up if there is one
    with open(_x(f), "r+b") as fh:  # noqa: PTH123
        view = mmap.mmap(fh.fileno(), 0)
        view[:] = _BAD * len(view)
        view.flush()
        view.close()
    time.sleep(1.2)


def _scn_setfiletime_minus_one(f: Path) -> None:
    size = os.lstat(_x(f)).st_size
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    handle = k32.CreateFileW(_x(f), 0xC0000000, 0, None, 3, 0x80, None)
    assert handle not in (None, -1)
    ft = wintypes.FILETIME(0xFFFFFFFF, 0xFFFFFFFF)  # "do not update LastWrite on this handle"
    assert k32.SetFileTime(handle, None, None, ctypes.byref(ft))
    written = wintypes.DWORD(0)
    assert k32.WriteFile(handle, _BAD * size, size, ctypes.byref(written), None)
    k32.CloseHandle(handle)


def _scn_copy2_over_with_forged_mtime(f: Path) -> None:
    st = os.lstat(_x(f))
    other = f.with_name("other.bin")
    Path(_x(other)).write_bytes(_BAD * st.st_size)
    shutil.copy2(_x(other), _x(f))
    os.utime(_x(f), ns=(st.st_atime_ns, st.st_mtime_ns))
    os.remove(_x(other))  # noqa: PTH107


_F1_SCENARIOS = {
    "inplace_rewrite_then_utime": _scn_inplace_then_utime,
    "mmap_write": _scn_mmap_write,
    "setfiletime_minus_one_write": _scn_setfiletime_minus_one,
    "copy2_over_forged_mtime": _scn_copy2_over_with_forged_mtime,
}
# The two a test can force deterministically keep every stat field by construction.
_STAT_PRESERVING = {"inplace_rewrite_then_utime", "copy2_over_forged_mtime"}


@pytest.mark.parametrize("side", ["original", "vault"])
@pytest.mark.parametrize("scenario", list(_F1_SCENARIOS))
def test_f1_a_write_that_keeps_size_mtime_and_file_id_is_still_reported_differs(
    tmp_path: Path, kept_copy: tuple[Path, Path], scenario: str, side: str
) -> None:
    top, vault = kept_copy
    target = (top if side == "original" else vault) / "a.bin"
    st = os.lstat(_x(target))
    before = (st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)
    _F1_SCENARIOS[scenario](target)
    st = os.lstat(_x(target))
    after = (st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)
    if scenario in _STAT_PRESERVING:
        assert after == before, "premise: this scenario leaves every stat field alone"
    assert Path(_x(target)).read_bytes()[:1] == _BAD, "premise: the content really changed"

    assert _states(tmp_path) == ["differs"], "default listing (fingerprints) must not say matches"
    assert _states(tmp_path, verify=True) == ["differs"], "control: a full hash agrees"


# --- fail closed: no USN means hash -------------------------------------------------------------


@pytest.mark.parametrize("unavailable", [None, 0])
def test_a_missing_or_zero_usn_at_listing_forces_a_rehash(
    tmp_path: Path,
    kept_copy: tuple[Path, Path],
    hash_counter: _HashCounter,
    monkeypatch: pytest.MonkeyPatch,
    unavailable: int | None,
) -> None:
    assert _states(tmp_path) == ["matches"] and hash_counter.calls == [], "control: reused"
    monkeypatch.setattr(fsverify, "file_usn", lambda _p: unavailable)
    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES, "every file hashed: nothing trusted"


def test_no_usn_at_keep_time_records_no_fingerprint_and_listing_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hash_counter: _HashCounter
) -> None:
    monkeypatch.setattr(fsverify, "file_usn", lambda _p: None)
    _keep_a_copy(tmp_path, monkeypatch)
    payload = json.loads(_sidecar(tmp_path).read_text(encoding="utf-8"))
    assert payload["vault"] == {} and payload["source"] == {}
    hash_counter.calls.clear()
    assert _states(tmp_path) == ["matches"]
    assert len(hash_counter.calls) == 2 * _N_FILES


# --- F1 keep time: a file that changes WHILE it is hashed gets no fingerprint (M10) -------------


def _hash_then(real: Any, mutate: Any) -> Any:
    def hashing(path: str) -> str | None:
        digest = real(path)
        mutate(path)
        return digest

    return hashing


@pytest.mark.parametrize(
    "how", ["mtime_moves", "mtime_moves_usn_constant", "usn_moves_stat_forged"]
)
def test_a_file_that_changes_while_it_is_hashed_is_not_fingerprinted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, needs_usn: None, how: str
) -> None:
    f = tmp_path / "f.bin"
    f.write_bytes(b"A" * 4096)
    st = os.lstat(_x(f))
    if how == "mtime_moves_usn_constant":  # isolates the stat re-check from the USN re-check
        monkeypatch.setattr(fsverify, "file_usn", lambda _p: 5)

    def mutate(path: str) -> None:
        if how.startswith("mtime_moves"):
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        else:
            with open(path, "r+b") as fh:  # noqa: PTH123
                fh.write(_BAD * 4096)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))  # stat looks untouched

    monkeypatch.setattr(fsverify, "_sha256_of", _hash_then(fsverify._sha256_of, mutate))
    record: dict[str, fsverify.FileFingerprint] = {}
    digest = fsverify._content_hash(_x(f), "f.bin", None, record)
    assert digest is not None
    assert record == {}, "changed mid-hash: no fingerprint, it is hashed again when listed"


def test_a_stored_fingerprint_is_never_reused_for_a_file_that_cannot_be_statted(
    tmp_path: Path,
) -> None:
    fp = fsverify.FileFingerprint(10, 5, 1, 2, 77, "a" * 64)
    assert (
        fsverify._content_hash(_x(tmp_path / "gone.bin"), "gone.bin", {"gone.bin": fp}, None)
        is None
    )


def test_a_file_that_does_not_change_while_hashed_is_fingerprinted_with_its_usn(
    tmp_path: Path, needs_usn: None
) -> None:
    f = tmp_path / "f.bin"
    f.write_bytes(b"A" * 4096)
    record: dict[str, fsverify.FileFingerprint] = {}
    digest = fsverify._content_hash(_x(f), "f.bin", None, record)
    usn = fsverify.file_usn(_x(f))
    assert usn is not None and record["f.bin"].usn == usn and record["f.bin"].sha256 == digest


# --- F5: a resolved kept copy's sidecar is deleted ---------------------------------------------


def _live_names(tmp_path: Path) -> list[str]:
    directory = tmp_path / KEPT_FINGERPRINT_DIRNAME
    return sorted(p.name for p in directory.iterdir()) if directory.is_dir() else []


def _reconcile(tmp_path: Path) -> None:
    from reclaim.recovery import reconcile_manifest

    reconcile_manifest(_manifest(tmp_path), tmp_path / "vault")


def test_the_sidecar_survives_while_its_copy_is_kept_and_goes_when_it_is_resolved(
    tmp_path: Path, kept_copy: tuple[Path, Path]
) -> None:
    _top, vault = kept_copy
    name = _sidecar(tmp_path).name
    _reconcile(tmp_path)
    assert _live_names(tmp_path) == [name], "still kept: its fingerprints are still needed"
    shutil.rmtree(_x(vault))  # resolved: the vault copy is gone
    _reconcile(tmp_path)
    assert _live_names(tmp_path) == []


def test_purge_never_selects_a_kept_copy_so_it_cannot_be_the_resolving_path(
    tmp_path: Path, kept_copy: tuple[Path, Path]
) -> None:
    """Why only `reclaim recover --apply` cleans sidecars: a kept copy is `needs_review`, which
    `fold_latest_manifest_entries` never yields, so `purge_expired` never touches it."""
    from reclaim.purge import purge_eligible_entries

    assert purge_eligible_entries(_manifest(tmp_path), time.time()) == []


def test_cleanup_deletes_an_orphan_sidecar_and_only_bare_named_regular_json_files(
    tmp_path: Path, kept_copy: tuple[Path, Path]
) -> None:
    directory = tmp_path / KEPT_FINGERPRINT_DIRNAME
    real = _sidecar(tmp_path).name
    (directory / "orphan.json").write_text("{}", encoding="utf-8")  # no manifest line names it
    (directory / "notes.txt").write_text("keep me", encoding="utf-8")
    (directory / "adir.json").mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    manifest_before = _manifest(tmp_path).read_bytes()

    assert executor_module.cleanup_fingerprint_sidecars(_manifest(tmp_path)) == 1
    assert _live_names(tmp_path) == sorted(["adir.json", real, "notes.txt"])
    assert outside.exists() and _manifest(tmp_path).read_bytes() == manifest_before


def test_cleanup_keeps_a_sidecar_whose_vault_copy_cannot_be_judged(
    tmp_path: Path, kept_copy: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _top, vault = kept_copy
    shutil.rmtree(_x(vault))
    monkeypatch.setattr(fsverify, "entry_state", lambda _p: "unknown")  # e.g. access denied
    assert executor_module.cleanup_fingerprint_sidecars(_manifest(tmp_path)) == 0
    assert len(_live_names(tmp_path)) == 1, "unknown counts as still there: nothing deleted"


def test_cleanup_with_no_manifest_deletes_nothing(tmp_path: Path) -> None:
    directory = tmp_path / KEPT_FINGERPRINT_DIRNAME
    directory.mkdir()
    (directory / "x.json").write_text("{}", encoding="utf-8")
    assert executor_module.cleanup_fingerprint_sidecars(_manifest(tmp_path)) == 0
    assert _live_names(tmp_path) == ["x.json"], "no manifest to judge by: fail closed"
