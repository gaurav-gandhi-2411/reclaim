from __future__ import annotations

# ruff: noqa: PTH119 -- the fake filesystem keys on plain str paths exactly like the product code
# ADR-0060: folders that are never finished in one snapshot are measured in parts, the ones that
# changed most get a share of every snapshot, and the view shows figures over a folder's own period.
import json
import os
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import pytest

from reclaim import growth
from reclaim.api.growth_api import build_growth_response
from reclaim.api.state import AppState
from reclaim.config import Config
from reclaim.growth import GIB, Environment, GrowthStore, KeySeries, Root, collect_snapshot

DIR = 0x10
H = 3600.0
NOW = 1_800_000_000.0
MB = 1024**2


class Disk:
    """A made-up directory tree: `{"a/b": size}` files below one root."""

    def __init__(self, root: Path) -> None:
        self.root = str(root)
        self.files: dict[str, int] = {}
        self.unreadable: set[str] = set()
        self.listed: list[str] = []

    def __call__(self, path: str) -> list[growth.Entry]:
        rel = os.path.relpath(path, self.root).replace("\\", "/")
        self.listed.append(rel)
        if rel in self.unreadable:
            raise PermissionError(path)
        prefix = "" if rel == "." else rel + "/"
        dirs: set[str] = set()
        out: list[growth.Entry] = []
        for name, size in self.files.items():
            if name.startswith(prefix):
                head, _, tail = name[len(prefix) :].partition("/")
                if tail:
                    dirs.add(head)
                else:
                    out.append((head, 0, size))
        if not dirs and not out and rel != ".":
            raise FileNotFoundError(path)
        return [(d, DIR, 0) for d in sorted(dirs)] + out


def _env(tmp: Path, exclusions: list[str] | None = None, **kw: object) -> Environment:
    base: dict[str, object] = {
        "profile": tmp / "none",
        "temp": tmp / "none" / "Temp",
        "volumes": [tmp],
        "project_roots": [],
        "cache_paths": [],
        "exclusions": exclusions or [],
    }
    return Environment(**{**base, **kw})  # type: ignore[arg-type]


class Rounds:
    """Snapshots one after the other through a real store, as the scheduled task takes them."""

    def __init__(self, tmp: Path, disk: Disk, env: Environment, entries: int) -> None:
        self.store = GrowthStore(tmp / "growth.sqlite3")
        self.disk, self.env, self.entries, self.t = disk, env, entries, NOW

    def take(self, times: int = 1) -> growth.Snapshot:
        for _ in range(times):
            self.t += 4 * H
            snap = collect_snapshot(
                self.env,
                last_seen=self.store.last_seen(),
                cut_off=self.store.cut_off_counts(),
                changes=growth.last_changes(self.store.load_series()),
                budget_s=1e9,
                budget_entries=self.entries,
                now=lambda: self.t,
                list_fn=self.disk,
                disk_usage=lambda _: (1000 * GIB, 400 * GIB, 600 * GIB),
            )
            self.store.write(snap)
        return snap

    def sizes(self) -> dict[str, int]:
        """Newest full size per folder, relative and with forward slashes."""
        return {
            os.path.relpath(p, self.disk.root).replace("\\", "/"): ks.points[-1][1]
            for p, ks in self.store.load_series().items()
            if ks.root.kind not in ("volume", "volume_total", "excluded")
        }


def _big(disk: Disk, folder: str, parts: int = 6, each: int = 30) -> int:
    for p in range(parts):
        for d in range(each):
            disk.files[f"{folder}/p{p}/d{d}/f"] = 10
    disk.files[f"{folder}/loose"] = 7
    return parts * each * 10 + 7


def test_a_folder_too_big_for_one_snapshot_is_measured_in_parts(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    total = _big(disk, "big")
    disk.files["small/f"] = 5
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)  # the whole folder needs about 370
    r.take(2)
    assert "big" not in r.sizes()
    r.take(6)
    sizes = r.sizes()
    assert "big" not in sizes
    assert sizes.pop("small") == 5
    assert set(sizes) == {*(f"big/p{i}" for i in range(6)), "big/*"}
    assert sum(sizes.values()) == total  # every byte once


def test_a_folder_that_fits_is_never_split(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    total = _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=10_000)
    assert r.take(5).complete
    assert r.sizes() == {"big": total}


def test_a_folder_cut_off_once_goes_first_and_gets_the_whole_budget(tmp_path: Path) -> None:
    """Cut off only because its turn came late: no reason to split it."""
    disk = Disk(tmp_path)
    for i in range(4):
        _big(disk, f"f{i}", parts=2, each=20)
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=130)  # one and a half of them
    r.take(8)
    assert set(r.sizes()) == {"f0", "f1", "f2", "f3"}


