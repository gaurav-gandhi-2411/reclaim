from __future__ import annotations

# Ship-gate cases: hand-built coherent fixtures, one term per test, each pinned at its boundary.
# (The adversarial candidates from both hostile reviews are in test_forecast_eval_adversarial.py.)
#
# Fixture shape. A "coherent" series has one origin per day d = 0..n-1 and a crossing on day n, so
# truth(d) = n - d. The candidate's point is truth + err; an alert needs point <= 14, so its
# standing alert starts ~12 d before the crossing. Baselines give bare points (no interval).
import dataclasses
import math

import pytest

from evals.forecast import gate as gate_mod
from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate, Forecast, Unclear
from evals.forecast.gate import Verdict, _over, interval_problem, ship_gate
from evals.forecast.heldout import scenario_of
from evals.forecast.metrics import ReferenceInterval
from evals.forecast.series import DAY_S

Results = dict[str, dict[str, list[OriginResult]]]
N = 80
# Reference interval = baseline "a"'s point + [2, 8]: with a's error of 5 it misses by 7 d, so its
# Winkler score is 6 + 10 x 7 = 76. Any sane candidate beats it; the tests that need it tight
# build their own.
REF = ReferenceInterval("a", 2.0, 8.0, 99, (1, 2))


def coherent(
    n: int = N,
    err: float = 2.0,
    hits: int | None = None,
    half: float = 3.0,
    series: str = "s",
    ivs: bool = True,
    floor: float = 0.0,
    abstain: range | set[int] = frozenset(),
    window: float = 30.0,
) -> list[OriginResult]:
    """Candidate rows. Origin d < hits has an interval holding the truth, the rest an interval
    whose lo is 0.5 d above it (a miss); coverage = hits / n. `floor` lifts the point (no alerts
    when above 14); `abstain` origins are Unclear."""
    hits = int(0.8 * n) if hits is None else hits
    out = []
    for d in range(n):
        truth = float(n - d)
        f: Forecast
        if d in abstain:
            f = Unclear("x")
        else:
            p = max(truth + err, floor)
            if not ivs:
                f = Estimate(p)
            elif d < hits:
                f = Estimate(p, p - half, p + half)
            else:
                f = Estimate(p, truth + 0.5, p + half)
        out.append(OriginResult(series, d * DAY_S, f, truth, window))
    return out


def base(
    err: float = 5.0,
    n: int = N,
    series: str = "s",
    floor: float = 0.0,
    abstain: range | set[int] = frozenset(),
) -> list[OriginResult]:
    """Baseline rows: bare points truth + err (no interval)."""
    out = []
    for d in range(n):
        truth = float(n - d)
        f: Forecast = Unclear("x") if d in abstain else Estimate(max(truth + err, floor))
        out.append(OriginResult(series, d * DAY_S, f, truth, 30.0))
    return out


def never(
    series: str, n: int, answer: Forecast, k: int, window: float = 30.0
) -> list[OriginResult]:
    """A never-crossing series: `answer` on the first k origins, Unclear on the rest."""
    return [
        OriginResult(series, d * DAY_S, answer if d < k else Unclear("x"), None, window)
        for d in range(n)
    ]


def res(cand: list[OriginResult], a: list[OriginResult], b: list[OriginResult]) -> Results:
    return {"cand": {"s": cand}, "a": {"s": a}, "b": {"s": b}}


def good() -> Results:
    return res(coherent(), base(5), base(5))


def spread(r: Results, k: int) -> Results:
    """Every series of every forecaster replicated k times as "<scenario>@<name>/<i>". The
    gate's rates are series-cluster bootstrapped, so a fixture of two or three series has a
    confidence interval as wide as the data allow (INCONCLUSIVE, correctly); k identical copies of
    each series make a cluster-resampled rate exact again, so a boundary test can pin it."""
    return {
        f: {
            f"{scenario_of(n)}@{n}/{i}": [dataclasses.replace(o, series=f"{n}/{i}") for o in rs]
            for n, rs in per.items()
            for i in range(k)
        }
        for f, per in r.items()
    }


def gate(r: Results, ref: ReferenceInterval | None = REF, k: int = 1) -> Verdict:
    return ship_gate("cand", ["a", "b"], spread(r, k) if k > 1 else r, ref)


def term(v: Verdict, scope: str, name: str) -> dict[str, object] | None:
    """The bootstrapped-rate term `name` judged on `scope` ("pooled", "scenario w"), or None when
    it did not apply there (too few alerts / origins behind it)."""
    rows = [t for t in v.details["rate_terms"] if t["scope"] == scope and t["term"] == name]  # type: ignore[attr-defined]
    return rows[0] if rows else None


def has(v: Verdict, text: str) -> bool:
    return any(text in r for r in v.reasons)


def has_rate(v: Verdict, head: str, tail: str) -> bool:
    """A failed bootstrapped rate: `head` (name and point) and `tail` (cap and scope) with the
    95% CI between them, e.g. "false-alert rate 0.333 (95% CI 0.333-0.333) > 0.250 on pooled"."""
    return any(r.startswith(head) and "95% CI" in r and tail in r for r in v.reasons)


def swap(rs: list[OriginResult], i: int, f: Forecast) -> list[OriginResult]:
    return [dataclasses.replace(r, forecast=f) if j == i else r for j, r in enumerate(rs)]


def add(r: Results, series: str, cand: list[OriginResult], ab: list[OriginResult] | None = None):  # type: ignore[no-untyped-def]
    """Add `series` to every forecaster (baselines get `ab`, default nothing)."""
    r["cand"][series] = cand
    for name in ("a", "b"):
        if ab is not None:
            r[name][series] = ab
    return r


