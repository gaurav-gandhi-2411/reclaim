# ruff: noqa: F811 -- fixtures imported from another test file are named again as parameters
from __future__ import annotations

# ADR-0059: the deletes and copies that run after an apply, in `purge` and across drives, and the
# pieces that no other test fails without.
import asyncio
import json
import os
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from test_exclusion_settings_api import (  # noqa: F401 -- fixtures
    URL,
    _add,
    _app,
    _scan,
    disk,
)
from test_exclusion_settings_config import _folder, _junction
from test_exclusion_settings_running_clean import _candidate, _old_files, _watch, _write_config
from test_exclusion_settings_stops import _after_unlink, _delete_old, _moved, _stage
from test_mcp_relocation import _click_when_pending, _ids, _plan, _request, env  # noqa: F401
from test_relocate_api import setup  # noqa: F401 -- a fixture
from test_relocate_cli import _cli, layout  # noqa: F401 -- a fixture

from reclaim import (
    autoclean_schedule,
    cli,
    exclusion_guard,
    exclusion_watch,
    executor,
    growth,
    regenerable,
    relocate,
    scanner,
)
from reclaim import config as config_module
from reclaim import purge as purge_module
from reclaim.api import exclusions, relocate_mcp, service
from reclaim.api.state import ScanStatus
from reclaim.config import (
    ConfigEditError,
    Written,
    add_excluded_folder,
    config_signature,
    load_config,
    remove_excluded_folder,
)
from reclaim.dedup import DedupStopped
from reclaim.executor import apply_batch, restore_batch
from reclaim.index import ScanIndex
from reclaim.mcp.server import build_mcp_server
from reclaim.mode import REQUIRED_POWER_MODE_CONFIRMATION, switch_to_power_mode
from reclaim.models import Candidate, FileRecord
from reclaim.safety import REASON_USER_DENY_LIST, SafetyValidator, directory_is_excluded

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

KEPT = '[safety]\ndeny = ["D:/kept"]\n'


