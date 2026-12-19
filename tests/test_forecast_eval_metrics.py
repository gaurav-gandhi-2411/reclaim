from __future__ import annotations

# Hand-computed metric and ship-gate cases for the forecast eval harness.
import pytest

from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate, Unclear
from evals.forecast.metrics import common_support_mae, ship_gate, summarize
from evals.forecast.series import DAY_S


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


def test_mae_median_and_abstention() -> None:
    m = summarize([R(0, 10, 12), R(1, 20, 15), R(2, 30, 40), R(3, None, 9)])
    assert m.n_origins == 4 and m.abstention_rate == 0.25
    assert m.n_scored == 3 and m.mae_days == pytest.approx((2 + 5 + 10) / 3)
    assert m.median_ae_days == 5.0


def test_coverage_bounds_are_inclusive_and_baselines_have_none() -> None:
    m = summarize([R(0, 12, 14, 10, 14), R(1, 12, 10, 10, 14), R(2, 12, 15, 10, 14)])
    assert m.n_interval == 3 and m.coverage == pytest.approx(2 / 3)  # 14 and 10 inside, 15 out
    assert m.mean_width_days == 4.0
    assert summarize([R(0, 12, 14)]).coverage is None  # n/a, never 0 or faked


def test_censored_truth_is_not_an_error_but_a_false_crossing_when_predicted_in_window() -> None:
    m = summarize([R(0, 5, None, window=20), R(1, 25, None, window=20)])
    assert m.n_scored == 0 and m.mae_days is None
    assert m.n_false_crossing == 1  # point 5 <= 20-day window; point 25 is outside it


def test_alert_lead_missed_and_false() -> None:
    a = [R(7, 20, 13), R(8, 13, 12), R(9, 5, 11)]  # crossing at day 20; first alert at day 8
    b = [R(7, 30, 23, series="b"), R(8, 30, 22, series="b")]  # crossing, never alerted: missed
    c = [R(7, 10, None, series="c")]  # alert, no crossing: false
    m = summarize(a + b + c)
    assert m.lead_times_days == [12.0] and m.n_crossings == 2
    assert m.n_missed_alerts == 1 and m.n_false_alerts == 1


def _results(
    cand_err: float, base_err: float, n_inside: int
) -> dict[str, dict[str, list[OriginResult]]]:
    def rs(err: float, iv: bool) -> list[OriginResult]:
        return [
            R(d, 20 + err, 20, 18 if d < n_inside else 30, 22 if d < n_inside else 32)
            if iv
            else R(d, 20 + err, 20)
            for d in range(10)
        ]

    return {
        "cand": {"s": rs(cand_err, True)},
        "a": {"s": rs(base_err, False)},
        "b": {"s": rs(base_err, False)},
    }


def test_gate_ships_when_better_and_calibrated_with_inclusive_boundaries() -> None:
    v = ship_gate("cand", ["a", "b"], _results(1, 3, 8))  # coverage 0.8, MAE 1 < 3
    assert v.ship and v.reasons == [] and v.per_series_wins == {"s": True}
    assert ship_gate("cand", ["a", "b"], _results(1, 3, 7)).ship  # 0.70 is exactly -10 points
    assert ship_gate("cand", ["a", "b"], _results(1, 3, 9)).ship  # 0.90 is exactly +10 points


def test_gate_fails_on_bad_coverage_or_no_win_and_names_the_reason() -> None:
    assert "coverage 0.600" in ship_gate("cand", ["a", "b"], _results(1, 3, 6)).reasons[0]
    v = ship_gate("cand", ["a", "b"], _results(3, 3, 8))  # tie is not a win
    assert not v.ship and v.per_series_wins == {"s": False}


def test_common_support_stops_a_forecaster_winning_by_abstaining() -> None:
    cand = [R(0, 20, 20), R(1, None, 20)]  # abstains on the origin the baseline gets wrong
    base = [R(0, 25, 20), R(1, 40, 20)]
    out = common_support_mae({"cand": cand, "base": base})
    assert out == {"cand": 0.0, "base": 5.0}  # only origin 0 is compared
