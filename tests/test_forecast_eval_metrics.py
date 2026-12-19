from __future__ import annotations

# Hand-computed metric cases for the forecast eval harness (the gate has its own test file).
import math

import pytest

from evals.forecast.backtest import OriginResult, backtest
from evals.forecast.forecaster import Estimate, LastWeekDelta, Unclear
from evals.forecast.metrics import (
    common_support_errors,
    final_run_start,
    fit_reference,
    point_error,
    quantile,
    reference_winkler,
    summarize,
    winkler_score,
)
from evals.forecast.series import DAY_S
from evals.forecast.synthetic import all_synthetic, derive_seeds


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


def test_abstention_is_judged_only_where_the_crossing_is_within_30_days() -> None:
    # Review 2 M4. Abstaining on crossing-free origins is correct, and abstaining where the
    # crossing is 31+ d away (warm-up, no visible trend yet) is not "abstaining where it matters".
    rs = [
        R(0, 10, 12),
        R(1, None, 9),  # near, abstained
        R(2, 10, 5),
        R(3, None, None),  # no crossing
        R(4, None, 45),  # crossing, but far
        R(5, None, 30.0),  # boundary: near, abstained
        R(6, None, 30.5),  # just past the boundary: ignored
    ]
    m = summarize(rs)
    assert m.abstention_rate == pytest.approx(5 / 7)
    assert m.n_near_crossing_origins == 4 and m.abstention_rate_near_crossing == pytest.approx(0.5)
    assert summarize([R(0, None, None), R(1, None, 31)]).abstention_rate_near_crossing is None
    assert summarize(rs, near_days=10.0).n_near_crossing_origins == 2  # 9 and 5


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
    # Review 2 M6.4: a point exactly at the window end is inside it (<=, not <).
    assert summarize([R(0, 20.0, None, window=20)]).n_false_crossing == 1
    assert summarize([R(0, 20.0001, None, window=20)]).n_false_crossing == 0


def test_a_beyond_horizon_point_or_upper_bound_is_an_abstention_for_coverage_and_crossings() -> (
    None
):
    # Review 2 B3. Estimate(point, lo, hi=1e6) used to be a free coverage hit on every hard
    # origin; it is now Unclear for abstention, coverage and false crossings.
    huge = R(0, 5, 12, 0, 1e6)  # truth is a crossing; hi far past the horizon
    far_point = R(1, 500, 12, 400, 450)
    m = summarize([huge, far_point, R(2, 10, 12, 8, 14)])
    assert m.n_estimates == 3 and m.n_beyond_horizon == 2
    assert m.n_interval == 1 and m.coverage == 1.0 and m.abstention_rate == pytest.approx(2 / 3)
    assert m.abstention_rate_near_crossing == pytest.approx(2 / 3)
    # ... but the point still counts for MAE (clipped), so abstaining this way is not free
    assert m.n_scored == 3 and m.mae_days == pytest.approx((7 + 78 + 2) / 3)
    wolf = summarize([R(0, 5, None, 4, 1e6, window=20)])  # crossing-free origin, "full in 5 d"
    assert wolf.n_false_crossing == 0 and wolf.abstention_rate == 1.0
    assert wolf.n_alerts == 1 and wolf.n_false_alerts == 1  # the alert channel still sees it
    # the boundary is strict: exactly 90 d is within the horizon
    edge = summarize([R(0, 90.0, 80, 70, 90.0)])
    assert edge.n_beyond_horizon == 0 and edge.n_interval == 1
    assert summarize([R(0, 90.0, 80, 70, 90.001)]).n_beyond_horizon == 1
    assert summarize([R(0, 90.001, 80)]).n_beyond_horizon == 1


def test_a_missing_interval_is_a_miss_only_when_required() -> None:
    rs = [R(0, 10, 10, 9, 11), R(1, 10, 10), R(2, 10, None, window=20)]  # hit, no iv, no iv
    lenient, strict = summarize(rs), summarize(rs, require_interval=True)
    assert lenient.n_interval == 1 and lenient.coverage == 1.0 and lenient.n_missing_interval == 2
    assert strict.n_interval == 3 and strict.coverage == pytest.approx(1 / 3)
    assert strict.n_missing_interval == 2 and strict.n_estimates == 3
    assert summarize([R(0, 10, 10)]).coverage is None  # baselines stay n/a when not required