@pytest.fixture(autouse=True)
def _guarded_like_the_product(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(exclusion_guard.HERMETIC_ENV_VAR)
    status = autoclean_schedule.TaskStatus(registered=False, task_name="task")
    monkeypatch.setattr(service.autoclean_schedule, "query_task", lambda **_: status)


def _deny(*folders: Path | str) -> str:
    entries = ", ".join(
        f'"{f.as_posix() if isinstance(f, Path) else f}"' for f in ["D:/kept", *folders]
    )
    return f"[safety]\ndeny = [{entries}]\n"


def _folder_candidate(tmp_path: Path, name: str = "proj") -> tuple[Path, Candidate]:
    """15 files of 10 bytes; a permanent delete that the size guard turns into vault, then purge."""
    top = tmp_path / name / "node_modules"
    for n in range(5):
        _old_files(top / f"k{n}", 3)
    return top, replace(
        _candidate(_old_files(tmp_path / name / "x", 1)[0]),
        path=top,
        is_dir=True,
        category="node_modules",
        category_group="dev_artifacts",
        size_bytes=150,
        retention_days=None,
        rebuild_instruction="npm install",
        rebuildable=True,
    )


def _apply(
    tmp_path: Path, config_path: Path, candidates: list[Candidate], watch: object, **kwargs: object
) -> executor.BatchApplyReport:
    return apply_batch(
        candidates,
        safety=SafetyValidator(load_config(config_path)),
        apply=True,
        method="vault",
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "vault" / "manifest.jsonl",
        exclusion_watch=watch,
        **kwargs,
    )


def _manifest(tmp_path: Path) -> Path:
    return tmp_path / "vault" / "manifest.jsonl"


def _files(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


def _when_intent(
    monkeypatch: pytest.MonkeyPatch, module: object, operation: str, then: object
) -> None:
    """Calls `then` right after the intent of `operation` is written."""
    real = module._append_and_sync

    def append(fh: object, entry: executor.QuarantineManifestEntry) -> None:
        real(fh, entry)
        if entry.phase == "intent" and entry.operation == operation:
            then()

    monkeypatch.setattr(module, "_append_and_sync", append)


# --- the purge right after an apply -----------------------------------------------------------


def test_the_purge_after_an_apply_goes_through_when_nothing_changes(tmp_path: Path) -> None:
    watch, config_path = _watch(tmp_path)
    _, candidate = _folder_candidate(tmp_path)

    report = _apply(tmp_path, config_path, [candidate], watch, direct_delete_size_guard_bytes=1)

    assert report.items[0].synchronously_purged


@pytest.mark.parametrize("change", ["its folder", "another folder", "broken"])
def test_the_purge_after_an_apply_does_not_start_after_a_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)
    text = {
        "its folder": _deny(top),
        "another folder": _deny(tmp_path / "elsewhere"),
        "broken": "not toml [",
    }[change]
    real = executor._atomic_move

    def move(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)
        _write_config(config_path, text)

    monkeypatch.setattr(executor, "_atomic_move", move)

    report = _apply(tmp_path, config_path, [candidate], watch, direct_delete_size_guard_bytes=1)

    item = report.items[0]
    assert (item.succeeded, item.synchronously_purged, item.vault_copy_note) == (True, False, None)
    assert len(_files(item.vault_path)) == 15
    assert '"operation":"purge"' not in _manifest(tmp_path).read_text("utf-8")


def test_the_purge_after_an_apply_looks_right_before_a_single_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    file = _old_files(tmp_path / "m", 1)[0]
    candidate = replace(_candidate(file), retention_days=None, rebuildable=True)
    _when_intent(monkeypatch, executor, "purge", lambda: _write_config(config_path, _deny(file)))

    report = _apply(tmp_path, config_path, [candidate], watch, direct_delete_size_guard_bytes=1)

    item = report.items[0]
    assert (item.synchronously_purged, item.vault_copy_note) == (False, None)
    assert item.vault_path.is_file()
    assert '"phase":"aborted"' in _manifest(tmp_path).read_text("utf-8")


@pytest.mark.parametrize("how", ["excluded", "broken", "locked file"])
def test_a_purge_after_an_apply_that_ends_part_way_says_what_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)

    real = executor.unlink_clear_readonly
    removed: list[str] = []

    def unlink(path: str) -> None:
        # only the purge's own removals: a rename that Windows refuses for a moment makes the
        # move copy instead, which removes the source's files through here too
        if f"{os.sep}vault{os.sep}" not in path:
            real(path)
            return
        if how == "locked file" and len(removed) == 3:
            raise OSError("in use")
        real(path)
        removed.append(path)
        if how != "locked file" and len(removed) == 3:
            _write_config(config_path, _deny(top) if how == "excluded" else "not toml [")

    monkeypatch.setattr(executor, "unlink_clear_readonly", unlink)

    report = _apply(tmp_path, config_path, [candidate], watch, direct_delete_size_guard_bytes=1)

    item = report.items[0]
    assert (item.succeeded, item.synchronously_purged) == (True, False)
    # a file that would not go is met later: an emptied folder has gone before it
    gone = 4 if how == "locked file" else 3
    lost = f"{gone} files and folders (30 bytes)"
    assert f"{lost} of the vault copy are gone" in item.vault_copy_note
    assert "the rest is still in the vault" in item.vault_copy_note
    assert len(_files(item.vault_path)) == 12
    assert (report.bytes_freed, report.bytes_moved, report.files_failed) == (30, 120, 0)
    assert report.category_breakdown["node_modules"].bytes_freed == 30
    assert report.category_breakdown["node_modules"].bytes_moved == 120
    answer = service._apply_response(report)
    assert answer.items[0].vault_copy_note == item.vault_copy_note
    (entry,) = executor.fold_latest_manifest_entries(_manifest(tmp_path))
    assert (entry.purged, entry.vault_lost_entries, entry.vault_lost_bytes) == (False, gone, 30)

    # the vault list says so
    state = SimpleNamespace(manifest_path=_manifest(tmp_path))
    (batch,) = service.list_quarantine_batches(state).batches
    assert batch.bytes_total == 120
    assert f"incomplete: {lost}" in batch.items[0].note

    # and so does a later undo, and one after that
    _write_config(config_path, KEPT)
    for _ in range(2):
        restored = restore_batch(
            report.batch_id,
            manifest_path=_manifest(tmp_path),
            vault_dir=tmp_path / "vault",
            safety=SafetyValidator(load_config(config_path)),
        )
        (back,) = restored.items
        assert back.succeeded and back.size_bytes == 120
        assert f"incomplete: {lost}" in back.incomplete
        assert service.restore_response(restored).items[0].incomplete == back.incomplete
    assert len(_files(top)) == 12


# --- purge ------------------------------------------------------------------------------------


def _vaulted(
    tmp_path: Path, config_path: Path, names: tuple[str, ...]
) -> tuple[list[Path], executor.BatchApplyReport]:
    built = [_folder_candidate(tmp_path, n) for n in names]
    candidates = [replace(c, retention_days=0) for _, c in built]
    report = _apply(tmp_path, config_path, candidates, None)
    assert report.files_succeeded == len(names)
    return [top for top, _ in built], report


