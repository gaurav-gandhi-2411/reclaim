from __future__ import annotations

# Hand-computed toy cases for the forecast eval harness (series, baselines, backtest).
import dataclasses
import hashlib
import sqlite3
from pathlib import Path

import pytest

from evals.forecast.backtest import backtest, first_crossing
from evals.forecast.forecaster import Estimate, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.series import DAY_S, History, Series, load_real_series

GB = 1e9


def daily(name: str, used_gb: list[float], total_gb: float = 1000.0) -> Series:
    n = len(used_gb)
    return Series(
        name,
        tuple(d * DAY_S for d in range(n)),
        tuple(u * GB for u in used_gb),
        (total_gb * GB,) * n,
    )


def at(name: str, days: list[float], used_gb: list[float], total_gb: float = 1000.0) -> Series:
    return Series(
        name,
        tuple(d * DAY_S for d in days),
        tuple(u * GB for u in used_gb),
        (total_gb * GB,) * len(days),
    )


def ramp(name: str, start_gb: float, rate_gb_day: float, days: float, step: float = 0.5) -> Series:
    """Samples every `step` days (default 12 h, the longest gap still counted as continuous)."""
    ds = [step * i for i in range(int(days / step) + 1)]
    return at(name, ds, [start_gb + rate_gb_day * d for d in ds])


def hist(s: Series) -> History:
    """Everything a forecaster sees at the series' last sample."""
    return s.upto(s.t[-1])


def test_linear_baseline_extrapolates_constant_growth() -> None:
    s = hist(ramp("g", 600, 10, 9))  # 690 GB now, 10 GB/day, gap 210 GB
    assert LinearTrend7d().forecast(s) == Estimate(pytest.approx(21.0))
    assert LastWeekDelta().forecast(s) == Estimate(pytest.approx(21.0))


def test_baselines_differ_when_the_last_week_is_a_step() -> None:
    # 100 GB until day 8, 170 GB at day 8.5. Delta: (170-100)/7 = 10 GB/d -> 730/10 days.
    # OLS over days 1.5..8.5 (15 pts, mean day 5, sxx 70, sxy 245): 3.5 GB/d -> 730/3.5 days.
    days = [0.5 * i for i in range(18)]
    s = hist(at("step", days, [100.0] * 17 + [170.0]))
    assert LastWeekDelta().forecast(s).point_days == pytest.approx(73.0)  # type: ignore[union-attr]
    assert LinearTrend7d().forecast(s).point_days == pytest.approx(730 / 3.5)  # type: ignore[union-attr]


@pytest.mark.parametrize("rate,days", [(10, 4), (0, 10), (-1, 10)])
def test_baselines_are_unclear_on_short_flat_or_falling_history(rate: float, days: float) -> None:
    for f in (LinearTrend7d(), LastWeekDelta()):
        assert isinstance(f.forecast(hist(ramp("x", 700, rate, days))), Unclear)


def test_delta_divides_by_the_actual_elapsed_time_not_a_fixed_7() -> None:
    # Samples every 12 h to day 7.0, then one at day 7.25: the latest sample at/before now-7d
    # (day 0.25) is day 0.0, so the two samples are 7.25 d apart, not 7.
    days = [0.5 * i for i in range(15)] + [7.25]
    s = at("e", days, [100.0 + 10 * d for d in days])  # exactly 10 GB/day
    assert LastWeekDelta().forecast(hist(s)) == Estimate(pytest.approx((900 - 172.5) / 10))


def test_delta_on_a_39_day_hole_is_unclear_not_a_slope_divided_by_7() -> None:
    # The reviewer's case: 1 day of samples, a 39-day hole, then 1 day. Calendar span is 41 d,
    # only 1 d is continuous; the old code divided the hole-spanning delta by 7.
    s = at("gap", [0.0, 1.0, 40.0, 40.5, 41.0], [500.0, 500.0, 700.0, 700.0, 701.0])
    assert s.span_days() == 41.0 and hist(s).continuous_days() == 1.0
    for f in (LinearTrend7d(), LastWeekDelta()):
        assert f.forecast(hist(s)) == Unclear("continuous history shorter than 7 days")


