from __future__ import annotations

# ruff: noqa: S311 -- seeded resampling RNGs, simulation not crypto
# The series-cluster bootstrap behind the gate's rate terms: counts equal summarize()'s, the CI
# carries the clustering, and the three-way judgement is pinned at its boundaries.
import math
import random

import pytest

from evals.forecast.backtest import OriginResult
from evals.forecast.cluster_bootstrap import (
    COVERAGE,
    FALSE_ALERT,
    FALSE_CROSSING,
    MISSED,
    N_BOOT,
    Counts,
    Outcome,
    RateCI,
    bootstrap_rates,
    judge_at_least,
    judge_at_most,
    point_rates,
    series_counts,
)
from evals.forecast.forecaster import Estimate, Unclear
from evals.forecast.metrics import summarize
from evals.forecast.series import DAY_S


def rows(
    series: str, n: int, answer: Estimate | Unclear, truth: float | None
) -> list[OriginResult]:
    return [OriginResult(series, d * DAY_S, answer, truth, 30.0) for d in range(n)]


def wolf(name: str, k: int) -> Counts:
    """A never-crossing series with k false alerts (and no coverage outcomes)."""
    return series_counts(
        rows(name, k, Estimate(10.0, 9.0, 11.0), None) + rows(name, 0, Unclear("x"), None)
    )


def clean(name: str, alerts: int) -> Counts:
    return Counts(0, 0, 0, alerts, alerts, alerts)


def test_series_counts_are_summarizes_counts_and_add_up_to_the_pooled_figures() -> None:
    a = [
        OriginResult("a", d * DAY_S, Estimate(10.0 + d, 5.0, 40.0), 30.0 - d, 30.0)
        for d in range(25)
    ]
    b = rows("b", 12, Estimate(10.0, 9.0, 11.0), None)  # never crosses: 12 false alerts/crossings
    c = rows("c", 5, Unclear("x"), None)
    parts = [series_counts(x) for x in (a, b, c)]
    pooled = summarize(a + b + c, require_interval=True)
    assert sum(p.false_alert for p in parts) == pooled.n_false_alerts
    assert sum(p.alerts for p in parts) == pooled.n_alerts
    assert sum(p.false_crossing for p in parts) == pooled.n_false_crossing
    assert sum(p.no_crossing_origins for p in parts) == pooled.n_no_crossing_origins
    assert sum(p.countable for p in parts) == pooled.n_interval
    rates = point_rates(parts)
    assert rates[COVERAGE] == pytest.approx(pooled.coverage)
    assert rates[FALSE_ALERT] == pytest.approx(pooled.false_alert_rate)
    assert rates[FALSE_CROSSING] == pytest.approx(pooled.false_crossing_rate)
    assert sum(p.crossings for p in parts) == pooled.n_crossings == 1
    assert sum(p.missed for p in parts) == pooled.n_missed_alerts
    assert rates[MISSED] == pytest.approx(pooled.n_missed_alerts / pooled.n_crossings)


def test_point_rates_are_none_without_a_denominator() -> None:
    assert point_rates([Counts(0, 0, 0, 0, 0, 0)]) == {
        FALSE_CROSSING: None,
        FALSE_ALERT: None,
        COVERAGE: None,
        MISSED: None,
    }
    assert point_rates([])[FALSE_ALERT] is None


def test_identical_clusters_give_a_degenerate_ci_at_the_point() -> None:
    cis = bootstrap_rates([Counts(1, 10, 2, 8, 6, 10)] * 30, random.Random(0), n_boot=200)
    for name, p in ((FALSE_CROSSING, 0.1), (FALSE_ALERT, 0.25), (COVERAGE, 0.6)):
        assert (cis[name].point, cis[name].lo, cis[name].hi) == (
            pytest.approx(p),
            pytest.approx(p),
            pytest.approx(p),
        )


def test_the_ci_is_wide_when_the_false_alerts_cluster_in_a_few_series() -> None:
    # Same pooled rate (40 false of 400 alerts) two ways: spread evenly over
    # 40 series, or concentrated in 4 of them. A pooled-alert bootstrap would call them equal;
    # the series-cluster one must not.
    lumped = [Counts(0, 0, 10, 10, 0, 0)] * 4 + [Counts(0, 0, 0, 10, 0, 0)] * 36  # 40 / 400
    even = [Counts(0, 0, 1, 10, 0, 0)] * 40  # 40 / 400, the same pooled rate
    a = bootstrap_rates(even, random.Random(1))[FALSE_ALERT]
    b = bootstrap_rates(lumped, random.Random(1))[FALSE_ALERT]
    assert a.point == b.point == pytest.approx(0.1)
    assert a.hi - a.lo < 1e-9 and b.hi - b.lo > 0.08  # type: ignore[operator]


