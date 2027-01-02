# ruff: noqa: F811 -- fixtures imported from another test file are named again as parameters
from __future__ import annotations

# ADR-0059: what is already under way when a folder is excluded, or the file breaks. Each test is
# a reproduction from the review of the first version.
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_exclusion_settings_api import (  # noqa: F401 -- fixtures
    URL,
    _add,
    _app,
    _excluded,
    _rows_under,
    _scan,
    disk,
)
from test_exclusion_settings_running_clean import _candidate, _old_files, _watch, _write_config
from test_relocate_api import _wait, setup  # noqa: F401 -- a fixture

from reclaim import autoclean_schedule, cli, exclusion_guard, executor, relocate, scanner
from reclaim.api import exclusions, relocate_routes, service
from reclaim.api.state import ScanStatus
from reclaim.config import load_config
from reclaim.executor import apply_batch
from reclaim.models import Candidate
from reclaim.safety import SafetyValidator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

KEPT = '[safety]\ndeny = ["D:/kept"]\n'


@pytest.fixture(autouse=True)
def _guarded_like_the_product(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(exclusion_guard.HERMETIC_ENV_VAR)
    status = autoclean_schedule.TaskStatus(registered=False, task_name="task")
    monkeypatch.setattr(service.autoclean_schedule, "query_task", lambda **_: status)


def _deny(*folders: Path) -> str:
    entries = ", ".join(f'"{e}"' for e in ["D:/kept", *(f.as_posix() for f in folders)])
    return f"[safety]\ndeny = [{entries}]\n"


def _apply(
    candidates: list[Candidate], config_path: Path, tmp_path: Path, watch: object, **kwargs: object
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


def _after_move(monkeypatch: pytest.MonkeyPatch, writes: dict[int, str], config_path: Path) -> None:
    """Writes `writes[n]` to config.toml right after the n-th file moved to the vault."""
    real = executor._atomic_move
    moved: list[int] = []

    def move(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)
        moved.append(1)
        if len(moved) in writes:
            _write_config(config_path, writes[len(moved)])

    monkeypatch.setattr(executor, "_atomic_move", move)


# --- the watch keeps looking ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("second", "reason"),
    [("add", "excluded_during_this_run"), ("break", "settings_file_unreadable")],
)
def test_a_second_change_during_the_same_apply_counts_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str, reason: str
) -> None:
    watch, config_path = _watch(tmp_path)
    files = [_old_files(tmp_path / "m" / n, 1)[0] for n in "abcd"]
    b, d = tmp_path / "m" / "b", tmp_path / "m" / "d"
    later = _deny(b, d) if second == "add" else "not toml ["
    _after_move(monkeypatch, {1: _deny(b), 2: later}, config_path)

    report = _apply([_candidate(f) for f in files], config_path, tmp_path, watch)

    assert [i.succeeded for i in report.items] == [True, False, True, False]
    assert report.items[3].skip_reason == reason
    assert files[3].exists()


def test_unreadable_stays_unreadable_for_the_run(tmp_path: Path) -> None:
    watch, config_path = _watch(tmp_path)
    _write_config(config_path, "not toml [")
    assert watch.stop_reason() == "unreadable"

    _write_config(config_path, KEPT)

    assert watch.stop_reason() == "unreadable"


# --- a permanent delete -----------------------------------------------------------------------


def _node_modules(tmp_path: Path) -> tuple[Path, Candidate]:
    top = tmp_path / "proj" / "node_modules"
    for n in range(5):
        _old_files(top / f"k{n}", 3)
    candidate = replace(
        _candidate(_old_files(tmp_path / "proj" / "x", 1)[0]),
        path=top,
        is_dir=True,
        category="node_modules",
        category_group="dev_artifacts",
        size_bytes=150,
        retention_days=None,
    )
    return top, candidate


def _after_unlink(monkeypatch: pytest.MonkeyPatch, count: int, write: object) -> None:
    real = executor.unlink_clear_readonly
    gone: list[int] = []

    def unlink(path: str) -> None:
        real(path)
        gone.append(1)
        if len(gone) == count:
            write()

    monkeypatch.setattr(executor, "unlink_clear_readonly", unlink)