def test_min_history_means_continuous_history_for_both_baselines() -> None:
    # 10 calendar days of samples but a 2.5-day hole: the continuous tail is 2 d -> Unclear.
    days = [0.5 * i for i in range(11)] + [7.5 + 0.5 * i for i in range(6)]
    holey = at("h", days, [500.0 + 5 * d for d in days])
    assert holey.span_days() == 10.0 and hist(holey).continuous_days() == 2.5
    # A 12 h gap is still continuous: exactly 8 d of 12-hourly samples.
    full = ramp("c", 500, 5, 8)
    assert hist(full).continuous_days() == 8.0
    # ...and so is a 12.5 h one (the threshold, review 3 L1); one second over it breaks it.
    shifted = [0.5 * i + ((0.5 / 24 + 1 / DAY_S) if i >= 5 else 0.0) for i in range(17)]
    broke = at("b", shifted, [500.0 + 5 * d for d in shifted])
    assert hist(broke).continuous_days() == pytest.approx(5.5)
    for f in (LinearTrend7d(), LastWeekDelta()):
        assert isinstance(f.forecast(hist(full)), Estimate)
        assert isinstance(f.forecast(hist(holey)), Unclear)
        assert isinstance(f.forecast(hist(broke)), Unclear)


def test_history_carries_only_t_used_total_and_an_opaque_key() -> None:
    # S1: a candidate must not be able to read the generator's params or the series name.
    assert {f.name for f in dataclasses.fields(History)} == {"key", "as_of", "t", "used", "total"}
    seen: list[History] = []

    class Spy:
        name = "spy"

        def forecast(self, history: History) -> Unclear:
            seen.append(history)
            return Unclear("spy")

    s = Series("secret_name", (0.0, DAY_S * 9), (1.0, 2.0), (3.0, 3.0), params={"rate_gb_day": 9})
    backtest(s, Spy(), history_key="h0")
    assert seen and all(h.key == "h0" for h in seen)
    for h in seen:
        assert not hasattr(h, "params") and not hasattr(h, "name")
        assert "secret_name" not in repr(h) and "rate_gb_day" not in repr(h)
    assert not hasattr(s.upto(DAY_S), "params")


def test_upto_keeps_only_samples_at_or_before_origin() -> None:
    s = daily("u", [1, 2, 3, 4])
    assert s.upto(2 * DAY_S).t == (0.0, DAY_S, 2 * DAY_S)


def test_backtest_origins_truth_and_no_leakage() -> None:
    s = daily("g", [600 + 10 * d for d in range(31)])  # reaches 900 GB (90%) at day 30
    seen: list[float] = []

    class Spy:
        name = "spy"

        def forecast(self, history: History) -> Unclear:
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


def test_origins_stop_at_the_first_crossing_even_if_the_disk_dips_and_refills() -> None:
    # Crosses 900 GB at day 10, is cleaned to 500 GB, then crosses again at day 25.
    used = [700 + 20 * d for d in range(13)] + [500 + 20 * d for d in range(13)]
    res = backtest(daily("redip", used), LinearTrend7d())
    assert [r.origin_t / DAY_S for r in res] == [7, 8, 9]  # none at or after day 10
    assert [r.truth_days for r in res] == [3.0, 2.0, 1.0]  # never the 2nd crossing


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


def test_history_as_of_is_the_origin_and_staleness_is_strictly_more_than_12_hours() -> None:
    s = at("a", [0.0, 1.0, 2.0], [1, 2, 3])
    assert s.upto(2.5 * DAY_S).as_of == 2.5 * DAY_S  # the origin, not the last sample
    assert s.upto(2.5 * DAY_S).is_stale() is False  # exactly 12 h old: still continuous
    assert s.upto(2.5 * DAY_S + 1.0).is_stale() is True  # 12 h + 1 s
    assert s.upto(2.0 * DAY_S).is_stale() is False
    assert s.upto(-1.0).is_stale() is True  # no samples at all
    assert s.upto(2.5 * DAY_S).upto(1.2 * DAY_S).as_of == 1.2 * DAY_S


def test_a_29_day_hole_makes_both_baselines_abstain_instead_of_using_a_stale_anchor() -> None:
    # Review 2 M1: noiseless 4 GB/day, samples every 4 h, nothing between day 21 and day 50. An
    # origin in the hole used to be answered from the day-20.8 anchor (25-day-old state).
    days = [i / 6 for i in range(121 * 6) if not 21 <= i / 6 < 50]
    s = at("hole", days, [500 + 4.0 * d for d in days])
    for f in (LinearTrend7d(), LastWeekDelta()):
        by_day = {round(r.origin_t / DAY_S): r.forecast for r in backtest(s, f)}
        assert isinstance(by_day[20], Estimate)  # data up to the origin: answered
        for d in (22, 30, 45, 49):
            assert isinstance(by_day[d], Unclear), (f.name, d)
        for d in (50, 53, 56):  # data resumed, but < 7 continuous days
            assert isinstance(by_day[d], Unclear), (f.name, d)
        assert isinstance(by_day[58], Estimate)  # 8 continuous days again


