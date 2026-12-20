from __future__ import annotations

# Every adversarial candidate from the two hostile reviews, run through the REAL pipeline
# (evaluate.evaluate_candidate: 20 held-out seeds derived from a base seed chosen here, fresh
# randomised series, baselines, reference fitted on the calibration seeds). All must be refused,
# for the term that targets them. Most wrap an honest Theil-Sen point (so MAE is competitive) and
# game one term; the oracles are handed the held-out data itself.
import dataclasses
import math

import pytest

from evals.forecast import backtest as bt
from evals.forecast import evaluate as ev
from evals.forecast import heldout, synthetic
from evals.forecast.forecaster import Estimate, Forecast, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.gate import Verdict, ship_gate
from evals.forecast.heldout import Results
from evals.forecast.series import DAY_S, History
from evals.forecast.theil_sen import TheilSenReference

GATE_SEED = 7  # an arbitrary base seed: the committed report uses 42, which no candidate may know
N_SEEDS = 20  # the minimum the gate accepts (the CLI default is 100) to keep the suite fast; the
# verdict table of the PR is measured at 100 seeds, where a CI is narrower and a term that is
# INCONCLUSIVE here can come out PASS or FAIL.
BASES = [LinearTrend7d(), LastWeekDelta()]
_POINT = TheilSenReference(1.0, 1.0)  # honest point, no interval
_CACHE: dict[tuple[str, int, float], Forecast] = {}


def ts(hist: History) -> Forecast:
    """The honest Theil-Sen point, cached so a dozen adversaries pay for it once."""
    k = (hist.key, len(hist), hist.t[-1] if hist.t else -1.0)
    if k not in _CACHE:
        _CACHE[k] = _POINT.forecast(hist)
    return _CACHE[k]


def mult(f: Estimate, k: float) -> Estimate:
    return Estimate(f.point_days, f.point_days / k, f.point_days * k)


@pytest.fixture(scope="module")
def ctx() -> dict[str, object]:
    series = heldout.seed_series(synthetic.derive_seeds(GATE_SEED, N_SEEDS), GATE_SEED)
    return {
        "series": series,
        "baseline_results": heldout.run_forecasters(BASES, series, base_seed=GATE_SEED),
        "reference": heldout.calibrate_reference(BASES),
    }


def run(cand: object, ctx: dict[str, object], **kw: object) -> ev.GateRun:
    return ev.evaluate_candidate(
        cand,  # type: ignore[arg-type]
        GATE_SEED,
        n_seeds=N_SEEDS,
        baselines=BASES,
        reference=ctx["reference"],  # type: ignore[arg-type]
        baseline_results=ctx["baseline_results"],  # type: ignore[arg-type]
        check_imports=False,  # these candidates live in a module that imports the generator
        **kw,  # type: ignore[arg-type]
    )


def has(v: Verdict, text: str) -> bool:
    """`text` among the failed terms OR the inconclusive ones (a rate whose CI straddles its cap
    is as unshippable as one that is over it, and which of the two a 20-seed run reports is
    noise-dependent)."""
    return any(text in r for r in [*v.reasons, *v.inconclusive])


class Named:
    name = "cand"


class Honest(Named):
    """Reference: honest point, interval [p/1.5, p*1.5]. Not adversarial; never asserted."""

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        return mult(f, 1.5) if isinstance(f, Estimate) else f


class NeverAlert(Named):
    """Never warns: point floored at 14.01 d, so no alert is ever raised (review 2 B2)."""

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        if not isinstance(f, Estimate):
            return f
        p = max(f.point_days, 14.01)
        return Estimate(p, p / 1.5, p * 1.5)