def test_winkler_prices_width_and_misses_on_one_scale() -> None:
    # alpha 0.2: penalty 10 per day outside. [8, 12] holds 10: score = width 4.
    assert winkler_score(Estimate(10, 8, 12), 10.0) == pytest.approx(4.0)
    assert winkler_score(Estimate(10, 8, 12), 15.0) == pytest.approx(4 + 10 * 3)
    assert winkler_score(Estimate(10, 8, 12), 5.0) == pytest.approx(4 + 10 * 3)
    assert winkler_score(Estimate(10, 8, 12), 12.0) == pytest.approx(4.0)  # boundary hit
    assert winkler_score(Estimate(10), 10.0) is None
    assert winkler_score(Estimate(10, 8, math.inf), 10.0) is None
    # bounds are clipped into [0, horizon]: a 1e6 upper bound is 90 wide at most, a negative lo 0
    assert winkler_score(Estimate(10, -50, 1e6), 20.0) == pytest.approx(90.0)
    m = summarize([R(0, 10, 10, 8, 12), R(1, 10, 15, 8, 12), R(2, 10, 12), R(3, None, 9)])
    assert m.mean_winkler == pytest.approx((4 + 34) / 2)  # only scored estimates with intervals
    assert summarize([R(0, 10, 12)]).mean_winkler is None


def test_quantile_interpolates_between_order_statistics() -> None:
    xs = [float(x) for x in range(-5, 6)]  # 11 values
    assert quantile(xs, 0.1) == -4.0 and quantile(xs, 0.9) == 4.0 and quantile(xs, 0.5) == 0.0
    assert quantile([0.0, 10.0], 0.25) == pytest.approx(2.5)
    assert quantile([3.0], 0.9) == 3.0


def test_the_reference_interval_is_the_better_baselines_point_plus_its_error_quantiles() -> None:
    # Truths 20; a's points 20 + (-5..5) (signed error truth - point = 5..-5), b is 3 d worse.
    pts = [20 + e for e in range(-5, 6)]
    a = [R(d, p, 20.0) for d, p in enumerate(pts)]
    b = [R(d, p + 3, 20.0) for d, p in enumerate(pts)]
    ref = fit_reference({"b": b, "a": a}, seeds=(1, 2))
    assert ref is not None and ref.baseline == "a" and ref.seeds == (1, 2)
    assert (ref.lo_offset_days, ref.hi_offset_days, ref.n_calibration) == (-4.0, 4.0, 11)
    assert ref.interval(30.0) == (26.0, 34.0)
    assert ref.interval(500.0) == (86.0, 94.0)  # the point is clipped at the horizon first
    # reference Winkler on a's own results: interval [p-4, p+4], width 8 (hi clipped at 90)
    w = reference_winkler(ref, a)
    assert len(w) == 11 and w[("s", 5 * DAY_S)] == pytest.approx(8.0)  # p=20: holds truth 20
    assert w[("s", 0.0)] == pytest.approx(8 + 10 * (20 - 19.0 - 0))  # p=15: [11, 19], truth 20
    assert fit_reference({"a": [R(0, None, 5.0)]}, seeds=()) is None  # nothing scored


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


def test_level_shift_delta_lead_is_the_final_run_not_the_first_alert_ever() -> None:
    # Review finding S2 (still true on the randomised series): on level_shift the delta
    # baseline alerts early, lapses after the cleanup, and alerts again. Lead is measured from
    # the final standing run, so it is shorter than crossing - first alert, and the lapsed early
    # alerts are counted false.
    shorter = 0
    for seed in derive_seeds(42):
        s = next(x for x in all_synthetic(seed) if x.name == "level_shift")
        rs = backtest(s, LastWeekDelta())
        m = summarize(rs)
        first_alert = next(
            (r for r in rs if isinstance(r.forecast, Estimate) and r.forecast.point_days <= 14),
            None,
        )
        if first_alert is None or not m.lead_times_days:
            continue
        crossing_lead = first_alert.truth_days
        assert crossing_lead is not None and m.lead_times_days[0] <= crossing_lead + 1e-9
        shorter += m.lead_times_days[0] < crossing_lead - 1.0
        assert m.n_false_alerts >= (m.lead_times_days[0] < crossing_lead - 1.0)
    assert shorter >= 1


def test_common_support_stops_a_forecaster_winning_by_abstaining() -> None:
    cand = [R(0, 20, 20), R(1, None, 20)]  # abstains on the origin the baseline gets wrong
    base = [R(0, 25, 20), R(1, 40, 20)]
    assert common_support_errors({"cand": cand, "base": base}) == {"cand": [0.0], "base": [5.0]}