def test_folders_measured_on_their_own_are_not_counted_in_the_container(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "users/me/cache", parts=3)
    _big(disk, "users/me/docs", parts=3)
    disk.files["users/me/note"] = 3
    disk.files["users/other/f"] = 2
    env = _env(tmp_path, cache_paths=[str(tmp_path / "users" / "me" / "cache")])
    r = Rounds(tmp_path, disk, env, entries=150)
    r.take(12)
    sizes = r.sizes()
    assert "users" not in sizes and "users/me" not in sizes
    assert sizes["users/me/*"] == 3
    assert sizes["users/other"] == 2
    assert sum(sizes.values()) == sum(disk.files.values())


def test_a_new_folder_in_a_split_one_reads_as_growth_of_the_rest_only(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(12)
    before = r.sizes()
    disk.files["big/new/f"] = 1000
    r.take(12)
    after = r.sizes()
    assert set(after) == set(before)
    assert after.pop("big/*") - before.pop("big/*") == 1000
    assert after == before


def test_a_part_stays_split_when_the_roots_inside_it_are_gone(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "temp/other")
    disk.files["temp/claude/proj/s1/f"] = 40
    disk.files["temp/claude/proj/note"] = 4
    env = _env(tmp_path, temp=tmp_path / "temp")
    r = Rounds(tmp_path, disk, env, entries=150)
    r.take(14)
    before = r.sizes()
    assert before["temp/claude/proj/s1"] == 40
    assert before["temp/claude/proj/*"] == 4
    del disk.files["temp/claude/proj/s1/f"]
    r.take(14)
    after = r.sizes()
    assert after["temp/*"] == before["temp/*"]  # proj's note did not move into the rest of temp
    assert after["temp/claude/proj/*"] == 4


def test_a_folder_with_very_many_subfolders_gets_no_key_for_each(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    for i in range(growth._PARTS_MAX + 1):
        disk.files[f"big/d{i}/f"] = 1
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=300)
    r.take(4)
    with GrowthStore(tmp_path / "growth.sqlite3") as store:
        keys = {os.path.basename(p) for p in store.last_seen()}
    assert keys == {"big", "*", tmp_path.name.lower(), tmp_path.name.lower() + "|total"}


def test_a_folder_that_can_neither_be_finished_nor_split_waits_a_week(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    for i in range(growth._PARTS_MAX + 1):
        disk.files[f"big/d{i}/f"] = 1
    for i in range(6):
        disk.files[f"small{i}/f"] = 1
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=230)  # listing it takes 202, the rest 402
    cut = []
    for _ in range(40):
        snap = r.take()
        cut.append(any(m.partial for m in snap.sizes))
    assert cut[:4].count(True) >= 3  # twice as a whole, then the rest
    assert not any(cut[6:40])  # less than a week of snapshots
    assert not snap.complete  # it is missing, and the snapshot says so
    assert any(any(m.partial for m in r.take().sizes) for _ in range(8))  # then once more
    assert set(r.sizes()) == {f"small{i}" for i in range(6)}


@pytest.mark.parametrize("command", ["task", "by hand"])
def test_every_snapshot_is_told_what_the_store_knows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from reclaim import cli, growth_alerts

    db = tmp_path / "growth.sqlite3"
    path, moved = str(tmp_path / "moved"), 3 * GIB
    with GrowthStore(db) as store:
        for n, (size, partial) in enumerate([(0, False), (moved, False), (1, True), (1, True)]):
            row = growth.Measurement(Root(path, "toplevel", "moved"), size, partial)
            store.write(growth.Snapshot(NOW + n * 4 * H, 120.0, False, [row]))
    told: dict[str, object] = {}

    def collect(_env: Environment, **kw: object) -> growth.Snapshot:
        told.update(kw)
        return growth.Snapshot(NOW + 99 * H, 120.0, True)

    def env(*_: object) -> Environment:
        return _env(tmp_path)

    if command == "task":
        done = growth_alerts.scheduled_snapshot(
            Config(), db, now=NOW + 99 * H, collect=collect, env_factory=env
        )
        assert done == "taken"
    else:
        monkeypatch.setattr(growth, "collect_snapshot", collect)
        monkeypatch.setattr(growth, "environment_from_config", env)
        config = tmp_path / "config.toml"
        config.write_text("", encoding="utf-8")
        args = ["growth", "--config", str(config), "--db", str(db), "snapshot"]
        assert cli.main([*args, "--index", str(tmp_path / "none.sqlite3")]) == 0
    key = growth.norm(path)
    assert (told["cut_off"], told["changes"]) == ({key: 2}, {key: moved})
    assert told["last_seen"] == {key: NOW + 12 * H}


def test_an_unreadable_part_does_not_hold_back_the_rest(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    disk.files["big/locked/f"] = 99
    disk.unreadable.add("big/locked")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(14)
    sizes = r.sizes()
    assert sizes["big/*"] == 7
    assert "big/locked" not in sizes  # no figure is not a figure of zero


@pytest.mark.parametrize("pattern", ["**/keep", "{root}/big/keep", "{root}/big/keep/**"])
def test_an_excluded_folder_in_a_split_one_is_never_listed_or_named(
    tmp_path: Path, pattern: str
) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    disk.files["big/keep/deep/f"] = 50
    exclusions = [pattern.replace("{root}", tmp_path.as_posix())]
    r = Rounds(tmp_path, disk, _env(tmp_path, exclusions), entries=150)
    r.take(14)
    assert not [p for p in disk.listed if "keep" in p]
    assert not [p for p in r.store.last_seen() if "keep" in p]
    assert r.sizes()["big/*"] == 7


@pytest.mark.parametrize("pattern", ["{root}/big", "**/big", "{root}/big/**"])
def test_an_exclusion_added_later_hides_the_parts_and_the_rest(
    tmp_path: Path, pattern: str
) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    disk.files["small/f"] = 5
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(12)
    assert "big/*" in r.sizes()
    patterns = [pattern.replace("{root}", tmp_path.as_posix())]
    visible = growth.hide_excluded(r.store.load_series(), patterns)
    assert [p for p in visible if "big" in p.replace(str(tmp_path), "")] == []
    r.env = _env(tmp_path, patterns)
    disk.listed.clear()
    r.take(4)
    assert not [p for p in disk.listed if p.startswith("big/")]


def test_a_folder_that_became_a_link_is_not_listed_to_split_it(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    path = str(tmp_path / "big")
    for linked in (True, False):
        walker = growth.Walker(
            disk, growth.Budget(1e9, 10**9, lambda: 0.0), [], reparse_fn=lambda _, v=linked: v
        )
        disk.listed.clear()
        roots, _ = growth._split_cut_off(
            [Root(path, "toplevel", "big")], walker, {growth.norm(path): 2}, {}
        )
        assert disk.listed == ([] if linked else ["big"])
        assert (path in [r.path for r in roots]) is linked


def test_moving_folders_get_a_share_of_every_second_snapshot(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    for i in range(12):
        for d in range(20):
            disk.files[f"f{i:02}/d{d}/f"] = 1
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)  # three of twelve each time
    r.take(6)
    key = growth.norm(tmp_path / "f07")

    def grow() -> None:
        disk.files["f07/d0/f"] += 200 * MB

    grow()
    for _ in range(6):  # its ordinary turn comes within one round
        r.take()
        if growth.last_changes(r.store.load_series()).get(key):
            break
    seen = []
    for _ in range(8):
        grow()
        r.take()
        seen.append(r.store.last_seen()[key] == r.t)
    assert seen.count(True) >= 3
    assert not any(a and b for a, b in pairwise(seen))
    # and nobody else waits for ever
    oldest = min(t for p, t in r.store.last_seen().items() if "f" in os.path.basename(p))
    assert r.t - oldest <= 8 * 4 * H


def test_a_moving_folder_does_not_start_after_its_share() -> None:
    clock = [0.0]
    budget = growth.Budget(120.0, 10**9, lambda: clock[0])
    moving = [Root(p, "toplevel", p) for p in ("m1", "m2", "m3")]
    others = [Root(p, "toplevel", p) for p in ("a", "m3", "b")]
    order = []
    clock[0] = 30.0  # the share counts from where its turn starts
    for root in growth._in_turn(others, moving, {"b": 1}, budget):
        order.append(root.path)
        clock[0] += 25.0
    assert order == ["b", "m1", "m2", "a", "m3"]  # 40 s: the third would start at 50


# ---------------------------------------------------------------- the view


def _ks(path: str, *points: tuple[float, float], kind: str = "toplevel") -> tuple[str, KeySeries]:
    """Points as (hours ago, GiB)."""
    return path, KeySeries(
        Root(path, kind, path.rsplit("\\", 1)[-1]), [(NOW - h * H, int(g * GIB)) for h, g in points]
    )


def _older(*series: tuple[str, KeySeries], window_h: float = 24.0) -> dict[str, float]:
    rows = growth.older_growth(dict(series), window_h * H, NOW, 6 * H, 6 * H)
    return {o.row.path: o.row.growth / GIB for o in rows}


def test_a_folder_measured_outside_the_window_is_shown_with_its_period() -> None:
    (row,) = growth.older_growth(dict([_ks("C:\\a", (50, 1), (10, 3))]), 24 * H, NOW, 6 * H, 6 * H)
    assert (row.start, row.end, row.row.growth) == (NOW - 50 * H, NOW - 10 * H, 2 * GIB)


@pytest.mark.parametrize(
    ("points", "shown"),
    [
        (((25, 1), (1, 2)), False),  # the window has its own figure for it
        (((70, 1), (48, 2)), True),
        (((70, 1), (48.1, 2)), False),  # too old
        (((30, 1), (10, 2)), True),  # 20 h: 4 h short of the window
        (((29.9, 1), (10, 2)), False),
        (((82, 1), (10, 2)), True),  # 72 h
        (((82.1, 1), (10, 2)), False),
        (((50, 2), (10, 2)), False),  # no change
        (((50, 3), (10, 2)), False),  # smaller
        (((10, 2),), False),
    ],
)
def test_limits_of_the_longer_period(points: tuple[tuple[float, float], ...], shown: bool) -> None:
    assert bool(_older(_ks("C:\\a", *points))) is shown


def test_nested_folders_are_listed_once_and_other_kinds_not_at_all() -> None:
    assert _older(
        _ks("C:\\a", (50, 1), (10, 5)),
        _ks("C:\\a\\b", (50, 1), (10, 4.9)),
        _ks("C:\\v", (50, 1), (10, 9), kind="volume"),
        _ks("C:\\e", (50, 1), (10, 9), kind="excluded"),
        _ks("C:\\o", (50, 1), (10, 9), kind="opaque"),
    ) == {"C:\\a\\b": pytest.approx(3.9)}


def test_longer_periods_never_enter_the_sums() -> None:
    series = dict(
        [
            _ks("C:\\", (25, 100), (1, 110), kind="volume"),
            _ks("C:\\in", (25, 1), (1, 3)),
            _ks("C:\\late", (50, 1), (10, 9)),
        ]
    )
    (vol,) = growth.growth_report(series, 24 * H, NOW, 6 * H, 6 * H).volumes
    assert (vol.attributed, vol.not_attributed) == (2 * GIB, 8 * GIB)


def _state(tmp_path: Path, series: dict[str, KeySeries], exclusions: list[str]) -> AppState:
    path = tmp_path / "growth.sqlite3"
    with GrowthStore(path) as store:
        for t in sorted({t for ks in series.values() for t, _ in ks.points}):
            snap = growth.Snapshot(t, 120.0, False)
            for ks in series.values():
                snap.sizes += [growth.Measurement(ks.root, b) for at, b in ks.points if at == t]
            store.write(snap)
    config = Config()
    config.safety.deny = exclusions
    state = AppState.__new__(AppState)
    state.config = config
    state.growth_db_path = path
    return state


SERIES = [
    _ks("C:\\", (25, 100), (1, 110), kind="volume"),
    _ks("D:\\", (25, 100), (1, 110), kind="volume"),
    _ks("C:\\late", (50, 1), (10, 9)),
    _ks("C:\\secret", (50, 1), (10, 9)),
    _ks("C:\\split\\*", (50, 1), (10, 2), kind="part"),
    _ks("D:\\late", (50, 1), (10, 9)),
]


def test_the_api_lists_them_with_dates_and_hides_excluded_ones(tmp_path: Path) -> None:
    state = _state(tmp_path, dict(SERIES), ["C:/secret", "C:/split"])
    out = build_growth_response(state, "1d", "C:\\", NOW)
    (row,) = out.older_rows
    assert (row.path, row.growth_bytes) == ("C:\\late", 8 * GIB)
    assert datetime.fromisoformat(row.measured_from) == datetime.fromtimestamp(NOW - 50 * H, UTC)
    assert datetime.fromisoformat(row.measured_to) == datetime.fromtimestamp(NOW - 10 * H, UTC)
    assert out.volumes[0].attributed_bytes == 0
    everything = build_growth_response(state, "1d", None, NOW)
    assert {r.path for r in everything.older_rows} == {"C:\\late", "D:\\late"}
    assert "secret" not in everything.model_dump_json()


def test_the_command_line_says_the_same(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from reclaim import cli

    _state(tmp_path, dict(SERIES), [])
    config = tmp_path / "config.toml"
    config.write_text('[safety]\ndeny = ["C:/secret"]\n', encoding="utf-8")
    monkeypatch.setattr("time.time", lambda: NOW)
    args = ["growth", "--config", str(config), "--db", str(tmp_path / "growth.sqlite3")]
    assert cli.main([*args, "report"]) == 0
    text = capsys.readouterr().out
    assert "measured over a longer time" in text
    assert "C:\\late" in text and "secret" not in text
    assert cli.main([*args, "report", "--json"]) == 0
    older = json.loads(capsys.readouterr().out)["older_rows"]
    assert {o["row"]["path"] for o in older} == {"C:\\late", "D:\\late", "C:\\split\\*"}
