from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_deletion_manifest import (
    DAY,
    RUN_ID,
    UV_IN_USE,
    Machine,
    _listing,
    _manifest,
    _norm,
    _read,
    _write,
)

from reclaim import autoclean_state, cli, notifications
from reclaim import deletion_manifest as dm
from reclaim import regenerable as rg
from reclaim.api import service
from reclaim.api.schemas import RegenerableCleanResponse
from reclaim.regenerable import CommandResult

# The class of defect under test: recording the manifest must be INCAPABLE of changing what is
# deleted or how an item is reported. The differential test is the load-bearing one -- the same
# seeded tree is cleaned with the manifest on and off and the outcomes must be identical.

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="NTFS names, times and junctions")

LOCKED_NAME = "held.tmp"


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def _seed(m: Machine, base: Path) -> dict[str, bool]:
    """Seeds `m.temp`/`m.crash` with the awkward cases. Returns which optional ones could be set
    on this machine (1601 times and lone-surrogate names depend on the filesystem)."""
    t0 = time.time()
    made: dict[str, bool] = {}
    d = m.temp / "dirA"
    for i in range(5):
        _write(d / f"f{i}.bin", 10, t0)
    os.utime(d / "f1.bin", (-86400.0 * 365, -86400.0 * 365))  # 1969
    try:
        os.utime(d / "f3.bin", (-11644473600.0, -11644473600.0))  # 1601-01-01
        # Windows may accept the call yet store something else: only claim what reads back.
        made["1601"] = (d / "f3.bin").lstat().st_mtime == -11644473600.0
    except (OSError, OverflowError, ValueError):
        made["1601"] = False
    os.utime(d, (t0, t0))
    bad = str(m.temp / "bad\udc80name.bin")
    try:
        fd = os.open(bad, os.O_CREAT | os.O_WRONLY)
        os.write(fd, b"y")
        os.close(fd)
        os.utime(bad, (t0, t0))
        made["surrogate"] = True
    except (OSError, ValueError):
        made["surrogate"] = False
    for i in range(620):  # > FLUSH_EVERY lines: the buffer is flushed mid-run
        _write(m.temp / "many" / f"n{i:04d}.bin", 3, t0)
    _write(m.temp / "nested" / "x" / "y" / "z.bin", 7, t0)
    _write(m.temp / LOCKED_NAME, 9, t0)
    _write(m.temp / "young.bin", 5, m.now - DAY)
    _write(m.crash / "a.dmp", 11, t0)
    outside = base / "precious"
    _write(outside / "keep.txt", 2, t0)
    subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(m.temp / "link"), str(outside)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    return made


def _outcome(m: Machine, report: rg.RegenerableReport, base: Path) -> tuple[object, ...]:
    remaining = sorted(
        os.path.relpath(p, base) for p in _listing(m.temp, m.crash, base / "precious")
    )
    items = [
        (i.key, i.status, i.bytes_removed, i.files_removed, i.files_skipped_in_use)
        for i in report.items
    ]
    return remaining, items, report.bytes_removed


def _clean(m: Machine, base: Path, *, with_manifest: bool) -> rg.RegenerableReport:
    env = m.env()
    env.has_open_handle = lambda p: Path(p).name == LOCKED_NAME
    if with_manifest:
        return rg.run_regenerable_clean(env, apply=True, audit_log_path=m.audit, run_id=RUN_ID)
    return rg.run_regenerable_clean(env, apply=True, audit_log_path=None, run_id=RUN_ID)


