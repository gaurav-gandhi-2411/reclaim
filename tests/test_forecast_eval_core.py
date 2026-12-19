from __future__ import annotations

# Hand-computed toy cases for the forecast eval harness (series, baselines, backtest).
import hashlib
import sqlite3
from pathlib import Path

import pytest

from evals.forecast.backtest import backtest, first_crossing
from evals.forecast.forecaster import Estimate, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.series import DAY_S, Series, load_real_series

GB = 1e9


def daily(name: str, used_gb: list[float], total_gb: float = 1000.0) -> Series:
    n = len(used_gb)
    return Series(
        name,
        tuple(d * DAY_S for d in range(n)),
        tuple(u * GB for u in used_gb),
        (total_gb * GB,) * n,
    )


def test_linear_baseline_extrapolates_constant_growth() -> None:
    s = daily("g", [600 + 10 * d for d in range(10)])  # 690 GB now, 10 GB/day, gap 210 GB
    assert LinearTrend7d().forecast(s) == Estimate(pytest.approx(21.0))
    assert LastWeekDelta().forecast(s) == Estimate(pytest.approx(21.0))


def test_baselines_differ_when_the_last_week_is_a_step() -> None:
    s = daily("step", [100] * 8 + [170])  # delta: 70/7 = 10/day; OLS over d1..8: 245/42 /day
    assert LastWeekDelta().forecast(s).point_days == pytest.approx(730 / 10)  # type: ignore[union-attr]
    assert LinearTrend7d().forecast(s).point_days == pytest.approx(730 / (245 / 42))  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "used", [[600 + 10 * d for d in range(5)], [700] * 10, [800 - d for d in range(10)]]
)
def test_baselines_are_unclear_on_short_flat_or_falling_history(used: list[float]) -> None:
    for f in (LinearTrend7d(), LastWeekDelta()):
        assert isinstance(f.forecast(daily("x", used)), Unclear)


def test_upto_keeps_only_samples_at_or_before_origin() -> None:
    s = daily("u", [1, 2, 3, 4])
    assert s.upto(2 * DAY_S).t == (0.0, DAY_S, 2 * DAY_S)


def test_backtest_origins_truth_and_no_leakage() -> None:
    s = daily("g", [600 + 10 * d for d in range(31)])  # reaches 900 GB (90%) at day 30
    seen: list[float] = []

    class Spy:
        name = "spy"

        def forecast(self, history: Series) -> Unclear:
            seen.append(history.t[-1])
            return Unclear("spy")

    res = backtest(s, Spy())
    assert [r.origin_t / DAY_S for r in res] == list(range(7, 30))  # 23 origins, daily
    assert seen == [r.origin_t for r in res]  # history ends exactly at the origin
    assert res[0].truth_days == 23.0 and res[-1].truth_days == 1.0
    assert res[0].window_days == 23.0


def test_backtest_censors_when_no_crossing_and_at_the_horizon() -> None:
    flat = daily("flat", [500] * 31)
    r = backtest(flat, LinearTrend7d())[0]
    assert r.truth_days is None and r.window_days == 23.0
    grow = daily("g", [600 + 10 * d for d in range(31)])
    capped = backtest(grow, LinearTrend7d(), horizon_days=10)[0]  # crossing at +23 d > 10 d cap
    assert capped.truth_days is None and capped.window_days == 10.0


def test_backtest_skips_origins_already_over_threshold() -> None:
    s = daily("full", [950] * 12)
    assert backtest(s, LinearTrend7d()) == []


def test_first_crossing_is_strictly_after_the_origin() -> None:
    s = daily("c", [100, 950, 100, 950])
    assert first_crossing(s, DAY_S, 0.9) == 3 * DAY_S
    assert first_crossing(s, 0.0, 0.9) == DAY_S


def _make_db(path: Path) -> None:
    c = sqlite3.connect(path)
    c.executescript(
        "CREATE TABLE keys (id INTEGER PRIMARY KEY, path TEXT, kind TEXT);"
        "CREATE TABLE snapshots (id INTEGER PRIMARY KEY, taken_at REAL, complete INTEGER);"
        "CREATE TABLE sizes (snapshot_id INT, key_id INT, bytes INT, partial INT);"
        "INSERT INTO keys VALUES (1,'C:\\','volume'),(2,'C:\\|total','volume_total'),"
        "(3,'D:\\','volume'),(4,'D:\\|total','volume_total');"
        "INSERT INTO snapshots VALUES (1,200.0,0),(2,100.0,0),(3,300.0,0);"  # complete=0 on all
        "INSERT INTO sizes VALUES (1,1,70,0),(1,2,100,0),(1,3,5,0),(1,4,50,0),"
        "(2,1,60,0),(2,2,100,0),(3,1,80,1),(3,2,100,0);"  # snapshot 3: partial C: row -> dropped
    )
    c.commit()
    c.close()


def test_loader_reads_one_volume_read_only_and_ignores_scan_complete_flag(tmp_path: Path) -> None:
    db = tmp_path / "g.sqlite3"
    _make_db(db)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    s = load_real_series(db)
    assert (s.t, s.used, s.total) == ((100.0, 200.0), (60.0, 70.0), (100.0, 100.0))
    assert load_real_series(db, "D:\\").used == (5.0,)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_loader_requires_an_existing_file(tmp_path: Path) -> None:
    with pytest.raises(sqlite3.OperationalError):
        load_real_series(tmp_path / "missing.sqlite3")  # mode=ro never creates the file
    assert not (tmp_path / "missing.sqlite3").exists()
