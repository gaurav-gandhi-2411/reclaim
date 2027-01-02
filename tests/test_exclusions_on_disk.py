from __future__ import annotations

# ADR-0059, on a real disk: a folder is excluded in Settings by one of its names and then reached by
# another one: as it is, through a junction, through a true symbolic link, by its 8.3 short name.
# Every pair is scanned and cleaned for real; the files beside the folder must be found and go.
#
# Not every PC can make every name: a symbolic link needs an administrator or developer mode, and
# short names are often off on a second drive. GitHub's machines can do both, so there a skip fails.
import os
import sys
from pathlib import Path

import pytest
from test_exclusion_settings_api import (  # noqa: F401 -- the last one is an autouse fixture
    _add,
    _app,
    _guarded_like_the_product,
    _rows_under,
    _scan,
)
from test_exclusion_settings_config import _junction, _short_name
from test_exclusion_settings_running_clean import OLD, _old_files

from reclaim import regenerable
from reclaim.api import service

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def place(tmp_path: Path) -> Path:
    """By its real name: on GitHub's machines the temp path has a short name in it already."""
    return Path(os.path.realpath(tmp_path))


WAYS = ["itself", "junction", "symbolic link", "short name"]


def _cannot(reason: str) -> None:
    assert not os.environ.get("GITHUB_ACTIONS"), reason
    pytest.skip(reason)


def _by(way: str, folder: Path, link: Path) -> Path:
    """`folder` by another name; `link` is where a link may be made."""
    if way == "junction":
        _junction(link, folder)
        return link
    if way == "symbolic link":
        try:
            link.symlink_to(folder, target_is_directory=True)
        except OSError as exc:
            _cannot(f"no symbolic links here: {exc}")
        assert link.is_symlink()
        return link
    if way == "short name":
        short = _short_name(folder)
        if short is None or Path(short).name.lower() == folder.name.lower():
            _cannot("no short names on this drive")
        return Path(short)
    return folder


def _clean(
    client: object, temp: Path, tmp_path: Path, patterns: tuple[str, ...] | None = None
) -> regenerable.RegenerableReport:
    env = regenerable.RegenerableEnv(
        home=tmp_path / "home",
        local_appdata=tmp_path / "local",
        temp_roots=(temp,),
        crash_dump_roots=(),
        which=lambda _name: None,
        running_process_names=lambda: frozenset(),
        has_open_handle=lambda _path: False,
        excluded_patterns=client.app.state.reclaim.safety.exclusion_patterns
        if patterns is None
        else patterns,
    )
    return regenerable.run_regenerable_clean(
        env, apply=True, audit_log_path=tmp_path / "audit.jsonl"
    )


@pytest.mark.parametrize("reached", WAYS)
@pytest.mark.parametrize("listed", WAYS)
def test_a_folder_excluded_by_one_name_is_left_alone_by_every_other(
    place: Path, listed: str, reached: str
) -> None:
    client, _ = _app(place)
    temp = place / "a place with a long name"
    kept = temp / "photos of the summer"
    mine = _old_files(kept / "deep", 3)
    os.utime(kept, (OLD, OLD))  # or its age alone would keep it
    junk = _old_files(temp / "old junk of a program", 3)

    answer = _add(client, _by(listed, kept, place / "listed-link"))
    assert answer["changed"] is True
    if listed != "itself":  # the page says where that really is
        assert answer["real_place"].lower() == str(kept).lower()

    way_in = _by(reached, temp, place / "way-in")
    _scan(client, way_in)
    seen = [p for at in (kept, way_in / kept.name) for p, _size in _rows_under(place, at)]
    below = [p for p in seen if Path(p).name.lower() != kept.name.lower()]
    assert below == []
    found = {Path(p).name for at in (temp, way_in) for p, _size in _rows_under(place, at)}
    assert {file.name for file in junk} <= found  # the scan did look beside it

    _clean(client, way_in, place)
    assert all(file.exists() for file in mine)
    # It did clean beside it. A temp folder that is itself a link is not cleaned at all.
    assert any(file.exists() for file in junk) is (reached in ("junction", "symbolic link"))


@pytest.mark.parametrize("way", ["junction", "symbolic link"])
def test_a_link_inside_the_scanned_folder_does_not_lead_into_an_excluded_one(
    place: Path, way: str
) -> None:
    client, _ = _app(place)
    kept = place / "elsewhere" / "photos"
    mine = _old_files(kept, 3)
    temp = place / "temp"
    junk = _old_files(temp / "junk", 2)
    _add(client, kept)
    _by(way, kept, temp / "shortcut")

    _scan(client, temp)
    _clean(client, temp, place)

    # Two things keep them: no link inside is followed, and the folder is on the list.
    assert all(file.exists() for file in mine)
    assert not any(file.exists() for file in junk)  # the clean did run
    assert _rows_under(place, kept) == []
    assert [p for p, _s in _rows_under(place, temp / "shortcut") if p.endswith(".tmp")] == []


def test_a_symbolic_link_to_a_file_keeps_the_file(place: Path) -> None:
    client, _ = _app(place)
    (mine,) = _old_files(place / "elsewhere" / "photos", 1)
    temp = place / "temp"
    _old_files(temp / "junk", 1)
    _add(client, mine.parent)
    try:
        (temp / "junk" / "picture.tmp").symlink_to(mine)
    except OSError as exc:
        _cannot(f"no symbolic links here: {exc}")

    _clean(client, temp, place)

    assert mine.read_bytes() == b"x" * 10


@pytest.mark.parametrize("path", ["\\\\server\\photos", "//server/photos", "\\\\?\\UNC\\srv\\p"])
def test_a_network_path_is_refused_and_the_page_says_so(place: Path, path: str) -> None:
    client, config_path = _app(place)
    before = config_path.read_bytes()

    response = client.post("/api/settings/exclusions", json={"path": path})

    assert response.status_code == 400
    assert "network folder cannot be added" in response.json()["detail"]
    assert config_path.read_bytes() == before


def test_a_network_drive_letter_is_refused_and_the_page_says_so(
    place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, config_path = _app(place)
    before = config_path.read_bytes()
    monkeypatch.setattr("reclaim.config.is_remote_drive", lambda drive: drive.upper() == "N:")

    response = client.post("/api/settings/exclusions", json={"path": "N:\\photos"})

    assert response.status_code == 400
    assert "network drive cannot be added" in response.json()["detail"]
    assert config_path.read_bytes() == before


def test_service_uses_the_same_patterns_for_the_weekly_clean(place: Path) -> None:
    """The cleans above are given the server's own list; the weekly one reads the file."""
    client, config_path = _app(place)
    kept = place / "temp" / "photos of the summer"
    mine = _old_files(kept / "deep", 2)
    junk = _old_files(place / "temp" / "junk", 2)
    _add(client, kept)
    from reclaim.config import exclusion_patterns, load_config

    assert set(exclusion_patterns(load_config(config_path))) == set(
        client.app.state.reclaim.safety.exclusion_patterns
    )
    env = service.regenerable_clean_env(exclusion_patterns(load_config(config_path)))
    _clean(client, place / "temp", place, tuple(env.excluded_patterns))
    assert all(file.exists() for file in mine) and not any(file.exists() for file in junk)
