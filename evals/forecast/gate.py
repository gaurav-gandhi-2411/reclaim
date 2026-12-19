from __future__ import annotations

# The ship gate (roadmap Phase 2b): a candidate ships only if it beats every baseline AND does so
# honestly. Review 1 showed accuracy plus pooled coverage can be faked (crying "full in 3 days"
# where the baselines abstain, infinite intervals mixed to land on 80%, abstaining everywhere but
# the easy last days). Review 2 showed the first fixes could still be gamed: a candidate that
# never alerts, an oracle that regenerates the committed series, a hi = 1e6 "abstention" that
# scores as a coverage hit, a handful of intervals on self-selected origins. Each term below
# closes one of those; all of them fail CLOSED (missing/NaN/empty never passes).
#
# What this module does NOT defend against, and what does:
#  - Memorisation. ship_gate scores whatever results it is given; evaluate.evaluate_candidate
#    gives it N >= 20 held-out seeds derived from a base seed chosen at gate time (synthetic
#    series randomise start time, disk size, fill and cadence per (seed, name)), so a table built
#    from any earlier run or committed seed does not match. That randomisation is the real
#    defence. evaluate.py also fails a candidate whose module imports evals.forecast.synthetic or
#    .heldout, but that check is shallow (an indirect import or a copied generator passes it); it
#    documents the contract, it does not enforce it.
#  - Candidates must give Unclear when History.is_stale() (see forecaster.Forecaster).
import math
import statistics
from dataclasses import dataclass, field

from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate
from evals.forecast.heldout import scenario_of
from evals.forecast.metrics import (
    MIN_LEAD_DAYS,
    NOMINAL_COVERAGE,
    ReferenceInterval,
    Summary,
    common_support_errors,
    reference_winkler,
    summarize,
    winkler_by_origin,
)

COVERAGE_TOL = 0.10  # pooled coverage must land in [0.70, 0.90] for a nominal 0.80
MAX_FALSE_CROSSING_RATE = 0.10  # of origins with no crossing, at most 10% may forecast one
MAX_FALSE_ALERT_RATE = 0.25  # a channel wrong more than 1 alert in 4 gets muted by users
MIN_RATE_N = 5  # per-scenario rate caps need >= 5 origins/alerts behind them (pooled always)
MAE_IMPROVEMENT = 0.98  # candidate MAE <= 0.98 x each baseline's: >= 2% better (champion rule)
ABSTAIN_MARGIN = 0.10  # may abstain at most this much more than the best baseline...
MAX_ABSTENTION = 0.30  # ...and never above this, both over origins within 30 d of the crossing
MIN_COMMON_N = 50  # pooled origins where candidate and every baseline answered, truth known
MIN_INTERVAL_N = 50  # countable interval outcomes behind the coverage figure, pooled...
MIN_INTERVAL_FRAC = 0.5  # ...and at least this share of the candidate's estimates
MIN_SCENARIO_COVERAGE = 0.5  # per-scenario coverage floor, on scenarios with enough outcomes
MIN_SCENARIO_INTERVALS = 10
TOL = 1e-9  # float slack on every boundary comparison


@dataclass(frozen=True)
class Verdict:
    ship: bool
    reasons: list[str]
    per_series_wins: dict[str, bool] = field(default_factory=dict)  # per scenario: beats all
    details: dict[str, object] = field(default_factory=dict)  # the numbers behind the verdict


def interval_problem(f: Estimate) -> str | None:
    """Why this estimate's interval/point is unusable, or None. A missing interval (both None)
    is not a problem here (the gate reports it separately); a half-open or non-finite or
    inverted one is."""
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
    return x is not None and not x <= cap + TOL  # NaN counts as over


def _rate_reasons(label: str, s: Summary, reasons: list[str]) -> None:
    """False-crossing and false-alert caps. Pooled always; per scenario only with >= MIN_RATE_N
    origins/alerts behind the rate, so one stray alert on a busy scenario is not a veto. The
    exception (review 2 M2): on a scenario where nothing ever crosses, every alert is false, so
    the false-alert cap applies from the FIRST alert (4 cries stayed under MIN_RATE_N before)."""
    pooled = label == "pooled"
    if _over(s.false_crossing_rate, MAX_FALSE_CROSSING_RATE) and (
        pooled or s.n_no_crossing_origins >= MIN_RATE_N
    ):
        reasons.append(
            f"false-crossing rate {s.false_crossing_rate:.3f} > {MAX_FALSE_CROSSING_RATE} on "
            f"{label} ({s.n_false_crossing} of {s.n_no_crossing_origins} no-crossing origins)"
        )
    enough = s.n_alerts >= MIN_RATE_N or (s.n_crossings == 0 and s.n_alerts >= 1)
    if _over(s.false_alert_rate, MAX_FALSE_ALERT_RATE) and (pooled or enough):
        reasons.append(
            f"false-alert rate {s.false_alert_rate:.3f} > {MAX_FALSE_ALERT_RATE} on "
            f"{label} ({s.n_false_alerts} of {s.n_alerts} alerts)"
        )