def test_gate_ships_a_better_calibrated_honest_candidate() -> None:
    v = gate(good())
    assert v.ship and v.reasons == [] and v.per_series_wins == {"s": True}
    assert v.details["n_common"] == N and v.details["candidate_median_ae_common"] == 2.0
    assert v.details["median_lead_days"] == 12.0 and v.details["missed_alerts"] == 0


@pytest.mark.parametrize("hits,ok", [(56, True), (72, True), (55, False), (73, False)])
def test_coverage_tolerance_is_exactly_ten_points(hits: int, ok: bool) -> None:
    v = gate(res(coherent(hits=hits), base(5), base(5)))
    assert v.ship is ok and has(v, "coverage 0.") is (not ok)


@pytest.mark.parametrize("order", [["a", "b"], ["b", "a"]])
def test_every_baseline_must_be_beaten_by_two_percent_not_just_the_first(order: list[str]) -> None:
    # Candidate MAE 2.0. The bar is 0.98 x the baseline's: 2.0408... d.
    def with_b(err: float) -> Verdict:
        r = {"cand": {"s": coherent()}, "a": {"s": base(5)}, "b": {"s": base(err)}}
        return ship_gate("cand", order, r, REF)

    v = with_b(1.5)  # b is better than the candidate
    assert not v.ship and has(v, "does not beat b") and not has(v, "does not beat a")
    assert not with_b(2.0).ship  # a tie is not a win
    v = with_b(2.04)  # 0.98 x 2.04 = 1.9992 < 2: better, but not by 2%
    assert not v.ship and has(v, "does not beat b") and has(v, "by 2%")
    assert with_b(2.05).ship  # 0.98 x 2.05 = 2.009 >= 2


def test_gate_fails_closed_on_degenerate_inputs() -> None:
    r = good()
    assert not ship_gate("cand", [], r, REF).ship  # nothing to beat is not a win
    assert has(ship_gate("cand", [], r, REF), "no baselines")
    assert has(ship_gate("cand", ["a", "a"], r, REF), "duplicate baseline")
    assert has(ship_gate("cand", ["a", "cand"], r, REF), "own baseline")
    assert has(ship_gate("cand", ["a", "zzz"], r, REF), "without results")
    missing = ship_gate("nope", ["a", "b"], r, REF)  # no KeyError
    assert missing.ship is False and has(missing, "no results") and missing.per_series_wins == {}
    assert not ship_gate("cand", ["a", "b"], {"cand": {}, "a": {}, "b": {}}, REF).ship


@pytest.mark.parametrize("n,ok", [(50, True), (49, False)])
def test_minimum_common_support_is_fifty_pooled(n: int, ok: bool) -> None:
    v = gate(res(coherent(n), base(5, n), base(5, n)))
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
def test_an_invalid_interval_fails_the_gate_with_a_clear_reason(
    row: tuple[float, float | None, float | None], why: str
) -> None:
    cand = swap(coherent(), 3, Estimate(*row))
    v = gate(res(cand, base(5), base(5)))
    assert not v.ship and has(v, f"invalid estimate on 1 of {N}") and has(v, why)


def test_interval_problem_accepts_valid_and_missing_intervals() -> None:
    assert interval_problem(Estimate(5.0)) is None
    assert interval_problem(Estimate(5.0, 5.0, 5.0)) is None  # zero width is valid


def test_every_estimate_must_carry_an_interval_and_a_missing_one_is_a_miss() -> None:
    bare = gate(res(coherent(ivs=False), base(5), base(5)))
    assert not bare.ship and has(bare, f"{N} of {N} estimates carry no interval")
    assert bare.details["coverage_pooled"] == 0.0  # all misses, not n/a
    # 56 hits is exactly 0.70 and ships; one hit replaced by a bare point is a miss: 55 / 80.
    ok = coherent(hits=56)
    assert gate(res(ok, base(5), base(5))).ship
    one_bare = swap(ok, 0, Estimate(ok[0].forecast.point_days))  # type: ignore[union-attr]
    v = gate(res(one_bare, base(5), base(5)))
    assert not v.ship and has(v, "1 of 80 estimates carry no interval") and has(v, "coverage 0.6")


def test_coverage_is_not_assessable_when_every_answer_is_beyond_the_horizon() -> None:
    far = [dataclasses.replace(r, forecast=Estimate(100.0, 95.0, 120.0)) for r in coherent()]
    v = gate(res(far, base(5), base(5)))
    assert not v.ship and has(v, "coverage n/a") and has(v, "abstention")


def test_a_beyond_horizon_upper_bound_is_an_abstention_not_a_coverage_hit() -> None:
    wide = [
        dataclasses.replace(r, forecast=Estimate(r.forecast.point_days, 0.0, 1e6))  # type: ignore[union-attr]
        for r in coherent()
    ]
    v = gate(res(wide, base(5), base(5)))
    assert not v.ship and v.details["n_beyond_horizon"] == N and v.details["n_interval"] == 0


def test_the_countable_interval_count_is_at_least_fifty_and_half_the_estimates() -> None:
    def far_first(k: int) -> Verdict:
        """The first k origins (truth far from the crossing) answer past the horizon: they are
        abstentions for coverage but still scored for MAE."""
        cand = coherent(hits=71)  # d >= 35: 36 hits + 9 misses of the 45 countable = 0.8
        for d in range(k):
            p = cand[d].forecast.point_days  # type: ignore[union-attr]
            cand = swap(cand, d, Estimate(p, p - 1.0, 91.0))
        return gate(res(cand, base(5), base(5)))

    assert far_first(30).ship  # 50 countable of 80
    v = far_first(31)  # 49 countable: >= half of 80 but under the absolute floor of 50
    assert not v.ship and has(v, "only 49 countable intervals for 80 estimates")