# GOLDEN expectations, written from the rules (ADR-0034/0036), NOT from running the code. The
# seed has now = real time + 30 d, so every entry written "just now" is 30 d old (>= the 7 d floor):
#   goes: dirA (5 files x 10 B, whatever their mtime, incl. 1969), bad\udc80name.bin (1 B),
#         many/ (620 x 3 B = 1,860 B), nested/x/y/z.bin (7 B), crash0's a.dmp (11 B), and the
#         junction `link` (removed as a link: counts as neither bytes nor a file).
#   stays: held.tmp (open handle -> skipped, 1 file counted in use), young.bin (1 d old, under the
#         floor), precious/keep.txt (the junction's target is never touched).
# temp0: files 5 + 1 + 620 + 1 = 627, bytes 50 + 1 + 1,860 + 7 = 1,918, skipped 1.
# crash0: 1 file, 11 B. Every tool is absent from PATH and no browser cache dir exists.
_GOLDEN_REMAINING = sorted(
    [
        str(Path("home", "AppData", "Local", "Temp", "held.tmp")),
        str(Path("home", "AppData", "Local", "Temp", "young.bin")),
        str(Path("precious", "keep.txt")),
    ]
)
_GOLDEN_ITEMS = {
    "pip": ("skipped_tool_missing", 0, 0, 0),
    "npm": ("skipped_tool_missing", 0, 0, 0),
    "conda": ("skipped_tool_missing", 0, 0, 0),
    "yarn": ("skipped_tool_missing", 0, 0, 0),
    "uv": ("skipped_tool_missing", 0, 0, 0),
    "temp0": ("cleaned", 1918, 627, 1),
    "crash0": ("cleaned", 11, 1, 0),
    "chrome": ("skipped_not_present", 0, 0, 0),
    "edge": ("skipped_not_present", 0, 0, 0),
    "brave": ("skipped_not_present", 0, 0, 0),
    "firefox": ("skipped_not_present", 0, 0, 0),
}
_GOLDEN_BYTES = 1918 + 11


def _assert_golden(outcome: tuple[object, ...], label: str) -> None:
    remaining, items, total = outcome
    assert remaining == _GOLDEN_REMAINING, label
    got = {key: (status, b, f, s) for key, status, b, f, s in items}  # type: ignore[misc, union-attr]
    assert got == _GOLDEN_ITEMS, label
    assert total == _GOLDEN_BYTES, label


def test_manifest_on_and_off_delete_exactly_the_same_things(tmp_path: Path) -> None:
    outcomes = []
    with_manifest = None
    for label, flag in (("on", True), ("off", False)):
        base = tmp_path / label
        base.mkdir()
        m = Machine(base)
        m.now = time.time() + 30 * DAY
        made = _seed(m, base)
        before = _listing(m.temp, m.crash)
        report = _clean(m, base, with_manifest=flag)
        outcomes.append(_outcome(m, report, base))
        _assert_golden(outcomes[-1], f"manifest {label}")
        if flag:
            with_manifest = (m, before, _listing(m.temp, m.crash), report, made)
    assert outcomes[0] == outcomes[1], (
        "the manifest changed what was deleted or how it was reported"
    )
    assert all(status != "failed" for _k, status, *_r in outcomes[0][1])  # type: ignore[misc]

    assert with_manifest is not None
    m, before, after, report, made = with_manifest
    assert made["surrogate"], "NTFS accepts a lone surrogate in a name; the seed must exist"
    gone = {_norm(p): before[p] for p in before.keys() - after.keys()}
    lines = _manifest(m)
    entries = lines[1:-1]
    listed = {_norm(str(e["path"])) for e in entries}
    footer = lines[-1]
    # Nothing is unlisted without the footer/audit row saying so.
    assert listed == set(gone)
    assert footer["incomplete"] is False and footer["truncated"] is False
    assert report.manifest_incomplete is False and report.manifest_truncated is False
    assert len(entries) > dm.FLUSH_EVERY, "the seed must cross a mid-run flush"

    raw = (m.manifests / f"{RUN_ID}.jsonl").read_text(encoding="ascii")  # pure ASCII on disk
    assert "\\udc80" in raw
    odd = {str(e["path"]): e for e in entries}
    assert odd[str(m.temp / "bad\udc80name.bin")]["size"] == 1
    d = m.temp / "dirA"
    assert odd[str(d / "f1.bin")]["mtime"] == "1969-01-01T00:00:00+00:00"
    if made["1601"]:
        assert odd[str(d / "f3.bin")]["mtime"] == "1601-01-01T00:00:00+00:00"