def _purge_cli(tmp_path: Path, config_path: Path, *more: str) -> int:
    mode_log = tmp_path / "mode.jsonl"
    switch_to_power_mode(REQUIRED_POWER_MODE_CONFIRMATION, log_path=mode_log)
    return cli.main(
        [
            "purge",
            "--config",
            str(config_path),
            "--manifest",
            str(_manifest(tmp_path)),
            "--vault-dir",
            str(tmp_path / "vault"),
            "--mode-log",
            str(mode_log),
            *more,
        ]
    )


@pytest.mark.parametrize("change", ["add", "break"])
def test_reclaim_purge_stops_inside_a_folder_and_says_what_is_gone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    tops, applied = _vaulted(tmp_path, config_path, ("a", "b"))
    text = _deny(tops[0].parent) if change == "add" else "not toml ["
    _after_unlink(monkeypatch, 3, lambda: _write_config(config_path, text))

    assert _purge_cli(tmp_path, config_path, "--apply") == 1

    out = capsys.readouterr()
    assert "3 files and folders (30 bytes) of the vault copy are gone" in out.err
    assert "bytes_freed=30 kept=1" in out.out
    assert "KEPT:" in out.out
    assert "Run the purge again" in out.err
    first, second = (item.vault_path for item in applied.items)
    assert len(_files(first)) == 12 and len(_files(second)) == 15
    entry = executor.fold_latest_manifest_entries(_manifest(tmp_path))[0]
    assert (entry.purged, entry.vault_lost_bytes) == (False, 30)
    lines = [json.loads(line) for line in _manifest(tmp_path).read_text("utf-8").splitlines()]
    started = [x for x in lines if (x["operation"], x["phase"]) == ("purge", "intent")]
    assert len(started) == 1  # the second was never started

    # what is left can still be purged, and only that is counted
    _write_config(config_path, KEPT)
    assert _purge_cli(tmp_path, config_path, "--apply") == 0
    assert "bytes_freed=270" in capsys.readouterr().out
    assert not first.exists() and not second.exists()


def test_reclaim_purge_looks_right_before_a_single_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    file = _old_files(tmp_path / "m", 1)[0]
    report = _apply(tmp_path, config_path, [replace(_candidate(file), retention_days=0)], None)
    _when_intent(
        monkeypatch, purge_module, "purge", lambda: _write_config(config_path, _deny(file.parent))
    )

    assert _purge_cli(tmp_path, config_path, "--apply") == 1

    assert report.items[0].vault_path.is_file()
    assert "succeeded=0 failed=0 bytes_freed=0 kept=1" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["above it", "inside it"])
@pytest.mark.parametrize("apply", [True, False])
def test_reclaim_purge_keeps_what_is_excluded_and_purges_the_rest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str, apply: bool
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    tops, applied = _vaulted(tmp_path, config_path, ("a", "b"))
    _write_config(config_path, _deny(tops[0].parent if where == "above it" else tops[0] / "k1"))

    assert _purge_cli(tmp_path, config_path, *(["--apply"] if apply else [])) == 0

    out = capsys.readouterr().out
    assert "succeeded=1 failed=0" in out and "kept=1" in out
    first, second = (item.vault_path for item in applied.items)
    assert len(_files(first)) == 15
    assert second.exists() is not apply


def test_purge_still_refuses_everything_for_a_protected_path(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    _vaulted(tmp_path, config_path, ("a",))
    manifest = _manifest(tmp_path)
    lines = [json.loads(line) for line in manifest.read_text("utf-8").splitlines()]
    for line in lines:
        line["original_path"] = f"{os.environ.get('SYSTEMDRIVE', 'C:')}/Windows/System32/x"
    manifest.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")

    with pytest.raises(executor.SafetyInvariantError):
        purge_module.purge_expired(
            apply=True,
            manifest_path=manifest,
            vault_dir=tmp_path / "vault",
            safety=SafetyValidator(load_config(config_path)),
        )


# --- a move to the vault on another drive -----------------------------------------------------


def _another_drive(monkeypatch: pytest.MonkeyPatch, source: Path) -> None:
    real = os.rename

    def rename(src: str, dst: str) -> None:
        if str(src).endswith(source.name):
            raise OSError(17, "not the same device")
        real(src, dst)

    monkeypatch.setattr(os, "rename", rename)


def _after_copy(monkeypatch: pytest.MonkeyPatch, count: int, write: object) -> None:
    real = executor.shutil.copy2
    copied: list[int] = []

    def copy2(source: str, target: str, **kwargs: object) -> object:
        result = real(source, target, **kwargs)
        copied.append(1)
        if len(copied) == count:
            write()
        return result

    monkeypatch.setattr(executor.shutil, "copy2", copy2)


@pytest.mark.parametrize(
    ("after", "change", "reason"),
    [
        (2, "add", "excluded_during_this_run"),
        (15, "add", "excluded_during_this_run"),
        (2, "break", "settings_file_unreadable"),
    ],
)
def test_a_copy_to_another_drive_stops_and_leaves_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after: int, change: str, reason: str
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)
    candidate = replace(candidate, retention_days=30)
    _another_drive(monkeypatch, top)
    text = _deny(top) if change == "add" else "not toml ["
    _after_copy(monkeypatch, after, lambda: _write_config(config_path, text))
    copy = executor.shutil.copy2
    copied: list[object] = []

    def counted(*args: object, **kwargs: object) -> object:
        copied.append(args[0])
        return copy(*args, **kwargs)

    monkeypatch.setattr(executor.shutil, "copy2", counted)

    report = _apply(tmp_path, config_path, [candidate], watch)

    item = report.items[0]
    assert (item.succeeded, item.skip_reason, item.error) == (False, reason, None)
    assert len(copied) == after  # no further file is copied
    assert len(_files(top)) == 15
    assert _files(tmp_path / "vault") == [_manifest(tmp_path)]
    assert executor.fold_latest_manifest_entries(_manifest(tmp_path)) == []


