# ruff: noqa: F811 -- fixtures imported from another test file are named again as parameters
from __future__ import annotations

# ADR-0059: what the third review found, and what no other test fails without: folders that lead
# elsewhere from inside an excluded one, what the records say after a stop, and every look.
import json
import os
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_exclusion_settings_api import (  # noqa: F401 -- fixtures
    URL,
    _add,
    _app,
    _scan,
    disk,
)
from test_exclusion_settings_config import _folder, _junction
from test_exclusion_settings_running_clean import _candidate, _old_files, _watch, _write_config
from test_exclusion_settings_stops import _after_unlink
from test_exclusion_settings_under_way import (  # noqa: F401 -- fixtures
    KEPT,
    _after_copy,
    _another_drive,
    _apply,
    _deny,
    _files,
    _folder_candidate,
    _guarded_like_the_product,
    _manifest,
    _purge_cli,
    _vaulted,
    _when_intent,
)

from reclaim import cli, config, executor, growth, growth_alerts
from reclaim.api import exclusions, service
from reclaim.config import (
    Config,
    GrowthConfig,
    add_excluded_folder,
    config_signature,
    load_config,
    remove_excluded_folder,
)
from reclaim.dedup import DedupStopped
from reclaim.exclusion_watch import watch_loaded
from reclaim.index import ScanIndex
from reclaim.safety import SafetyValidator

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _protected(config_path: Path, path: Path) -> bool:
    validator = SafetyValidator(load_config(config_path))
    return validator.exclusion_match(path) is not None


def _link(tmp_path: Path, link: Path) -> Path:
    """`link` leads to a folder somewhere else; returns that folder."""
    real = _folder(tmp_path, "elsewhere")
    (real / "a.txt").write_text("x", "utf-8")
    link.parent.mkdir(parents=True, exist_ok=True)
    _junction(link, real)
    return real


# --- a folder that leads elsewhere ------------------------------------------------------------


@pytest.mark.parametrize("below", ["", "/sub"])
def test_a_link_inside_an_excluded_folder_is_excluded_where_it_leads(
    tmp_path: Path, below: str
) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "parent" / "link"
    real = _link(tmp_path, link)
    _write_config(config_path, _deny(link.parent))
    assert not _protected(config_path, real / "a.txt")

    added = add_excluded_folder(config_path, f"{link}{below}")

    assert added.changed and added.real_place == real.as_posix() + below
    assert _protected(config_path, Path(f"{real}{below}") / "a.txt")
    assert not add_excluded_folder(config_path, f"{link}{below}").changed  # now it is listed


def test_a_scan_and_a_clean_leave_the_files_such_a_link_leads_to(
    tmp_path: Path, disk: Path
) -> None:
    client, _ = _app(tmp_path)
    real = disk / "photos"
    pictures = _old_files(real, 3)
    _junction(disk / "secret-proj" / "photos", real)
    _add(client, disk / "secret-proj")

    answer = _add(client, disk / "secret-proj" / "photos")

    assert (answer["changed"], answer["real_place"]) == (True, str(real))
    _scan(client, disk)
    state = client.app.state.reclaim
    with ScanIndex(state.db_path) as index:
        assert not [p for p, _ in index.iter_paths(None) if p.endswith(".tmp")]
    with pytest.raises(executor.SafetyInvariantError):
        executor.apply_batch(
            [replace(_candidate(p), retention_days=None) for p in pictures],
            safety=state.safety,
            apply=True,
            method="vault",
            vault_dir=tmp_path / "vault",
            manifest_path=_manifest(tmp_path),
            exclusion_watch=exclusions.watch_for_run(state),
        )
    assert all(p.is_file() for p in pictures)


def test_a_place_that_only_another_link_leads_to_is_not_counted_as_excluded(
    tmp_path: Path,
) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "parent" / "link"
    real = _link(tmp_path, link)
    other = tmp_path / "other-link"
    _junction(other, real)
    _write_config(config_path, _deny(link.parent, other))

    assert add_excluded_folder(config_path, str(link)).changed

    remove_excluded_folder(config_path, other.as_posix())
    assert _protected(config_path, real / "a.txt")