def test_more_series_narrow_the_ci_and_the_ci_contains_the_point() -> None:
    def mix(n: int) -> list[Counts]:  # 20% of series are wolves, the rest clean
        return [wolf("w", 6) if i % 5 == 0 else clean("c", 12) for i in range(n)]

    small = bootstrap_rates(mix(20), random.Random(3))[FALSE_ALERT]
    large = bootstrap_rates(mix(100), random.Random(3))[FALSE_ALERT]
    assert small.lo <= small.point <= small.hi and large.lo <= large.point <= large.hi  # type: ignore[operator]
    assert (large.hi - large.lo) < 0.6 * (small.hi - small.lo)  # type: ignore[operator]
    assert small.n_clusters == 20 and large.n_clusters == 100


def test_the_bootstrap_is_a_pure_function_of_the_rng_seed() -> None:
    cl = [Counts(0, 0, (i * 7) % 5, 6 + (i * 3) % 11, 0, 0) for i in range(40)]  # all different
    a = bootstrap_rates(cl, random.Random("bootstrap/9"), n_boot=300)
    b = bootstrap_rates(cl, random.Random("bootstrap/9"), n_boot=300)
    c = bootstrap_rates(cl, random.Random("bootstrap/10"), n_boot=300)
    assert a == b and a != c


def test_a_resample_without_alerts_is_skipped_not_counted_as_rate_zero_review_4_m1() -> None:
    # One wolf among 3 series: the resamples that miss it have no alert at all. They have no
    # false-alert rate, so they are SKIPPED; every remaining resample holds the wolf and is at
    # rate 1: the CI is [1, 1] and the lone wolf FAILS. (Counted as 0 the CI was [0, 1] and the
    # same data was merely INCONCLUSIVE: the zeros came from resamples with nothing to judge.)
    ci = bootstrap_rates(
        [wolf("w", 5), Counts(0, 0, 0, 0, 0, 0), Counts(0, 0, 0, 0, 0, 0)], random.Random(0)
    )
    assert ci[FALSE_ALERT].lo == 1.0 and ci[FALSE_ALERT].hi == 1.0
    assert judge_at_most(ci[FALSE_ALERT], 0.25) is Outcome.FAIL
    # the same for false crossings: a resample with no no-crossing origin has no such rate
    only = Counts(4, 10, 0, 0, 0, 0)  # 4 false crossings in 10 no-crossing origins
    none = Counts(0, 0, 0, 0, 0, 0)
    fc = bootstrap_rates([only, none, none, none], random.Random(0))[FALSE_CROSSING]
    assert fc.lo == 0.4 and fc.hi == 0.4  # every resample that has a rate has 4/10


def test_every_rate_skips_a_resample_with_a_zero_denominator() -> None:
    # Coverage and missed already skipped; pin all four so a resample is never read as a zero.
    one = Counts(1, 2, 1, 2, 1, 2, 1, 1)
    empty = Counts(0, 0, 0, 0, 0, 0)
    ci = bootstrap_rates([one, empty, empty, empty, empty, empty], random.Random(3))
    for name in (FALSE_CROSSING, FALSE_ALERT, COVERAGE, MISSED):
        assert (ci[name].lo, ci[name].hi) == (ci[name].point, ci[name].point), name


def test_the_resample_count_is_pinned_review_4_l3() -> None:
    # The CI's stability (about +-0.005 on a percentile) rests on this count: lowering it widens
    # the noise in a verdict near a cap without any test noticing.
    import inspect

    assert N_BOOT == 1000
    assert inspect.signature(bootstrap_rates).parameters["n_boot"].default == N_BOOT
    calls: list[int] = []

    class Spy(random.Random):
        def choices(self, population, weights=None, *, cum_weights=None, k=1):  # type: ignore[no-untyped-def]
            calls.append(k)
            return super().choices(population, weights, cum_weights=cum_weights, k=k)

    bootstrap_rates([clean("a", 4)] * 5, Spy(0))
    assert len(calls) == 1000 and set(calls) == {5}  # one whole-series resample per draw


