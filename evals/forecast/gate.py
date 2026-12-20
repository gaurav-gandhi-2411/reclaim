from __future__ import annotations

# The ship gate (roadmap Phase 2b): a candidate ships only if it beats every baseline AND does so
# honestly. Review 1 showed accuracy plus pooled coverage can be faked (crying "full in 3 days"
# where the baselines abstain, infinite intervals mixed to land on 80%, abstaining everywhere but
# the easy last days). Review 2 showed the first fixes could still be gamed: a candidate that
# never alerts, an oracle that regenerates the committed series, a hi = 1e6 "abstention" that
# scores as a coverage hit, a handful of intervals on self-selected origins. Each term below
# closes one of those; all of them fail CLOSED (missing/NaN/empty never passes).
#
# Review 3 made the verdict a three-way outcome that no longer flips with the base seed. The
# honest Theil-Sen reference shipped on 14 of 20 base seeds because its level_shift false-alert
# rate (mean 0.217, sd 0.051 across base seeds) sat next to the 0.25 cap and rests on only ~20
# series. Now: (1) 100 held-out seeds by default; (2) the false-crossing rate, the false-alert
# rate, the missed-alert ceiling and the per-scenario coverage floor are judged on a series-cluster
# bootstrap CI
# (cluster_bootstrap.py): FAIL when the whole CI is beyond the cap/floor, PASS when it is wholly
# inside, INCONCLUSIVE when it straddles ("run more seeds"); the verdict is "ship" only when every
# term passes, and an inconclusive term never ships; (3) round 3 also made the false-alert cap
# relative to the best baseline. Review 4 REMOVED that (see MAX_FALSE_ALERT_RATE).
#
# Review 4 (the final review cycle). B1: only the absolute 0.25 false-alert cap applies, pooled
# and per scenario. M1: a term whose CI straddles its cap while the POINT is already beyond it
# stays inconclusive (never ships) but is labelled "point over cap"; resamples with a zero
# denominator are skipped (cluster_bootstrap.py). M2: per-scenario rate terms need >= 10 distinct
# SERIES behind the denominator (MIN_SCENARIO_SERIES), not >= 5 origins/alerts.
#
# Threat model, stated exactly. The party being guarded against is the candidate's AUTHOR, who is
# the project itself: a mistake or a convenient shortcut, not a hostile third party. This gate
# CANNOT detect an oracle that runs in the same process as the gate (it can read the backtest's
# stack frame, take the generator out of sys.modules, brute-force small base seeds): that code
# sees what the gate sees. What the held-out machinery does defeat is OFFLINE knowledge (a table or
# regenerated copy of the committed set or of an earlier run) and inference from labels, order
# and day indices; the per-run random base seed (secrets.randbits in the CLI) removes the guessable
# part of the seed. The import check in evaluate.py is a TRIPWIRE for the obvious oracle and is
# shallow by design (an indirect import or a copied generator passes it). The hardening path,
# not built here, is running each candidate in a subprocess that is handed histories over a pipe
# and never the generator, the seeds or the series.
#
# Candidates must give Unclear when History.is_stale() (see forecaster.Forecaster).
import math
import random
import statistics
from dataclasses import dataclass, field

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
    point_beyond,
    series_counts,
)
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
# A channel wrong more than 1 alert in 4 gets muted by users: the ABSOLUTE cap, pooled and per
# scenario, and the only one. Review 3 (B1c) made it relative as well, max(0.25, best baseline's
# rate + 0.05), and review 4 removed that again: on noisy_high_variance both naive baselines cry
# wolf about 50% of the time, so the relative cap rose to about 0.59 and a candidate that cried
# wolf on 43% of its alerts there shipped (WolfWhereLoose, base seeds 101, 202, 303). A baseline
# that is bad at a scenario is no licence to be bad too: users mute a 43% channel whatever the
# baselines do. A scenario that is hard for everyone makes the candidate INCONCLUSIVE or FAIL
# there, which is the honest answer. The threshold itself (0.25) is the owner's, to be set on
# real history; it is not tuned here.
MAX_FALSE_ALERT_RATE = 0.25
MAX_MISSED_FRAC = 0.20  # absolute ceiling on missed alerts, next to <= the best baseline's
# Per-scenario rate terms (false crossing, false alert, coverage floor) apply only when >= 10
# distinct SERIES contribute to the term's denominator (review 4 M2). The old guard counted
# origins/alerts (>= 5), but the 2-5 alerts a series raises are one cluster: 5 alerts can be one
# series, and a rate over one series is an anecdote. Below it the term is N/A for that scenario;
# the pooled terms always apply, so nothing escapes (a wolf shows in the pooled rate).
MIN_SCENARIO_SERIES = 10
MAE_IMPROVEMENT = 0.98  # candidate MAE <= 0.98 x each baseline's: >= 2% better (champion rule)
ABSTAIN_MARGIN = 0.10  # may abstain at most this much more than the best baseline...
MAX_ABSTENTION = 0.30  # ...and never above this, both over origins within 30 d of the crossing
MIN_COMMON_N = 50  # pooled origins where candidate and every baseline answered, truth known
MIN_INTERVAL_N = 50  # countable interval outcomes behind the coverage figure, pooled...
MIN_INTERVAL_FRAC = 0.5  # ...and at least this share of the candidate's estimates
MIN_SCENARIO_COVERAGE = 0.5  # per-scenario coverage floor, on scenarios with enough series
TOL = 1e-9  # float slack on every boundary comparison