def test_a_link_in_a_listed_link_is_excluded_at_the_end_of_the_way(tmp_path: Path) -> None:
    """One place on the way is covered by the listed link; the last one is not."""
    config_path, middle = tmp_path / "config.toml", tmp_path / "middle"
    real = _link(tmp_path, middle / "inner")
    _junction(tmp_path / "listed", middle)
    _write_config(config_path, _deny(tmp_path / "listed"))

    assert add_excluded_folder(config_path, str(tmp_path / "listed" / "inner")).changed
    assert _protected(config_path, real / "a.txt")


@pytest.mark.parametrize("target_listed", [True, False])
@pytest.mark.parametrize("parent_listed", [True, False])
def test_removing_a_link_to_a_link_goes_by_where_the_files_are(
    tmp_path: Path, parent_listed: bool, target_listed: bool
) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "parent" / "link"
    link.parent.mkdir()
    real = _link(tmp_path, tmp_path / "middle")
    _junction(link, tmp_path / "middle")
    others = [link.parent] * parent_listed + [real] * target_listed
    _write_config(config_path, _deny(link, *others))

    removed = remove_excluded_folder(config_path, link.as_posix())

    protected = _protected(config_path, real / "a.txt")
    assert protected is target_listed
    assert removed.covered_by == (others[0].as_posix() if others else None)
    only_the_path = parent_listed and not target_listed
    assert removed.bare_place == (real.as_posix() if only_the_path else None)


@pytest.mark.parametrize("typed", [str.upper, str.lower])
def test_a_listed_folder_in_other_letters_is_not_looked_up_on_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: object
) -> None:
    config_path, folder = tmp_path / "config.toml", _folder(tmp_path, "Kept one")
    _write_config(config_path, _deny(folder))
    monkeypatch.setattr(config, "real_locations", lambda _p: pytest.fail("looked up"))

    assert not add_excluded_folder(config_path, typed(str(folder))).changed


def test_the_target_is_written_when_only_a_link_to_it_is_listed(tmp_path: Path) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "link"
    real = _link(tmp_path, link)
    _write_config(config_path, _deny(link))

    assert add_excluded_folder(config_path, str(real)).changed


def test_a_name_that_fits_only_the_link_does_not_cover_where_it_leads(tmp_path: Path) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "x" / "keep-me"
    real = _link(tmp_path, link)
    _write_config(config_path, '[exclusions]\nproject_names = ["keep-me"]\n')

    add_excluded_folder(config_path, str(link))

    assert _protected(config_path, real / "a.txt")


@pytest.mark.parametrize("name", ["a%b%", "%TEMP%", "x[1]", "a; b"])
def test_an_odd_name_does_not_lose_the_place_it_leads_to(tmp_path: Path, name: str) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / name
    real = _link(tmp_path, link)
    _write_config(config_path, _deny())

    add_excluded_folder(config_path, str(link))

    assert _protected(config_path, real / "a.txt") and _protected(config_path, link / "a.txt")


def test_a_folder_called_covered_by_a_hand_written_variable_really_is(tmp_path: Path) -> None:
    config_path, folder = tmp_path / "config.toml", _folder(tmp_path, "%TEMP%")
    _write_config(config_path, _deny(folder))  # as typed by hand, not as Settings writes it
    before = _protected(config_path, folder / "a.txt")

    added = add_excluded_folder(config_path, str(folder))

    assert before is not added.changed
    assert _protected(config_path, folder / "a.txt")


def test_removing_a_link_says_that_the_place_it_leads_to_is_open_again(
    tmp_path: Path, disk: Path
) -> None:
    client, _ = _app(tmp_path)
    parent, link = disk / "secret-proj", disk / "secret-proj" / "link"
    real = _link(tmp_path, link)
    _add(client, link)
    _add(client, parent)

    answer = client.request("DELETE", URL, json={"entry": link.as_posix()})
    if answer.status_code == 405:
        answer = client.post(f"{URL}/remove", json={"entry": link.as_posix()})

    assert answer.status_code == 200, answer.text
    assert answer.json()["covered_by"] == str(parent)
    assert answer.json()["real_place"] == str(real)


def test_a_target_stays_excluded_through_a_link_that_is_still_listed(tmp_path: Path) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "link"
    real = _link(tmp_path, link)
    _write_config(config_path, _deny(real, link))

    removed = remove_excluded_folder(config_path, real.as_posix())

    assert (removed.covered_by, removed.bare_place) == (link.as_posix(), None)