def test_a_copy_of_a_single_file_stops_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    watch, config_path = _watch(tmp_path)
    file = _old_files(tmp_path / "m", 1)[0]
    _another_drive(monkeypatch, file)
    _after_copy(monkeypatch, 1, lambda: _write_config(config_path, _deny(file)))

    report = _apply(tmp_path, config_path, [_candidate(file)], watch)

    assert report.items[0].skip_reason == "excluded_during_this_run"
    assert file.is_file()
    assert _files(tmp_path / "vault") == [_manifest(tmp_path)]


@pytest.mark.parametrize("watched", [True, False])
def test_a_copy_goes_on_for_another_folder_or_without_a_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, watched: bool
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)
    candidate = replace(candidate, retention_days=30)
    _another_drive(monkeypatch, top)
    text = _deny(tmp_path / "elsewhere") if watched else _deny(top)
    _after_copy(monkeypatch, 2, lambda: _write_config(config_path, text))

    report = _apply(tmp_path, config_path, [candidate], watch if watched else None)

    assert report.items[0].succeeded and not top.exists()


# --- a permanent delete, and the watch itself -------------------------------------------------


def test_a_permanent_delete_of_one_file_looks_last_thing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    file = _old_files(tmp_path / "m", 1)[0]
    _when_intent(monkeypatch, executor, "apply", lambda: _write_config(config_path, _deny(file)))

    report = _apply(tmp_path, config_path, [replace(_candidate(file), retention_days=None)], watch)

    assert file.exists() and not report.items[0].succeeded


def test_no_permanent_delete_starts_after_an_unrelated_addition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    files = _old_files(tmp_path / "m", 2)
    real = executor.unlink_clear_readonly

    def unlink(path: str) -> None:
        real(path)
        _write_config(config_path, _deny(tmp_path / "unrelated"))

    monkeypatch.setattr(executor, "unlink_clear_readonly", unlink)

    report = _apply(
        tmp_path, config_path, [replace(_candidate(f), retention_days=None) for f in files], watch
    )

    assert [item.skip_reason for item in report.items] == [None, "stopped_exclusions_changed"]
    assert files[1].exists()
    lines = [json.loads(line) for line in _manifest(tmp_path).read_text("utf-8").splitlines()]
    begun = {x["original_path"] for x in lines if x["phase"] == "intent"}
    assert begun == {str(files[0])}  # the second was never started


def test_removing_an_exclusion_does_not_stop_a_run(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, _deny(tmp_path / "gone"))
    watch = exclusion_watch.ExclusionWatch(
        config_path, load_config(config_path), config_signature(config_path)
    )

    _write_config(config_path, KEPT)

    assert watch.stop_reason() is None


def test_a_file_held_for_a_moment_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    real = exclusion_watch.load_config
    calls: list[int] = []

    def load(path: Path) -> object:
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("being saved")
        return real(path)

    monkeypatch.setattr(exclusion_watch, "load_config", load)
    _write_config(config_path, _deny(tmp_path / "new"))

    assert watch.stop_reason() == "added"


def test_a_file_put_in_place_of_the_old_one_is_noticed(tmp_path: Path) -> None:
    old, new = tmp_path / "config.toml", tmp_path / "new.toml"
    old.write_bytes(b"aaaa")
    new.write_bytes(b"bbbb")
    os.utime(new, ns=(old.stat().st_atime_ns, old.stat().st_mtime_ns))
    before = config_signature(old)

    new.replace(old)

    assert config_signature(old) != before


