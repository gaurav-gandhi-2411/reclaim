from __future__ import annotations

# Hand-computed metric cases for the forecast eval harness (the gate has its own test file).
import pytest

from evals.forecast.backtest import OriginResult, backtest
from evals.forecast.forecaster import Estimate, LastWeekDelta, Unclear
from evals.forecast.metrics import (
    common_support_errors,
    final_run_start,
    point_error,
    summarize,
)
from evals.forecast.series import DAY_S
from evals.forecast.synthetic import all_synthetic


def R(
    day: float,
    point: float | None,
    truth: float | None,
    lo: float | None = None,
    hi: float | None = None,
    window: float = 30.0,
    series: str = "s",
) -> OriginResult:
    f = Unclear("x") if point is None else Estimate(point, lo, hi)
    return OriginResult(series, day * DAY_S, f, truth, window)


def alerts(flags: list[bool], series: str = "s") -> list[OriginResult]:
    """One origin per day, crossing on day len(flags); an alert = point 10 d (<= 14), else 30 d."""
    n = len(flags)
    return [R(d, 10 if f else 30, n - d, series=series) for d, f in enumerate(flags)]


def test_mae_median_and_abstention_rates() -> None:
    m = summarize([R(0, 10, 12), R(1, 20, 15), R(2, 30, 40), R(3, None, 9)])
    assert m.n_origins == 4 and m.abstention_rate == 0.25
    assert m.n_scored == 3 and m.mae_days == pytest.approx((2 + 5 + 10) / 3)
    assert m.median_ae_days == 5.0


def test_abstention_is_also_reported_over_crossing_origins_only() -> None:
    # 5 origins; 3 have a crossing and the forecaster abstains on 1 of them. The abstentions on
    # the two crossing-free origins are correct behaviour and must not raise the rate.
    rs = [R(0, 10, 12), R(1, None, 9), R(2, 10, 5), R(3, None, None), R(4, None, None)]
    m = summarize(rs)
    assert m.abstention_rate == pytest.approx(3 / 5)
    assert m.n_crossing_origins == 3 and m.abstention_rate_on_crossings == pytest.approx(1 / 3)
    assert summarize([R(0, None, None)]).abstention_rate_on_crossings is None


def test_points_beyond_the_horizon_are_clipped_before_scoring() -> None:
    assert point_error(Estimate(5000.0), 80.0, horizon_days=90.0) == 10.0
    m = summarize([R(0, 5000, 80), R(1, 82, 80)], horizon_days=90.0)
    assert m.mae_days == pytest.approx(6.0) and m.median_ae_days == pytest.approx(6.0)


def test_coverage_bounds_are_inclusive_and_baselines_have_none() -> None:
    m = summarize([R(0, 12, 14, 10, 14), R(1, 12, 10, 10, 14), R(2, 12, 15, 10, 14)])
    assert m.n_interval == 3 and m.coverage == pytest.approx(2 / 3)  # 14 and 10 inside, 15 out
    assert m.median_width_days == 4.0
    assert summarize([R(0, 12, 14)]).coverage is None  # n/a, never 0 or faked


def test_censored_origin_with_interval_ending_inside_the_window_is_a_miss() -> None:
    # window 20 d, no crossing observed: truth is > 20. hi=10 and hi=20 (boundary) cannot
    # contain it -> MISS; hi=25 might -> undetermined, excluded and counted.
    miss, edge, open_ = (R(d, 5, None, 4, hi, window=20) for d, hi in enumerate((10, 20, 25)))
    m = summarize([miss, edge, open_])
    assert (m.n_censored_missed, m.n_censored_excluded) == (2, 1)
    assert m.n_interval == 2 and m.coverage == 0.0 and m.n_scored == 0


def test_coverage_denominator_is_exactly_hits_plus_misses() -> None:
    rs = [
        R(0, 10, 10, 9, 11),  # hit
        R(1, 10, 20, 9, 11),  # miss
        R(2, None, 10),  # abstentions: not in the denominator
        R(3, None, 10),
        R(4, None, None),
        R(5, 5, None, 4, 40, window=20),  # censored, undetermined: not in the denominator
        R(6, 5, None, 4, 50, window=20),
        R(7, 5, None),  # censored, no interval
    ]
    m = summarize(rs)
    assert m.n_interval == 2 and m.coverage == 0.5
    assert (m.n_censored_missed, m.n_censored_excluded) == (0, 2)