def test_removing_a_link_does_not_call_a_place_open_that_another_entry_excludes(
    tmp_path: Path,
) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "parent" / "link"
    real = _link(tmp_path, link)
    _write_config(config_path, _deny(link.parent, link, real))

    removed = remove_excluded_folder(config_path, link.as_posix())

    assert (removed.covered_by, removed.bare_place) == (link.parent.as_posix(), None)
    assert _protected(config_path, real / "a.txt")


# --- what the records say ---------------------------------------------------------------------


def test_a_part_purged_copy_never_looks_whole_even_after_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, manifest = tmp_path / "config.toml", _manifest(tmp_path)
    _write_config(config_path, KEPT)
    _vaulted(tmp_path, config_path, ("a",))
    _after_unlink(monkeypatch, 3, lambda: _write_config(config_path, _deny(tmp_path / "new")))

    _purge_cli(tmp_path, config_path, "--apply")

    lines = manifest.read_text("utf-8").splitlines()
    done, aborted = (json.loads(line) for line in lines[-2:])
    assert (done["phase"], aborted["phase"]) == ("done", "aborted")
    assert "excluded folders changed" in aborted["failure_reason"]
    assert done["schema_version"] == aborted["schema_version"] == 3
    manifest.write_text("\n".join(lines[:-1]) + "\n", "utf-8")  # a crash before the last line
    (entry,) = executor.fold_latest_manifest_entries(manifest)
    assert (entry.purged, entry.vault_lost_entries) == (False, 3)
    state = SimpleNamespace(manifest_path=manifest)
    assert "incomplete" in service.list_quarantine_batches(state).batches[0].items[0].note


def test_two_purges_that_end_early_are_added_up_and_undo_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    _, applied = _vaulted(tmp_path, config_path, ("a",))
    for n in (1, 2):
        with monkeypatch.context() as patched:
            text = _deny(tmp_path / f"new{n}")
            _after_unlink(patched, 3, lambda text=text: _write_config(config_path, text))
            _purge_cli(tmp_path, config_path, "--apply")

    (entry,) = executor.fold_latest_manifest_entries(_manifest(tmp_path))

    left = len(_files(applied.items[0].vault_path))
    assert left == 9
    assert entry.vault_lost_bytes == 150 - 10 * left
    assert entry.vault_lost_entries == 6 + 1  # six files, and the folder the first three left empty
    capsys.readouterr()
    args = ["undo", applied.batch_id, "--config", str(config_path)]
    args += ["--manifest", str(_manifest(tmp_path)), "--vault-dir", str(tmp_path / "vault")]
    assert cli.main(args) == 0
    assert "INCOMPLETE:" in capsys.readouterr().err


def test_a_stopped_copy_that_cannot_be_looked_at_is_not_called_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)
    _another_drive(monkeypatch, top)

    def change() -> None:
        _write_config(config_path, _deny(top))
        monkeypatch.setattr(executor, "entry_state", lambda _path: "unknown")

    _after_copy(monkeypatch, 5, change)

    report = _apply(tmp_path, config_path, [replace(candidate, retention_days=30)], watch)

    assert "could not be removed" in report.items[0].error


@pytest.mark.parametrize("held", [True, False])
def test_a_stopped_copy_that_cannot_be_taken_away_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)
    _another_drive(monkeypatch, top)
    handles = []

    def change() -> None:
        _write_config(config_path, _deny(top))
        if held:
            copy = next(p for p in _files(tmp_path / "vault") if p.suffix == ".tmp")
            handles.append(copy.open("rb"))  # Windows refuses to remove it

    _after_copy(monkeypatch, 5, change)
    try:
        report = _apply(tmp_path, config_path, [replace(candidate, retention_days=30)], watch)
    finally:
        for handle in handles:
            handle.close()

    item = report.items[0]
    last = json.loads(_manifest(tmp_path).read_text("utf-8").splitlines()[-1])
    assert len(_files(top)) == 15 and not item.succeeded
    if held:
        assert item.skip_reason is None and item.vault_path.exists()
        assert "the original was left complete" in item.error and str(item.vault_path) in item.error
        assert (last["phase"], last["failure_reason"]) == ("needs_review", item.error)
    else:
        assert (item.skip_reason, item.error) == ("excluded_during_this_run", None)
        assert (item.vault_path, last["phase"]) == (None, "aborted")