def test_a_truth_exactly_at_the_horizon_is_an_observed_crossing_not_censored() -> None:
    # Review 2 M6.5: crossing on day 97, first origin day 7: truth = 90.0 = the horizon, observed.
    s = daily("edge", [500.0] * 97 + [900.0])
    first = backtest(s, LinearTrend7d())[0]
    assert first.truth_days == 90.0 and first.window_days == 90.0
    assert backtest(s, LinearTrend7d())[1].truth_days == 89.0
    s2 = daily("edge2", [500.0] * 98 + [900.0])  # day 98: 91 d away from the first origin
    assert backtest(s2, LinearTrend7d())[0].truth_days is None


def test_a_two_sample_drop_under_jitter_does_not_break_continuity() -> None:
    # Review 3 L1. 4 h cadence; two consecutive samples dropped (indices 21, 22) with the worst
    # jitter on either side: the surviving neighbours are 12 h 20 min apart, which a 12 h limit
    # called a hole (and made every baseline abstain for the next 7+ days).
    step = 4 / 24
    days = [step * i for i in range(80) if i not in (21, 22)]
    jit = {20: -10 / 1440, 23: +10 / 1440}  # +-10 min, the generator's bound
    days = [d + jit.get(round(d / step), 0.0) for d in days]
    s = at("drop2", days, [500.0 + 3 * d for d in days])
    gap_h = max(b - a for a, b in zip(s.t, s.t[1:], strict=False)) / 3600
    assert 12.3 < gap_h < 12.4  # the 12 h gap, stretched by the jitter
    assert hist(s).continuous_days() == pytest.approx(s.span_days())
    assert isinstance(LinearTrend7d().forecast(hist(s)), Estimate)
    # four dropped samples in a row (a 20 h hole) is a real hole
    holey_days = [d for d in days if round(d / step) not in (20, 21, 22, 23)]
    holey = at("drop3", holey_days, [500.0 + 3 * d for d in holey_days])
    assert hist(holey).continuous_days() < holey.span_days()


def test_the_continuity_gap_limit_is_inclusive_to_the_second() -> None:
    # A gap of exactly 12.5 h (45000 s, exact in floats) is continuous; one more second is not.
    # Pins `<=` against `<` in History.continuous_days (a surviving mutant of review 3).
    exact = History("k", 90000.0, (0.0, 45000.0, 90000.0), (1, 2, 3), (10, 10, 10))
    assert exact.continuous_days() == 90000.0 / DAY_S
    over = History("k", 90002.0, (0.0, 45001.0, 90002.0), (1, 2, 3), (10, 10, 10))
    assert over.continuous_days() == 0.0 and over.continuous_days(45001.0) == 90002.0 / DAY_S


def test_the_history_ends_at_the_origin_even_when_a_sample_exists_4_h_later() -> None:
    # Review 3 V12: a mutant that handed the forecaster `series.upto(origin + 4 h)` survived
    # because every fixture had its next sample a day away. 4-hourly samples, origins on the grid.
    days = [i / 6 for i in range(6 * 40 + 1)]
    s = at("fine", days, [500.0 + 5 * d for d in days])
    seen: list[tuple[float, float, int]] = []

    class Spy:
        name = "spy"

        def forecast(self, history: History) -> Unclear:
            seen.append((history.as_of, max(history.t), len(history)))
            return Unclear("spy")

    res = backtest(s, Spy())
    assert seen and len(seen) == len(res)
    for (as_of, newest, n), r in zip(seen, res, strict=True):
        assert as_of == r.origin_t  # the history's as_of IS the origin...
        assert newest <= r.origin_t  # ...and no sample is later than it
        assert n == sum(t <= r.origin_t for t in s.t)
    # the sample 4 h after the first origin exists in the series: it just must not be visible
    assert any(t == res[0].origin_t + 4 * 3600 for t in s.t)