def test_the_countable_interval_share_must_reach_half_of_the_estimates() -> None:
    # 80 countable outcomes plus k estimates on a never-crossing series whose interval reaches
    # past the observed window (undetermined, excluded): 80 / (80 + k) must be >= 0.5.
    def with_undetermined(k: int) -> Verdict:
        r = good()
        und = Estimate(50.0, 40.0, 60.0)  # point beyond the 30 d window: no false crossing
        add(r, "u", never("u", k, und, k), [])
        return gate(r)

    assert with_undetermined(80).ship
    v = with_undetermined(81)
    assert not v.ship and has(v, "only 80 countable intervals for 161 estimates")


def test_a_scenario_of_bare_points_fails_its_own_coverage_floor() -> None:
    # Missing intervals are misses per scenario too, not only pooled: scenario t answers with
    # bare points on 20 origins (pooled coverage stays 0.64 / 0.80 = fine either way).
    r = good()
    r["cand"]["t@1"] = coherent(20, series="t@1", ivs=False)
    r["a"]["t@1"] = r["b"]["t@1"] = base(5, 20, "t@1")
    v = gate(r, k=10)  # ten copies: ten series behind scenario t (review 4 M2)
    assert not v.ship and has(v, "coverage 0.000 < 0.5 on scenario t (200 outcomes")


def test_no_series_with_a_crossing_means_missed_alerts_are_not_assessable() -> None:
    def quiet(n: int = 100) -> list[OriginResult]:
        return never("q", n, Unclear("x"), 0)

    r = {"cand": {"q": quiet()}, "a": {"q": quiet()}, "b": {"q": quiet()}}
    v = gate(r)
    assert not v.ship and has(v, "no series with a crossing: missed alerts not assessable")


def test_per_scenario_coverage_floor_applies_from_ten_series() -> None:
    # Review 4 M2: the unit is the series (a cluster), not the outcome. Scenario t has `copies`
    # identical series of 10 outcomes; scenario s ten series of 80 dilutes the pooled coverage.
    def with_t(hits: int, copies: int) -> Verdict:
        r: Results = {"cand": {}, "a": {}, "b": {}}
        for i in range(10):
            r["cand"][f"s@{i}"] = coherent(hits=72, series=f"s@{i}")
            r["a"][f"s@{i}"] = r["b"][f"s@{i}"] = base(5, series=f"s@{i}")
        for i in range(copies):
            r["cand"][f"t@{i}"] = coherent(10, hits=hits, series=f"t@{i}")
            r["a"][f"t@{i}"] = r["b"][f"t@{i}"] = base(5, 10, f"t@{i}")
        return gate(r)

    assert with_t(5, 10).ship  # exactly 0.5: not below the floor
    v = with_t(4, 10)  # 0.4 over 100 outcomes; pooled 760 / 900 = 0.84 is fine
    assert not v.ship and has(v, "coverage 0.400 < 0.5 on scenario t") and not has(v, "outside")
    low9 = with_t(3, 9)  # 0.3, but only 9 series: the floor is N/A for the scenario
    assert low9.ship and term(low9, "scenario t", "coverage") is None
    assert term(with_t(3, 10), "scenario t", "coverage") is not None  # the 10th series is the bar


def test_abstaining_near_the_crossing_is_capped_relative_to_the_best_baseline() -> None:
    # Near origins: truth <= 30, i.e. d = 50..79 (30 of them). Abstentions sit on d = 50...
    def case(k_cand: int, a_abs: int, b_abs: int) -> bool:
        r = res(
            coherent(abstain=range(50, 50 + k_cand)),
            base(5, abstain=range(50, 50 + a_abs)),
            base(5, abstain=range(50, 50 + b_abs)),
        )
        return gate(r).ship

    assert case(3, 0, 0) and not case(4, 0, 0)  # best baseline 0/30 + 0.10 = 3/30
    # Different baselines: the cap follows the BEST one (0.10), not the worst (0.50 -> 0.30).
    assert not case(4, 0, 12) and case(3, 0, 12)
    assert not case(4, 12, 0)
    assert case(9, 15, 15) and not case(10, 15, 15)  # both baselines 0.5: the 0.30 ceiling binds


def test_abstention_far_from_the_crossing_is_free_and_warm_up_does_not_fail_a_candidate() -> None:
    # Review 2 M4: a candidate that needs a long window (a 21-day Theil-Sen is the example)
    # abstains on the early origins only. Truth > 30 d there: not judged.
    r = good()
    far = coherent(abstain=range(0, 20))  # truth 80..61
    r["cand"]["s"] = far
    v = gate(r)
    assert v.ship, v.reasons
    assert v.details["abstention_near_crossings"] == 0.0 and v.details["n_common"] == N - 20


def test_over_has_a_one_billionth_tolerance_and_nan_is_over() -> None:
    assert not _over(0.1, 0.1) and not _over(0.1 + 1e-12, 0.1)
    assert _over(0.1005, 0.1) and _over(0.1 + 1e-6, 0.1)  # 1e-3 slack would pass both
    assert _over(math.nan, 0.1) and not _over(None, 0.1)