def test_a_copy_asks_again_for_every_newer_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    top, candidate = _folder_candidate(tmp_path)
    _another_drive(monkeypatch, top)
    new = tmp_path / "new"
    _after_copy(monkeypatch, 3, lambda: _write_config(config_path, _deny(new)))
    _after_copy(monkeypatch, 7, lambda: _write_config(config_path, _deny(new, top)))

    report = _apply(tmp_path, config_path, [replace(candidate, retention_days=30)], watch)

    assert report.items[0].skip_reason == "excluded_during_this_run"
    assert len(_files(top)) == 15


def test_a_single_file_excluded_before_its_copy_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    watch, config_path = _watch(tmp_path)
    file = _old_files(tmp_path / "m", 1)[0]
    _another_drive(monkeypatch, file)
    _when_intent(monkeypatch, executor, "apply", lambda: _write_config(config_path, _deny(file)))

    report = _apply(tmp_path, config_path, [_candidate(file)], watch)

    assert report.items[0].skip_reason == "excluded_during_this_run"
    left = [p for p in (tmp_path / "vault").rglob("*") if p.parent.parent == tmp_path / "vault"]
    assert file.is_file() and left == []


# --- purge ------------------------------------------------------------------------------------


@pytest.mark.parametrize("position", [0, 1, 2])
def test_purge_keeps_the_excluded_one_wherever_it_stands(tmp_path: Path, position: int) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    tops, applied = _vaulted(tmp_path, config_path, ("a", "b", "c"))
    _write_config(config_path, _deny(tops[position].parent))

    assert _purge_cli(tmp_path, config_path, "--apply") == 0

    there = [item.vault_path.exists() for item in applied.items]
    assert there == [n == position for n in range(3)]


def test_purge_notices_a_change_made_while_it_was_reading_the_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    _, applied = _vaulted(tmp_path, config_path, ("a",))
    real = cli._load_config_or_none

    def load(*args: object, **kwargs: object) -> object:
        loaded = real(*args, **kwargs)
        _write_config(config_path, _deny(tmp_path / "new"))
        return loaded

    monkeypatch.setattr(cli, "_load_config_or_none", load)

    assert _purge_cli(tmp_path, config_path, "--apply") == 1

    assert "Run the purge again" in capsys.readouterr().err
    assert len(_files(applied.items[0].vault_path)) == 15


