from __future__ import annotations

# The ship gate (roadmap Phase 2b): a candidate ships only if it beats every baseline AND does so
# honestly. The first version scored accuracy and pooled coverage only, and review showed both
# can be faked: crying "full in 3 days" where the baselines abstain, infinite or zero-width
# intervals mixed to land on 80%, abstaining everywhere except the easy last days. Each term
# below closes one of those; all of them fail CLOSED (missing/NaN/empty never passes).
import math
import statistics
from dataclasses import dataclass, field

from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate
from evals.forecast.metrics import NOMINAL_COVERAGE, Summary, common_support_errors, summarize

COVERAGE_TOL = 0.10  # pooled coverage must land in [0.70, 0.90] for a nominal 0.80
MAX_FALSE_CROSSING_RATE = 0.10  # of origins with no crossing, at most 10% may forecast one
MAX_FALSE_ALERT_RATE = 0.25  # a channel wrong more than 1 alert in 4 gets muted by users
MIN_RATE_N = 5  # per-series rate caps need >= 5 origins/alerts behind them (pooled always applies)
# Width cap: median interval width <= K x the candidate's own MAE. A calibrated 80% interval on
# Gaussian errors is 2*1.28 sigma wide while MAE = 0.8 sigma, a ratio of 3.2 (Laplace: 3.2 too),
# so K=4 leaves a calibrated forecaster ~25% headroom but rejects padding to buy coverage.
WIDTH_MAE_K = 4.0
ABSTAIN_MARGIN = 0.10  # may abstain at most this much more than the best baseline...
MAX_ABSTENTION = 0.30  # ...and never above this, both over origins where a crossing happens
MIN_COMMON_N = 50  # pooled origins where candidate and every baseline answered, truth known


@dataclass(frozen=True)
class Verdict:
    ship: bool
    reasons: list[str]
    per_series_wins: dict[str, bool] = field(default_factory=dict)  # beats all baselines there
    details: dict[str, object] = field(default_factory=dict)  # the numbers behind the verdict


def interval_problem(f: Estimate) -> str | None:
    """Why this estimate's interval/point is unusable, or None. A missing interval (both None)
    is not a problem here; a half-open or non-finite or inverted one is."""
    if not math.isfinite(f.point_days):
        return "point not finite"
    if (f.lo_days is None) != (f.hi_days is None):
        return "only one interval bound given"
    if f.lo_days is None or f.hi_days is None:
        return None
    if not (math.isfinite(f.lo_days) and math.isfinite(f.hi_days)):
        return "interval bound not finite"
    if not f.lo_days <= f.point_days <= f.hi_days:
        return "lo <= point <= hi violated"
    return None


def _over(x: float | None, cap: float) -> bool:
    return x is not None and x > cap + 1e-9


def _rate_reasons(label: str, s: Summary, reasons: list[str]) -> None:
    """False-crossing and false-alert caps. Pooled always; per series only with >= MIN_RATE_N
    origins/alerts behind the rate so one stray alert on a quiet series is not a veto."""
    pooled = label == "pooled"
    if _over(s.false_crossing_rate, MAX_FALSE_CROSSING_RATE) and (
        pooled or s.n_no_crossing_origins >= MIN_RATE_N
    ):
        reasons.append(
            f"false-crossing rate {s.false_crossing_rate:.3f} > {MAX_FALSE_CROSSING_RATE} on "
            f"{label} ({s.n_false_crossing} of {s.n_no_crossing_origins} no-crossing origins)"
        )
    if _over(s.false_alert_rate, MAX_FALSE_ALERT_RATE) and (pooled or s.n_alerts >= MIN_RATE_N):
        reasons.append(
            f"false-alert rate {s.false_alert_rate:.3f} > {MAX_FALSE_ALERT_RATE} on "
            f"{label} ({s.n_false_alerts} of {s.n_alerts} alerts)"
        )


def _mean_median(errs: list[float]) -> tuple[float | None, float | None]:
    return (statistics.fmean(errs), statistics.median(errs)) if errs else (None, None)