def test_point_beyond_says_whether_the_point_itself_is_over_the_cap_or_under_the_floor() -> None:
    from evals.forecast.cluster_bootstrap import point_beyond

    assert point_beyond(RateCI(0.30, 0.1, 0.5, 9), 0.25, "max")
    assert not point_beyond(RateCI(0.25, 0.1, 0.5, 9), 0.25, "max")  # exactly at the cap
    assert not point_beyond(RateCI(0.25 + 1e-10, 0.1, 0.5, 9), 0.25, "max")  # inside the slack
    assert not point_beyond(RateCI(0.20, 0.1, 0.5, 9), 0.25, "max")
    assert point_beyond(RateCI(0.40, 0.3, 0.7, 9), 0.5, "min")  # under a floor
    assert not point_beyond(RateCI(0.50, 0.3, 0.7, 9), 0.5, "min")
    assert not point_beyond(RateCI(0.60, 0.3, 0.7, 9), 0.5, "min")
    assert not point_beyond(RateCI(None, None, None, 0), 0.25, "max")  # no rate: no label
    assert not point_beyond(RateCI(math.nan, 0.1, 0.2, 9), 0.25, "max")


def test_a_concentrated_failure_has_point_over_cap_and_a_straddling_ci_review_4_m1() -> None:
    # review 4's bprobe: true pooled false-alert rate 0.50, all false alerts in 5 of 100 series
    # (190 alerts each, all false), the other 95 raise 10 true alerts. The CI [~0.16, ~0.65]
    # straddles 0.25 (INCONCLUSIVE, correctly never a ship), but the point 0.50 is 2x the cap.
    cl = [Counts(0, 0, 190, 190, 0, 0)] * 5 + [Counts(0, 0, 0, 10, 0, 0)] * 95
    ci = bootstrap_rates(cl, random.Random("bootstrap/1"))[FALSE_ALERT]
    assert ci.point == pytest.approx(0.5) and ci.lo is not None and ci.hi is not None
    assert ci.lo < 0.25 < ci.hi and judge_at_most(ci, 0.25) is Outcome.INCONCLUSIVE
    from evals.forecast.cluster_bootstrap import point_beyond

    assert point_beyond(ci, 0.25, "max")
    spread = [Counts(0, 0, 5, 10, 0, 0)] * 100  # same 0.50 spread evenly: wholly over the cap
    assert judge_at_most(bootstrap_rates(spread, random.Random(0))[FALSE_ALERT], 0.25) is (
        Outcome.FAIL
    )


def test_an_empty_scope_has_no_rates() -> None:
    ci = bootstrap_rates([], random.Random(0))
    assert all(v == RateCI(None, None, None, 0) for v in ci.values())


@pytest.mark.parametrize(
    ("lo", "hi", "expected"),
    [
        (0.10, 0.25, Outcome.PASS),  # the whole CI inside, upper end exactly on the cap
        (0.10, 0.2500000001, Outcome.PASS),  # within the 1e-9 slack
        (0.10, 0.26, Outcome.INCONCLUSIVE),  # reaches over the cap
        (0.25, 0.30, Outcome.INCONCLUSIVE),  # lower end exactly on the cap: not wholly beyond
        (0.26, 0.30, Outcome.FAIL),  # wholly over
        (0.25 + 1e-9, 0.30, Outcome.INCONCLUSIVE),  # lower end exactly on the 1e-9 slack
    ],
)
def test_judge_at_most_is_pass_inside_fail_beyond_inconclusive_between(
    lo: float, hi: float, expected: Outcome
) -> None:
    assert judge_at_most(RateCI((lo + hi) / 2, lo, hi, 10), 0.25) is expected


@pytest.mark.parametrize(
    ("lo", "hi", "expected"),
    [
        (0.50, 0.80, Outcome.PASS),  # lower end exactly on the floor
        (0.49, 0.80, Outcome.INCONCLUSIVE),
        (0.30, 0.50, Outcome.INCONCLUSIVE),  # upper end exactly on the floor: not wholly below
        (0.30, 0.49, Outcome.FAIL),
        (0.30, 0.5 - 1e-9, Outcome.INCONCLUSIVE),  # upper end exactly on the 1e-9 slack
    ],
)
def test_judge_at_least_mirrors_it_for_a_floor(lo: float, hi: float, expected: Outcome) -> None:
    assert judge_at_least(RateCI((lo + hi) / 2, lo, hi, 10), 0.5) is expected


def test_the_judgement_fails_closed_and_a_missing_rate_does_not_apply() -> None:
    nan = math.nan
    for j in (judge_at_most, judge_at_least):
        assert j(RateCI(None, None, None, 0), 0.5) is Outcome.PASS  # no denominator: no term
        assert j(RateCI(0.3, None, None, 5), 0.5) is Outcome.FAIL  # a rate without a CI
        assert j(RateCI(nan, 0.1, 0.2, 5), 0.5) is Outcome.FAIL
        assert j(RateCI(0.3, nan, 0.2, 5), 0.5) is Outcome.FAIL
