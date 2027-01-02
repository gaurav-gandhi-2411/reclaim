from __future__ import annotations

# What the review of 2 Jan 2027 found about links: one that is pointed elsewhere while a clean is
# under way, rows stored through one, very long paths, and links to the network.
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_api import _warm_candidates_and_wait
from test_exclusion_settings_api import (  # noqa: F401
    _add,
    _app,
    _guarded_like_the_product,
    _rows_under,
    _scan,
)
from test_exclusion_settings_config import _folder, _junction
from test_exclusion_settings_running_clean import _old_files, _write_config
from test_exclusion_settings_under_way import _deny

from reclaim import config, exclusion_locations, regenerable
from reclaim.config import (
    ExclusionChangeError,
    add_excluded_folder,
    config_signature,
    exclusion_patterns,
    load_config,
    remove_excluded_folder,
)
from reclaim.exclusion_watch import ExclusionWatch

URL = "/api/settings/exclusions"


def _watch(config_path: Path) -> ExclusionWatch:
    return ExclusionWatch(config_path, load_config(config_path), config_signature(config_path))


@pytest.mark.parametrize("moved", [True, False])
def test_a_clean_stops_when_a_link_on_the_list_leads_elsewhere(tmp_path: Path, moved: bool) -> None:
    config_path, temp, link = tmp_path / "config.toml", tmp_path / "temp", tmp_path / "link"
    first = _old_files(temp / "b-first", 2)
    second = _old_files(temp / "c-second", 2)
    junk = _old_files(temp / "a-junk", 2)
    _junction(link, temp / "b-first")
    _write_config(config_path, _deny(link))
    watch = _watch(config_path)
    asked = 0

    def in_use(_path: str) -> bool:
        nonlocal asked
        asked += 1
        if asked == 1 and moved:
            link.rmdir()
            _junction(link, temp / "c-second")
            time.sleep(1.1)  # longer than a look may be old
        return False

    env = regenerable.RegenerableEnv(
        home=tmp_path / "home",
        local_appdata=tmp_path / "local",
        temp_roots=(temp,),
        crash_dump_roots=(),
        which=lambda _n: None,
        running_process_names=lambda: frozenset(),
        has_open_handle=in_use,
        excluded_patterns=tuple(exclusion_patterns(load_config(config_path))),
        exclusions_stop=watch.stop_reason,
    )
    regenerable.run_regenerable_clean(env, apply=True, audit_log_path=None)
    assert asked
    assert all(f.exists() for f in first)
    assert all(f.exists() for f in second) is moved
    assert watch.stop_reason() == ("added" if moved else None)
    if moved:  # a move to the vault asks for each item
        assert watch.skip_reason(second[0], is_dir=False) == "excluded_during_this_run"
        assert watch.skip_reason(junk[0], is_dir=False) is None


def test_where_links_lead_is_not_asked_at_every_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, kept = tmp_path / "config.toml", _folder(tmp_path, "kept")
    _write_config(config_path, _deny(kept))
    now = spent = 0.0

    def lookup(_folder: str) -> list[str]:
        nonlocal now, spent
        now += 0.01
        spent += 0.01
        return []

    monkeypatch.setattr(exclusion_locations, "_real_locations", lookup)
    monkeypatch.setattr(exclusion_locations, "time", SimpleNamespace(monotonic=lambda: now))
    watch = _watch(config_path)
    once, spent = spent, 0.0
    for _ in range(20_000):
        now += 0.001
        assert watch.stop_reason() is None
    assert 0 < spent <= now / 20 + once


@pytest.mark.parametrize("links", [1, 2])
@pytest.mark.parametrize("inside", [True, False])
def test_rows_stored_through_a_link_go_when_the_target_is_excluded(
    tmp_path: Path, links: int, inside: bool
) -> None:
    client, _ = _app(tmp_path)
    target = tmp_path / "disk" / "photos"
    _old_files(target / "secretname", 1)[0].write_bytes(b"z" * 3_000_000)
    _old_files(tmp_path / "disk" / "other", 1)
    way = target if not inside else target.parent
    for n in range(links):
        _junction(tmp_path / f"way{n}", way)
        way = tmp_path / f"way{n}"
    _scan(client, way)
    assert [p for p, _ in _rows_under(tmp_path, way) if "secretname" in p]

    _add(client, target)

    assert not [p for p, _ in _rows_under(tmp_path, way) if "secretname" in p]
    _warm_candidates_and_wait(client)
    answer = client.get("/api/treemap")
    assert answer.status_code == 200 and "secretname" not in answer.text
    if inside:  # what lies beside it stays
        assert [p for p, _ in _rows_under(tmp_path, way) if "/other/" in p]