def test_false_crossing_counts_predicted_crossings_inside_a_censored_window() -> None:
    m = summarize([R(0, 5, None, window=20), R(1, 25, None, window=20), R(2, None, None)])
    assert m.n_scored == 0 and m.mae_days is None
    assert m.n_no_crossing_origins == 3 and m.n_false_crossing == 1  # 5 <= 20; 25 is outside
    assert m.false_crossing_rate == pytest.approx(1 / 3)
    assert summarize([R(0, 5, 3)]).false_crossing_rate is None


def test_final_run_bridges_exactly_one_flicker() -> None:
    assert final_run_start([True] * 5) == 0
    assert final_run_start([True, True, False, True, True]) == 0  # one gap bridged
    assert final_run_start([True, False, True, False, True, True]) == 2  # second gap: stop
    assert final_run_start([True, False, False, True, True]) == 3  # two in a row: stop
    assert final_run_start([False, True, False]) is None  # lapsed before the crossing
    assert final_run_start([False, False, True]) == 2
    assert final_run_start([]) is None


def test_lead_is_measured_from_the_start_of_the_final_run() -> None:
    m = summarize(alerts([True] * 3 + [False] + [True] * 8))  # crossing day 12, run from day 0
    assert m.lead_times_days == [12.0] and m.n_missed_alerts == 0 and m.n_false_alerts == 0
    # Early alerts at days 0-1, a lapse, then the standing run from day 3: the early ones are
    # outside the final run and count as false; lead is 9 d, not 12.
    m = summarize(alerts([True, True, False, True, False] + [True] * 7))
    assert m.lead_times_days == [9.0] and m.n_false_alerts == 2 and m.n_alerts == 10


def test_alert_that_lapsed_before_the_crossing_is_missed_and_false() -> None:
    m = summarize(alerts([True] * 6 + [False] * 6))
    assert m.lead_times_days == [] and m.n_missed_alerts == 1 and m.n_false_alerts == 6


def test_missed_means_no_standing_alert_min_lead_before_the_crossing() -> None:
    rs = alerts([False] * 6 + [True] * 6)  # run starts 6 days before the crossing
    assert summarize(rs).n_missed_alerts == 1 and summarize(rs).lead_times_days == [6.0]
    assert summarize(rs, min_lead_days=6.0).n_missed_alerts == 0  # parameter, boundary inclusive


def test_false_alert_window_is_alert_days_plus_seven() -> None:
    inside = summarize(alerts([False] * 12 + [True] * 18))  # first alert 18 d before crossing
    assert inside.n_false_alerts == 0
    edge = summarize(alerts([False] * 9 + [True] * 21))  # 21 d: boundary, not false
    assert edge.n_false_alerts == 0
    over = summarize(alerts([False] * 8 + [True] * 22))  # 22 d > 14 + 7: that one is false
    assert over.n_false_alerts == 1 and over.lead_times_days == [22.0]


def test_alerts_with_no_crossing_are_all_false_and_series_are_independent() -> None:
    a = alerts([True] * 10, "a")  # crossing, alerted
    b = [R(d, 10, None, series="b") for d in range(5)]  # alerts, no crossing
    c = alerts([False] * 10, "c")  # crossing, never alerted: missed
    m = summarize(a + b + c)
    assert (m.n_crossings, m.n_missed_alerts, m.n_alerts, m.n_false_alerts) == (2, 1, 15, 5)
    assert m.false_alert_rate == pytest.approx(5 / 15)


def test_reviewer_example_level_shift_delta_lead_is_no_longer_the_first_alert() -> None:
    # Review finding S2: lead was measured from the FIRST alert ever, which on level_shift/delta
    # was an early alert that lapsed (47.8 d). From the start of the final standing run it is
    # 8.83 d; the lapsed alerts are now counted false (8 of 17).
    s = next(x for x in all_synthetic() if x.name == "level_shift")
    m = summarize(backtest(s, LastWeekDelta()))
    assert m.lead_times_days == [pytest.approx(8.8333, abs=1e-3)]
    assert (m.n_alerts, m.n_false_alerts, m.n_missed_alerts) == (17, 8, 0)


def test_common_support_stops_a_forecaster_winning_by_abstaining() -> None:
    cand = [R(0, 20, 20), R(1, None, 20)]  # abstains on the origin the baseline gets wrong
    base = [R(0, 25, 20), R(1, 40, 20)]
    assert common_support_errors({"cand": cand, "base": base}) == {"cand": [0.0], "base": [5.0]}