@pytest.mark.parametrize(
    ("target", "exc"),
    [
        ("record_deleted", RuntimeError),
        ("_add", ValueError),
        ("_flush", ValueError),
        ("_emit", UnicodeEncodeError),
        ("close", RuntimeError),
    ],
)
def test_any_manifest_exception_leaves_deletion_and_the_audit_row_intact(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, target: str, exc: type[Exception]
) -> None:
    files = [_write(machine.temp / f"f{i}.bin", 10, time.time()) for i in range(4)]

    def boom(*_a: object, **_k: object) -> None:
        raise exc("injected") if exc is not UnicodeEncodeError else exc("x", "y", 0, 1, "injected")

    monkeypatch.setattr(dm.DeletionManifest, target, boom)
    report = machine.run()

    assert not any(f.exists() for f in files)
    assert report.bytes_removed == 40
    assert next(i for i in report.items if i.key == "temp0").status == "cleaned"
    summary = _read(machine.audit)[-1]
    assert summary["summary"] is True and summary["bytes_removed"] == 40
    assert summary["manifest_incomplete"] is True


def test_odd_mtime_does_not_stop_the_rest_of_the_item(machine: Machine) -> None:
    d = machine.temp / "dirA"
    for i in range(5):
        _write(d / f"f{i}.bin", 10, time.time())
    os.utime(d / "f2.bin", (-86400.0 * 365, -86400.0 * 365))
    report = machine.run()
    assert not d.exists() and report.bytes_removed == 50
    entry = next(e for e in _manifest(machine)[1:-1] if str(e["path"]).endswith("f2.bin"))
    assert entry["mtime"] == "1969-01-01T00:00:00+00:00"


def test_unrepresentable_mtime_is_recorded_as_null_with_the_raw_value() -> None:
    assert dm._mtime_fields(float("nan"))["mtime"] is None
    assert dm._mtime_fields(1e18) == {"mtime": None, "mtime_raw": "1e+18"}
    assert dm._mtime_fields(0.0) == {"mtime": "1970-01-01T00:00:00+00:00"}


def test_existing_manifest_is_never_overwritten(machine: Machine) -> None:
    machine.manifests.mkdir(parents=True)
    keep = machine.manifests / f"{RUN_ID}.jsonl"
    keep.write_text("precious audit data\n", encoding="utf-8")
    target = _write(machine.temp / "old.bin", 10, time.time())
    report = machine.run()
    assert not target.exists()
    assert keep.read_text(encoding="utf-8") == "precious audit data\n"
    assert report.manifest_incomplete is True


def test_bytes_counted_equal_bytes_written(tmp_path: Path) -> None:
    m = dm.DeletionManifest(tmp_path / "m", RUN_ID, started_at=0.0, trigger="t")
    st = (tmp_path / "x").parent.stat()
    for i in range(30):
        m.record_deleted(f"p{i}", st, "temp0", "dir")
    m.close(1.0)
    assert (tmp_path / "m" / f"{RUN_ID}.jsonl").stat().st_size == m._written_bytes


def test_byte_cap_overshoots_by_at_most_one_line_and_the_footer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm, "MAX_BYTES_PER_RUN", 1000)
    m = dm.DeletionManifest(tmp_path / "m", RUN_ID, started_at=0.0, trigger="t")
    st = tmp_path.stat()
    for i in range(100):
        m.record_deleted(f"p{i:04d}", st, "temp0", "dir")
    before_footer = m._written_bytes + m._pending_bytes
    m.close(1.0)
    longest = 200
    assert before_footer <= 1000 + longest
    assert m.truncated and m.listed < 100