@dataclass(frozen=True)
class Verdict:
    """ship is True only when `reasons` (terms that FAILED) and `inconclusive` (terms whose CI
    straddles its cap/floor) are both empty. `status` names the three outcomes."""

    ship: bool
    reasons: list[str]
    per_series_wins: dict[str, bool] = field(default_factory=dict)  # per scenario: beats all
    details: dict[str, object] = field(default_factory=dict)  # the numbers behind the verdict
    inconclusive: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        """ "ship", "fail" (some term failed or the run was refused) or "inconclusive" (nothing
        failed, but at least one rate's CI straddles its cap: run more seeds)."""
        if self.ship:
            return "ship"
        return "fail" if self.reasons or not self.inconclusive else "inconclusive"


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


def _pt(ci: RateCI) -> str:
    return "n/a" if ci.point is None else f"{ci.point:.3f}"


def _ci(ci: RateCI) -> str:
    return "n/a" if ci.lo is None or ci.hi is None else f"95% CI {ci.lo:.3f}-{ci.hi:.3f}"


def _record(
    out: list[dict[str, object]],
    scope: str,
    term: str,
    ci: RateCI,
    bound: float,
    kind: str,
    outcome: Outcome,
) -> bool:
    """Append the term's row to the report table. Returns whether the POINT is already beyond
    the bound (review 4 M1), which is also stored as `point_beyond`."""
    beyond = point_beyond(ci, bound, kind)
    out.append(
        {"scope": scope, "term": term, "bound": bound, "kind": kind, **ci.as_dict()}
        | {"outcome": outcome.value, "point_beyond": beyond}
    )
    return beyond


def _inconclusive_note(what: str, kind: str, beyond: bool, bound: str, where: str) -> str:
    """The "inconclusive" line for a term whose CI straddles its bound. When the point estimate
    is already beyond the bound the label says so (review 4 M1): "point over cap" for a cap,
    "point under floor" for a floor. The term does not ship either way."""
    word = "cap" if kind == "max" else "floor"
    tag = f", point {'over cap' if kind == 'max' else 'under floor'}" if beyond else ""
    return f"inconclusive{tag}: {what} straddles the {bound} {word} {where}: run more seeds"


def _n_series(counts: list[Counts], denominator: str) -> int:
    """Distinct series whose count for `denominator` (a Counts field) is positive."""
    return sum(getattr(c, denominator) > 0 for c in counts)