@pytest.mark.parametrize("change", ["add", "break"])
def test_a_permanent_delete_of_a_folder_stops_between_two_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _node_modules(tmp_path)
    second = replace(_candidate(_old_files(tmp_path / "other", 1)[0]), retention_days=None)
    text = _deny(top.parent) if change == "add" else "not toml ["
    _after_unlink(monkeypatch, 3, lambda: _write_config(config_path, text))

    report = _apply([candidate, second], config_path, tmp_path, watch)

    left = [p for p in top.rglob("*") if p.is_file()]
    assert len(left) == 12  # three went, nothing after the change
    item = report.items[0]
    assert not item.succeeded
    assert item.error is not None and item.error.startswith("partly removed: stopped because")
    assert "3 files and folders (30 bytes) are gone" in item.error
    assert (item.partly_removed_bytes, report.bytes_freed, report.files_failed) == (30, 30, 2)
    assert report.category_breakdown["node_modules"].bytes_freed == 30
    assert '"phase":"aborted"' in (tmp_path / "vault" / "manifest.jsonl").read_text("utf-8")
    # the next permanent delete is not started
    assert second.path.exists()
    assert report.items[1].skip_reason in (
        "stopped_exclusions_changed",
        "settings_file_unreadable",
    )


def test_a_permanent_delete_stopped_before_its_first_file_is_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _node_modules(tmp_path)
    real = executor._hold_tree

    def hold(*args: object) -> None:  # the file changes while the folder is being listed
        _write_config(config_path, _deny(top.parent))
        real(*args)

    monkeypatch.setattr(executor, "_hold_tree", hold)

    report = _apply([candidate], config_path, tmp_path, watch)

    item = report.items[0]
    assert (item.error, item.skip_reason) == (None, "stopped_exclusions_changed")
    assert len([p for p in top.rglob("*") if p.is_file()]) == 15


def test_a_vault_copy_is_not_purged_once_its_folder_is_excluded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    file = _old_files(tmp_path / "m" / "a", 1)[0]
    candidate = replace(_candidate(file), retention_days=None, category_group="package_caches")
    _after_move(monkeypatch, {1: _deny(tmp_path / "m")}, config_path)

    report = _apply([candidate], config_path, tmp_path, watch, direct_delete_size_guard_bytes=1)

    item = report.items[0]
    assert (item.method, item.succeeded, item.synchronously_purged) == ("vault", True, False)
    assert item.vault_path is not None and item.vault_path.is_file()


# --- relocate: the old copy -------------------------------------------------------------------


def _moved(client: TestClient, source: Path) -> dict[str, str]:
    state = client.app.state.reclaim
    state.config_path.parent.mkdir(parents=True, exist_ok=True)
    state.config_path.write_text('[exclusions]\nproject_names = ["zzexclproj"]\n', "utf-8")
    client.get("/api/mode")
    for n in range(4):
        (source / f"f{n}.bin").write_bytes(bytes([n]) * 100)
    plan = client.post("/api/relocate/plan", json={"source": str(source)}).json()
    body = {k: plan[k] for k in ("source", "target", "confirm_token")}
    assert client.post("/api/relocate/move", json=body).status_code == 202
    assert _wait(client)["status"] == "done"
    (move,) = client.get("/api/relocate/moves").json()["moves"]
    return move


def _delete_old(client: TestClient, move: dict[str, str]) -> dict[str, object]:
    response = client.post(f"/api/relocate/{move['id']}/delete-old", json={"confirm": True})
    assert response.status_code == 202, response.text
    return _wait(client)


def _stage(client: TestClient) -> str:
    return client.get("/api/relocate/moves").json()["moves"][0]["stage"]