@pytest.mark.parametrize(
    ("way_to", "listed", "left"),
    [
        ("disk", "disk/a/photos", {"/a", "/a/photos", "/b"}),  # deep below where the link leads
        ("disk/a", "disk", {""}),  # above where the link leads
        ("disk/a", "disk/a", {""}),
        ("disk/a", "disk/b", {"/photos", "/photos/deep"}),  # somewhere else: nothing changes
    ],
)
def test_rows_below_a_link_become_the_one_row_of_the_excluded_folder(
    tmp_path: Path, way_to: str, listed: str, left: set[str]
) -> None:
    from reclaim.excluded_rows import collapse_excluded_rows, rows_inside_excluded
    from reclaim.index import ScanIndex

    client, _ = _app(tmp_path)
    _old_files(tmp_path / "disk" / "a" / "photos" / "deep", 2)
    _old_files(tmp_path / "disk" / "b", 1)
    way = tmp_path / "way"
    _junction(way, tmp_path / way_to)
    _scan(client, way)
    # The plain path only, as a hand-written entry: it matches the folder and not what is in it.
    patterns = [(tmp_path / listed).as_posix()]
    with ScanIndex(tmp_path / "db" / "index.sqlite3") as index:
        collapse_excluded_rows(index, patterns)
        rows = {p.removeprefix(way.as_posix()) for p, is_dir in index.iter_paths() if is_dir}
        assert rows == left
        assert rows_inside_excluded(index, patterns) == {}  # nothing is left to do
        assert collapse_excluded_rows(index, patterns) == (0, 0)


def _long(tmp_path: Path, name: str) -> Path:
    deep = tmp_path / "parent" / ("d" * 100) / ("e" * 100) / name
    Path("\\\\?\\" + str(deep.parent)).mkdir(parents=True)
    return deep


def test_removing_a_link_with_a_very_long_path_names_what_is_open_again(tmp_path: Path) -> None:
    import _winapi

    config_path, real = tmp_path / "config.toml", _folder(tmp_path, "elsewhere")
    link = _long(tmp_path, "link")
    assert len(str(link)) > 260
    _winapi.CreateJunction(str(real), "\\\\?\\" + str(link))
    _write_config(config_path, _deny(tmp_path / "parent", link))

    removed = remove_excluded_folder(config_path, link.as_posix())

    assert removed.covered_by == (tmp_path / "parent").as_posix()
    assert removed.bare_place == real.as_posix()


@pytest.mark.parametrize("prefix", ["", "\\\\?\\"])
def test_a_folder_with_a_very_long_path_can_be_added(tmp_path: Path, prefix: str) -> None:
    config_path, folder = tmp_path / "config.toml", _long(tmp_path, "photos")
    Path("\\\\?\\" + str(folder)).mkdir()
    _write_config(config_path, _deny(tmp_path / "another"))

    added = add_excluded_folder(config_path, prefix + str(folder))

    assert added.changed and added.folder == folder.as_posix()


def test_a_link_to_the_network_is_refused_without_asking_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, link = tmp_path / "config.toml", tmp_path / "link"
    _junction(link, _folder(tmp_path, "stands for the share"))
    _write_config(config_path, _deny(tmp_path / "another"))
    asked: list[str] = []
    with monkeypatch.context() as m:
        m.setattr(os, "readlink", lambda _p: "\\\\?\\UNC\\server\\share\\photos")
        m.setattr(config, "real_locations", lambda f: asked.append(f) or [])
        m.setattr(config.stat, "S_ISDIR", lambda _m: asked.append("stat") or True)
        with pytest.raises(ExclusionChangeError, match="leads to a network folder"):
            add_excluded_folder(config_path, str(link))
    assert asked == []