def _rate_terms(
    label: str,
    s: Summary,
    ci: dict[str, RateCI],
    counts: list[Counts],
    reasons: list[str],
    inconclusive: list[str],
    table: list[dict[str, object]],
) -> None:
    """False-crossing and false-alert caps, judged on the cluster-bootstrap CI (see
    cluster_bootstrap). Pooled always; per scenario only when >= MIN_SCENARIO_SERIES distinct
    series contribute to that rate's denominator (review 4 M2), otherwise the term is N/A for the
    scenario and the pooled term still covers it. The false-alert cap is the absolute
    MAX_FALSE_ALERT_RATE everywhere (review 4 B1). `s` carries the point counts, `counts` the
    scope's series."""
    pooled = label == "pooled"
    if pooled or _n_series(counts, "no_crossing_origins") >= MIN_SCENARIO_SERIES:
        rate, cap = ci[FALSE_CROSSING], MAX_FALSE_CROSSING_RATE
        out = judge_at_most(rate, cap)
        beyond = _record(table, label, FALSE_CROSSING, rate, cap, "max", out)
        text = _pt(rate)
        if out is Outcome.FAIL:
            reasons.append(
                f"false-crossing rate {text} ({_ci(rate)}) > {cap} on {label} "
                f"({s.n_false_crossing} of {s.n_no_crossing_origins} no-crossing origins)"
            )
        elif out is Outcome.INCONCLUSIVE:
            inconclusive.append(
                _inconclusive_note(
                    f"false-crossing rate {text} ({_ci(rate)})", "max", beyond, str(cap),
                    f"on {label}",
                )
            )  # fmt: skip
    if pooled or _n_series(counts, "alerts") >= MIN_SCENARIO_SERIES:
        rate, cap = ci[FALSE_ALERT], MAX_FALSE_ALERT_RATE
        out = judge_at_most(rate, cap)
        beyond = _record(table, label, FALSE_ALERT, rate, cap, "max", out)
        text = _pt(rate)
        if out is Outcome.FAIL:
            reasons.append(
                f"false-alert rate {text} ({_ci(rate)}) > {cap:.3f} on {label} "
                f"({s.n_false_alerts} of {s.n_alerts} alerts)"
            )
        elif out is Outcome.INCONCLUSIVE:
            inconclusive.append(
                _inconclusive_note(
                    f"false-alert rate {text} ({_ci(rate)})", "max", beyond, f"{cap:.3f}",
                    f"on {label}",
                )
            )  # fmt: skip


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


def _interval_reasons(cand: Summary, ests: list[Estimate], reasons: list[str]) -> None:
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


def _coverage_floor_terms(
    by_scen: dict[str, Summary],
    cis: dict[str, dict[str, RateCI]],
    scope_counts: dict[str, list[Counts]],
    reasons: list[str],
    inconclusive: list[str],
    table: list[dict[str, object]],
) -> None:
    """Per-scenario coverage must stay >= MIN_SCENARIO_COVERAGE on scenarios with >=
    MIN_SCENARIO_SERIES series that have a countable interval (review 4 M2), judged on the
    cluster-bootstrap CI: a calibrated-on-average candidate is not allowed to be wrong on one
    scenario, and a floor missed by sampling noise is INCONCLUSIVE, not a ship."""
    for scen, s in by_scen.items():
        if s.coverage is None or _n_series(scope_counts[scen], "countable") < MIN_SCENARIO_SERIES:
            continue
        rate = cis[scen][COVERAGE]
        out = judge_at_least(rate, MIN_SCENARIO_COVERAGE)
        beyond = _record(
            table, f"scenario {scen}", COVERAGE, rate, MIN_SCENARIO_COVERAGE, "min", out
        )
        if out is Outcome.FAIL:
            reasons.append(
                f"coverage {_pt(rate)} < {MIN_SCENARIO_COVERAGE} on scenario {scen} "
                f"({s.n_interval} outcomes, {_ci(rate)}): calibrated on average, wrong where it "
                "matters"
            )
        elif out is Outcome.INCONCLUSIVE:
            inconclusive.append(
                _inconclusive_note(
                    f"coverage {_pt(rate)} ({_ci(rate)})", "min", beyond,
                    str(MIN_SCENARIO_COVERAGE), f"on scenario {scen}",
                )
            )  # fmt: skip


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