def test_no_origins_near_a_crossing_means_abstention_is_not_assessable() -> None:
    r = res(coherent(), base(5), base(5))
    far_only = {
        k: [x for x in v if x.truth_days and x.truth_days > 30] for k, v in r["cand"].items()
    }
    r["cand"] = far_only
    v = gate({**r, "a": {"s": base(5)}})
    assert not v.ship and has(v, "abstention not assessable")


def test_a_candidate_that_never_warns_is_refused() -> None:
    # Review 2 B2: point floored at 14.01 d -> no alert is ever raised.
    def run(floor_cand: float, floor_base: float = 0.0) -> Verdict:
        r = {"cand": {}, "a": {}, "b": {}}
        for s in ("s", "s2"):
            r["cand"][s] = coherent(series=s, floor=floor_cand, half=15.0)
            r["a"][s] = base(5, series=s, floor=floor_base)
            r["b"][s] = base(5, series=s, floor=floor_base)
        return gate(r)

    assert run(0.0).ship
    v = run(14.01)
    assert not v.ship and has(v, "2 of 2 crossings missed > best baseline's 0")
    assert has(v, "no crossing was warned about")


def test_missed_alerts_may_equal_but_not_exceed_the_best_baselines() -> None:
    # s2 is a short series (truth 14..1, point floored at 14.01: never an alert). Both baselines
    # miss it; b also misses s. The BEST baseline (a) therefore missed 1 and the candidate may
    # miss 1, not 2 (comparing with the worst baseline, b: 2, would let it miss both).
    def run(cand_s_floor: float) -> Verdict:
        r = {"cand": {}, "a": {}, "b": {}}
        r["cand"]["s"] = coherent(floor=cand_s_floor, half=15.0)
        r["cand"]["s2"] = coherent(14, series="s2", floor=14.01, half=15.0, hits=14)
        r["a"]["s"], r["b"]["s"] = base(5), base(5, floor=14.01)  # b misses s as well
        for b in ("a", "b"):
            r[b]["s2"] = base(5, 14, "s2", floor=14.01)
        for i in range(8):  # eight more crossings everyone warns about: the 20% ceiling holds
            for name in ("cand", "a", "b"):
                r[name][f"w{i}"] = (coherent if name == "cand" else base)(series=f"w{i}")
        return gate(r)

    ok = run(0.0)
    assert ok.reasons == [], ok.reasons  # 1 of 10 missed: nothing failed (the CI is inconclusive)
    assert ok.details["missed_alerts"] == 1 and ok.details["best_baseline_missed_alerts"] == 1
    bad = run(14.01)  # now it misses s as well: 2 > 1
    assert not bad.ship and has(bad, "2 of 10 crossings missed > best baseline's 1")


def test_missed_alerts_have_an_absolute_ceiling_judged_on_a_ci_review_3_l3() -> None:
    # Every forecaster misses the same share (the baselines have a 14 d floor on the point, so
    # none ever alerts there): "no worse than the best baseline" holds, the ceiling is separate.
    def run(n_missed: int, n: int = 10) -> Verdict:
        r: Results = {"cand": {}, "a": {}, "b": {}}
        for i in range(n):
            miss, name = i < n_missed, f"w@{i}"
            r["cand"][name] = coherent(series=name, floor=14.01 if miss else 0.0, half=15.0)
            for b in ("a", "b"):
                r[b][name] = base(5, series=name, floor=14.01 if miss else 0.0)
        return gate(r)

    none = run(0)
    assert term(none, "pooled", "missed")["outcome"] == "pass" and none.ship  # type: ignore[index]
    allmiss = run(10)  # 10 of 10 missed in every resample: wholly over the 20% ceiling
    assert not allmiss.ship and has(allmiss, "missed-alert rate 1.000")
    assert term(allmiss, "pooled", "missed")["outcome"] == "fail"  # type: ignore[index]
    assert not has(allmiss, "> best baseline's")  # the baselines miss as many
    some = run(3)  # 3 of 10 = 30%, but ten series cannot tell it from 20%: INCONCLUSIVE
    t = term(some, "pooled", "missed")
    assert t is not None and t["point"] == pytest.approx(0.3) and t["outcome"] == "inconclusive"
    assert any("missed-alert rate 0.300" in m and "20% ceiling" in m for m in some.inconclusive)
    assert not some.ship and not any("ceiling" in r for r in some.reasons)  # not a failure


@pytest.mark.parametrize("err,ok", [(7.0, True), (6.0, True), (8.0, False), (9.0, False)])
def test_median_lead_on_warned_crossings_must_be_at_least_seven_days(err: float, ok: bool) -> None:
    # Alert starts when truth + err <= 14, i.e. lead = 14 - err. Baselines are 1.5 d worse (the 2%
    # margin) and so alert later. err 8 -> lead 6 (a miss, but not worse than the baselines').
    half = err + 1.0
    r = res(coherent(err=err, half=half), base(err + 1.5), base(err + 1.5))
    v = gate(r)
    assert v.ship is ok, v.reasons
    assert has(v, "median lead") is (not ok)
    assert v.details["median_lead_days"] == 14.0 - err


def test_the_lead_gate_is_a_median_not_a_mean() -> None:
    # Three crossings warned about 2 d, 2 d and 20 d ahead: the mean (8) clears 7, the median (2)
    # does not. Baselines are 1.5 d worse everywhere (lead 0.5 d: all missed), so only the lead
    # term can refuse the candidate.
    errs = {"s1": 12.0, "s2": 12.0, "s3": -6.0}
    r: Results = {"cand": {}, "a": {}, "b": {}}
    for s, e in errs.items():
        r["cand"][s] = coherent(60, err=e, half=abs(e) + 1.0, hits=60 if e < 0 else 48, series=s)
        r["a"][s] = r["b"][s] = base(13.5, 60, s)
    v = gate(r)
    assert v.details["median_lead_days"] == 2.0
    assert not v.ship and has(v, "median lead 2.00 d on warned crossings < 7 d")
    assert not has(v, "> best baseline's")  # 2 missed <= the baselines' 3