def _mean_median(errs: list[float]) -> tuple[float | None, float | None]:
    return (statistics.fmean(errs), statistics.median(errs)) if errs else (None, None)


def _by_scenario(per_series: dict[str, list[OriginResult]]) -> dict[str, list[OriginResult]]:
    out: dict[str, list[OriginResult]] = {}
    for name, rs in per_series.items():
        out.setdefault(scenario_of(name), []).extend(rs)
    return out


def _structural_problem(
    candidate: str, baselines: list[str], results: dict[str, dict[str, list[OriginResult]]]
) -> str | None:
    if candidate not in results:
        return f"candidate {candidate!r} has no results"
    if not baselines:
        return "no baselines given: nothing to beat"
    if len(set(baselines)) != len(baselines):
        return f"duplicate baseline names {baselines}"
    if candidate in baselines:
        return f"candidate {candidate!r} listed as its own baseline"
    absent = [b for b in baselines if b not in results]
    return f"baselines without results: {absent}" if absent else None


def _interval_reasons(
    cand: Summary, ests: list[Estimate], by_scen: dict[str, Summary], reasons: list[str]
) -> None:
    """Validity, presence, count and calibration of the candidate's intervals."""
    bad = [p for e in ests if (p := interval_problem(e)) is not None]
    if bad:
        reasons.append(f"invalid estimate on {len(bad)} of {len(ests)} answers (first: {bad[0]})")
    missing = sum(e.lo_days is None and e.hi_days is None for e in ests)
    if missing:
        reasons.append(f"{missing} of {len(ests)} estimates carry no interval (every one must)")
    if cand.coverage is None:
        reasons.append("coverage n/a: no countable intervals (none given, or none usable)")
        return
    if cand.n_interval < MIN_INTERVAL_N or cand.n_interval < MIN_INTERVAL_FRAC * cand.n_estimates:
        reasons.append(
            f"only {cand.n_interval} countable intervals for {cand.n_estimates} estimates "
            f"(need >= {MIN_INTERVAL_N} and >= {MIN_INTERVAL_FRAC:.0%} of them)"
        )
    if abs(cand.coverage - NOMINAL_COVERAGE) > COVERAGE_TOL + TOL:
        reasons.append(f"coverage {cand.coverage:.3f} outside {NOMINAL_COVERAGE}+-{COVERAGE_TOL}")
    for scen, s in by_scen.items():
        if (
            s.coverage is not None
            and s.n_interval >= MIN_SCENARIO_INTERVALS
            and s.coverage < MIN_SCENARIO_COVERAGE - TOL
        ):
            reasons.append(
                f"coverage {s.coverage:.3f} < {MIN_SCENARIO_COVERAGE} on scenario {scen} "
                f"({s.n_interval} outcomes): calibrated on average, wrong where it matters"
            )


def _winkler_reasons(
    flat: dict[str, list[OriginResult]],
    candidate: str,
    reference: ReferenceInterval | None,
    reasons: list[str],
) -> dict[str, object]:
    """Mean Winkler score (alpha 0.2) of the candidate must not exceed the reference interval's
    (better baseline's point +- its empirical 10/90% errors, fitted on the calibration seeds),
    both over the origins where candidate and that baseline both answered with a known truth."""
    if reference is None:
        reasons.append("no reference interval given: Winkler score not assessable")
        return {}
    if reference.baseline not in flat:
        reasons.append(f"reference baseline {reference.baseline!r} has no results")
        return {}
    cw = winkler_by_origin(flat[candidate])
    rw = reference_winkler(reference, flat[reference.baseline])
    common = sorted(cw.keys() & rw.keys())
    out: dict[str, object] = {
        "winkler_n_common": len(common),
        "reference_baseline": reference.baseline,
    }
    if len(common) < MIN_COMMON_N:
        reasons.append(f"Winkler support n={len(common)} < {MIN_COMMON_N}: not comparable")
        return out
    c = statistics.fmean(cw[k] for k in common)
    r = statistics.fmean(rw[k] for k in common)
    out |= {"winkler_candidate": c, "winkler_reference": r}
    if not c <= r + TOL:  # NaN fails closed
        reasons.append(
            f"mean Winkler score {c:.2f} > the reference interval's {r:.2f} "
            f"(better baseline {reference.baseline} +- its own 10/90% errors)"
        )
    return out