def _missed_ceiling_term(
    s: Summary,
    ci: RateCI,
    reasons: list[str],
    inconclusive: list[str],
    table: list[dict[str, object]],
) -> None:
    """The absolute missed-alert ceiling (review 3 L3): at most MAX_MISSED_FRAC of the crossings
    may go unwarned, whatever the baselines miss. A bootstrapped rate like the others: as a point
    comparison it shipped the honest reference on 2 of 9 base seeds and refused it on 7."""
    if s.n_crossings == 0:
        return  # reported by _alert_reasons ("not assessable")
    out = judge_at_most(ci, MAX_MISSED_FRAC)
    beyond = _record(table, "pooled", MISSED, ci, MAX_MISSED_FRAC, "max", out)
    if out is Outcome.FAIL:
        reasons.append(
            f"missed-alert rate {_pt(ci)} ({_ci(ci)}) > the {MAX_MISSED_FRAC:.0%} ceiling "
            f"({s.n_missed_alerts} of {s.n_crossings} crossings missed), whatever the baselines "
            "miss"
        )
    elif out is Outcome.INCONCLUSIVE:
        tag = ", point over cap" if beyond else ""
        inconclusive.append(
            f"inconclusive{tag}: missed-alert rate {_pt(ci)} ({_ci(ci)}) straddles the "
            f"{MAX_MISSED_FRAC:.0%} ceiling: run more seeds"
        )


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
    rng_seed: int = 0,
    n_boot: int = N_BOOT,
) -> Verdict:
    """`results[forecaster][series]` are backtest results (series named "<scenario>@<seed>" or
    plain). Ships only if ALL hold: every interval present, valid and finite; >= 50 countable
    intervals and >= 50% of the estimates; pooled coverage (censored misses and missing
    intervals included, beyond-horizon answers excluded as abstentions) within COVERAGE_TOL;
    candidate MAE <= 0.98 x EACH baseline's on common support (n >= 50); mean Winkler score <=
    the reference interval's; abstention within 30 d of a crossing <= best baseline + 0.10 and
    <= 0.30; missed alerts <= the best baseline's, with median lead >= 7 d; and the four
    bootstrapped rates PASS: missed-alert rate <= 0.20 (pooled), false-crossing rate <= 0.10 and
    false-alert rate <= 0.25 (both absolute, pooled and per scenario), and coverage >= 0.5 on
    every scenario; the per-scenario terms apply only where >= 10 distinct series stand behind
    the term's denominator. Each bootstrapped rate is FAIL when its 95% series-cluster
    CI lies wholly beyond the cap/floor, PASS when wholly inside, INCONCLUSIVE when it straddles
    (labelled "point over cap" when the point itself is beyond the bound);
    an inconclusive verdict is not a ship (`Verdict.inconclusive`, "run more seeds"). `rng_seed`
    seeds the resampling (the evaluator passes the base seed). Per-scenario wins are reported
    (not gated) so a pooled result carried by one scenario is visible."""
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
    _interval_reasons(cand, ests, reasons)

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

    # Rates: cluster bootstrap over the candidate's series (see cluster_bootstrap). The RNG is a
    # pure function of rng_seed, so a verdict is reproducible; the scopes are visited in order.
    inconclusive: list[str] = []
    table: list[dict[str, object]] = []
    rng = random.Random(f"bootstrap/{rng_seed}")  # noqa: S311 -- resampling, not crypto
    counts: dict[str, Counts] = {
        name: series_counts(rs, require_interval=True) for name, rs in results[candidate].items()
    }
    scope_counts: dict[str, list[Counts]] = {"pooled": list(counts.values())}
    for name, c in counts.items():
        scope_counts.setdefault(scenario_of(name), []).append(c)
    cis = {k: bootstrap_rates(v, rng, n_boot) for k, v in scope_counts.items()}
    _rate_terms("pooled", cand, cis["pooled"], scope_counts["pooled"], reasons, inconclusive, table)
    for s, ps in by_scen.items():
        _rate_terms(f"scenario {s}", ps, cis[s], scope_counts[s], reasons, inconclusive, table)
    _coverage_floor_terms(by_scen, cis, scope_counts, reasons, inconclusive, table)
    _missed_ceiling_term(cand, cis["pooled"][MISSED], reasons, inconclusive, table)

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
    details["rate_terms"] = table
    return Verdict(not reasons and not inconclusive, reasons, wins, details, inconclusive)