def test_false_crossing_rate_is_capped_at_ten_percent_pooled_and_per_scenario() -> None:
    def flat_with(answer: Estimate, k: int) -> Verdict:
        r = good()
        add(r, "flat", never("flat", 100, answer, k), [])
        return gate(r, k=10)

    cries = Estimate(20.0, 18.0, 35.0)  # "full in 20 days" with the observed window 30 d
    assert flat_with(cries, 10).ship  # 10 of 100 no-crossing origins: exactly the cap
    v = flat_with(cries, 11)
    assert not v.ship and has_rate(v, "false-crossing rate 0.110", "> 0.1 on pooled")
    assert has_rate(v, "false-crossing rate 0.110", "> 0.1 on scenario flat")
    # A point exactly at the window end is inside it (<=): review 2 mutant 4.
    assert not flat_with(Estimate(30.0, 28.0, 35.0), 11).ship
    assert flat_with(Estimate(30.001, 28.0, 35.0), 11).ship


def test_a_far_forecast_on_a_never_crossing_series_is_not_a_false_crossing() -> None:
    far = Estimate(50.0, 40.0, 60.0)  # past the 30 d window, inside the horizon: undetermined
    r = good()
    add(r, "flat", never("flat", 80, far, 80), [])
    v = gate(r)
    assert v.ship, v.reasons
    assert v.details["censored_excluded_pooled"] == 80 and v.details["censored_missed_pooled"] == 0
    assert v.details["coverage_by_scenario"] == {"s": 0.8, "flat": None}


def test_censored_intervals_ending_inside_the_window_count_as_misses_in_coverage() -> None:
    # 64 hits of 80, plus 10 censored origins whose interval ends inside the window: the truth is
    # known to be outside, so coverage = 64 / 90, not 64 / 80.
    r = good()
    add(r, "flat", never("flat", 100, Estimate(20.0, 18.0, 25.0), 10), [])
    v = gate(r)
    assert v.details["censored_missed_pooled"] == 10
    assert v.details["coverage_pooled"] == pytest.approx(64 / 90)


def stray_alerts(k: int) -> Results:
    """A coherent crossing series the candidate warns about in time (12 true alerts), plus k
    alerts on a never-crossing series whose window (5 d) is shorter than the 10 d point, so they
    are false alerts but not false crossings."""
    r = good()
    add(r, "flat", never("flat", 20, Estimate(10.0, 9.0, 11.0), k, window=5.0), [])
    return r


def test_false_alerts_on_a_never_crossing_scenario_are_capped_once_ten_series_cry() -> None:
    # Review 2 M2 (4 cries per series stayed under the old 5-alert guard), as re-based by review
    # 4 M2. Nothing ever crosses on "flat", so every alert there is false: one per series is
    # enough, once ten series carry them. Fewer than ten: the pooled rate is what judges.
    assert gate(stray_alerts(0)).ship  # 12 true alerts, no false ones
    v = gate(stray_alerts(1), k=10)  # 10 of 130 pooled = 0.08 is fine; 10 of 10 on "flat" is not
    assert not v.ship and has_rate(v, "false-alert rate 1.000", "> 0.250 on scenario flat")
    assert not has(v, "on pooled")
    nine = gate(stray_alerts(1), k=9)  # nine series: the per-scenario term is N/A
    assert term(nine, "scenario flat", "false_alert") is None and not has(nine, "on scenario flat")
    v = gate(stray_alerts(6))  # 6 of 18 = 0.333 pooled, but only two series stand behind it
    t = term(v, "pooled", "false_alert")
    assert t is not None and t["point"] == pytest.approx(1 / 3)
    assert t["outcome"] == "inconclusive" and t["lo"] < 0.25 < t["hi"]  # type: ignore[operator]
    assert t["point_beyond"] is True  # review 4 M1: the point is over the cap, the CI straddles
    assert any("inconclusive, point over cap: false-alert rate 0.333" in r for r in v.inconclusive)


def _scenario_with_crossing_and_k_false_alerts(k: int) -> Results:
    """Scenario "w" has a crossing series (no alerts raised, both baselines miss it too) and a
    never-crossing one with k false alerts; "s" and "s2" dilute the pooled rate under the cap."""
    r = {"cand": {}, "a": {}, "b": {}}
    for s in ("s", "s2", "s3", "s4", "s5"):
        r["cand"][s] = coherent(series=s)
        r["a"][s] = r["b"][s] = base(5, series=s)
    r["cand"]["w@2"] = coherent(10, series="w@2", floor=14.01, half=15.0, hits=10)
    r["a"]["w@2"] = r["b"]["w@2"] = base(5, 10, "w@2", floor=14.01)
    r["cand"]["w@1"] = never("w@1", 20, Estimate(10.0, 9.0, 11.0), k, window=5.0)
    return r