def _alert_reasons(
    cand: Summary, base: dict[str, Summary], reasons: list[str]
) -> dict[str, object]:
    """A forecaster that never warns is not a warning system: its missed-alert count must not
    exceed the best baseline's, and on the crossings it did warn about, the median lead must be
    at least MIN_LEAD_DAYS."""
    best = min(s.n_missed_alerts for s in base.values())
    med = statistics.median(cand.lead_times_days) if cand.lead_times_days else None
    if cand.n_crossings == 0:
        reasons.append("no series with a crossing: missed alerts not assessable")
    else:
        if cand.n_missed_alerts > best:
            reasons.append(
                f"{cand.n_missed_alerts} of {cand.n_crossings} crossings missed > best baseline's "
                f"{best} (no standing alert >= {MIN_LEAD_DAYS:g} d before the crossing)"
            )
        if med is None:
            reasons.append("no crossing was warned about: median lead not defined")
        elif med < MIN_LEAD_DAYS - TOL:
            reasons.append(f"median lead {med:.2f} d on warned crossings < {MIN_LEAD_DAYS:g} d")
    return {
        "missed_alerts": cand.n_missed_alerts,
        "best_baseline_missed_alerts": best,
        "n_crossings": cand.n_crossings,
        "median_lead_days": med,
    }


def ship_gate(
    candidate: str,
    baselines: list[str],
    results: dict[str, dict[str, list[OriginResult]]],
    reference: ReferenceInterval | None = None,
) -> Verdict:
    """`results[forecaster][series]` are backtest results (series named "<scenario>@<seed>" or
    plain). Ships only if ALL hold: every interval present, valid and finite; >= 50 countable
    intervals and >= 50% of the estimates; pooled coverage (censored misses and missing
    intervals included, beyond-horizon answers excluded as abstentions) within COVERAGE_TOL and
    >= 0.5 on every scenario with >= 10 outcomes; candidate MAE <= 0.98 x EACH baseline's on
    common support (n >= 50); mean Winkler score <= the reference interval's; abstention within
    30 d of a crossing <= best baseline + 0.10 and <= 0.30; missed alerts <= the best
    baseline's with median lead >= 7 d; false-crossing and false-alert rates under their caps,
    pooled and per scenario. Per-scenario wins are reported (not gated) so a pooled result
    carried by one scenario is visible."""
    problem = _structural_problem(candidate, baselines, results)
    if problem:
        return Verdict(False, [problem])
    reasons: list[str] = []
    names = [candidate, *baselines]
    flat = {n: [r for rs in results[n].values() for r in rs] for n in names}
    scen = {n: _by_scenario(results[n]) for n in names}
    cand = summarize(flat[candidate], require_interval=True)
    by_scen = {s: summarize(rs, require_interval=True) for s, rs in scen[candidate].items()}
    base = {b: summarize(flat[b]) for b in baselines}

    ests = [r.forecast for r in flat[candidate] if isinstance(r.forecast, Estimate)]
    _interval_reasons(cand, ests, by_scen, reasons)

    errs = common_support_errors(flat)
    n_common = len(errs[candidate])
    c_mae, c_med = _mean_median(errs[candidate])
    base_stats = {b: _mean_median(errs[b]) for b in baselines}
    if n_common < MIN_COMMON_N:
        reasons.append(f"common support n={n_common} < {MIN_COMMON_N}: MAE not comparable")
    for b, (b_mae, _) in base_stats.items():
        if c_mae is None or b_mae is None or not c_mae <= MAE_IMPROVEMENT * b_mae + TOL:
            reasons.append(
                f"MAE {c_mae} d does not beat {b} ({b_mae}) by {1 - MAE_IMPROVEMENT:.0%} "
                "on common support"
            )

    winkler = _winkler_reasons(flat, candidate, reference, reasons)

    base_abs = [
        a for a in (s.abstention_rate_near_crossing for s in base.values()) if a is not None
    ]
    cap = min(MAX_ABSTENTION, min(base_abs, default=0.0) + ABSTAIN_MARGIN)
    a = cand.abstention_rate_near_crossing
    if a is None:
        reasons.append("no origins within 30 d of a crossing: abstention not assessable")
    elif _over(a, cap):
        reasons.append(f"abstention {a:.3f} near crossings > {cap:.3f} (best baseline + 0.10)")

    alert = _alert_reasons(cand, base, reasons)

    _rate_reasons("pooled", cand, reasons)
    for s, ps in by_scen.items():
        _rate_reasons(f"scenario {s}", ps, reasons)

    wins: dict[str, bool] = {}
    for s in scen[candidate]:
        e = common_support_errors({n: scen[n].get(s, []) for n in names})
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
        "n_interval": cand.n_interval,
        "n_estimates": cand.n_estimates,
        "n_beyond_horizon": cand.n_beyond_horizon,
        "coverage_by_scenario": {s: ps.coverage for s, ps in by_scen.items()},
        "censored_excluded_pooled": cand.n_censored_excluded,
        "censored_excluded_by_scenario": {s: ps.n_censored_excluded for s, ps in by_scen.items()},
        "censored_missed_pooled": cand.n_censored_missed,
        "abstention_near_crossings": a,
        "abstention_cap": cap,
        **winkler,
        **alert,
    }
    return Verdict(not reasons, reasons, wins, details)