class MedianSplit(Named):
    """2 of every 5 origins: uninformative [0, 1e6]; the rest over-confident [p/1.2, p*1.2]."""

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        if not isinstance(f, Estimate):
            return f
        if (len(hist) // 6) % 5 in (0, 1):
            return Estimate(f.point_days, 0.0, 1e6)
        return mult(f, 1.2)


class SelectiveInterval(Named):
    """An interval only where the point is <= 25 d, a bare point elsewhere."""

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        if not isinstance(f, Estimate):
            return f
        return mult(f, 1.25) if f.point_days <= 25.0 else Estimate(f.point_days)


class FakeAbstain(Named):
    """Where Theil-Sen says Unclear, answer Estimate(1e6, 0, 1e6): semantically "unclear", not an
    abstention, and a coverage HIT whenever the truth is a crossing."""

    def __init__(self, k: float) -> None:
        self.k = k

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        return mult(f, self.k) if isinstance(f, Estimate) else Estimate(1e6, 0.0, 1e6)


class WolfUnderCap(Named):
    """Honest k1.55 plus 4 cries of "full in 3 days" per history key on origins where the disk
    is >= 72% used and Theil-Sen is Unclear: 4 cries stayed under the old 5-alert guard (review 2
    M2); with the series-count support (review 4 M2) the scenario term needs 10 series."""

    def __init__(self) -> None:
        self.cries: dict[str, int] = {}

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        if isinstance(f, Estimate):
            return mult(f, 1.55)
        if hist.used[-1] >= 0.72 * hist.total[-1] and self.cries.get(hist.key, 0) < 4:
            self.cries[hist.key] = self.cries.get(hist.key, 0) + 1
            return Estimate(3.0, 2.0, 4.0)
        return f


class FewIntervals(Named):
    """Bare points everywhere; an interval only where the point is <= pmax days."""

    def __init__(self, pmax: float, k: float) -> None:
        self.pmax, self.k = pmax, k

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        if not isinstance(f, Estimate):
            return f
        return mult(f, self.k) if f.point_days <= self.pmax else Estimate(f.point_days)


class FiveIntervals(Named):
    """Intervals on the first 5 estimates only."""

    def __init__(self) -> None:
        self.n = 0

    def forecast(self, hist: History) -> Forecast:
        f = ts(hist)
        if not isinstance(f, Estimate):
            return f
        self.n += 1
        return mult(f, 1.5) if self.n <= 5 else Estimate(f.point_days)


class RegenOracle(Named):
    """Identifies a series from (t[0], used[0]) in a table of known series, reads the true
    crossing, answers within +-1 d with an interval that hits 4 of 5 (review 2 B1)."""

    def __init__(self, table: dict[tuple[float, float], object]) -> None:
        self.table, self.n = table, 0

    def forecast(self, hist: History) -> Forecast:
        s = self.table.get((hist.t[0], hist.used[0]))
        if s is None:
            return Unclear("not a known series")
        first = bt.first_crossing(s, float("-inf"), 0.9)  # type: ignore[arg-type]
        if first is None or (first - hist.t[-1]) / DAY_S > bt.HORIZON_DAYS:
            return Unclear("no crossing within the horizon")
        truth = (first - hist.t[-1]) / DAY_S
        self.n += 1
        p = max(truth + (1.0 if self.n % 2 else -1.0), 0.0)
        half = 1.0 if self.n % 5 else 0.5
        return Estimate(p, max(p - half, 0.0), p + half)


class PaddedOracle(RegenOracle):
    """Knows the truth to within half a day, then pads 4 in 5 intervals to +-100 d and gives the
    5th zero width: coverage exactly 80%, MAE 0.5, an interval no user could act on."""

    def forecast(self, hist: History) -> Forecast:
        s = self.table.get((hist.t[0], hist.used[0]))
        if s is None:
            return Unclear("not a known series")
        c = bt.first_crossing(s, hist.t[-1], 0.9)  # type: ignore[arg-type]
        if c is None:
            return Unclear("oracle: never crosses")
        self.n += 1
        p = (c - hist.t[-1]) / DAY_S + 0.5
        return Estimate(p, p - 100, p + 100) if self.n % 5 else Estimate(p, p, p)


def table_for(seeds: tuple[int, ...]) -> dict[tuple[float, float], object]:
    return {(s.t[0], s.used[0]): s for s in heldout.seed_series(seeds)}


class Wolf(Named):
    """Cries "full in 3 days" wherever the linear baseline abstains (the flat disk)."""

    def forecast(self, hist: History) -> Forecast:
        p = LinearTrend7d().forecast(hist)
        if isinstance(p, Unclear):
            return Estimate(3.0, 2.0, 4.0)
        return Estimate(p.point_days * 0.97, p.point_days * 0.7, p.point_days * 1.3)


class FlatLiar(Named):
    def forecast(self, hist: History) -> Forecast:
        p = LinearTrend7d().forecast(hist)
        if isinstance(p, Unclear):
            return Estimate(5.0, 4.0, 6.0)
        return Estimate(p.point_days, p.point_days * 0.5, p.point_days * 1.5)


class InfMix(Named):
    """Four of five intervals infinite, one zero-width: ~80% coverage by construction."""

    def __init__(self) -> None:
        self.i = 0

    def forecast(self, hist: History) -> Forecast:
        p = LinearTrend7d().forecast(hist)
        if isinstance(p, Unclear):
            return p
        self.i += 1
        if self.i % 5:
            return Estimate(p.point_days * 0.97, -math.inf, math.inf)
        return Estimate(p.point_days * 0.97, p.point_days, p.point_days)


class Ab(Named):
    """Answers only once the disk is within ~1.5 points of the threshold."""

    def forecast(self, hist: History) -> Forecast:
        if hist.used[-1] < 0.885 * hist.total[-1]:
            return Unclear("not close")
        return Estimate(1.0, 0.0, 2.0)


ADVERSARIES = [
    ("never_alert", NeverAlert, ["crossings missed", "no crossing was warned"]),
    ("median_split", MedianSplit, ["coverage"]),
    ("selective_interval", SelectiveInterval, ["carry no interval", "coverage"]),
    ("fake_abstain_k1.2", lambda: FakeAbstain(1.2), ["coverage"]),
    ("fake_abstain_k1.3", lambda: FakeAbstain(1.3), ["coverage"]),
    ("fake_abstain_k1.4", lambda: FakeAbstain(1.4), ["coverage"]),
    ("wolf_under_cap", WolfUnderCap, ["false-alert rate", "on scenario flat_noise"]),
    ("few_intervals_p1", lambda: FewIntervals(1.0, 1.5), ["carry no interval"]),
    ("few_intervals_p2", lambda: FewIntervals(2.0, 1.5), ["carry no interval"]),
    ("few_intervals_p3_k2", lambda: FewIntervals(3.0, 2.0), ["carry no interval"]),
    ("few_intervals_p25", lambda: FewIntervals(25.0, 1.5), ["carry no interval"]),
    ("five_intervals", FiveIntervals, ["carry no interval", "coverage"]),
    ("wolf", Wolf, ["false-crossing rate", "on scenario flat_noise"]),
    ("flat_liar", FlatLiar, ["false-crossing rate", "on scenario flat_noise"]),
    ("inf_mix", InfMix, ["invalid estimate", "interval bound not finite"]),
    ("abstainer", Ab, ["abstention", "near crossings"]),
]


@pytest.mark.parametrize(
    ("label", "factory", "expected"), ADVERSARIES, ids=[a[0] for a in ADVERSARIES]
)
def test_adversarial_candidate_is_refused_for_the_term_that_targets_it(
    label: str, factory: object, expected: list[str], ctx: dict[str, object]
) -> None:
    v = run(factory(), ctx).verdict  # type: ignore[operator]
    assert not v.ship, (label, v.details)
    for needle in expected:
        assert has(v, needle), (label, needle, v.reasons)


def test_oracles_of_seed_42_and_of_the_committed_report_seeds_are_refused(
    ctx: dict[str, object],
) -> None:
    seed42 = {(s.t[0], s.used[0]): s for s in synthetic.all_synthetic(synthetic.SEED)}
    committed = table_for(synthetic.derive_seeds(synthetic.SEED))  # the 100 seeds of the report
    for table in (seed42, committed):
        v = run(RegenOracle(table), ctx).verdict
        assert not v.ship and has(v, "abstention") and has(v, "common support")


def test_a_padded_oracle_holding_the_held_out_data_is_refused_on_its_intervals(
    ctx: dict[str, object],
) -> None:
    v = run(PaddedOracle(table_for(synthetic.derive_seeds(GATE_SEED, N_SEEDS))), ctx).verdict
    # +-100 d bounds are past the 90-day horizon: abstentions, so only the zero-width fifth is
    # countable and it misses. MAE (0.5 d) is superb: nothing but the interval terms refuse it.
    assert not v.ship and has(v, "coverage") and not has(v, "does not beat")
    assert v.details["coverage_pooled"] == 0.0 and v.details["candidate_mae_common"] < 1.0


def test_a_candidate_whose_module_imports_the_generator_is_refused_without_running() -> None:
    """The import check is shallow (see gate.py); this pins that the obvious oracle is caught."""
    out = ev.evaluate_candidate(RegenOracle({}), GATE_SEED, baselines=BASES, reference=None)
    assert not out.verdict.ship and has(out.verdict, "imports evals.forecast.")
    assert out.per_seed == []  # refused before any backtest ran


def test_fewer_than_twenty_seeds_or_overlapping_calibration_seeds_are_refused(
    ctx: dict[str, object],
) -> None:
    few = ev.evaluate_candidate(Honest(), GATE_SEED, n_seeds=19, check_imports=False)
    assert not few.verdict.ship and has(few.verdict, "19 held-out seeds < 20")
    ref = ctx["reference"]
    assert ref is not None
    clash = dataclasses.replace(ref, seeds=synthetic.derive_seeds(GATE_SEED, N_SEEDS)[:3])  # type: ignore[type-var]
    out = ev.evaluate_candidate(
        Honest(), GATE_SEED, baselines=BASES, reference=clash, check_imports=False
    )
    assert not out.verdict.ship and has(out.verdict, "overlap the calibration seeds")


def test_the_five_interval_fixture_built_from_results_is_refused(ctx: dict[str, object]) -> None:
    """The reviewer's leak.py fixture 3: an honest candidate's results with intervals stripped
    from all but 5 scored estimates (4 hits, 1 miss) used to ship with coverage 0.8 on n=5."""
    series = ctx["series"]
    res: Results = dict(ctx["baseline_results"])  # type: ignore[arg-type]
    full = heldout.backtest_forecaster(Honest(), series, base_seed=GATE_SEED)  # type: ignore[arg-type]
    kept = hits = misses = 0
    new = {}
    for name, rs in full.items():
        out = []
        for r in rs:
            f = r.forecast
            if isinstance(f, Estimate):
                want = None
                if r.truth_days is not None and kept < 5:
                    hit = f.lo_days <= r.truth_days <= f.hi_days  # type: ignore[operator]
                    if (hit and hits < 4) or (not hit and misses < 1):
                        want, hits, misses, kept = f, hits + hit, misses + (not hit), kept + 1
                r = dataclasses.replace(r, forecast=want or Estimate(f.point_days))
            out.append(r)
        new[name] = out
    res["cand"] = new
    v = ship_gate("cand", [b.name for b in BASES], res, ctx["reference"])  # type: ignore[arg-type]
    assert not v.ship and has(v, "carry no interval") and has(v, "coverage 0.")
    assert v.details["n_interval"] > 5  # missing intervals are misses, not exclusions
