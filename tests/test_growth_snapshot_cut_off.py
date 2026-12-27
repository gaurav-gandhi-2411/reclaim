from __future__ import annotations

# A growth snapshot on a busy PC (ADR-0046 addendum). On 27 Dec 2026 one index query had no time
# limit: Windows stopped the task after 15 minutes and nothing at all had been saved.
import sqlite3
import time
from pathlib import Path

import pytest

from evals.forecast.series import load_real_series
from reclaim import growth, growth_alerts, task_health
from reclaim.config import Config
from reclaim.growth import Environment, GrowthStore, Snapshot
from reclaim.index import ScanIndex

VOLUME = "C:\\"


class Killed(BaseException):
    """What Task Scheduler does to the process: no handler of the product may see it."""


def _env(tmp: Path) -> Environment:
    profile = tmp / "profile"
    for name in ("a", "b"):
        (profile / name).mkdir(parents=True)
        (profile / name / "f.bin").write_bytes(b"x" * 1000)
    return Environment(
        profile=profile,
        temp=tmp / "temp",
        volumes=[Path(VOLUME)],
        project_roots=[],
        cache_paths=[],
        exclusions=["*never-there*"],
    )


def _usage(_: str) -> tuple[int, int, int]:
    return 1000, 600, 400


def _listing(env: Environment) -> growth.ListFn:
    """The real lister for the made-up profile; the fake drive root is empty."""
    real = growth.make_default_lister()
    return lambda path: real(path) if path.startswith(str(env.profile)) else []


def _store_state(path: Path) -> list[tuple[int, str, int]]:
    with sqlite3.connect(path) as conn:
        return conn.execute(
            "SELECT s.complete, s.stopped, COUNT(z.key_id) FROM snapshots s "
            "LEFT JOIN sizes z ON z.snapshot_id = s.id GROUP BY s.id ORDER BY s.id"
        ).fetchall()


def _run(tmp: Path, env: Environment, collect: growth_alerts.SnapshotFn) -> str:
    return growth_alerts.scheduled_snapshot(
        Config(), tmp / "growth.sqlite3", collect=collect, env_factory=lambda _: env
    )


def test_a_run_killed_while_it_reads_the_index_keeps_the_drive_and_the_folders(
    tmp_path: Path,
) -> None:
    env = _env(tmp_path)

    class Hangs:
        def stop_queries_after(self, seconds: float) -> None:
            assert 0 < seconds < 15 * 60 - 120

        def opaque_aggregates(self, *_: object, **__: object) -> list[object]:
            raise Killed

    def collect(e: Environment, **kw: object) -> Snapshot:
        kw["index"] = Hangs()
        return growth.collect_snapshot(e, disk_usage=_usage, list_fn=_listing(env), **kw)  # type: ignore[arg-type]

    with pytest.raises(Killed):
        _run(tmp_path, env, collect)
    db = tmp_path / "growth.sqlite3"
    assert _store_state(db) == [(0, growth.STOPPED_INDEX, 4)]  # used, total, a, b
    with GrowthStore(db, read_only=True) as store:
        assert store.last_cut_off() == growth.STOPPED_INDEX
        assert store.complete_snapshot_times(env.exclusions) == []
        # Due again at the next 4-hourly run, not hammered at once.
        assert not growth.snapshot_due(store, 3.0, time.time())
    # The forecast reads the drive figures only, and they are exact.
    series = load_real_series(db, VOLUME)
    assert (series.used, series.total) == ((600.0,), (1000.0,))


def test_a_run_killed_in_the_first_folder_keeps_the_drive(tmp_path: Path) -> None:
    env = _env(tmp_path)

    def killed_listing(_: str) -> list[growth.Entry]:
        raise Killed

    def collect(e: Environment, **kw: object) -> Snapshot:
        return growth.collect_snapshot(e, disk_usage=_usage, list_fn=killed_listing, **kw)  # type: ignore[arg-type]

    with pytest.raises(Killed):
        _run(tmp_path, env, collect)
    db = tmp_path / "growth.sqlite3"
    assert _store_state(db) == [(0, growth.STOPPED_WALK, 2)]
    assert load_real_series(db, VOLUME).used == (600.0,)


def test_a_long_walk_is_saved_as_it_goes(tmp_path: Path) -> None:
    env = _env(tmp_path)
    now = [0.0]
    real = _listing(env)

    def slow(path: str) -> list[growth.Entry]:
        if path.endswith("b"):
            raise Killed
        now[0] += growth._SAVE_EVERY_S
        return real(path)

    def collect(e: Environment, **kw: object) -> Snapshot:
        return growth.collect_snapshot(
            e,
            disk_usage=_usage,
            list_fn=slow,
            clock=lambda: now[0],
            **kw,  # type: ignore[arg-type]
        )

    with pytest.raises(Killed):
        _run(tmp_path, env, collect)
    assert _store_state(tmp_path / "growth.sqlite3") == [(0, growth.STOPPED_WALK, 3)]