def test_link_removal_counts_zero_bytes_like_the_report(tmp_path: Path) -> None:
    f = _write(tmp_path / "f", 123, time.time())
    m = dm.DeletionManifest(tmp_path / "m", RUN_ID, started_at=0.0, trigger="t")
    m.record_deleted(str(f), f.lstat(), "temp0", "file", link=True)
    m.record_deleted(str(f), f.lstat(), "temp0", "file")
    summary = m.close(1.0)
    footer = _read(tmp_path / "m" / f"{RUN_ID}.jsonl")[-1]
    assert footer["bytes_deleted"] == 123 and footer["files_deleted"] == 1
    assert footer["links_deleted"] == 1 and summary.incomplete is False


# --- the manifest folder itself being a link ----------------------------------------


def test_manifest_dir_that_is_a_junction_is_not_written_or_rotated(
    machine: Machine, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    decoy = elsewhere / "111111111111.jsonl"
    decoy.write_text("not ours to rotate", encoding="utf-8")
    machine.manifests.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(machine.manifests), str(elsewhere)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    target = _write(machine.temp / "old.bin", 10, time.time())
    report = machine.run()
    assert not target.exists() and report.bytes_removed == 10
    assert report.manifest_incomplete is True
    assert sorted(p.name for p in elsewhere.iterdir()) == ["111111111111.jsonl"]
    assert dm.rotate(machine.manifests, keep="x", max_files=0, max_total_bytes=0) == 0
    assert decoy.exists()


# --- B: the uv in-use marker must not hide a real failure -----------------------------------------


def test_uv_that_got_the_lock_and_then_failed_is_failed_not_retried(machine: Machine) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    out = f"{UV_IN_USE}\nPruning cache at: C:\\x\\uv\\cache\nerror: failed to remove file"
    machine.effect["uv"] = CommandResult(2, "", out)
    item = next(i for i in machine.run(audit_log_path=None).items if i.key == "uv")
    assert item.status == "failed"
    assert "failed to remove file" in item.detail


def test_uv_that_never_got_the_lock_is_a_skip(machine: Machine) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    machine.effect["uv"] = CommandResult(2, "", UV_IN_USE)
    item = next(i for i in machine.run(audit_log_path=None).items if i.key == "uv")
    assert item.status == "skipped_in_use"


def test_the_in_use_marker_only_counts_for_uv(machine: Machine) -> None:
    _write(machine.local / "npm-cache" / "a", 100, time.time())
    machine.on_path.add("npm")
    machine.effect["npm"] = CommandResult(1, "", UV_IN_USE)
    item = next(i for i in machine.run(audit_log_path=None).items if i.key == "npm")
    assert item.status == "failed"


# --- trigger from the CLI -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "trigger"),
    [(["--apply"], "auto-clean-manual"), (["--apply", "--scheduled"], "auto-clean-scheduled")],
)
def test_cli_passes_a_distinct_trigger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    argv: list[str],
    trigger: str,
) -> None:
    monkeypatch.setattr(cli, "assert_not_elevated", lambda: None)
    monkeypatch.setattr(autoclean_state, "utc_now", lambda: datetime(2026, 10, 5, tzinfo=UTC))
    monkeypatch.setattr(notifications, "send_autoclean_toast", lambda *_a: True)
    calls: list[dict[str, object]] = []

    def fake(**kwargs: object) -> RegenerableCleanResponse:
        calls.append(kwargs)
        return RegenerableCleanResponse(
            run_id="run-1",
            apply=True,
            items=[],
            bytes_removed=0,
            bytes_removed_human="0 B",
            files_skipped_in_use=0,
            disk_free_before_bytes=None,
            disk_free_after_bytes=None,
            disk_free_delta_bytes=None,
            percent_used_after=None,
            duration_seconds=0.1,
            excluded_applied=0,
        )

    monkeypatch.setattr(service, "regenerable_clean_response", fake)
    cfg = tmp_path / "config.toml"
    cfg.write_text("[autoclean]\nenabled = true\n", encoding="utf-8")
    assert cli.main(["auto-clean", *argv, "--config", str(cfg), "--json"]) == 0
    assert [c["trigger"] for c in calls] == [trigger]
    _ = (json, timedelta)


# --- uv: contention vs a real error behind the same first line ---------------------