def test_per_scenario_rates_need_ten_series_not_five_alerts_review_4_m2() -> None:
    # Scenario w has ONE series that cries (5 false alerts) however often it is copied: with 9
    # copies the term is N/A for w (three series would equally be N/A: a scenario with 3
    # contributing series produces no per-scenario term), with 10 it applies. The old guard
    # counted alerts (>= 5), which one series alone can supply.
    v3 = gate(_scenario_with_crossing_and_k_false_alerts(5), k=3)
    assert term(v3, "scenario w", "false_alert") is None and not has(v3, "on scenario w")
    v9 = gate(_scenario_with_crossing_and_k_false_alerts(5), k=9)
    assert term(v9, "scenario w", "false_alert") is None and not has(v9, "on scenario w")
    v = gate(_scenario_with_crossing_and_k_false_alerts(5), k=10)  # 50 of 50 false on scenario w
    assert not v.ship and has_rate(v, "false-alert rate 1.000", "> 0.250 on scenario w")
    assert term(v, "scenario w", "false_alert")["outcome"] == "fail"  # type: ignore[index]
    assert not has(v, "on pooled")  # 50 of 650 pooled = 0.08: wide, but not a failure


def test_per_scenario_false_crossing_rate_needs_ten_series() -> None:
    def run(copies: int) -> Verdict:
        r: Results = {"cand": {}, "a": {}, "b": {}}
        for i in range(10):
            add(r, f"s@{i}", coherent(series=f"s@{i}"), base(5, series=f"s@{i}"))
            add(r, f"flat@{i}", never(f"flat@{i}", 100, Unclear("x"), 0), [])  # dilutes pooled
        for i in range(copies):
            r["cand"][f"u@{i}"] = [
                OriginResult(f"u@{i}", d * DAY_S,
                             Estimate(20.0, 18.0, 25.0) if d == 0 else Unclear("x"), None, 30.0)
                for d in range(5)
            ]  # fmt: skip
        return gate(r)

    # 1 of 5 = 0.2 per series: over the cap in scenario u, but nine series are too few to judge
    assert term(run(3), "scenario u", "false_crossing") is None
    assert term(run(9), "scenario u", "false_crossing") is None and not has(run(9), "scenario u")
    v = run(10)
    assert not v.ship and has_rate(v, "false-crossing rate 0.200", "> 0.1 on scenario u")
    assert term(v, "scenario u", "false_crossing")["outcome"] == "fail"  # type: ignore[index]
    assert not has(v, "on pooled")


def tight_reference_results(widen: float) -> tuple[Results, ReferenceInterval]:
    """Candidate and baseline "a" both exact (err 0, 50 origins); a's reference interval is
    [p - 3, p + 3] (Winkler 6). The candidate's intervals are [p - h, p + h] around the truth."""
    n = 50
    cand = [
        OriginResult("s", d * DAY_S, Estimate(float(n - d), n - d - widen, n - d + widen),
                     float(n - d), 30.0)
        for d in range(n)
    ]  # fmt: skip
    a = base(0.0, n)
    return {"cand": {"s": cand}, "a": {"s": a}, "b": {"s": base(1.0, n)}}, ReferenceInterval(
        "a", -3.0, 3.0, n, (1,)
    )


def test_winkler_score_may_equal_but_not_exceed_the_references() -> None:
    r, ref = tight_reference_results(3.0)  # width 6 everywhere, all hits: 6.0 vs 6.0
    v = gate(r, ref)
    assert not has(v, "Winkler"), v.reasons  # equal passes (other terms may still object)
    assert v.details["winkler_candidate"] == pytest.approx(v.details["winkler_reference"])
    r, ref = tight_reference_results(3.01)  # 6.02 vs 6.0
    assert has(gate(r, ref), "mean Winkler score")  # a hair wider than the reference: refused


def test_winkler_needs_a_reference_a_present_baseline_and_fifty_common_origins() -> None:
    assert has(gate(good(), None), "no reference interval given")
    ghost = ReferenceInterval("zzz", 0.0, 0.0, 10, (1,))
    assert has(gate(good(), ghost), "reference baseline 'zzz' has no results")
    r = res(coherent(40), base(5, 40), base(5, 40))
    assert has(gate(r), "Winkler support n=40 < 50")


def test_winkler_is_compared_on_the_origins_both_candidate_and_reference_baseline_answered() -> (
    None
):
    # The candidate is superb where the reference baseline answers (s) and awful on "x", where
    # that baseline abstains. Scoring the candidate on all of its own origins would blame it for
    # x, scoring the reference there is impossible: the comparison must use the common origins.
    r = good()
    wide = [
        OriginResult("x", d * DAY_S, Estimate(60.0 - d + 2, 0.0, 90.0), 60.0 - d, 30.0)
        for d in range(60)
    ]  # Winkler ~85 each
    r["cand"]["x"] = wide
    r["a"]["x"] = [OriginResult("x", d * DAY_S, Unclear("x"), 60.0 - d, 30.0) for d in range(60)]
    r["b"]["x"] = r["a"]["x"]
    # a's reference interval is [p - 3, p + 3] around p = truth + 5: Winkler 6 + 10 x 2 = 26. The
    # candidate's mean over s alone is ~6.7, over s and x ~40: only the common support passes.
    v = gate(r, ReferenceInterval("a", -3.0, 3.0, 99, (1,)))
    assert v.details["winkler_n_common"] == N  # the 80 origins of s only
    assert v.details["winkler_reference"] == pytest.approx(26.0)
    assert v.details["winkler_candidate"] < 10.0
    assert not has(v, "Winkler"), v.reasons


def test_per_series_wins_and_coverage_are_reported_not_hidden() -> None:
    r = good()
    r["cand"]["t"] = coherent(60, err=9.0, half=10.0, hits=48, series="t")
    r["a"]["t"] = r["b"]["t"] = base(1.0, 60, "t")  # much better than the candidate on t
    v = gate(r)
    assert v.per_series_wins == {"s": True, "t": False}
    assert v.details["coverage_by_scenario"] == {"s": 0.8, "t": 0.8}