def test_a_finished_run_replaces_its_own_early_saves(tmp_path: Path) -> None:
    env = _env(tmp_path)

    def collect(e: Environment, **kw: object) -> Snapshot:
        return growth.collect_snapshot(e, disk_usage=_usage, list_fn=_listing(env), **kw)  # type: ignore[arg-type]

    assert _run(tmp_path, env, collect) == "taken"
    assert _store_state(tmp_path / "growth.sqlite3") == [(1, "", 5)]  # + the excluded aggregate


def _index(path: Path, rows: int) -> None:
    with ScanIndex(path):
        pass
    with sqlite3.connect(path) as conn:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(files)") if r[3] and r[4] is None]
        for i in range(rows):
            row = {c: 0 for c in columns} | {"path": f"C:/p/{i}/node_modules"}
            row |= {"opaque": 1, "agg_bytes": i, "last_scanned": 5.0, "is_dir": 1}
            conn.execute(
                f"INSERT INTO files ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",  # noqa: S608
                list(row.values()),
            )


def test_a_query_that_takes_too_long_costs_only_the_dependency_folders(tmp_path: Path) -> None:
    env = _env(tmp_path)
    _index(tmp_path / "index.sqlite3", 3000)

    def collect(e: Environment, **kw: object) -> Snapshot:
        return growth.collect_snapshot(
            e,
            disk_usage=_usage,
            list_fn=_listing(env),
            index_budget_s=0.0,
            **kw,  # type: ignore[arg-type]
        )

    started = time.monotonic()
    status = growth_alerts.scheduled_snapshot(
        Config(),
        tmp_path / "growth.sqlite3",
        index_path=tmp_path / "index.sqlite3",
        collect=collect,
        env_factory=lambda _: Environment(
            Path("C:/p"), env.temp, env.volumes, [env.profile], [], env.exclusions
        ),
    )
    assert status == "partial"
    assert time.monotonic() - started < 10
    [(complete, stopped, keys)] = _store_state(tmp_path / "growth.sqlite3")
    assert (complete, stopped) == (1, growth.STOPPED_INDEX)
    assert keys == 5  # drive used and total, both folders, and the excluded aggregate (unknown)
    assert "too busy" in task_health._RESULT_LABELS["partial"]


def test_both_forms_of_the_dependency_query_give_the_same_answer(tmp_path: Path) -> None:
    db = tmp_path / "index.sqlite3"
    _index(db, 200)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE files SET path = 'C:/p' WHERE path = 'C:/p/7/node_modules'")
        conn.execute("UPDATE files SET path = 'C:/p-other/x' WHERE path = 'C:/p/9/node_modules'")
        conn.execute("UPDATE files SET opaque = 0 WHERE path = 'C:/p/11/node_modules'")

    def ask() -> tuple[list[tuple[str, int, float]], str]:
        with ScanIndex(db, read_only=True) as index:
            seen: list[str] = []
            index._conn.set_trace_callback(seen.append)
            rows = index.opaque_aggregates(Path("C:/p"), limit=1000)
            plan = index._conn.execute(f"EXPLAIN QUERY PLAN {seen[-1]}").fetchall()
            return rows, " ".join(str(r[3]) for r in plan)

    fast, plan = ask()
    assert "idx_files_opaque" in plan
    with sqlite3.connect(db) as conn:
        conn.execute("DROP INDEX idx_files_opaque")
    slow, plan = ask()
    assert "idx_files_opaque" not in plan
    assert fast == slow
    paths = {p for p, _, _ in fast}
    assert len(paths) == 198
    assert "C:/p" in paths
    assert not paths & {"C:/p-other/x", "C:/p/11/node_modules"}


def test_a_store_from_an_older_build_gains_the_reason_and_keeps_its_rows(tmp_path: Path) -> None:
    db = tmp_path / "growth.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.executescript(growth._SCHEMA)
        conn.execute("INSERT INTO snapshots(taken_at, budget_s, complete) VALUES (1.0, 120, 0)")
    with GrowthStore(db) as store:
        assert store.last_cut_off() == ""
        assert store.last_snapshot_time() == 1.0
        # An older build put back on top still writes: it does not know the new column.
        store._conn.execute(
            "INSERT INTO snapshots(taken_at, budget_s, complete) VALUES (2.0, 120, 0)"
        )
        assert store.last_snapshot_time() == 2.0
