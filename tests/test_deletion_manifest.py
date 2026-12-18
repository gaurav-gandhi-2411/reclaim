from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reclaim import autoclean_state
from reclaim import deletion_manifest as dm
from reclaim import regenerable as rg
from reclaim.regenerable import CommandResult, RegenerableEnv, run_regenerable_clean

# Every path lives under tmp_path; the clock is fixed relative to the real one only where an NTFS
# junction (whose own timestamps cannot be back-dated) is involved.
DAY = 86400.0
RUN_ID = "abcdef012345"


def _write(path: Path, size: int, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))
    return path


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat()


class Machine:
    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.local = self.home / "AppData" / "Local"
        self.temp = self.local / "Temp"
        self.crash = self.local / "CrashDumps"
        for d in (self.temp, self.crash):
            d.mkdir(parents=True)
        self.audit = tmp_path / "data" / "regenerable_audit.jsonl"
        self.manifests = tmp_path / "data" / "deletion_manifests"
        self.locked: set[str] = set()
        self.on_path: set[str] = set()
        self.commands: list[list[str]] = []
        self.effect: dict[str, CommandResult] = {}
        self.shrink: dict[str, Path] = {}
        self.now = time.time() + 30 * DAY  # every seeded entry (mtime ~ real now) is >= 30 d old

    def env(self) -> RegenerableEnv:
        def which(name: str) -> str | None:
            return f"C:/fake/{name}.exe" if name in self.on_path else None

        def run(argv: Sequence[str], _timeout: float, _env: dict[str, str]) -> CommandResult:
            self.commands.append(list(argv))
            key = Path(argv[0]).stem
            target = self.shrink.get(key)
            if target is not None and target.exists():
                for p in sorted(target.rglob("*"), reverse=True):
                    p.unlink() if p.is_file() else p.rmdir()
            return self.effect.get(key, CommandResult(0, "ok", ""))

        return RegenerableEnv(
            home=self.home,
            local_appdata=self.local,
            temp_roots=(self.temp,),
            crash_dump_roots=(self.crash,),
            now=lambda: self.now,
            running_process_names=lambda: frozenset(),
            which=which,
            run_command=run,
            has_open_handle=lambda p: p in self.locked,
        )

    def run(self, **kwargs: object) -> rg.RegenerableReport:
        kwargs.setdefault("apply", True)
        kwargs.setdefault("audit_log_path", self.audit)
        kwargs.setdefault("run_id", RUN_ID)
        return run_regenerable_clean(self.env(), **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


def _read(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _manifest(m: Machine) -> list[dict[str, object]]:
    return _read(m.manifests / f"{RUN_ID}.jsonl")


def _listing(*roots: Path) -> dict[str, os.stat_result]:
    """Independent walk (no code from the module under test): every entry under `roots` with its
    lstat, never descending into a reparse point (os.walk would follow a junction)."""
    found: dict[str, os.stat_result] = {}
    stack = [str(r) for r in roots]
    while stack:
        current = stack.pop()
        with os.scandir(current) as it:
            for entry in it:
                st = entry.stat(follow_symlinks=False)
                found[entry.path] = st
                reparse = bool(getattr(st, "st_file_attributes", 0) & 0x400)
                if stat.S_ISDIR(st.st_mode) and not reparse:
                    stack.append(entry.path)
    return found


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


# --- the owner's test: the manifest lists exactly the removed files ---------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS junction")
def test_autoclean_manifest_lists_exactly_the_removed_paths(
    machine: Machine, tmp_path: Path
) -> None:
    t0 = time.time()
    young_mtime = machine.now - DAY
    _write(machine.temp / "old1.log", 1000, t0)
    _write(machine.temp / "olddir" / "a.bin", 2000, t0)
    _write(machine.temp / "olddir" / "sub" / "b.bin", 3000, t0)
    young = _write(machine.temp / "young.log", 500, young_mtime)
    held = _write(machine.temp / "held.tmp", 700, t0)
    machine.locked.add(str(held))
    _write(machine.temp / "mixed" / "free.bin", 400, t0)
    held_in_dir = _write(machine.temp / "mixed" / "held.bin", 300, t0)
    machine.locked.add(str(held_in_dir))
    dump = _write(machine.crash / "reclaim.exe.1.dmp", 5000, t0)
    outside = tmp_path / "precious"
    keep = _write(outside / "keep.txt", 50, t0)
    junction = machine.temp / "link"
    subprocess.run(  # noqa: S603
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],  # noqa: S607
        check=True,
        capture_output=True,
    )

    before = _listing(machine.temp, machine.crash)
    report = machine.run()
    after = _listing(machine.temp, machine.crash)

    assert not (after.keys() & {str(dump)}), "the crash dump must have been deleted"
    assert str(young) in after and str(held) in after and str(held_in_dir) in after
    assert keep.exists(), "a junction's target is never touched"

    # Independent ground truth: what existed before and exists no more.
    gone = {_norm(p): before[p] for p in before.keys() - after.keys()}
    assert len(gone) >= 6  # old1, olddir (+a, sub, b), free.bin, link, dump: sanity, not exactness

    lines = _manifest(machine)
    header, footer, entries = lines[0], lines[-1], lines[1:-1]
    assert header["header"] is True and header["run_id"] == RUN_ID
    assert header["apply"] is True and header["trigger"] == "unknown"
    assert all(e["kind"] in ("file", "dir") for e in entries)
    listed = {_norm(str(e["path"])): e for e in entries}
    assert len(listed) == len(entries), "no path is listed twice"
    assert set(listed) == set(gone), "manifest == exactly the paths that no longer exist"

    for path, entry in listed.items():
        st = gone[path]
        assert entry["kind"] == ("dir" if stat.S_ISDIR(st.st_mode) else "file")
        if entry["kind"] == "file":
            assert entry["size"] == st.st_size
            assert entry["mtime"] == _iso(st.st_mtime)
        else:
            assert entry["size"] == 0
    rules = {str(e["rule"]) for e in entries}
    assert rules == {"temp0", "crash0"}
    assert next(e for e in entries if e["path"] == str(dump))["rule"] == "crash0"
    assert (
        next(e for e in entries if e["path"] == str(machine.temp / "old1.log"))["rule"] == "temp0"
    )

    removed_files = [e for e in entries if e["kind"] == "file" and not e.get("link")]
    assert footer["footer"] is True and footer["truncated"] is False
    assert footer["incomplete"] is False and footer["unlisted"] == 0
    assert footer["files_deleted"] == len(removed_files)  # a removed link is not a file...
    assert footer["links_deleted"] == 1  # ...it is the junction, counted apart with 0 bytes
    assert footer["bytes_deleted"] == sum(int(str(e["size"])) for e in removed_files)
    assert footer["bytes_deleted"] == report.bytes_removed == 1000 + 2000 + 3000 + 400 + 5000

    link_entry = listed[_norm(str(junction))]
    assert link_entry["link"] is True and link_entry["kind"] == "dir"

    summary = _read(machine.audit)[-1]
    assert summary["summary"] is True
    assert summary["manifest"] == f"{RUN_ID}.jsonl"
    assert summary["manifest_incomplete"] is False and summary["manifest_truncated"] is False
    assert report.manifest_name == f"{RUN_ID}.jsonl"


def test_trigger_goes_in_the_header(machine: Machine) -> None:
    machine.run(trigger="auto-clean")
    assert _manifest(machine)[0]["trigger"] == "auto-clean"


def test_failed_unlink_is_not_listed(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    t0 = time.time()
    stuck = _write(machine.temp / "stuck.bin", 100, t0)
    gone = _write(machine.temp / "gone.bin", 200, t0)
    real_unlink = os.unlink

    def flaky(path: str | os.PathLike[str], *a: object, **k: object) -> None:
        # The deleters pass the `\\?\` form now (ADR-0047); compare the logical path.
        if str(path).removeprefix("\\\\?\\") == str(stuck):
            raise PermissionError("denied")
        real_unlink(path, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(rg.os, "unlink", flaky)
    monkeypatch.setattr(rg.os, "chmod", lambda *a, **k: None)
    machine.run()

    body = _manifest(machine)[1:-1]
    listed = {str(e["path"]) for e in body if e["kind"] != "failed"}
    failed = {str(e["path"]) for e in body if e["kind"] == "failed"}
    assert stuck.exists() and not gone.exists()
    assert listed == {str(gone)}
    # An attempted delete that left the file in place is FAILED, never listed as deleted
    # and never a silent skip (owner rule, ADR-0047).
    assert failed == {str(stuck)}


def test_dry_run_writes_no_manifest(machine: Machine) -> None:
    target = _write(machine.temp / "old.bin", 100, time.time())
    report = machine.run(apply=False)
    assert target.exists()
    assert not machine.manifests.exists()
    assert report.manifest_name is None
    assert _read(machine.audit)[-1]["manifest"] is None


def test_no_audit_log_means_no_manifest_unless_a_dir_is_given(
    machine: Machine, tmp_path: Path
) -> None:
    _write(machine.temp / "old.bin", 100, time.time())
    machine.run(audit_log_path=None)
    assert not machine.manifests.exists()
    custom = tmp_path / "elsewhere"
    machine.run(audit_log_path=None, manifest_dir=custom)
    assert (custom / f"{RUN_ID}.jsonl").is_file()


def test_empty_apply_run_still_has_header_and_footer(machine: Machine) -> None:
    machine.run()
    lines = _manifest(machine)
    assert [bool(line.get("header")) for line in lines] == [True, False]
    assert lines[1]["files_deleted"] == 0 and lines[1]["footer"] is True


def test_non_hex_run_id_has_no_manifest_and_says_incomplete(machine: Machine) -> None:
    _write(machine.temp / "old.bin", 100, time.time())
    report = machine.run(run_id="not-a-run-id")
    assert report.manifest_name is None and report.manifest_incomplete is True
    assert not machine.manifests.exists() or not list(machine.manifests.iterdir())


# --- native tools ---------------------------------------------------------------------------------


def test_native_tool_run_is_one_tool_line_not_enumerated(machine: Machine) -> None:
    cache = machine.local / "uv" / "cache"
    _write(cache / "a", 1000, time.time())
    _write(cache / "b", 2000, time.time())
    machine.on_path.add("uv")
    machine.shrink["uv"] = cache
    machine.run()

    entries = _manifest(machine)[1:-1]
    assert len(entries) == 1
    tool = entries[0]
    assert tool["kind"] == "tool" and tool["rule"] == "uv" and tool["status"] == "cleaned"
    assert tool["command"] == "C:/fake/uv.exe cache prune"
    assert tool["root"] == str(cache)
    assert (tool["bytes_before"], tool["bytes_after"]) == (3000, 0)
    assert "not enumerated" in str(tool["note"])
    footer = _manifest(machine)[-1]
    assert footer["tool_runs"] == 1 and footer["files_deleted"] == 0


def test_skipped_tool_is_not_recorded_as_a_run(machine: Machine) -> None:
    machine.run()  # no tool on PATH
    assert _manifest(machine)[1:-1] == []


# --- bounds ---------------------------------------------------------------------------------------


def test_listing_is_capped_but_counts_and_bytes_keep_summing(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm, "MAX_ENTRIES_PER_RUN", 3)
    t0 = time.time()
    for n in range(7):
        _write(machine.temp / f"f{n}.bin", 10, t0)
    machine.run()

    lines = _manifest(machine)
    footer = lines[-1]
    assert len(lines[1:-1]) == 3
    assert footer["truncated"] is True and footer["unlisted"] == 4 and footer["listed"] == 3
    assert footer["files_deleted"] == 7 and footer["bytes_deleted"] == 70
    summary = _read(machine.audit)[-1]
    assert summary["manifest_truncated"] is True and summary["manifest_incomplete"] is False


def test_listing_is_capped_by_bytes_too(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dm, "MAX_BYTES_PER_RUN", 1)  # the header alone exceeds it
    _write(machine.temp / "f.bin", 10, time.time())
    machine.run()
    footer = _manifest(machine)[-1]
    assert footer["truncated"] is True and footer["files_deleted"] == 1


def _make_runs(directory: Path, names: list[str], *, size: int = 10) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    base = time.time() - 10_000
    for i, name in enumerate(names):  # increasing mtime: names[0] is the oldest
        p = directory / name
        p.write_bytes(b"x" * size)
        os.utime(p, (base + i, base + i))


def test_rotation_by_count_removes_oldest_and_keeps_the_current(tmp_path: Path) -> None:
    d = tmp_path / "m"
    names = [f"{i:012x}.jsonl" for i in range(6)]
    _make_runs(d, names)
    removed = dm.rotate(d, keep=names[0], max_files=3, max_total_bytes=10**9)
    left = sorted(p.name for p in d.iterdir())
    # names[0] is the oldest but is the current run: never removed; the next-oldest go instead.
    assert removed == 3
    assert left == sorted([names[0], names[4], names[5]])


def test_rotation_by_total_size(tmp_path: Path) -> None:
    d = tmp_path / "m"
    names = [f"{i:012x}.jsonl" for i in range(5)]
    _make_runs(d, names, size=100)
    dm.rotate(d, keep=names[4], max_files=100, max_total_bytes=250)
    assert sorted(p.name for p in d.iterdir()) == names[3:]


def test_rotation_never_touches_anything_but_exact_run_files(tmp_path: Path) -> None:
    d = tmp_path / "m"
    runs = [f"{i:012x}.jsonl" for i in range(4)]
    _make_runs(d, runs)
    decoys_files = ["notes.txt", "ABCDEF012345.jsonl", "abcdef01234.jsonl", "abcdef0123456.jsonl"]
    decoys_files += ["abcdef012345.jsonl.bak", "abcdef012345.json", "x_abcdef012345.jsonl"]
    _make_runs(d, decoys_files)
    (d / "aaaaaaaaaaaa.jsonl").mkdir()  # a DIRECTORY with a matching name
    (d / "aaaaaaaaaaaa.jsonl" / "inner.txt").write_text("keep")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep")
    link_made = False
    if sys.platform == "win32":
        done = subprocess.run(  # noqa: S603
            ["cmd", "/c", "mklink", "/J", str(d / "bbbbbbbbbbbb.jsonl"), str(outside)],  # noqa: S607
            check=False,
            capture_output=True,
        )
        link_made = done.returncode == 0
    else:
        (d / "bbbbbbbbbbbb.jsonl").symlink_to(outside, target_is_directory=True)
        link_made = True
    assert link_made

    dm.rotate(d, keep=runs[3], max_files=1, max_total_bytes=10**9)

    assert sorted(p.name for p in d.iterdir() if p.name in runs) == [runs[3]]
    for name in decoys_files:
        assert (d / name).is_file(), f"{name} must be untouched"
    assert (d / "aaaaaaaaaaaa.jsonl" / "inner.txt").is_file()
    assert (d / "bbbbbbbbbbbb.jsonl").exists()
    assert (outside / "precious.txt").is_file(), "a link is never followed"


def test_rotation_happens_at_the_end_of_a_run(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm, "MAX_RUN_FILES", 2)
    old = [f"{i:012x}.jsonl" for i in range(1, 4)]
    _make_runs(machine.manifests, old)
    machine.run()
    assert sorted(p.name for p in machine.manifests.iterdir()) == sorted(
        [old[2], f"{RUN_ID}.jsonl"]
    )


# --- failure handling -----------------------------------------------------------------------------


def test_unwritable_manifest_dir_does_not_stop_the_clean(machine: Machine, tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory")
    target = _write(machine.temp / "old.bin", 10, time.time())
    report = machine.run(manifest_dir=blocker / "sub")
    assert not target.exists() and report.bytes_removed == 10
    assert report.manifest_incomplete is True
    assert _read(machine.audit)[-1]["manifest_incomplete"] is True


def test_write_failure_mid_run_is_incomplete_and_the_clean_continues(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Boom:
        def write(self, _text: str) -> int:
            raise OSError("disk full")

        def flush(self) -> None:
            raise OSError("disk full")

        def close(self) -> None:
            return None

    original = dm.DeletionManifest._open

    def open_then_break(self: dm.DeletionManifest, started_at: float, trigger: str) -> None:
        original(self, started_at, trigger)
        self._fh = Boom()  # type: ignore[assignment]

    monkeypatch.setattr(dm.DeletionManifest, "_open", open_then_break)
    a = _write(machine.temp / "a.bin", 10, time.time())
    b = _write(machine.temp / "b.bin", 20, time.time())
    report = machine.run()
    assert not a.exists() and not b.exists() and report.bytes_removed == 30
    assert report.manifest_incomplete is True
    assert _read(machine.audit)[-1]["manifest_incomplete"] is True


# --- B: uv outcome classification -----------------------------------------------------------------

UV_IN_USE = (
    "Cache is currently in-use, waiting for other uv processes to finish "
    "(use `--force` to override)"
)


def test_uv_cache_in_use_message_is_a_skip_not_a_failure(machine: Machine) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    machine.effect["uv"] = CommandResult(2, "", UV_IN_USE)
    report = machine.run(audit_log_path=None)
    item = next(i for i in report.items if i.key == "uv")
    assert item.status == "skipped_in_use"
    assert "in-use" in item.detail
    assert all("--force" not in c for c in machine.commands[0])


def test_a_skipped_uv_run_is_retried_by_the_scheduled_logon_run() -> None:
    now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    previous = autoclean_state.AutoCleanState(now - timedelta(hours=2), frozenset())
    plan = autoclean_state.decide_scheduled_run(
        autoclean_state.AutoCleanState(None, frozenset()), now
    )
    assert plan.mode == "full"
    state = autoclean_state.state_after_run(
        previous, plan, [("uv", "skipped_in_use"), ("pip", "cleaned")], {"uv", "pip"}, now
    )
    assert state.pending_tools == frozenset({"uv"})
    retry = autoclean_state.decide_scheduled_run(state, now + timedelta(hours=1))
    assert retry.mode == "retry" and retry.only_keys == frozenset({"uv"})


def test_uv_classification_end_to_end_feeds_the_retry_policy(machine: Machine) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    machine.effect["uv"] = CommandResult(2, "", UV_IN_USE)
    report = machine.run(audit_log_path=None, only_keys=frozenset({"uv"}))
    now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    plan = autoclean_state.decide_scheduled_run(autoclean_state.AutoCleanState(), now)
    state = autoclean_state.state_after_run(
        autoclean_state.AutoCleanState(),
        plan,
        [(i.key, i.status) for i in report.items if i.kind == "native_command"],
        {"uv"},
        now,
    )
    assert autoclean_state.decide_scheduled_run(state, now).only_keys == frozenset({"uv"})


def test_other_nonzero_exit_is_still_failed(machine: Machine) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    machine.effect["uv"] = CommandResult(2, "", "error: something else broke")
    report = machine.run(audit_log_path=None)
    assert next(i for i in report.items if i.key == "uv").status == "failed"


def test_failed_detail_keeps_the_head_and_the_tail_of_the_output(machine: Machine) -> None:
    _write(machine.local / "uv" / "cache" / "a", 100, time.time())
    machine.on_path.add("uv")
    out = "HEAD-MARK " + "m" * 2000 + " TAIL-MARK: the real cause"
    machine.effect["uv"] = CommandResult(2, "", out)
    item = next(i for i in machine.run(audit_log_path=None).items if i.key == "uv")
    assert item.status == "failed"
    assert item.detail.startswith("HEAD-MARK") and item.detail.endswith("the real cause")
    assert " [...] " in item.detail
    assert len(item.detail) == 300 + len(" [...] ") + 700


def test_short_output_is_kept_whole_and_empty_output_names_the_exit(machine: Machine) -> None:
    assert rg._bounded_output_detail(CommandResult(1, "", " boom "), "exit 1") == "boom"
    assert rg._bounded_output_detail(CommandResult(1, "", ""), "exit 1") == "exit 1"
    assert rg._bounded_output_detail(CommandResult(1, "only stdout", ""), "x") == "only stdout"