# ---- review 3 B1: three-way outcome, cluster bootstrap; review 4 B1: absolute cap -----------


def _mixed_scenario(n_wolf: int, n_clean: int = 10, wolf_alerts: int = 6) -> Results:
    """Scenario "w": `n_clean` crossing series the candidate warns about in time (12 true alerts
    each) and `n_wolf` never-crossing ones with `wolf_alerts` false alerts each. The false-alert
    rate is a*w / (a*w + 12c), carried by few series when n_wolf is small."""
    r: Results = {"cand": {}, "a": {}, "b": {}}
    for i in range(n_clean):
        n = f"w@c{i}"
        r["cand"][n] = coherent(series=n)
        r["a"][n] = r["b"][n] = base(5, series=n)
    for i in range(n_wolf):
        n = f"w@x{i}"
        r["cand"][n] = never(n, max(20, wolf_alerts), Estimate(10.0, 9.0, 11.0), wolf_alerts, 5.0)
    return r


def test_a_concentrated_failure_is_inconclusive_but_labelled_point_over_cap_review_4_m1() -> None:
    # Review 4's bprobe setup in miniature: the false alerts pile up in 3 of 12 series (20 each),
    # so the point (60 of 168 = 0.357) is over the 0.25 cap but a resample that misses the
    # wolves is far under it: the CI straddles the cap. It must not ship, and it must not read like
    # a borderline pass (0.09 point, hi just over the cap): it carries the "point over cap" label.
    v = gate(_mixed_scenario(3, 9, wolf_alerts=20))
    t = term(v, "pooled", "false_alert")
    assert t is not None and t["point"] == pytest.approx(60 / 168)
    assert t["lo"] < 0.25 < t["hi"] and t["outcome"] == "inconclusive"  # type: ignore[operator]
    assert t["point_beyond"] is True and not v.ship and v.status == "inconclusive"
    labelled = [m for m in v.inconclusive if "false-alert rate 0.357" in m and "on pooled" in m]
    assert labelled and all(m.startswith("inconclusive, point over cap:") for m in labelled)
    # the borderline case is NOT labelled: the point is under the cap, only the CI reaches it
    border = gate(_mixed_scenario(2, 10))
    tb = term(border, "pooled", "false_alert")
    assert tb is not None and tb["outcome"] == "inconclusive" and tb["point_beyond"] is False
    assert all(not m.startswith("inconclusive, point") for m in border.inconclusive)


def test_the_missed_alert_ceiling_labels_a_point_over_it_too_review_4_m1() -> None:
    # The honest reference's pooled missed rate sits at 0.22-0.23 with a CI reaching under 0.20:
    # a point over the ceiling, never a ship, and labelled as such; 0.15 with a CI reaching over
    # the ceiling is borderline and carries no label.
    from types import SimpleNamespace

    from evals.forecast.cluster_bootstrap import RateCI

    def line(point: float, lo: float, hi: float) -> tuple[list[str], list[str], list[dict]]:  # type: ignore[type-arg]
        reasons: list[str] = []
        inconclusive: list[str] = []
        table: list[dict] = []  # type: ignore[type-arg]
        s = SimpleNamespace(n_crossings=500, n_missed_alerts=int(point * 500))
        gate_mod._missed_ceiling_term(
            s,  # type: ignore[arg-type]
            RateCI(point, lo, hi, 100),
            reasons,
            inconclusive,
            table,
        )
        return reasons, inconclusive, table

    reasons, inconclusive, table = line(0.23, 0.19, 0.27)
    assert reasons == [] and table[0]["outcome"] == "inconclusive" and table[0]["point_beyond"]
    assert len(inconclusive) == 1
    assert inconclusive[0].startswith("inconclusive, point over cap: missed-alert rate 0.230")
    reasons, inconclusive, table = line(0.15, 0.10, 0.25)
    assert table[0]["outcome"] == "inconclusive" and table[0]["point_beyond"] is False
    assert inconclusive[0].startswith("inconclusive: missed-alert rate 0.150")


def test_a_rate_whose_ci_straddles_its_cap_is_inconclusive_and_never_ships() -> None:
    # 2 of 12 series are wolves: pooled 12 / (12 + 120) = 0.09 under the cap, but a resample with
    # 4 wolves in 12 draws is at 0.25 and above. The CI reaches the cap: INCONCLUSIVE.
    v = gate(_mixed_scenario(2, 10))
    t = term(v, "pooled", "false_alert")
    assert t is not None and t["point"] < 0.25 < t["hi"]  # type: ignore[operator]
    assert t["outcome"] == "inconclusive" and not v.ship and not has(v, "false-alert rate")
    assert v.status == "inconclusive" and v.inconclusive
    assert all(
        m.startswith("inconclusive:") and m.endswith("run more seeds") for m in v.inconclusive
    )


def test_a_rate_wholly_over_the_cap_fails_and_wholly_under_it_passes() -> None:
    over = gate(_mixed_scenario(10, 0), k=1)  # every series is a wolf: 1.0 in every resample
    assert term(over, "pooled", "false_alert")["outcome"] == "fail"  # type: ignore[index]
    assert over.status == "fail" and has_rate(over, "false-alert rate 1.000", "on pooled")
    under = gate(_mixed_scenario(0, 10))  # no wolf at all: 0 in every resample
    assert term(under, "pooled", "false_alert")["outcome"] == "pass"  # type: ignore[index]
    assert under.ship and under.status == "ship" and under.inconclusive == []