def test_an_exclusion_through_a_link_counts_for_removing_the_link(tmp_path: Path) -> None:
    watch, config_path = _watch(tmp_path)
    (tmp_path / "target").mkdir()
    link = tmp_path / "link"
    _junction(link, tmp_path / "target")

    _write_config(config_path, _deny(link / "not-there-now"))

    assert watch.skip_reason(link, is_dir=True) == "excluded_during_this_run"


def test_a_link_is_not_removed_by_a_clean_that_must_stop(tmp_path: Path) -> None:
    (tmp_path / "target").mkdir()
    link = tmp_path / "link"
    _junction(link, tmp_path / "target")
    env_ = regenerable.RegenerableEnv(
        home=tmp_path / "home",
        local_appdata=tmp_path / "local",
        temp_roots=(),
        crash_dump_roots=(),
        which=lambda _n: None,
        running_process_names=lambda: frozenset(),
        has_open_handle=lambda _p: False,
        exclusions_stop=lambda: "added",
    )
    result = SimpleNamespace(files_removed=0, bytes_freed=0, skipped=0, skipped_examples=[])

    with pytest.raises(Exception, match=r"excluded|exclusion|added"):
        regenerable._remove_reparse_entry(str(link), os.lstat(link), result, env=env_)

    assert os.path.lexists(link)


@pytest.mark.parametrize("walk", ["count", "scan"])
def test_a_scan_looks_at_every_folder_not_only_the_first(tmp_path: Path, walk: str) -> None:
    deepest = tmp_path / "root" / "a" / "b" / "c"
    deepest.mkdir(parents=True)
    (deepest / "f.bin").write_bytes(b"x")

    class AtTheSecondLook(scanner.LookingEvent):
        looks = 0

        def look(self) -> None:
            self.looks += 1
            if self.looks == 2:
                self.set()

    event = AtTheSecondLook()
    if walk == "count":
        assert (
            scanner.count_entries_fast(
                tmp_path / "root", cancel_event=event, excluded_patterns=("D:/kept",)
            )
            < 4
        )
    else:
        with ScanIndex(tmp_path / "index.sqlite3") as index:
            scanner.scan_tree(
                tmp_path / "root", index, cancel_event=event, excluded_patterns=("D:/kept",)
            )
        assert event.looks >= 2


# --- the server -------------------------------------------------------------------------------


def test_a_run_started_while_the_file_cannot_be_used_stops(tmp_path: Path) -> None:
    client, config_path = _app(tmp_path)
    _write_config(config_path, "not toml [")
    assert client.get("/api/mode").status_code == 200
    state = client.app.state.reclaim
    assert state.config_problem is not None

    assert exclusions.watch_for_run(state).stop_reason() == "unreadable"


def test_the_servers_own_switch_does_not_mark_a_broken_file_as_seen() -> None:
    """The refused file was read under one signature; a switch written over it is still news."""
    state = SimpleNamespace(config_problem="broken", config_signature=(1, 2, 3))

    exclusions.own_write(state, Written(before=(1, 2, 3), after=(4, 5, 6)))

    assert state.config_signature == (1, 2, 3)


def test_no_warm_up_starts_while_the_file_cannot_be_used(tmp_path: Path, disk: Path) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    _scan(client, disk)
    state.candidates_cache = None
    started: list[object] = []
    state.warm_spawner = started.append
    state.config.dedup.warm_after_scan = True
    state.candidates_warm_status = state.candidates_warm_status.__class__()
    state.config_problem = "broken"

    assert not service.start_auto_warm(state)
    assert started == []


def test_a_cancelled_scan_does_not_wait_for_the_lock(tmp_path: Path) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.cancel_scan_event.set()
    got: list[object] = []
    asker = threading.Thread(target=lambda: got.append(service._watch_for_scan(state)))
    with state.config_lock:
        asker.start()
        asker.join(timeout=5)
        answered = not asker.is_alive()
    asker.join(timeout=5)

    assert answered and got == [None]


