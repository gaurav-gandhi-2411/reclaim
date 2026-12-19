from __future__ import annotations

# Ship-gate cases: hand-built fixtures for each term, then the adversarial candidates from the
# hostile review (each must be refused, with the reason that names the term that caught it).
import math
from collections.abc import Callable

import pytest

from evals.forecast import backtest as bt
from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate, Forecaster, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.gate import Verdict, interval_problem, ship_gate
from evals.forecast.series import DAY_S, History, Series
from evals.forecast.synthetic import all_synthetic

Row = tuple[float | None, float | None, float | None]  # (point, lo, hi); point None = Unclear
Results = dict[str, dict[str, list[OriginResult]]]


def mk(
    fn: Callable[[int], Row],
    n: int = 100,
    truth: Callable[[int], float | None] = lambda d: 20.0,
    window: float = 30.0,
    series: str = "s",
) -> list[OriginResult]:
    out = []
    for d in range(n):
        p, lo, hi = fn(d)
        f = Unclear("x") if p is None else Estimate(p, lo, hi)
        out.append(OriginResult(series, d * DAY_S, f, truth(d), window))
    return out


def calibrated(err: float, hits: int) -> Callable[[int], Row]:
    """Point = truth(20) + err. The first `hits` origins' interval holds the truth, the rest do
    not (lo above truth but still <= point): coverage = hits / n. Median width 6 (hits > half)."""
    return lambda d: (20 + err, 19.0, 20 + err + 1) if d < hits else (20 + err, 20.5, 20 + err + 1)


def point_only(err: float, abstain_below: int = 0) -> Callable[[int], Row]:
    return lambda d: (None, None, None) if d < abstain_below else (20 + err, None, None)


def res(cand: list[OriginResult], a: list[OriginResult], b: list[OriginResult]) -> Results:
    return {"cand": {"s": cand}, "a": {"s": a}, "b": {"s": b}}


def good() -> Results:
    return res(mk(calibrated(2, 80)), mk(point_only(5)), mk(point_only(5)))


def gate(r: Results) -> Verdict:
    return ship_gate("cand", ["a", "b"], r)


def has(v: Verdict, text: str) -> bool:
    return any(text in r for r in v.reasons)


def test_gate_ships_a_better_calibrated_honest_candidate() -> None:
    v = gate(good())
    assert v.ship and v.reasons == [] and v.per_series_wins == {"s": True}
    assert v.details["n_common"] == 100 and v.details["candidate_median_ae_common"] == 2.0


@pytest.mark.parametrize("hits,ok", [(70, True), (90, True), (69, False), (91, False)])
def test_coverage_tolerance_is_exactly_ten_points(hits: int, ok: bool) -> None:
    v = gate(res(mk(calibrated(2, hits)), mk(point_only(5)), mk(point_only(5))))
    assert v.ship is ok and has(v, "coverage") is (not ok)


@pytest.mark.parametrize("order", [["a", "b"], ["b", "a"]])
def test_every_baseline_must_be_beaten_not_just_the_first(order: list[str]) -> None:
    r = {"cand": {"s": mk(calibrated(2, 80))}, "a": {"s": mk(point_only(5))}}
    r["b"] = {"s": mk(point_only(1.5))}  # b is better than the candidate (MAE 1.5 < 2)
    v = ship_gate("cand", order, r)
    assert not v.ship and has(v, "does not beat b") and not has(v, "does not beat a")
    r["b"] = {"s": mk(point_only(2))}  # a tie is not a win
    assert not ship_gate("cand", order, r).ship


def test_gate_fails_closed_on_degenerate_inputs() -> None:
    r = good()
    assert not ship_gate("cand", [], r).ship  # nothing to beat is not a win
    assert has(ship_gate("cand", [], r), "no baselines")
    assert has(ship_gate("cand", ["a", "a"], r), "duplicate baseline")
    assert has(ship_gate("cand", ["a", "cand"], r), "own baseline")
    assert has(ship_gate("cand", ["a", "zzz"], r), "without results")
    missing = ship_gate("nope", ["a", "b"], r)  # no KeyError
    assert missing.ship is False and has(missing, "no results") and missing.per_series_wins == {}
    assert not ship_gate("cand", ["a", "b"], {"cand": {}, "a": {}, "b": {}}).ship


