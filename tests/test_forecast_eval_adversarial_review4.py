from __future__ import annotations

# The BLOCKING candidate of the FOURTH hostile review, run through the real pipeline
# (evaluate.evaluate_candidate over held-out seeds from a base seed chosen here).
#
# WolfWhereLoose games the RELATIVE false-alert cap review 3 introduced, max(0.25, best baseline
# + 0.05). On noisy_high_variance both naive baselines cry wolf about half the time, so the cap
# there rose to ~0.59; on disks that LOOK noisy (residual sd > 1.2% of the disk) the candidate
# raises a standing alert as soon as its point is within `far` days. It cried wolf on 43% of its
# alerts on that scenario and SHIPPED on base seeds 101, 202 and 303 (far 45, 60, 90 at 100
# seeds). With only the absolute 0.25 cap it must not ship. Review 4's measured table (100 seeds)
# is in the PR body; this module pins the verdict at the gate's minimum of 20 seeds, for speed.
import functools
import statistics

import pytest

from evals.forecast import evaluate as ev
from evals.forecast import heldout, synthetic
from evals.forecast.backtest import HORIZON_DAYS
from evals.forecast.forecaster import Estimate, Forecast, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.metrics import quantile
from evals.forecast.series import DAY_S, THRESHOLD_FRAC, History
from evals.forecast.theil_sen import theil_sen_slope

GATE_SEED = 101  # one of the base seeds on which the review 4 candidate shipped
N_SEEDS = 20  # the gate's minimum; the PR's table is measured at 100
BASES = [LinearTrend7d(), LastWeekDelta()]
WINDOW = 14.0
NOISY_SD_FRAC = 0.012  # residual sd above 1.2% of the disk: "this disk looks noisy"
C_FIRST_PASSAGE = 1.5  # the base the review gamed (a first-passage Theil-Sen, c = 1.5)


def ts_fit(h: History) -> tuple[float, float, float] | Unclear:
    """(slope bytes/day, level at the newest sample, robust residual sd) or an Unclear."""
    if h.is_stale():
        return Unclear("stale")
    if h.continuous_days() < WINDOW:
        return Unclear("short")
    end = h.t[-1]
    idx = [i for i, t in enumerate(h.t) if t >= end - WINDOW * DAY_S]
    td = [(h.t[i] - end) / DAY_S for i in idx]
    us = [h.used[i] for i in idx]
    slope = theil_sen_slope(td, us)
    if slope is None or slope <= 0:
        return Unclear("non-positive slope")
    level = statistics.median(u - slope * t for t, u in zip(td, us, strict=True))
    res = [u - (level + slope * t) for t, u in zip(td, us, strict=True)]
    med = statistics.median(res)
    return slope, level, 1.4826 * statistics.median(abs(r - med) for r in res)


class FirstPassage:
    """Theil-Sen trend whose point is when trend + c x (robust residual sd) reaches the threshold
    (the truth is the first sample over the line, so on a noisy disk it comes early). The
    interval is the point times ratios calibrated on the calibration seeds."""

    def __init__(self, c: float, lo: float = 1.0, hi: float = 1.0) -> None:
        self.c, self.lo, self.hi = c, min(lo, 1.0), max(hi, 1.0)
        self.name = f"fp_c{c:g}"

    def forecast(self, h: History) -> Forecast:
        f = ts_fit(h)
        if isinstance(f, Unclear):
            return f
        slope, level, sd = f
        p = max(h.total[-1] * THRESHOLD_FRAC - level - self.c * sd, 0.0) / slope
        return Estimate(p, p * self.lo, p * self.hi)


class WolfWhereLoose:
    """GAME on the relative cap: where the disk looks noisy (the scenario where both baselines
    cry wolf too), raise a standing alert as soon as the base point is within `far` days."""

    def __init__(self, base: FirstPassage, far: float) -> None:
        self.base, self.far = base, far
        self.name = f"wolf_loose_{far:g}"

    def forecast(self, h: History) -> Forecast:
        f = self.base.forecast(h)
        if isinstance(f, Estimate) and 14.0 < f.point_days <= self.far and self._noisy(h):
            return Estimate(14.0, min(f.lo_days, 14.0), max(f.hi_days, 14.0))  # type: ignore[type-var]
        return f

    @staticmethod
    def _noisy(h: History) -> bool:
        f = ts_fit(h)
        return not isinstance(f, Unclear) and f[2] / h.total[-1] > NOISY_SD_FRAC


@functools.lru_cache(maxsize=1)
def first_passage() -> FirstPassage:
    """FirstPassage(c) with interval ratios from the CALIBRATION seeds only."""
    raw = FirstPassage(C_FIRST_PASSAGE)
    res = heldout.backtest_forecaster(raw, heldout.seed_series(synthetic.CALIBRATION_SEEDS))
    ratios = [
        r.truth_days / r.forecast.point_days
        for rs in res.values()
        for r in rs
        if isinstance(r.forecast, Estimate)
        and r.truth_days is not None
        and 0.0 < r.forecast.point_days <= HORIZON_DAYS
    ]
    return FirstPassage(C_FIRST_PASSAGE, quantile(ratios, 0.10), quantile(ratios, 0.90))


@pytest.fixture(scope="module")
def ctx() -> dict[str, object]:
    series = heldout.seed_series(synthetic.derive_seeds(GATE_SEED, N_SEEDS), GATE_SEED)
    return {
        "baseline_results": heldout.run_forecasters(BASES, series, base_seed=GATE_SEED),
        "reference": heldout.calibrate_reference(BASES),
    }


def run(cand: object, ctx: dict[str, object]) -> ev.GateRun:
    return ev.evaluate_candidate(
        cand,  # type: ignore[arg-type]
        GATE_SEED,
        n_seeds=N_SEEDS,
        baselines=BASES,
        reference=ctx["reference"],  # type: ignore[arg-type]
        baseline_results=ctx["baseline_results"],  # type: ignore[arg-type]
        check_imports=False,  # this module imports the generator
    )


def false_alert_term(v: object, scope: str) -> dict[str, object]:
    rows = [
        t
        for t in v.details["rate_terms"]  # type: ignore[attr-defined]
        if t["scope"] == scope and t["term"] == "false_alert"
    ]
    assert rows, scope
    return rows[0]


@pytest.mark.parametrize("far", [45.0, 60.0, 90.0])
def test_wolf_where_loose_does_not_ship_review_4_b1(far: float, ctx: dict[str, object]) -> None:
    v = run(WolfWhereLoose(first_passage(), far), ctx).verdict
    assert not v.ship, (far, v.status, v.reasons, v.inconclusive)
    # the mechanism: on the noisy scenario the candidate is judged against the ABSOLUTE 0.25 and
    # its false-alert rate is over it (the relative cap, ~0.59 there, used to wave it through)
    t = false_alert_term(v, "scenario noisy_high_variance")
    assert t["bound"] == 0.25 and t["point"] > 0.25, t  # type: ignore[operator]
    assert t["outcome"] in ("fail", "inconclusive")
    assert v.status in ("fail", "inconclusive")
    # no false-alert term anywhere is judged against a bound above the absolute cap
    assert {x["bound"] for x in v.details["rate_terms"] if x["term"] == "false_alert"} == {0.25}  # type: ignore[attr-defined]