@pytest.mark.parametrize(
    ("tail", "status"),
    [
        ("", "skipped_in_use"),  # contention only
        ("error: failed to open lock file: Access is denied. (os error 5)", "failed"),
        ("error: something else broke", "failed"),
        ("error: Timeout (5s) when waiting for lock on cache", "skipped_in_use"),
    ],
)
def test_uv_contention_line_followed_by_a_real_error_stays_failed(
    machine: Machine, tail: str, status: str
) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    machine.effect["uv"] = CommandResult(2, "", f"{UV_IN_USE}\n{tail}".strip())
    item = next(i for i in machine.run(audit_log_path=None).items if i.key == "uv")
    assert item.status == status


# --- rotation races ----------------------------------------


def _runs(directory: Path, count: int) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    names = [f"{i:012x}.jsonl" for i in range(count)]
    base = time.time() - 10_000
    for i, name in enumerate(names):
        (directory / name).write_bytes(b"x" * 10)
        os.utime(directory / name, (base + i, base + i))
    return names


def test_rotation_aborts_when_the_folder_is_swapped_for_a_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "m"
    _runs(folder, 6)
    target = tmp_path / "target"
    victims = _runs(target, 6)  # exact-pattern names that must NOT be deleted
    real = dm._dir_identity
    calls = {"n": 0}

    def swap_after_listing(directory: Path) -> tuple[int, int] | None:
        calls["n"] += 1
        if calls["n"] == 2:  # first re-check, right before the first unlink
            folder.rename(tmp_path / "m_moved")
            subprocess.run(  # noqa: S603
                ["cmd", "/c", "mklink", "/J", str(folder), str(target)],  # noqa: S607
                check=True,
                capture_output=True,
            )
        return real(directory)

    monkeypatch.setattr(dm, "_dir_identity", swap_after_listing)
    removed = dm.rotate(folder, keep="x", max_files=1, max_total_bytes=10**9)
    assert removed == 0
    assert sorted(p.name for p in target.iterdir()) == sorted(victims)
    assert len(list((tmp_path / "m_moved").iterdir())) == 6


def test_rotation_does_not_over_delete_when_a_candidate_vanishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "m"
    names = _runs(folder, 6)
    real = dm._dir_identity
    calls = {"n": 0}

    def vanish_oldest(directory: Path) -> tuple[int, int] | None:
        calls["n"] += 1
        if calls["n"] == 2:
            (folder / names[0]).unlink()  # someone else removed the oldest after the listing
        return real(directory)

    monkeypatch.setattr(dm, "_dir_identity", vanish_oldest)
    dm.rotate(folder, keep=names[5], max_files=3, max_total_bytes=10**9)
    # 6 listed, 3 allowed: the vanished one counts as one of the 3 removals, so only 2 more go.
    assert sorted(p.name for p in folder.iterdir()) == names[3:]


def test_writer_refuses_a_folder_whose_identity_changes_before_the_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = dm._dir_identity
    seen = {"n": 0}

    def changing(directory: Path) -> tuple[int, int] | None:
        seen["n"] += 1
        found = real(directory)
        return found if seen["n"] == 1 or found is None else (found[0], found[1] + 1)

    monkeypatch.setattr(dm, "_dir_identity", changing)
    m = dm.DeletionManifest(tmp_path / "m", RUN_ID, started_at=0.0, trigger="t")
    assert m.incomplete is True
    assert not (tmp_path / "m" / f"{RUN_ID}.jsonl").exists()


def test_record_tool_arguments_are_built_inside_the_protected_hook(machine: Machine) -> None:
    class Hostile:
        def __str__(self) -> str:
            raise RuntimeError("cannot stringify")

    env = machine.env()
    env.manifest = dm.DeletionManifest(machine.manifests, RUN_ID, started_at=0.0, trigger="t")
    rg._record_tool(env, "uv", ["a", "b"], Hostile(), 1, 0, "cleaned")  # type: ignore[arg-type]
    assert env.manifest.incomplete is True
