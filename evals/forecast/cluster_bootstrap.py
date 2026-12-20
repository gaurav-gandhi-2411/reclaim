from __future__ import annotations

# Series-cluster bootstrap for the rates the ship gate caps (review 3 B1).
#
# Why a cluster bootstrap. A false alert is not an independent event: the 2-5 false alerts a
# series raises come on consecutive days from the same wrong level, so the effective sample size
# of a rate is the number of SERIES behind it (about 100 per scenario at 100 held-out seeds, 20
# at the old 20), not the number of alerts. A point estimate compared with a cap therefore flips
# with the base seed whenever the true rate sits within about two standard errors of the cap
# (the honest Theil-Sen reference shipped on 14 of 20 base seeds). Resampling whole series with
# replacement gives a confidence interval that carries that clustering, and the gate compares
# the WHOLE interval with the cap:
#   - FAIL           the whole CI is on the wrong side of the cap (the rate is over it, with
#                    confidence);
#   - PASS           the whole CI is on the right side;
#   - INCONCLUSIVE   the CI straddles the cap: the data cannot tell, so more seeds are needed.
# INCONCLUSIVE never ships (gate.py). The resampling RNG is a deterministic function of the
# base seed, so a verdict is reproducible.
#
# Review 4 M1 (two changes). (1) A resample with a zero denominator for a rate (no alerts, say)
# is SKIPPED for that rate; it used to count as rate 0, which dragged the lower end of a
# concentrated failure's CI to 0 (the false alerts sit in a few series, so many resamples miss
# them all) and made it look borderline. (2) When the CI straddles the cap but the POINT is
# already beyond it, the term stays INCONCLUSIVE (never ships) and is labelled "point over cap"
# (point_beyond), so a concentrated failure is not read like a borderline pass.
#
# The same disease, found in the first stability run at 100 seeds: the 20% missed-alert ceiling
# (review 3 L3), first written as a point comparison, shipped the honest reference on 2 of 9 base
# seeds (missed 18.0% and 20.0% of 500 crossings) and refused it on the other 7 (21.2%-23.2%): a
# fixed cap against a noisy rate flips. It is the fourth bootstrapped rate (MISSED).
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from evals.forecast.backtest import OriginResult
from evals.forecast.metrics import interval_outcome, quantile, summarize

N_BOOT = 1000  # resamples; the percentile CI is stable to about +-0.005 at this count
CI_LEVEL = 0.95  # two-sided: the 2.5th and 97.5th percentiles of the resampled rate
TOL = 1e-9  # float slack on every boundary comparison

FALSE_CROSSING = "false_crossing"
FALSE_ALERT = "false_alert"
COVERAGE = "coverage"
MISSED = "missed"
RATES = (FALSE_CROSSING, FALSE_ALERT, COVERAGE, MISSED)


class Outcome(StrEnum):
    PASS = "pass"  # noqa: S105 -- an outcome label, not a password
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class Counts:
    """One series' numerators and denominators for the three rates (a cluster)."""

    false_crossing: int
    no_crossing_origins: int
    false_alert: int
    alerts: int
    hits: int  # coverage hits (a missing interval is a miss: the candidate's view)
    countable: int
    crossings: int = 0  # 1 when the series has a crossing an alert could precede
    missed: int = 0  # ...and no standing alert >= 7 d ahead (metrics.summarize)


@dataclass(frozen=True)
class RateCI:
    """A rate over the whole scope and its cluster-bootstrap interval. `point` is None when the
    scope has no denominator (no alerts, no countable intervals): the term does not apply."""

    point: float | None
    lo: float | None
    hi: float | None
    n_clusters: int

    def as_dict(self) -> dict[str, object]:
        return {"point": self.point, "lo": self.lo, "hi": self.hi, "n_series": self.n_clusters}


def series_counts(results: list[OriginResult], require_interval: bool = True) -> Counts:
    """The cluster contribution of one series' backtest `results`. The false-crossing and
    false-alert counts are exactly summarize()'s (both are per-series quantities that add up to
    the pooled figure), coverage is interval_outcome() summed."""
    s = summarize(results)
    outcomes = [interval_outcome(r, require_interval) for r in results]
    counted = [o for o in outcomes if o is not None]
    return Counts(
        s.n_false_crossing,
        s.n_no_crossing_origins,
        s.n_false_alerts,
        s.n_alerts,
        sum(counted),
        len(counted),
        s.n_crossings,
        s.n_missed_alerts,
    )


def _ratio(num: int, den: int, zero: float | None) -> float | None:
    return num / den if den else zero