def test_apply_on_the_command_line_says_what_is_gone_from_a_copy(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client, config_path = _app(tmp_path)
    _scan(client, disk)
    watch, other = _watch(_folder(tmp_path, "made"))
    report = _apply(other.parent, other, [_candidate(_old_files(other.parent / "m", 1)[0])], watch)
    noted = replace(report.items[0], vault_copy_note="partly removed: as noted")
    monkeypatch.setattr(cli, "apply_batch", lambda *_a, **_k: replace(report, items=[noted]))

    db = str(tmp_path / "db" / "index.sqlite3")
    cli.main(["apply", str(disk), "--db", db, "--config", str(config_path)])

    assert "partly removed: as noted" in capsys.readouterr().err


# --- every look starts from what was read -----------------------------------------------------


def _computing(config_path: Path, loaded: Config, problem: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        config_path=config_path,
        config=loaded,
        config_signature=config_signature(config_path),
        config_problem=problem,
        lock=threading.Lock(),
    )


def test_work_started_with_an_older_list_or_a_broken_file_stops(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    loaded = load_config(config_path)
    state = _computing(config_path, loaded)
    assert exclusions.watch_for_computing(state).stop_reason() is None

    _write_config(config_path, _deny(tmp_path / "new"))  # no request told the server
    assert exclusions.watch_for_computing(state).stop_reason() == "added"

    _write_config(config_path, "not toml [")  # seen by the server, which keeps its last list
    state = _computing(config_path, loaded, problem="cannot be read")
    assert exclusions.watch_for_computing(state).stop_reason() == "unreadable"


@pytest.mark.parametrize(
    ("change", "reason"), [("none", None), ("added", "added"), ("gone", "unreadable")]
)
def test_a_watch_made_after_the_load_reads_the_file_again(
    tmp_path: Path, change: str, reason: str | None
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    loaded = load_config(config_path)
    if change == "added":
        _write_config(config_path, _deny(tmp_path / "new"))
    elif change == "gone":
        config_path.unlink()

    assert watch_loaded(config_path, loaded).stop_reason() == reason


def test_without_a_file_and_without_a_list_a_snapshot_is_not_stopped(tmp_path: Path) -> None:
    assert watch_loaded(tmp_path / "none.toml", Config()).stop_reason() is None


def test_the_duplicate_stage_of_the_candidates_is_followed_by_a_look(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, config_path = _app(tmp_path)
    _scan(client, disk)
    state = client.app.state.reclaim
    real = service.generate_duplicate_candidates

    def generate(*args: object, **kwargs: object) -> object:
        found = real(*args, **kwargs)
        _write_config(config_path, _deny(disk / "secret-proj"))
        return found

    monkeypatch.setattr(service, "generate_duplicate_candidates", generate)

    with ScanIndex(state.db_path) as index, pytest.raises(DedupStopped):
        service._all_candidates(index, state)


def test_the_duplicate_check_of_the_candidate_list_is_watched(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, config_path = _app(tmp_path)
    _scan(client, disk)
    state = client.app.state.reclaim
    with ScanIndex(state.db_path) as index:
        found = service._cached_all_candidates(index, state)
    assert any(c.category_group == "duplicates" for c in found)
    real = service.find_duplicate_clusters

    def clusters(*args: object, **kwargs: object) -> object:
        _write_config(config_path, _deny(disk / "secret-proj"))
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "find_duplicate_clusters", clusters)

    with pytest.raises(DedupStopped):
        service.list_candidates(state, tier="both", category_group=None)


# --- the growth snapshot ----------------------------------------------------------------------


def test_what_a_stopped_snapshot_saves_on_the_way_names_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(growth, "_SAVE_EVERY_S", 0.0)
    for name in ("one", "two", "three"):
        (tmp_path / "v" / name / "deep").mkdir(parents=True)
    env_ = growth.Environment(
        volumes=[tmp_path / "v"],
        profile=tmp_path / "profile",
        temp=str(tmp_path / "temp"),
        cache_paths=[],
        project_roots=[],
        exclusions=["D:/kept"],
    )
    listed: list[str] = []
    saved: list[tuple[bool, set[str]]] = []
    real = growth.make_default_lister()

    def stopped() -> bool:
        return len(listed) >= 4

    growth.collect_snapshot(
        env_,
        list_fn=lambda path: listed.append(path) or real(path),
        disk_usage=lambda _p: (100, 60, 40),
        save=lambda part: saved.append((stopped(), {m.root.kind for m in part.sizes})),
        must_stop=stopped,
    )

    late = [kinds for after, kinds in saved if after]
    assert late and all(kinds == {"volume", "volume_total"} for kinds in late)


def test_a_snapshot_the_exclusions_stopped_is_reported_as_partial(tmp_path: Path) -> None:
    measured = [growth.Measurement(growth.Root("C:\\", "volume", "C:\\"), 10)]

    def collect(_env: object, **_kwargs: object) -> growth.Snapshot:
        snap = growth.Snapshot(1_800_000_000.0, 120.0, False, measured)
        snap.stopped = growth.STOPPED_EXCLUSIONS
        return snap

    status = growth_alerts.scheduled_snapshot(
        Config(growth=GrowthConfig(enabled=True)),
        tmp_path / "growth.sqlite3",
        now=1_800_000_000.0,
        collect=collect,
        env_factory=lambda _c: growth.Environment(Path("p"), "t", [], [], [], []),
        must_stop=lambda: True,
    )

    assert status == "partial"


# --- the lock file ----------------------------------------------------------------------------


def test_asking_why_a_lock_fails_leaves_no_file_and_blames_no_one_wrongly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "config.toml.lock"
    lock.write_bytes(b"")
    assert config._why_never_locked(lock) is None
    assert list(tmp_path.iterdir()) == [lock]

    # another program has the probe open when it is closed here: it must still not stay
    real, others = os.close, []

    def close(handle: int) -> None:
        (probe,) = (p for p in tmp_path.iterdir() if p != lock)
        others.append(config.os.open(probe, os.O_RDONLY | os.O_TEMPORARY))
        real(handle)

    monkeypatch.setattr(config.os, "close", close)
    try:
        assert config._why_never_locked(lock) is None
    finally:
        monkeypatch.undo()
        for other in others:
            os.close(other)
    assert list(tmp_path.iterdir()) == [lock]