@pytest.mark.parametrize("n,ok", [(50, True), (49, False)])
def test_minimum_common_support_is_fifty_pooled(n: int, ok: bool) -> None:
    v = gate(res(mk(calibrated(2, n * 8 // 10), n), mk(point_only(5), n), mk(point_only(5), n)))
    assert v.ship is ok and has(v, "common support n=") is (not ok)


@pytest.mark.parametrize(
    "row,why",
    [
        ((22.0, -math.inf, math.inf), "not finite"),
        ((22.0, math.nan, math.nan), "not finite"),
        ((math.nan, 19.0, 25.0), "point not finite"),
        ((22.0, 23.0, 25.0), "lo <= point <= hi"),
        ((22.0, 19.0, 21.0), "lo <= point <= hi"),
        ((22.0, 19.0, None), "only one interval bound"),
    ],
)
def test_an_invalid_interval_fails_the_gate_with_a_clear_reason(row: Row, why: str) -> None:
    base = calibrated(2, 80)
    cand = mk(lambda d: row if d == 3 else base(d))
    v = gate(res(cand, mk(point_only(5)), mk(point_only(5))))
    assert not v.ship and has(v, "invalid estimate on 1 of 100") and has(v, why)


def test_interval_problem_accepts_valid_and_missing_intervals() -> None:
    assert interval_problem(Estimate(5.0)) is None
    assert interval_problem(Estimate(5.0, 5.0, 5.0)) is None  # zero width is valid (but see width)


def test_a_candidate_with_no_intervals_cannot_ship() -> None:
    v = gate(res(mk(point_only(2)), mk(point_only(5)), mk(point_only(5))))
    assert not v.ship and has(v, "coverage n/a")


def test_width_is_capped_at_four_times_the_candidates_own_mae() -> None:
    # MAE 2 -> the cap is 8 d. Every interval holds the truth and the point (coverage 0.8 via the
    # 20 zero-width misses is irrelevant here: the median is what is capped).
    def wide(width: float) -> Callable[[int], Row]:
        return lambda d: (22.0, 22 - width / 2, 22 + width / 2) if d < 80 else (22.0, 22.0, 22.0)

    assert gate(res(mk(wide(8.0)), mk(point_only(5)), mk(point_only(5)))).ship
    v = gate(res(mk(wide(8.5)), mk(point_only(5)), mk(point_only(5))))
    assert not v.ship and has(v, "median interval width 8.50 d > 4.0 x own MAE")


def test_abstaining_where_a_crossing_happens_is_capped_relative_to_the_best_baseline() -> None:
    def case(cand_abstain: int, base_abstain: int, n: int = 200) -> bool:
        def cand(d: int) -> Row:  # 80% of the answers hold the truth (d % 5 != 0)
            if d < cand_abstain:
                return (None, None, None)
            return (22.0, 19.0, 23.0) if d % 5 else (22.0, 20.5, 23.0)

        r = res(mk(cand, n), mk(point_only(5, base_abstain), n), mk(point_only(5, base_abstain), n))
        return gate(r).ship

    assert case(45, 25) and not case(46, 25)  # best baseline 25/200 + 0.10 = 0.225
    assert case(60, 80) and not case(61, 80)  # baselines 40% abstain: the 0.30 ceiling binds
    assert case(20, 0) and not case(21, 0)  # baselines never abstain: cap = 0.10 = 20/200


def test_abstaining_on_origins_with_no_crossing_is_correct_and_not_counted() -> None:
    flat = mk(lambda d: (None, None, None), 100, lambda d: None, series="flat")
    base_flat = mk(point_only(5), 100, lambda d: None, series="flat")  # baselines answer there
    r = good()
    for name, extra in (("cand", flat), ("a", base_flat), ("b", base_flat)):
        r[name]["flat"] = extra
    v = gate(r)
    assert v.ship, v.reasons
    assert v.details["abstention_on_crossings"] == 0.0


def flat_with(answer: Row, k: int) -> Results:
    """good() plus a never-crossing series where the candidate gives `answer` on k of 100
    origins (window 30) and abstains on the rest; the baselines answer everywhere."""
    r = good()
    cand = mk(lambda d: answer if d < k else (None, None, None), 100, lambda d: None, 30.0, "flat")
    base = mk(point_only(5), 100, lambda d: None, 30.0, "flat")
    r["cand"]["flat"], r["a"]["flat"], r["b"]["flat"] = cand, base, base
    return r


def test_false_crossing_rate_is_capped_at_ten_percent() -> None:
    cries = (20.0, 18.0, 25.0)  # "full in 20 days" with the observed window 30 d: a false crossing
    assert gate(flat_with(cries, 10)).ship  # 10 of 100 no-crossing origins: exactly the cap
    v = gate(flat_with(cries, 11))
    assert not v.ship and has(v, "false-crossing rate 0.110 > 0.1 on pooled")
    assert has(v, "false-crossing rate 0.110 > 0.1 on series flat")


def test_a_far_forecast_on_a_never_crossing_series_is_not_a_false_crossing() -> None:
    assert gate(flat_with((500.0, 400.0, 600.0), 100)).ship  # beyond the window: undetermined


def test_censored_intervals_ending_inside_the_window_count_as_misses_in_coverage() -> None:
    # 100 hits-or-misses at 0.80 plus 30 censored origins whose interval ends inside the window:
    # the truth is known to be outside, so coverage = 80/130 = 0.615, not 0.80.
    v = gate(flat_with((20.0, 18.0, 25.0), 10))
    assert v.details["censored_missed_pooled"] == 10
    r = flat_with((500.0, 400.0, 600.0), 30)  # undetermined: excluded, and counted, not missed
    v = gate(r)
    assert v.ship and v.details["censored_excluded_pooled"] == 30
    assert v.details["censored_excluded_by_series"] == {"s": 0, "flat": 30}
    assert v.details["coverage_by_series"] == {"s": 0.8, "flat": None}
    assert v.details["coverage_pooled"] == 0.8


def stray_alerts(k: int) -> Results:
    """A coherent crossing series (truth = 100 - d) the candidate warns about in time, plus k
    alerts on a never-crossing series whose window (5 d) is shorter than the 10 d point, so they
    are false alerts but not false crossings."""

    def near(d: int) -> Row:
        p = 100.0 - d + 1  # error 1
        return (p, p - 2, p + 3) if d % 5 else (p, p - 0.5, p + 2)  # 80% hits

    main = mk(near, 100, lambda d: 100.0 - d)
    flat = mk(lambda d: (10.0, 9.0, 11.0) if d < k else (None, None, None), 20,
              lambda d: None, 5.0, "flat")  # fmt: skip
    base = mk(lambda d: (100.0 - d + 5, None, None), 100, lambda d: 100.0 - d)
    return {
        "cand": {"s": main, "flat": flat},
        "a": {"s": base, "flat": []},
        "b": {"s": base, "flat": []},
    }


def test_false_alert_rate_is_capped_pooled_and_per_series() -> None:
    assert gate(stray_alerts(0)).ship  # 13 true alerts, no false ones
    assert gate(stray_alerts(4)).ship  # 4 of 17 = 0.235 pooled; per-series n < 5: no veto
    v = gate(stray_alerts(6))  # 6 of 19 = 0.316 pooled, and 6 of 6 on the flat series
    assert not v.ship and has(v, "false-alert rate 0.316 > 0.25 on pooled")
    assert has(v, "false-alert rate 1.000 > 0.25 on series flat")


def test_per_series_wins_and_coverage_are_reported_not_hidden() -> None:
    r = good()
    r["cand"]["t"] = mk(calibrated(9, 80), series="t")  # much worse than baselines on series t
    r["a"]["t"] = r["b"]["t"] = mk(point_only(1), series="t")
    v = gate(r)
    assert v.per_series_wins == {"s": True, "t": False}
    assert v.details["coverage_by_series"] == {"s": 0.8, "t": 0.8}


# ---- adversarial candidates (the hostile review's probes) against the real synthetic series ---

SERIES = all_synthetic()
BASES = [LinearTrend7d(), LastWeekDelta()]
BN = [b.name for b in BASES]


@pytest.fixture(scope="module")
def base_results() -> Results:
    return {b.name: {s.name: bt.backtest(s, b) for s in SERIES} for b in BASES}


def verdict(cand_factory: Callable[[Series], Forecaster], base_results: Results) -> Verdict:
    r = dict(base_results)
    r["cand"] = {s.name: bt.backtest(s, cand_factory(s)) for s in SERIES}
    return ship_gate("cand", BN, r)


class Named:
    name = "cand"


class Wolf(Named):
    """Cries "full in 3 days" wherever the linear baseline abstains (the flat disk)."""

    def forecast(self, history: History) -> Estimate | Unclear:
        p = LinearTrend7d().forecast(history)
        if isinstance(p, Unclear):
            return Estimate(3.0, 2.0, 4.0)
        return Estimate(p.point_days * 0.97, p.point_days * 0.7, p.point_days * 1.3)


class FlatLiar(Named):
    def forecast(self, history: History) -> Estimate | Unclear:
        p = LinearTrend7d().forecast(history)
        if isinstance(p, Unclear):
            return Estimate(5.0, 4.0, 6.0)
        return Estimate(p.point_days, p.point_days * 0.5, p.point_days * 1.5)


class InfMix(Named):
    """Four of five intervals infinite, one zero-width: lands on ~80% coverage by construction."""

    def __init__(self) -> None:
        self.i = 0

    def forecast(self, history: History) -> Estimate | Unclear:
        p = LinearTrend7d().forecast(history)
        if isinstance(p, Unclear):
            return p
        self.i += 1
        if self.i % 5:
            return Estimate(p.point_days * 0.97, -math.inf, math.inf)
        return Estimate(p.point_days * 0.97, p.point_days, p.point_days)


class Ab(Named):
    """Answers only once the disk is within ~1.5 points of the threshold, abstains elsewhere."""

    def forecast(self, history: History) -> Estimate | Unclear:
        if history.used[-1] < 0.885 * history.total[-1]:
            return Unclear("not close")
        return Estimate(1.0, 0.0, 2.0)


class PaddedOracle(Named):
    """Knows the truth (holds the series; a real candidate cannot) and answers it to within half
    a day, then pads 4 in 5 intervals to +-100 d and gives the 5th zero width: coverage exactly
    80%, MAE 0.5, and an interval no user could act on."""

    def __init__(self, s: Series) -> None:
        self.s, self.i = s, 0

    def forecast(self, history: History) -> Estimate | Unclear:
        c = bt.first_crossing(self.s, history.t[-1], 0.9)
        if c is None:
            return Unclear("oracle: never crosses")
        truth = (c - history.t[-1]) / DAY_S
        self.i += 1
        p = truth + 0.5
        return Estimate(p, p - 100, p + 100) if self.i % 5 else Estimate(p, p, p)


def test_wolf_that_cries_on_the_flat_disk_is_refused(base_results: Results) -> None:
    v = verdict(lambda s: Wolf(), base_results)
    assert not v.ship and has(v, "false-crossing rate") and has(v, "on series flat_noise")


def test_flatliar_is_refused_for_false_crossings(base_results: Results) -> None:
    v = verdict(lambda s: FlatLiar(), base_results)
    assert not v.ship and has(v, "false-crossing rate") and has(v, "on series flat_noise")


def test_infmix_is_refused_for_non_finite_intervals(base_results: Results) -> None:
    v = verdict(lambda s: InfMix(), base_results)
    assert not v.ship and has(v, "invalid estimate") and has(v, "interval bound not finite")


def test_abstainer_is_refused_for_abstaining_where_crossings_happen(base_results: Results) -> None:
    v = verdict(lambda s: Ab(), base_results)
    assert not v.ship and has(v, "abstention") and has(v, "on crossing origins")


def test_padded_oracle_is_refused_for_width_bought_coverage(base_results: Results) -> None:
    v = verdict(PaddedOracle, base_results)
    assert not v.ship and has(v, "median interval width") and not has(v, "does not beat")
    assert v.details["coverage_pooled"] == pytest.approx(0.8, abs=0.01)  # coverage alone passes


def test_a_candidate_cannot_read_generator_params_or_the_series_name() -> None:
    # The reviewer's leaked-params oracle read history.params / history.name: impossible now.
    seen: list[str] = []

    class Peek(Named):
        def forecast(self, history: History) -> Unclear:
            for attr in ("params", "name"):
                try:
                    getattr(history, attr)
                except AttributeError:
                    seen.append(attr)
            return Unclear("peeked")

    bt.backtest(SERIES[0], Peek())
    assert set(seen) == {"params", "name"}


def test_the_baselines_cannot_ship_because_they_give_no_intervals(base_results: Results) -> None:
    v = ship_gate(BN[0], [BN[1]], base_results)
    assert not v.ship and has(v, "coverage n/a")