def test_a_tidy_up_that_failed_after_a_scan_is_noted(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    monkeypatch.setattr(service, "collapse_newly_excluded", lambda *_: False)
    state.scan_status = ScanStatus(status="running", root=disk)

    service.run_scan(state, [disk], time.time())

    assert state.collapse_pending
    assert (tmp_path / "db" / "index.sqlite3.tidy-pending").exists()


def test_the_assistant_lists_nothing_while_rows_are_left_to_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.collapse_pending = True
    monkeypatch.setattr(exclusions, "_collapse", lambda _s: False)
    server = build_mcp_server(state)

    async def ask() -> object:
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            return await session.call_tool("list_candidates", {})

    result = asyncio.run(ask())

    assert result.isError and exclusions.TIDYING in str(result.content)


def test_an_ai_cancel_right_after_the_start_is_kept(tmp_path: Path, disk: Path) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    _scan(client, disk)
    held: list[bool] = []

    class Event(threading.Event):
        def clear(self) -> None:
            held.append(state.lock.locked())
            super().clear()

    state.ai_cancel_event = Event()
    state.ai_status = state.ai_status.__class__()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(service, "run_ai_analysis", lambda *_: None)
        assert client.post("/api/ai/analyze").status_code == 202

    assert held == [True]


def test_the_answer_says_what_a_running_clean_does(tmp_path: Path, disk: Path) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.apply_status = replace(state.apply_status, status="running")

    (note,) = _add(client, disk / "secret-proj")["notes"]

    assert "A clean is running now" in note
    assert _add(client, disk / "secret-proj")["notes"] == []


def test_a_duplicate_check_stops_for_a_hand_edit(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, config_path = _app(tmp_path)
    state = client.app.state.reclaim
    _scan(client, disk)
    state.candidates_cache = None
    state.candidates_warm_status = state.candidates_warm_status.__class__()
    said = "excluded folders changed"
    real = service.generate_candidates

    def generate(*args: object, **kwargs: object) -> object:
        _write_config(config_path, _deny(disk / "secret-proj"))  # no request tells the server
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "generate_candidates", generate)
    read: list[str] = []
    real_hash = service.find_duplicate_clusters.__globals__["_compute_partial_hash"]
    monkeypatch.setitem(
        service.find_duplicate_clusters.__globals__,
        "_compute_partial_hash",
        lambda path, size: read.append(str(path)) or real_hash(path, size),
    )

    with ScanIndex(state.db_path) as index, pytest.raises(DedupStopped, match=said):
        service._cached_all_candidates(index, state)

    assert read == [] and state.candidates_cache is None


def test_a_warm_up_never_waits_for_a_change_that_is_waiting_for_it(
    tmp_path: Path,
    disk: Path,
) -> None:
    """An addition holds `config_lock` while it waits for the warm-up to end."""
    client, _ = _app(tmp_path)
    _scan(client, disk)
    state = client.app.state.reclaim
    deadline = time.monotonic() + 5

    with state.config_lock:  # as `add_exclusion` does, on another thread than the warm-up's
        assert service.start_auto_warm(state)
        while state.candidates_warm_status.status == "computing" and time.monotonic() < deadline:
            time.sleep(0.02)
        ended = state.candidates_warm_status.status

    assert ended == "ready"


def test_reclaim_apply_stops_its_duplicate_check(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, config_path = _app(tmp_path)
    _scan(client, disk)
    real = cli.generate_candidates

    def generate(*args: object, **kwargs: object) -> object:
        _write_config(config_path, _deny(disk / "secret-proj"))
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "generate_candidates", generate)

    code = cli.main(
        [
            "apply",
            str(disk),
            "--include-duplicates",
            "--db",
            str(tmp_path / "db" / "index.sqlite3"),
            "--config",
            str(config_path),
        ]
    )

    assert code == 1
    assert "The duplicate check stopped because" in capsys.readouterr().err


# --- the growth snapshot ----------------------------------------------------------------------


def test_a_stopped_growth_snapshot_keeps_only_the_drives(tmp_path: Path) -> None:
    for name in ("one", "two"):
        (tmp_path / "v" / name / "deep").mkdir(parents=True)
    listed: list[str] = []
    real = growth.make_default_lister()

    def lister(path: str) -> list[object]:
        listed.append(path)
        return real(path)

    env_ = growth.Environment(
        volumes=[tmp_path / "v"],
        profile=tmp_path / "profile",
        temp=str(tmp_path / "temp"),
        cache_paths=[],
        project_roots=[],
        exclusions=["D:/kept"],
    )
    saved: list[set[str]] = []

    snap = growth.collect_snapshot(
        env_,
        list_fn=lister,
        disk_usage=lambda _p: (100, 60, 40),
        save=lambda part: saved.append({m.root.kind for m in part.sizes}),
        must_stop=lambda: len(listed) >= 3,
    )

    assert not snap.complete and snap.stopped == growth.STOPPED_EXCLUSIONS
    assert {m.root.kind for m in snap.sizes} == {"volume", "volume_total"}
    assert len(listed) == 3
    assert saved == [{"volume", "volume_total"}]


@pytest.mark.parametrize("scheduled", [False, True])
def test_both_growth_snapshot_commands_look_at_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scheduled: bool
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    config = load_config(config_path)
    seen: list[bool] = []

    class Taken(Exception):
        pass

    def snapshot(*_args: object, must_stop: object, **_kwargs: object) -> None:
        seen.append(must_stop())
        _write_config(config_path, _deny(tmp_path / "new"))
        seen.append(must_stop())
        raise Taken

    if scheduled:
        monkeypatch.setattr("reclaim.growth_alerts.scheduled_snapshot", snapshot)
        monkeypatch.setattr(cli, "resolve_index_db", lambda *_: tmp_path / "none")
        cli._scheduled_growth_snapshot(config, config_path, tmp_path / "g.sqlite3")
    else:
        monkeypatch.setattr(growth, "collect_snapshot", snapshot)
        monkeypatch.setattr(growth, "environment_from_config", lambda *_: None)
        monkeypatch.setattr(cli, "data_root", lambda: tmp_path)
        with pytest.raises(Taken):
            cli.main(
                [
                    "growth",
                    "--config",
                    str(config_path),
                    "snapshot",
                    "--index",
                    str(tmp_path / "none"),
                ]
            )

    assert seen == [False, True]


# --- what is written --------------------------------------------------------------------------


def test_a_folder_covered_only_through_a_link_is_written(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    real = _folder(tmp_path, "real")
    link = tmp_path / "link"
    _junction(link, real)
    config_path.write_text(_deny(real), "utf-8")

    added = add_excluded_folder(config_path, str(link))

    assert added.changed
    assert load_config(config_path).safety.deny[-1] == link.as_posix()
    # written out, an entry covers what is below it
    assert not add_excluded_folder(config_path, str(link / "sub")).changed


@pytest.mark.parametrize("name", ["%PROJ%", "$PROJ%"])
def test_a_folder_named_like_a_variable_excludes_only_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("PROJ", "alpha")
    config_path = tmp_path / "config.toml"
    config_path.write_text(KEPT, "utf-8")
    folder = _folder(tmp_path, name)
    _folder(tmp_path, "alpha")

    added = add_excluded_folder(config_path, str(folder))

    patterns = config_module.exclusion_patterns(load_config(config_path))
    assert directory_is_excluded(folder.as_posix(), patterns)
    assert directory_is_excluded((folder / "sub").as_posix(), patterns)
    assert not directory_is_excluded((tmp_path / "alpha").as_posix(), patterns)
    assert not directory_is_excluded((tmp_path / "alpha%").as_posix(), patterns)
    (listed,) = [e for e in config_module.listed_exclusions(load_config(config_path))][1:]
    assert listed.shown == str(folder) and listed.removable
    assert not add_excluded_folder(config_path, str(folder)).changed
    remove_excluded_folder(config_path, added.entry)
    assert load_config(config_path).safety.deny == ["D:/kept"]


def test_a_lock_that_can_never_be_made_is_said_at_once(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(KEPT, "utf-8")
    (tmp_path / "config.toml.lock").mkdir()
    folder = _folder(tmp_path)
    started = time.monotonic()

    with pytest.raises(ConfigEditError, match="cannot be saved: there is a folder named"):
        add_excluded_folder(config_path, str(folder))

    assert time.monotonic() - started < 2


def test_no_right_to_make_the_lock_is_said_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(KEPT, "utf-8")
    folder = _folder(tmp_path)
    real = Path.open

    def refused(self: Path, *args: object, **kwargs: object) -> object:
        if ".lock" in self.name:
            raise PermissionError(13, "Access is denied")
        return real(self, *args, **kwargs)

    def refused_too(path: object, *args: object, **kwargs: object) -> int:
        if ".lock" in str(path):
            raise PermissionError(13, "Access is denied")
        return real_os(path, *args, **kwargs)

    real_os = os.open
    monkeypatch.setattr(Path, "open", refused)
    monkeypatch.setattr(os, "open", refused_too)
    started = time.monotonic()

    with pytest.raises(ConfigEditError, match="does not let this account create files"):
        add_excluded_folder(config_path, str(folder))

    assert time.monotonic() - started < 2


def test_a_linked_settings_file_is_written_where_it_leads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file link needs a right most accounts lack, so where it leads is said by `realpath`."""
    link, target = tmp_path / "config.toml", tmp_path / "kept" / "config.toml"
    target.parent.mkdir()
    for path in (link, target):
        path.write_text(KEPT, "utf-8")
    real = os.path.realpath
    monkeypatch.setattr(
        os.path,
        "realpath",
        lambda p, **kw: str(target) if str(p) == str(link) else real(p, **kw),
    )

    add_excluded_folder(link, str(_folder(tmp_path)))

    assert "Photos" in target.read_text("utf-8")
    assert link.read_text("utf-8") == KEPT


# --- relocate ---------------------------------------------------------------------------------


def test_a_resumed_delete_of_the_old_copy_is_watched_too(
    setup: tuple[object, Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, source, _ = setup
    move = _moved(client, source)
    state = client.app.state.reclaim
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
    _after_unlink(monkeypatch, 1, lambda: service.add_exclusion(state, str(tmp_path / "first")))
    assert _delete_old(client, move)["status"] == "failed"

    _after_unlink(monkeypatch, 1, lambda: service.add_exclusion(state, str(tmp_path / "second")))
    job = _delete_old(client, move)

    assert job["status"] == "failed"
    assert len(list(Path(move["moved"]).iterdir())) == 3


def _wrapped(monkeypatch: pytest.MonkeyPatch, name: str, before: object) -> None:
    real = getattr(relocate, name)

    def call(*args: object, **kwargs: object) -> object:
        before()
        return real(*args, **kwargs)

    monkeypatch.setattr(relocate, name, call)


def test_the_command_line_move_and_delete_old_are_watched(
    layout: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = layout["config"]
    config_path.write_text(KEPT, "utf-8")
    source, target = layout["source"], layout["d"] / "models"
    source.mkdir(parents=True)
    (source / "a.bin").write_bytes(b"a" * 10)
    move = ["move", str(source), "--target", str(target), "--yes"]

    with monkeypatch.context() as patch:
        _wrapped(patch, "execute_move", lambda: _write_config(config_path, _deny(layout["hub"])))
        assert _cli(layout, *move) == 1
    assert not relocate._is_reparse(str(source)) and not target.exists()

    _write_config(config_path, KEPT)
    assert _cli(layout, *move) == 0
    journal = max(layout["journals"].glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
    old = source.with_name(source.name + ".reclaim-moved")
    _wrapped(
        monkeypatch,
        "delete_old_copy",  # an unrelated folder: the policy does not refuse it, the watch stops
        lambda: _write_config(config_path, _deny(layout["d"] / "unrelated")),
    )
    capsys.readouterr()

    assert _cli(layout, "delete-old", journal.stem.removeprefix("relocate-"), "--confirm") == 1
    assert (old / "a.bin").is_file()
    assert "nothing more was deleted" in capsys.readouterr().err


async def test_the_assistants_move_is_watched(
    env: object, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config_path = tmp_path / "assistant.toml"
    _write_config(config_path, KEPT)
    state = env.state
    state.config_path = config_path
    state.config_signature = config_signature(config_path)
    (tmp_path / "elsewhere").mkdir()
    _wrapped(
        monkeypatch,
        "execute_move",
        lambda: _write_config(config_path, _deny(tmp_path / "elsewhere")),
    )
    async with create_connected_server_and_client_session(env.server()._mcp_server) as session:
        option_id, drive_id, _ = await _ids(session, env.hub)
        plan = await _plan(session, option_id, drive_id)
        clicker = asyncio.create_task(_click_when_pending(env, approve=True))
        result = await _request(session, option_id, drive_id, plan["plan_hash"])
        await clicker

    assert result.isError is True
    assert "a folder was excluded" in str(result.content)
    assert not relocate._is_reparse(str(env.hub))
    assert relocate_mcp.execute_relocation.__name__  # the move above is the assistant's own


def test_the_old_copy_is_not_marked_as_being_deleted_after_a_late_change(
    setup: tuple[object, Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The addition lands after the last compared file, before the delete is journaled."""
    client, source, _ = setup
    move = _moved(client, source)
    state = client.app.state.reclaim
    (tmp_path / "late").mkdir()
    real = relocate._listing
    listed: list[int] = []

    def listing(root: str) -> object:
        result = real(root)
        if os.path.normcase(str(root).removeprefix("\\\\?\\")) != os.path.normcase(move["moved"]):
            listed.append(1)
            if len(listed) == 2:  # the live copy, listed again for its folders
                service.add_exclusion(state, str(tmp_path / "late"))
        return result

    monkeypatch.setattr(relocate, "_listing", listing)

    _delete_old(client, move)

    assert len(listed) >= 2
    assert _stage(client) == "done"


def test_a_taken_over_validator_forgets_a_removed_deny_pattern(tmp_path: Path) -> None:
    old = tmp_path / "old.toml"
    new = tmp_path / "new.toml"
    _write_config(old, _deny("D:/kept", (tmp_path / "a" / "f.tmp").as_posix()))
    _write_config(new, _deny("D:/kept"))
    record = FileRecord(
        path=tmp_path / "a" / "f.tmp",
        is_dir=False,
        size_bytes=1,
        attributes=0,
        ext=".tmp",
        mtime=0.0,
        ctime=0.0,
        git_repo_root=None,
        git_repo_clean=False,
    )
    validator = SafetyValidator(load_config(old))
    assert validator.evaluate(record).reason_code == REASON_USER_DENY_LIST

    validator.take_over(SafetyValidator(load_config(new)))

    assert validator.evaluate(record).reason_code != REASON_USER_DENY_LIST