def test_the_verdict_is_ship_only_when_nothing_failed_and_nothing_is_inconclusive() -> None:
    v = gate(_mixed_scenario(2, 10))
    assert v.ship is False and v.reasons == [] and v.status == "inconclusive"
    assert Verdict(True, [], inconclusive=[]).status == "ship"
    assert Verdict(False, ["x"], inconclusive=["y"]).status == "fail"  # a failure outranks
    assert Verdict(False, ["refused"]).status == "fail"


def test_the_bootstrap_is_deterministic_in_the_seed_and_the_ci_is_reported() -> None:
    a, b = gate(_mixed_scenario(2, 10)), gate(_mixed_scenario(2, 10))
    assert a.details["rate_terms"] == b.details["rate_terms"] and a == b
    other = ship_gate("cand", ["a", "b"], _mixed_scenario(2, 10), REF, rng_seed=1)
    ta, tb = term(a, "pooled", "false_alert"), term(other, "pooled", "false_alert")
    assert ta is not None and tb is not None
    assert ta["point"] == tb["point"]  # the point is data, only the resampling depends on the seed
    assert ta["n_series"] == 12 and ta["kind"] == "max" and ta["bound"] == 0.25


def test_the_false_alert_cap_is_absolute_whatever_the_baselines_do_review_4_b1() -> None:
    # Review 3 made the cap max(0.25, best baseline + 0.05); on noisy_high_variance the naive
    # baselines cry wolf ~50% of the time, the cap rose to ~0.59 and a 43% candidate shipped
    # (WolfWhereLoose: tests/test_forecast_eval_adversarial_review4.py runs it end to end).
    # Scenario "flat" never crosses, so every alert is false. All three forecasters alert on 10
    # origins of each of 10 series (rate 1.0 for each): the candidate FAILS against the absolute
    # 0.25 whether the baselines cry wolf as well or stay silent.
    def run(baselines_cry: bool) -> Verdict:
        r: Results = {"cand": {}, "a": {}, "b": {}}
        for i in range(10):
            n = f"flat@{i}"
            r["cand"][n] = never(n, 40, Estimate(10.0, 9.0, 11.0), 10, window=5.0)
            ans = Estimate(10.0) if baselines_cry else Unclear("x")
            r["a"][n] = r["b"][n] = never(n, 40, ans, 10, window=5.0)
        return gate(r)

    for cry in (True, False):
        v = run(cry)
        t = term(v, "scenario flat", "false_alert")
        assert t is not None and t["bound"] == 0.25 and t["outcome"] == "fail", cry
        assert has_rate(v, "false-alert rate 1.000", "> 0.250 on scenario flat"), cry
        assert has_rate(v, "false-alert rate 1.000", "> 0.250 on pooled"), cry
        assert not v.ship, cry
        pooled = term(v, "pooled", "false_alert")
        assert pooled is not None and pooled["bound"] == 0.25, cry
    assert not hasattr(gate_mod, "false_alert_cap")  # no relative cap left to widen the bound


def test_a_scenario_coverage_floor_is_judged_on_the_ci_too() -> None:
    def scenario(n_good: int, n_bad: int) -> Results:
        r: Results = {"cand": {}, "a": {}, "b": {}}
        for i in range(n_good + n_bad):
            n = f"t@{i}"
            r["cand"][n] = coherent(20, hits=20 if i < n_good else 0, series=n)
            r["a"][n] = r["b"][n] = base(5, 20, n)
        return r

    sure_fail = gate(scenario(0, 12))  # coverage 0 on every series
    assert has(sure_fail, "coverage 0.000 < 0.5 on scenario t")
    assert term(sure_fail, "scenario t", "coverage")["outcome"] == "fail"  # type: ignore[index]
    # 6 of 12 series fully covered, 6 not: point 0.5 = exactly the floor, CI straddles it
    v = gate(scenario(6, 6))
    t = term(v, "scenario t", "coverage")
    assert t is not None and t["point"] == 0.5 and t["outcome"] == "inconclusive"  # type: ignore[index]
    assert any("coverage 0.500" in m and "floor on scenario t" in m for m in v.inconclusive)
    assert not has(v, "on scenario t")  # not a failure: the data cannot say
    ok = gate(scenario(12, 0))
    assert term(ok, "scenario t", "coverage")["outcome"] == "pass"  # type: ignore[index]


def test_the_gate_resamples_n_boot_1000_times_by_default_review_4_l3() -> None:
    import inspect

    from evals.forecast.cluster_bootstrap import N_BOOT

    assert N_BOOT == 1000
    assert inspect.signature(ship_gate).parameters["n_boot"].default == N_BOOT


def test_the_bootstrap_rng_is_a_pure_function_of_the_rng_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Surviving mutant of review 3: a gate that ignored rng_seed (a fixed bootstrap stream) would
    # still be deterministic, but would not follow the base seed it is documented to follow.
    first_draw: list[float] = []
    real = gate_mod.bootstrap_rates

    def spy(clusters, rng, *a, **k):  # type: ignore[no-untyped-def]
        first_draw.append(rng.random())
        return real(clusters, rng, *a, **k)

    monkeypatch.setattr(gate_mod, "bootstrap_rates", spy)
    r = good()
    for seed in (1, 2, 1):
        ship_gate("cand", ["a", "b"], r, REF, rng_seed=seed)
    per_run = len(first_draw) // 3
    one, two, again = (first_draw[i * per_run : (i + 1) * per_run] for i in range(3))
    assert one == again and one != two