@pytest.mark.parametrize(
    "volume",
    [
        "\\\\?\\Volume{11111111-2222-3333-4444-555555555555}\\",
        "\\\\?\\GLOBALROOT\\Device\\HarddiskVolume7\\",
    ],
)
def test_a_folder_where_a_disk_of_this_pc_is_mounted_is_not_a_network_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, volume: str
) -> None:
    """rev-ex10 L2: a mount point's target has no drive letter, and it is still on this PC."""
    config_path, link = tmp_path / "config.toml", tmp_path / "mounted"
    _junction(link, _folder(tmp_path, "stands for the second disk"))
    _write_config(config_path, _deny(tmp_path / "another"))
    real = os.readlink
    monkeypatch.setattr(os, "readlink", lambda p: volume if str(p).endswith("mounted") else real(p))
    assert not exclusion_locations.leads_to_network(link.as_posix() + "/photos")
    assert add_excluded_folder(config_path, str(link)).changed


def test_a_folder_on_a_network_drive_is_not_looked_up_when_it_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, _deny(tmp_path / "another", "Q:/photos"))
    monkeypatch.setattr(config, "is_remote_drive", lambda d: d.upper().startswith("Q:"))
    monkeypatch.setattr(exclusion_locations, "is_remote_drive", lambda d: d.upper()[:2] == "Q:")
    monkeypatch.setattr(config, "real_locations", lambda _p: pytest.fail("the server was asked"))

    removed = remove_excluded_folder(config_path, "Q:/photos")

    assert (removed.covered_by, removed.bare_place) == (None, None)


def test_other_letters_are_not_another_place(tmp_path: Path) -> None:
    config_path, folder = tmp_path / "config.toml", _folder(tmp_path, "Holiday")
    entry = folder.as_posix().replace("Holiday", "HOLIDAY")
    _write_config(config_path, _deny(entry, tmp_path / "another"))

    assert remove_excluded_folder(config_path, entry).bare_place is None


def test_removing_a_link_that_nothing_else_covers_says_where_it_leads(tmp_path: Path) -> None:
    client, _ = _app(tmp_path)
    real, link = _folder(tmp_path, "photos on another place"), tmp_path / "link"
    _junction(link, real)
    _add(client, link)

    answer = client.post(f"{URL}/remove", json={"entry": link.as_posix()}).json()

    assert (answer["covered_by"], answer["real_place"]) == (None, str(real))


def _own_row(db: Path, folder: Path) -> None:
    """A row for the folder itself, as a scan of the folder above it writes one."""
    from reclaim.index import ScanIndex

    text = folder.as_posix()
    row = (text, 0, 1.0, 1.0, "", 16, 0, 0, 1, 0, 0, None, 0, 1.0, folder.name, text.lower())
    with ScanIndex(db) as index:
        index.upsert_rows([(*row, 0, 0, 0, None, 0, None, None)])


def test_a_scan_root_with_a_row_of_its_own_is_asked_where_it_leads(tmp_path: Path) -> None:
    """rev-ex10 A7: the root of the scan has a row, so it is not only the parent of rows."""
    from reclaim.excluded_rows import collapse_excluded_rows
    from reclaim.index import ScanIndex

    client, _ = _app(tmp_path)
    target = tmp_path / "disk" / "photos"
    _old_files(target / "secretname", 2)
    way = tmp_path / "way"
    _junction(way, target)
    _scan(client, way)
    db = tmp_path / "db" / "index.sqlite3"
    _own_row(db, way)
    with ScanIndex(db) as index:
        collapse_excluded_rows(index, [target.as_posix()])
        left = [path for path, _ in index.iter_paths()]
    assert left == [way.as_posix()]  # the one row of the excluded folder, nothing named in it


def test_an_empty_root_that_leads_to_an_excluded_folder_becomes_its_one_row(tmp_path: Path) -> None:
    """rev-ex10 A8: nothing below it, and still not the excluded folder's row yet."""
    from reclaim.excluded_rows import collapse_excluded_rows, rows_inside_excluded
    from reclaim.index import ScanIndex

    target = _folder(tmp_path, "photos")
    way = tmp_path / "way"
    _junction(way, target)
    db = tmp_path / "i.sqlite3"
    _own_row(db, way)
    with ScanIndex(db) as index:
        assert rows_inside_excluded(index, [target.as_posix()]) == {way.as_posix(): 0}
        collapse_excluded_rows(index, [target.as_posix()])
        assert set(index.excluded_aggregates()) == {way.as_posix().lower()}
        assert rows_inside_excluded(index, [target.as_posix()]) == {}  # done once