def test_delete_old_copy_stops_while_it_compares(
    setup: tuple[TestClient, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, source, _ = setup
    move = _moved(client, source)
    real = relocate._read_manifest

    def read(journal: relocate.Journal) -> dict[str, object]:
        service.add_exclusion(client.app.state.reclaim, move["moved"])
        return real(journal)

    monkeypatch.setattr(relocate, "_read_manifest", read)

    job = _delete_old(client, move)

    assert job["status"] == "failed"
    assert "stopped, a folder was excluded: nothing more was deleted" in str(job["error"])
    assert len(list(Path(move["moved"]).iterdir())) == 5
    assert _stage(client) == "done"


@pytest.mark.parametrize("excluded", ["elsewhere", "the old copy", "broken"])
def test_delete_old_copy_stops_between_two_removals(
    setup: tuple[TestClient, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    excluded: str,
) -> None:
    client, source, _ = setup
    move = _moved(client, source)
    state = client.app.state.reclaim
    (tmp_path / "elsewhere").mkdir()
    old = Path(move["moved"])

    def change() -> None:
        if excluded == "broken":
            _write_config(state.config_path, "not toml [")
        else:
            folder = old if excluded == "the old copy" else tmp_path / "elsewhere"
            service.add_exclusion(state, str(folder))

    _after_unlink(monkeypatch, 2, change)

    job = _delete_old(client, move)

    assert job["status"] == "failed"
    why = "settings file cannot be read" if excluded == "broken" else "a folder was excluded"
    assert why in str(job["error"])
    assert "2 files and folders of the old copy were removed" in str(job["error"])
    assert len(list(old.iterdir())) == 3  # never reported as done
    assert _stage(client) == "deleting_old"

    # a rerun finishes it, or says why not
    if excluded == "broken":
        _write_config(state.config_path, '[exclusions]\nproject_names = ["zzexclproj"]\n')
    job = _delete_old(client, move)
    if excluded == "the old copy":
        assert job["status"] == "failed" and "excluded" in str(job["error"])
        assert len(list(old.iterdir())) == 3
    else:
        assert job["status"] == "done", job
        assert not old.exists()


# --- relocate: a move -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("at", "moved"), [("copy_file", False), ("after_verify", False), ("after_freeze", True)]
)
def test_a_move_stops_before_the_rename_and_finishes_after_it(
    setup: tuple[TestClient, Path, Path],
    tmp_path: Path,
    at: str,
    moved: bool,
) -> None:
    client, source, d = setup
    state = client.app.state.reclaim
    state.config_path.parent.mkdir(parents=True, exist_ok=True)
    state.config_path.write_text('[exclusions]\nproject_names = ["zzexclproj"]\n', "utf-8")
    client.get("/api/mode")
    (source / "second.bin").write_bytes(b"2" * 100)
    (tmp_path / "elsewhere").mkdir()
    watch = exclusions.watch_for_run(state)
    seen: list[str] = []

    def checkpoint(name: str) -> None:
        seen.append(name)
        if name == at and seen.count(at) == 1:
            service.add_exclusion(state, str(tmp_path / "elsewhere"))  # any addition stops

    def move() -> None:
        relocate.execute_move(
            source,
            d / "moved",
            relocate_routes._policy(state, watch.config),
            relocate_routes.journal_dir(state),
            checkpoint=checkpoint,
            exclusion_watch=watch,
        )

    if moved:
        move()
    else:
        with pytest.raises(relocate.RelocateError, match="a folder was excluded"):
            move()

    assert relocate._is_reparse(str(source)) is moved
    assert (source / "w.bin").read_bytes() == b"w" * 1000
    assert (d / "moved").exists() is moved
    if at == "copy_file":
        assert seen.count("copy_file") == 1  # no second file was copied


@pytest.mark.parametrize(
    ("action", "words"),
    [("move", "has not been renamed yet"), ("delete-old", "That stops now")],
)
def test_the_answer_says_that_a_running_relocate_job_works_there(
    tmp_path: Path,
    disk: Path,
    action: str,
    words: str,
) -> None:
    client, _ = _app(tmp_path)
    job = relocate_routes.RelocateJob(
        status="running", action=action, paths=(str(disk / "secret-proj" / "deep"),)
    )
    client.app.state.relocate = relocate_routes._Runtime(job=job)

    assert _add(client, disk / "other")["notes"] == []
    notes = _add(client, disk / "secret-proj")["notes"]

    assert len(notes) == 1 and words in notes[0]


def test_a_relocate_job_knows_its_folders(
    setup: tuple[TestClient, Path, Path],
) -> None:
    client, source, _ = setup
    move = _moved(client, source)

    assert client.app.state.relocate.job.paths == (move["source"], move["target"])
    _delete_old(client, move)
    assert client.app.state.relocate.job.paths == (move["source"], move["target"], move["moved"])


# --- scans ------------------------------------------------------------------------------------


def _made_after_the_first_scan(disk: Path) -> Path:
    folder = disk / "zz-late" / "deeper"
    folder.mkdir(parents=True)
    (folder / "late.bin").write_bytes(b"x")
    return folder


def _write_when_listing(
    monkeypatch: pytest.MonkeyPatch, root: Path, config_path: Path, text: str
) -> None:
    real = scanner.os.scandir
    done: list[int] = []

    def scandir(path: str) -> object:
        if not done and str(path).endswith(root.name):
            done.append(1)
            _write_config(config_path, text)
        return real(path)

    monkeypatch.setattr(scanner.os, "scandir", scandir)


@pytest.mark.parametrize(
    ("change", "said"),
    [("add", "the excluded folders changed"), ("break", "the settings file could not be read")],
)
def test_reclaim_scan_stops_and_keeps_nothing_inside_the_new_folder(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
    said: str,
) -> None:
    client, config_path = _app(tmp_path)
    _scan(client, disk)  # the index already holds rows inside the folder
    late = _made_after_the_first_scan(disk)
    text = _deny(disk / "secret-proj") if change == "add" else "not toml ["
    _write_when_listing(monkeypatch, disk, config_path, text)
    db = tmp_path / "db" / "index.sqlite3"

    code = cli.main(["scan", str(disk), "--db", str(db), "--config", str(config_path)])

    assert code == 1
    assert said in capsys.readouterr().err
    assert _rows_under(tmp_path, late) == []  # it stopped, it did not only say so at the end
    if change == "add":
        assert len(_rows_under(tmp_path, disk / "secret-proj")) == 1


@pytest.mark.parametrize("when", ["during", "after"])
def test_a_scan_of_the_server_or_assistant_stops_too(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    """`run_scan` is what the assistant server runs; no request tells it about the change."""
    client, config_path = _app(tmp_path)
    _scan(client, disk)
    late = _made_after_the_first_scan(disk)
    state = client.app.state.reclaim
    text = _deny(disk / "secret-proj")
    if when == "during":
        _write_when_listing(monkeypatch, disk, config_path, text)
    else:
        real = service.scan_tree

        def scan(*args: object, **kwargs: object) -> object:
            stats = real(*args, **kwargs)
            _write_config(config_path, text)
            return stats

        monkeypatch.setattr(service, "scan_tree", scan)
    state.scan_status = ScanStatus(status="running", root=disk)

    service.run_scan(state, [disk], time.time())

    assert state.scan_status.status == "cancelled"
    assert "excluded folders changed" in (state.scan_status.error or "")
    if when == "during":
        assert _rows_under(tmp_path, late) == []
    assert len(_rows_under(tmp_path, disk / "secret-proj")) == 1


def test_a_scan_the_user_cancels_gives_no_reason(
    tmp_path: Path,
    disk: Path,
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.cancel_scan_event.set()

    service.run_scan(state, [disk], time.time())

    assert (state.scan_status.status, state.scan_status.error) == ("cancelled", None)


def test_a_file_that_becomes_unusable_stops_what_runs(tmp_path: Path) -> None:
    client, config_path = _app(tmp_path)
    state = client.app.state.reclaim
    state.scan_status = ScanStatus(status="running")
    state.ai_status = state.ai_status.__class__(status="running")
    state.candidates_warm_status = state.candidates_warm_status.__class__(status="computing")
    _write_config(config_path, "not toml [")

    assert client.get("/api/mode").status_code == 200

    assert state.cancel_scan_event.is_set()
    assert state.ai_cancel_event.is_set()
    assert state.candidates_warm_cancel_event.is_set()


# --- the start of a clean, and a restart ------------------------------------------------------


def test_the_new_config_is_published_after_its_patterns(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    old = state.config
    seen: list[bool] = []
    real = SafetyValidator.take_over

    def take_over(self: SafetyValidator, newer: SafetyValidator) -> None:
        seen.append(state.config is old)
        real(self, newer)

    monkeypatch.setattr(SafetyValidator, "take_over", take_over)

    _add(client, disk / "secret-proj")

    assert seen == [True]


def test_an_exclusion_added_while_a_one_click_clean_starts_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reclaim import regenerable

    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    temp = tmp_path / "temp"
    files = _old_files(temp / "secret", 3)
    monkeypatch.setattr(
        service,
        "regenerable_clean_env",
        lambda _p: regenerable.RegenerableEnv(
            home=tmp_path / "home",
            local_appdata=tmp_path / "local",
            temp_roots=(temp,),
            crash_dump_roots=(),
            which=lambda _n: None,
            running_process_names=lambda: frozenset(),
            has_open_handle=lambda _p: False,
        ),
    )
    real = service._pytest_temp_mode

    def between(s: object) -> object:  # another request, between two steps of the start
        service.add_exclusion(state, str(temp / "secret"))
        return real(s)

    monkeypatch.setattr(service, "_pytest_temp_mode", between)

    service.start_regenerable_clean(state, audit_log_path=tmp_path / "audit.jsonl")
    _wait_for_clean()

    assert all(f.exists() for f in files)


def _wait_for_clean() -> None:
    for _ in range(400):
        if service.get_regenerable_status().status != "running":
            return
        time.sleep(0.05)
    raise AssertionError("the clean never finished")


@pytest.mark.parametrize("fails", ["reload", "collapse"])
def test_a_tidy_up_a_stopped_process_left_is_done_by_the_next_one(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
    fails: str,
) -> None:
    client, config_path = _app(tmp_path)
    folder = disk / "secret-proj"
    _scan(client, disk)
    marker = tmp_path / "db" / "index.sqlite3.tidy-pending"

    def dies(*_args: object) -> None:
        raise RuntimeError("the process ended")

    with monkeypatch.context() as patch:
        if fails == "reload":  # right after the write
            patch.setattr(exclusions, "refresh_config", dies)
            with pytest.raises(RuntimeError):
                service.add_exclusion(client.app.state.reclaim, str(folder))
        else:  # a hand edit, picked up, and the index is locked
            patch.setattr(exclusions, "collapse_excluded_rows", dies)
            _write_config(
                config_path,
                config_path.read_text("utf-8").replace(
                    '"D:/kept"', f'"D:/kept", "{folder.as_posix()}"'
                ),
            )
            client.get("/api/mode")
    assert marker.exists()
    assert len(_rows_under(tmp_path, folder)) > 1

    again, _ = _app(tmp_path, config_path.read_text("utf-8"))

    assert again.app.state.reclaim.collapse_pending
    assert "d1.bin" not in again.get("/api/treemap").text
    assert len(_rows_under(tmp_path, folder)) == 1
    assert not marker.exists()


def test_a_marker_that_cannot_be_written_does_not_stop_the_exclusion(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _app(tmp_path)

    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(exclusions, "os", type("os", (), {"fsync": staticmethod(full)}))

    assert _add(client, disk / "secret-proj")["changed"]
    assert _excluded(client, disk / "secret-proj")


def test_nothing_is_left_to_tidy_when_nothing_was_added(
    tmp_path: Path,
    disk: Path,
) -> None:
    client, _ = _app(tmp_path)
    marker = tmp_path / "db" / "index.sqlite3.tidy-pending"

    assert client.post(URL, json={"path": str(tmp_path / "missing")}).status_code == 400
    _add(client, disk / "secret-proj")
    _add(client, disk / "secret-proj")

    assert not marker.exists()
    assert (disk / "secret-proj").exists()