def point_rates(clusters: Sequence[Counts]) -> dict[str, float | None]:
    """The pooled point estimates over `clusters` (ratio of sums)."""
    return {
        FALSE_CROSSING: _ratio(
            sum(c.false_crossing for c in clusters),
            sum(c.no_crossing_origins for c in clusters),
            None,
        ),
        FALSE_ALERT: _ratio(
            sum(c.false_alert for c in clusters), sum(c.alerts for c in clusters), None
        ),
        COVERAGE: _ratio(sum(c.hits for c in clusters), sum(c.countable for c in clusters), None),
        MISSED: _ratio(sum(c.missed for c in clusters), sum(c.crossings for c in clusters), None),
    }


def bootstrap_rates(
    clusters: Sequence[Counts],
    rng: random.Random,
    n_boot: int = N_BOOT,
    level: float = CI_LEVEL,
) -> dict[str, RateCI]:
    """Percentile CIs of the four pooled rates over `clusters`, resampling whole series with
    replacement. A resample whose denominator for a rate is zero (no alerts, no no-crossing
    origins, no countable interval, no crossing) has no such rate and is SKIPPED for that rate,
    never counted as 0 (review 4 M1). Draws `n_boot` x len(clusters) numbers from `rng`."""
    n = len(clusters)
    point = point_rates(clusters)
    if n == 0:
        return {k: RateCI(None, None, None, 0) for k in RATES}
    cols = {
        name: [getattr(c, name) for c in clusters]
        for name in (
            "false_crossing",
            "no_crossing_origins",
            "false_alert",
            "alerts",
            "hits",
            "countable",
            "crossings",
            "missed",
        )
    }
    draws: dict[str, list[float]] = {k: [] for k in RATES}
    idx_range = range(n)
    for _ in range(n_boot):
        idx = rng.choices(idx_range, k=n)
        s = {name: sum(map(col.__getitem__, idx)) for name, col in cols.items()}
        # A resample with nothing to be wrong about (no alerts / no no-crossing origins) has no
        # rate: it is SKIPPED, not counted as 0 (review 4 M1). Counting it as 0 let resamples that
        # happened to miss the few series carrying every false alert pull the lower end to 0 and
        # turn a concentrated failure into a borderline "inconclusive".
        if s["no_crossing_origins"]:
            draws[FALSE_CROSSING].append(s["false_crossing"] / s["no_crossing_origins"])
        if s["alerts"]:
            draws[FALSE_ALERT].append(s["false_alert"] / s["alerts"])
        if s["countable"]:
            draws[COVERAGE].append(s["hits"] / s["countable"])
        if s["crossings"]:
            draws[MISSED].append(s["missed"] / s["crossings"])
    tail = (1.0 - level) / 2.0
    out: dict[str, RateCI] = {}
    for k in RATES:
        d = draws[k]
        if point[k] is None or not d:
            out[k] = RateCI(point[k], None, None, n)
        else:
            out[k] = RateCI(point[k], quantile(d, tail), quantile(d, 1.0 - tail), n)
    return out


def judge_at_most(ci: RateCI, cap: float) -> Outcome:
    """The rate must be <= cap. A scope without a rate (no denominator) passes: the term does
    not apply to it. A CI that is missing or NaN where a rate exists fails closed."""
    if ci.point is None:
        return Outcome.PASS
    if ci.lo is None or ci.hi is None or any(math.isnan(x) for x in (ci.point, ci.lo, ci.hi)):
        return Outcome.FAIL
    if ci.lo > cap + TOL:
        return Outcome.FAIL
    return Outcome.PASS if ci.hi <= cap + TOL else Outcome.INCONCLUSIVE


def judge_at_least(ci: RateCI, floor: float) -> Outcome:
    """The rate must be >= floor (the per-scenario coverage floor); same conventions."""
    if ci.point is None:
        return Outcome.PASS
    if ci.lo is None or ci.hi is None or any(math.isnan(x) for x in (ci.point, ci.lo, ci.hi)):
        return Outcome.FAIL
    if ci.hi < floor - TOL:
        return Outcome.FAIL
    return Outcome.PASS if ci.lo >= floor - TOL else Outcome.INCONCLUSIVE


def point_beyond(ci: RateCI, bound: float, kind: str) -> bool:
    """True when the POINT estimate itself is beyond `bound` ("max": above the cap, "min": below
    the floor). Used only to label an INCONCLUSIVE term (review 4 M1): a CI that straddles the
    cap with the point already over it is a concentrated failure, not a borderline pass. It never
    changes the outcome: an inconclusive term does not ship either way."""
    if ci.point is None or math.isnan(ci.point):
        return False
    return ci.point > bound + TOL if kind == "max" else ci.point < bound - TOL