def ship_gate(
    candidate: str,
    baselines: list[str],
    results: dict[str, dict[str, list[OriginResult]]],
) -> Verdict:
    """`results[forecaster][series]` are backtest results. Ships only if ALL hold: every
    interval valid and finite; candidate MAE beats EVERY baseline on common support (n >= 50);
    pooled coverage (censored misses included) within COVERAGE_TOL; median width <= K x own MAE;
    abstention over crossing origins <= best baseline + 0.10 and <= 0.30; false-crossing and
    false-alert rates under their caps, pooled and per series. Per-series wins and coverage are
    reported (not gated per series) so a pooled result carried by one series is visible."""
    if candidate not in results:
        return Verdict(False, [f"candidate {candidate!r} has no results"])
    if not baselines:
        return Verdict(False, ["no baselines given: nothing to beat"])
    if len(set(baselines)) != len(baselines):
        return Verdict(False, [f"duplicate baseline names {baselines}"])
    if candidate in baselines:
        return Verdict(False, [f"candidate {candidate!r} listed as its own baseline"])
    absent = [b for b in baselines if b not in results]
    if absent:
        return Verdict(False, [f"baselines without results: {absent}"])

    reasons: list[str] = []
    flat = {n: [r for rs in results[n].values() for r in rs] for n in [candidate, *baselines]}
    cand = summarize(flat[candidate])

    ests = [r.forecast for r in flat[candidate] if isinstance(r.forecast, Estimate)]
    bad = [p for e in ests if (p := interval_problem(e)) is not None]
    if bad:
        reasons.append(f"invalid estimate on {len(bad)} of {len(ests)} answers (first: {bad[0]})")
    if cand.coverage is None:
        reasons.append("coverage n/a: no countable intervals (none given, or none usable)")

    errs = common_support_errors({n: flat[n] for n in flat})
    n_common = len(errs[candidate])
    c_mae, c_med = _mean_median(errs[candidate])
    base_stats = {b: _mean_median(errs[b]) for b in baselines}
    if n_common < MIN_COMMON_N:
        reasons.append(f"common support n={n_common} < {MIN_COMMON_N}: MAE not comparable")
    for b, (b_mae, _) in base_stats.items():
        if c_mae is None or b_mae is None or not c_mae < b_mae:
            reasons.append(f"MAE {c_mae} d does not beat {b} ({b_mae}) on common support")

    if cand.coverage is not None and abs(cand.coverage - NOMINAL_COVERAGE) > COVERAGE_TOL + 1e-9:
        reasons.append(f"coverage {cand.coverage:.3f} outside {NOMINAL_COVERAGE}+-{COVERAGE_TOL}")

    if cand.median_width_days is not None and (
        cand.mae_days is None or cand.median_width_days > WIDTH_MAE_K * cand.mae_days
    ):
        reasons.append(
            f"median interval width {cand.median_width_days:.2f} d > {WIDTH_MAE_K} x own MAE "
            f"({cand.mae_days}): coverage bought with width"
        )

    base_abs = [
        a
        for a in (summarize(flat[b]).abstention_rate_on_crossings for b in baselines)
        if a is not None
    ]
    cap = min(MAX_ABSTENTION, min(base_abs, default=0.0) + ABSTAIN_MARGIN)
    a = cand.abstention_rate_on_crossings
    if a is None:
        reasons.append("no origins with an observed crossing: abstention not assessable")
    elif _over(a, cap):
        reasons.append(f"abstention {a:.3f} on crossing origins > {cap:.3f} (best baseline + 0.10)")

    per = {s: summarize(rs) for s, rs in results[candidate].items()}
    _rate_reasons("pooled", cand, reasons)
    for s, ps in per.items():
        _rate_reasons(f"series {s}", ps, reasons)

    wins: dict[str, bool] = {}
    for s in results[candidate]:
        e = common_support_errors({n: results[n].get(s, []) for n in [candidate, *baselines]})
        m = _mean_median(e[candidate])[0]
        wins[s] = m is not None and all(
            (bm := _mean_median(e[b])[0]) is not None and m < bm for b in baselines
        )
    details: dict[str, object] = {
        "n_common": n_common,
        "candidate_mae_common": c_mae,
        "candidate_median_ae_common": c_med,
        "baselines_mae_median_common": {b: list(v) for b, v in base_stats.items()},
        "coverage_pooled": cand.coverage,
        "coverage_by_series": {s: ps.coverage for s, ps in per.items()},
        "censored_excluded_pooled": cand.n_censored_excluded,
        "censored_excluded_by_series": {s: ps.n_censored_excluded for s, ps in per.items()},
        "censored_missed_pooled": cand.n_censored_missed,
        "abstention_on_crossings": a,
    }
    return Verdict(not reasons, reasons, wins, details)
