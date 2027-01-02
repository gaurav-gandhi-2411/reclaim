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
        self.clock = lambda: 0.0

    def take(self, times: int = 1) -> growth.Snapshot:
        for _ in range(times):
            self.t += 4 * H
            snap = collect_snapshot(
                self.env,
                last_seen=self.store.last_seen(),
                cut_off=self.store.cut_offs(120.0),
                changes=growth.last_changes(self.store.load_series()),
                known=self.store.known_keys(),
                budget_s=120.0,
                clock=self.clock,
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
        assert {os.path.basename(p) for p in store.known_keys()} == keys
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
    assert cut[:4].count(True) >= 2  # once as a whole, then the rest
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
    assert (told["cut_off"], told["changes"]) == ({key: growth.GO_FIRST}, {key: moved})
    assert told["known"] == {key: Root(path, "toplevel", "moved")}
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


def test_an_unreadable_part_is_no_reason_to_call_every_snapshot_incomplete(
    tmp_path: Path,
) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    disk.files["big/locked/f"] = 99
    disk.unreadable.add("big/locked")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(14)
    r.entries = 10_000
    assert r.take(3).complete


def test_a_split_folder_with_a_new_subfolder_every_time_is_measured_all_the_same(
    tmp_path: Path,
) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    for i in range(20):
        disk.files[f"big/new{i}/f"] = 1
        r.take()
    parts = {p for p in r.store.known_keys() if "big" in p.replace(str(tmp_path).lower(), "")}
    assert len(parts) <= 12  # the first ones, the rest, and the folder itself
    (rest,) = (ks for p, ks in r.store.load_series().items() if p.endswith("*"))
    assert len(rest.points) >= 3


@pytest.mark.parametrize("gone", ["p0", "p1"])
def test_a_part_that_was_renamed_is_not_growth(tmp_path: Path, gone: str) -> None:
    disk = Disk(tmp_path)
    total = _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(14)
    before = r.sizes()
    for name in [n for n in disk.files if n.startswith(f"big/{gone}/")]:
        disk.files[name.replace(gone, "renamed")] = disk.files.pop(name)
    disk.files["big/honest"] = 11
    r.take(12)
    after = r.sizes()
    assert after[f"big/{gone}"] == 0
    assert after["big/*"] - before["big/*"] == before[f"big/{gone}"] + 11
    assert sum(after.values()) == total + 11
    series = r.store.load_series()
    rest = next(p for p in series if p.endswith("*"))
    for window in (48 * H, 72 * H):
        report = growth.growth_report(series, window, r.t, 1e9, 1e9)
        assert next(x.growth for x in report.rows if x.path == rest) == 11
    (older,) = growth.older_growth(series, 48 * H, r.t, -1e9, -1e9)
    assert (older.row.path, older.row.growth) == (rest, 11)


def test_only_what_went_away_within_the_period_is_taken_off_the_rest() -> None:
    """`x` (7) was renamed into the rest before its loss was seen 60 h ago. With the rest's
    period starting 70 h ago the move is inside it and taken off; starting 50 h ago the rest
    already held it, and taking it off again would read -6. The rest also grew 1 of its own."""
    part = [_ks("C:\\a\\x", (90, 7), (60, 0), (2, 0), kind="part")]
    for hours, at_start in ((70, 1), (50, 8)):
        rest = _ks("C:\\a\\*", (95, 1), (hours, at_start), (2, 9), kind="part")
        series = dict([*part, rest])
        rows = growth.growth_report(series, 48 * H, NOW, 1e9, 1e9).rows
        assert {r.path: r.growth / GIB for r in rows}["C:\\a\\*"] == 1.0


def test_a_part_deleted_while_nothing_grew_beside_it_hides_no_growth() -> None:
    """Review rev-gr5: a part that is deleted is no move into the rest. Its loss is not taken off
    its own rest (which did not grow), nor off a rest further up that grew for its own reasons."""
    series = dict(
        [
            _ks("C:\\u\\*", (25, 3), (1, 13), kind="part"),  # loose files in u: +10 real
            _ks("C:\\u\\me\\*", (25, 0), (1, 0), kind="part"),  # holds only subfolders
            _ks("C:\\u\\me\\roaming", (25, 10), (1, 0), kind="part"),  # really deleted
        ]
    )
    rows = {
        r.path: r.growth / GIB for r in growth.growth_report(series, 24 * H, NOW, 6 * H, 6 * H).rows
    }
    assert rows["C:\\u\\*"] == 10.0 and rows["C:\\u\\me\\roaming"] == -10.0
    assert rows["C:\\u\\me\\*"] == 0.0


def test_a_part_renamed_and_made_again_is_no_growth_and_no_alert() -> None:
    """Review rev-gr5: p0 (10) renamed to p0-old inside the folder, and a new, small p0 made."""
    series = dict(
        [
            _ks("C:\\big\\*", (25, 2), (1, 12), kind="part"),
            _ks("C:\\big\\p0", (25, 10), (1, 0.5), kind="part"),
        ]
    )
    rows = {
        r.path: r.growth / GIB for r in growth.growth_report(series, 24 * H, NOW, 6 * H, 6 * H).rows
    }
    assert rows["C:\\big\\*"] == 0.5  # the new, small p0 is what really grew


def test_a_part_that_shrank_by_less_than_half_is_not_taken_for_a_move() -> None:
    series = dict(
        [
            _ks("C:\\big\\*", (25, 2), (1, 6), kind="part"),
            _ks("C:\\big\\cache", (25, 10), (1, 6), kind="part"),  # a clean, not a rename
        ]
    )
    rows = {
        r.path: r.growth / GIB for r in growth.growth_report(series, 24 * H, NOW, 6 * H, 6 * H).rows
    }
    assert rows["C:\\big\\*"] == 4.0


def test_a_part_measured_in_the_snapshot_that_divides_is_stored_as_measured(
    tmp_path: Path,
) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    while not any(p.endswith("*") for p in r.store.known_keys()):
        snap = r.take()
    paths = [m.root.path for m in snap.sizes]
    assert len(paths) == len(set(paths))
    assert any(m.root.kind == "part" and not m.partial and m.bytes for m in snap.sizes)


def test_parts_of_a_drive_that_is_away_are_not_gone(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(14)
    before = r.sizes()
    files, disk.files = disk.files, {"other/f": 1}
    # the folder itself is still planned: its listing is what fails
    r.env = _env(tmp_path, cache_paths=[str(tmp_path / "big")])
    r.take(6)
    assert {k: v for k, v in r.sizes().items() if k != "other"} == before
    disk.files = files
    disk.unreadable.add("big")  # nothing can be said about what is in it
    del disk.files["big/p0/d0/f"]
    r.take(6)
    assert r.sizes()["big/p1"] == before["big/p1"]


def test_a_part_is_not_gone_when_the_folder_above_it_cannot_be_read(tmp_path: Path) -> None:
    """Review rev-gr5, fault 3: no access to the split folder says nothing about its parts."""
    disk = Disk(tmp_path)
    disk.files = {"big/p0/f": 5, "big/gone-not/f": 1}
    walker = growth.Walker(disk, growth.Budget(60.0, 10_000, lambda: 0.0), ["*zz-excl*"])
    walker.split.add(growth.norm(str(tmp_path / "big")))
    part = str(tmp_path / "big" / "p0")
    disk.unreadable.add("big")
    assert walker.gone(part) is False
    disk.unreadable.clear()
    assert walker.gone(part) is False  # readable now: p0 is listed
    assert walker.gone(str(tmp_path / "big" / "p9")) is True


def test_what_the_parts_are_is_decided_once_also_with_very_many_subfolders(
    tmp_path: Path,
) -> None:
    """As in Temp: hundreds of subfolders, and one of them holds folders measured on their own."""
    disk = Disk(tmp_path)
    for i in range(growth._PARTS_MAX + 20):
        disk.files[f"temp/t{i}/f"] = 1
    for i in range(100):
        disk.files[f"temp/claude/proj/s1/d{i}/f"] = 1
    disk.files["temp/claude/proj/note"] = 4
    env = _env(tmp_path, temp=tmp_path / "temp")
    r = Rounds(tmp_path, disk, env, entries=720)  # enough for the rest, not for all of it
    seen: list[dict[str, int]] = []
    for _ in range(20):
        r.take()
        seen.append({k: v for k, v in r.sizes().items() if k.startswith("temp/")})
    assert seen[-1]["temp/*"] == growth._PARTS_MAX + 20
    assert seen[-1]["temp/claude/proj/*"] == 4
    for path in seen[-1]:
        assert len({s[path] for s in seen if path in s}) == 1  # no byte ever changes its key


def test_a_part_that_cannot_be_read_while_it_is_divided_keeps_its_bytes(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "temp/other")
    disk.files["temp/claude/proj/s1/f"] = 40
    disk.files["temp/claude/proj/note"] = 4
    env = _env(tmp_path, temp=tmp_path / "temp")
    r = Rounds(tmp_path, disk, env, entries=150)
    listed = 0

    def once(path: str) -> list[growth.Entry]:
        nonlocal listed
        if path.endswith("proj"):  # found as the folder of a session, then not readable
            listed += 1
            if listed > 1:
                raise PermissionError(path)
        return disk(path)

    while not any(p.endswith("*") for p in r.store.known_keys()):
        listed = 0
        divided_now = growth.SPLIT in r.store.cut_offs(120.0).values()
        r.disk = once if divided_now else disk  # type: ignore[assignment]
        r.take()
    r.disk = disk
    r.take(14)
    sizes = r.sizes()
    assert sizes["temp/claude/proj/*"] == 4
    assert sizes["temp/*"] == 0  # nothing lies directly in it


def test_planning_asks_nothing_of_the_disk_for_folders_split_earlier(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    for i in range(3000):
        disk.files[f"big/d{i}/f"] = 1
    path = str(tmp_path / "big")
    rest = Root(path + "\\*", "part", "big (other files)")
    budget = growth.Budget(1e9, 10**9, lambda: 0.0)
    walker = growth.Walker(disk, budget, [], reparse_fn=lambda _: False)
    roots, new, planned = growth._split_cut_off(
        [Root(path, "toplevel", "big")], walker, {}, {growth.norm(rest.path): rest}
    )
    assert (roots, new, planned, disk.listed) == ([rest], [], True, [])


def test_planning_stops_when_the_budget_is_used_up(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    path = str(tmp_path / "big")
    budget = growth.Budget(1e9, 0, lambda: 0.0)
    walker = growth.Walker(disk, budget, [], reparse_fn=lambda _: False)
    roots, new, planned = growth._split_cut_off(
        [Root(path, "toplevel", "big")], walker, {growth.norm(path): growth.SPLIT}, {}
    )
    assert ([r.path for r in roots], new, planned, disk.listed) == ([path], [], False, [])


@pytest.mark.parametrize("earlier", [False, True])
def test_an_excluded_folder_is_not_listed_to_split_it(tmp_path: Path, earlier: bool) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    path = str(tmp_path / "big")
    budget = growth.Budget(1e9, 10**9, lambda: 0.0)
    walker = growth.Walker(disk, budget, ["**/big"], reparse_fn=lambda _: False)
    rest = Root(path + "\\*", "part", "big (other files)")
    known = {growth.norm(rest.path): rest} if earlier else {}
    _roots, new, _ = growth._split_cut_off(
        [Root(path, "toplevel", "big")], walker, {growth.norm(path): growth.SPLIT}, known
    )
    assert (new, disk.listed, walker.split) == ([], [], set())


@pytest.mark.parametrize("nested", [False, True])
def test_a_stored_part_that_is_excluded_now_is_left_out(tmp_path: Path, nested: bool) -> None:
    disk = Disk(tmp_path)
    path = str(tmp_path / "big")
    keys = [
        Root(path + "\\*", "part", "big (other files)"),
        Root(path + "\\keep" + ("\\*" if nested else ""), "part", "big\\keep"),
        Root(path + "\\p", "part", "big\\p"),
    ]
    budget = growth.Budget(1e9, 10**9, lambda: 0.0)
    walker = growth.Walker(disk, budget, ["**/keep"], reparse_fn=lambda _: False)
    roots, _, _ = growth._split_cut_off(
        [Root(path, "toplevel", "big")], walker, {}, {growth.norm(r.path): r for r in keys}
    )
    assert {r.path for r in roots} == {keys[0].path, keys[2].path}


def test_a_part_that_became_a_link_leaves_no_row(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(10)
    p0 = str(tmp_path / "big" / "p0")
    assert "big/p0" in r.sizes()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(growth, "is_reparse_point", lambda p: growth.norm(p) == growth.norm(p0))
        for _ in range(6):
            assert p0 not in [x.root.path for x in r.take().sizes]


@pytest.mark.parametrize(
    ("rows", "state"),
    [
        ("f", None),
        ("fp", "GO_FIRST"),
        ("fppppppp", "GO_FIRST"),  # finished once, and its turn always came late
        ("fw", "GO_FIRST"),
        ("fww", "SPLIT"),
        ("fwfw", "GO_FIRST"),  # a full measurement starts the count again
        ("fs", "GO_FIRST"),  # a try of one second, by hand
        ("fsss", "GO_FIRST"),
        ("p", "GO_FIRST"),
        ("w", "SPLIT"),
        ("pppp", "GO_FIRST"),
        ("ppppp", "SPLIT"),  # never finished in five turns: a store of an older version
        ("nnnnnn", None),  # only announced, or not readable
        ("nnw", "SPLIT"),
    ],
)
def test_when_a_folder_goes_first_and_when_it_is_split(
    tmp_path: Path, rows: str, state: str | None
) -> None:
    kinds = {"f": (False, None), "p": (True, None), "w": (True, 120.0), "s": (True, 1.0)}
    kinds["n"] = (True, growth._NO_TRY)
    with GrowthStore(tmp_path / "growth.sqlite3") as store:
        for i, kind in enumerate(rows):
            partial, how = kinds[kind]
            row = growth.Measurement(Root("C:\\a", "toplevel", "a"), 1, partial, how)
            store.write(growth.Snapshot(NOW + i * 4 * H, 120.0, False, [row]))
        want = {} if state is None else {"c:\\a": getattr(growth, state)}
        assert store.cut_offs(120.0) == want
        assert bool(store.last_seen()) is (set(rows) != {"n"})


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
        roots, new, _ = growth._split_cut_off(
            [Root(path, "toplevel", "big")], walker, {growth.norm(path): growth.SPLIT}, {}
        )
        assert bool(new) is not linked
        assert disk.listed == ([] if linked else ["big"])
        assert (path in [r.path for r in roots]) is linked


def test_moving_folders_get_a_share_of_every_second_snapshot(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    for i in range(36):
        for d in range(6):
            disk.files[f"f{i:02}/d{d}/f"] = 1
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=200)  # ten of 36 each time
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
    assert seen.count(True) >= 3, seen
    assert not any(a and b for a, b in pairwise(seen))
    # and nobody else waits for ever
    oldest = min(t for p, t in r.store.last_seen().items() if "f" in os.path.basename(p))
    assert r.t - oldest <= 8 * 4 * H


class Slow(Disk):
    """Listing a top-level folder takes as long as it says; everything else takes no time."""

    def __init__(self, root: Path, seconds: dict[str, float]) -> None:
        super().__init__(root)
        self.seconds, self.now = seconds, 0.0

    def __call__(self, path: str) -> list[growth.Entry]:
        out = super().__call__(path)
        folder, _, inside = self.listed[-1].partition("/")
        if inside:  # ten subfolders each
            self.now += self.seconds.get(folder, 0.0) / 10
        return out


@pytest.mark.parametrize(("movers", "cost"), [(0, 0.0), (2, 60.0), (2, 100.0), (3, 100.0)])
def test_slow_folders_that_keep_changing_do_not_hold_up_the_others(
    tmp_path: Path, movers: int, cost: float
) -> None:
    """876 s of folders, as on the owner's PC. Each must be measured twice within the 48 h and
    72 h that the view allows, whatever the slow ones do."""
    slow = {f"slow{i}": cost for i in range(movers)}
    quiet = {f"q{i:02}": (876.0 - movers * cost) / 60 for i in range(60)}
    disk = Slow(tmp_path, {**slow, **quiet})
    for folder in disk.seconds:
        for d in range(10):
            disk.files[f"{folder}/d{d}/f"] = 1
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=10**9)
    r.clock = lambda: disk.now
    for _ in range(60):
        for folder in slow:
            disk.files[f"{folder}/d0/f"] += 200 * MB
        r.take()
    times = {p: [t for t, _ in ks.points] for p, ks in r.store.load_series().items()}
    for folder in disk.seconds:
        newest = times[str(tmp_path / folder)]
        assert r.t - newest[-1] <= growth.OLDER_END_AGE_S, folder
        assert max(b - a for a, b in pairwise(newest[2:])) <= growth.OLDER_END_AGE_S, folder


def test_a_moving_folder_is_stopped_at_its_share_and_keeps_its_ordinary_turn(
    tmp_path: Path,
) -> None:
    disk = Slow(tmp_path, {"m": 50.0, "a": 10.0, "b": 100.0})
    for folder in disk.seconds:
        for d in range(10):
            disk.files[f"{folder}/d{d}/f"] = 1
    got: dict[str, bool] = {}
    for last in ({"m": 1.0, "a": 2.0, "b": 3.0}, {"m": 2.0, "a": 1.0, "b": 3.0}):
        disk.now = 0.0
        snap = collect_snapshot(
            _env(tmp_path),
            last_seen={growth.norm(tmp_path / k): v for k, v in last.items()},
            changes={growth.norm(tmp_path / "m"): 200 * MB},
            clock=lambda: disk.now,
            list_fn=disk,
            disk_usage=lambda _: (3, 2, 1),
        )
        got = {m.root.label: m.partial for m in snap.sizes if m.root.kind == "toplevel"}
        # 40 s of its 50 are lost, then it gets its turn; it is never stored as cut off
        assert got == {"m": False, "a": False, "b": True}


def test_a_moving_folder_does_not_start_after_its_share() -> None:
    clock = [0.0]
    budget = growth.Budget(120.0, 10**9, lambda: clock[0])
    moving = [Root(p, "toplevel", p) for p in ("m1", "m2", "m3")]
    others = [Root(p, "toplevel", p) for p in ("a", "m3", "b")]
    order = []
    for root in growth._in_turn(others, moving, {}, budget):
        order.append(root.path)
        clock[0] += 25.0
    assert order == ["m1", "m2", "a", "m3", "b"]  # 40 s: the third would start at 50
    for seconds, then in ((20.0, ["b", "m1", "a", "m3"]), (41.0, ["b", "a", "m3"])):
        budget = growth.Budget(120.0, 10**9, lambda: clock[0])
        order = []
        for root in growth._in_turn(others, moving, {"b": growth.GO_FIRST}, budget):
            order.append(root.path)
            clock[0] += seconds if root.path == "b" else 25.0
        assert order == then  # what the first one used is taken from the share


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


def test_at_most_ten_of_them_are_listed() -> None:
    many = [_ks(f"C:\\d{i:02}", (50, 1), (10, 2 + i)) for i in range(14)]
    assert set(_older(*many)) == {f"C:\\d{i:02}" for i in range(4, 14)}


def test_the_rest_of_a_split_folder_is_called_what_it_is(tmp_path: Path) -> None:
    disk = Disk(tmp_path)
    _big(disk, "big")
    r = Rounds(tmp_path, disk, _env(tmp_path), entries=150)
    r.take(6)
    labels = {ks.root.label for p, ks in r.store.load_series().items() if "big" in p}
    assert {"big (other files)", "big\\p0"} <= labels and "big" not in labels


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
    assert "measured over another period" in text
    assert "C:\\late" in text and "secret" not in text
    assert cli.main([*args, "report", "--json"]) == 0
    older = json.loads(capsys.readouterr().out)["older_rows"]
    assert {o["row"]["path"] for o in older} == {"C:\\late", "D:\\late", "C:\\split\\*"}
