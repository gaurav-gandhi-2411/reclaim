from __future__ import annotations

# Metrics over backtest results (per series and pooled). The ship gate that consumes them lives
# in gate.py.
import math
import statistics
from dataclasses import dataclass, field

from evals.forecast.backtest import HORIZON_DAYS, OriginResult
from evals.forecast.forecaster import Estimate, Forecast, Unclear
from evals.forecast.series import DAY_S

ALERT_DAYS = 14.0  # rule: alert when the point (or the stated alert_days) <= 14 days
FALSE_ALERT_EXTRA_DAYS = 7.0  # an alert is false if no crossing within 14 + 7 days
MIN_LEAD_DAYS = 7.0  # "missed" = no standing alert at least this long before the crossing
NOMINAL_COVERAGE = 0.80
WINKLER_ALPHA = 1.0 - NOMINAL_COVERAGE  # interval score for a nominal-80% interval
# Abstention is judged only where the crossing is this close: a forecaster that has not yet
# warmed up (or cannot see a trend 80 days out) is not "abstaining where it matters" there.
NEAR_CROSSING_DAYS = 30.0


@dataclass(frozen=True)
class Summary:
    n_origins: int
    abstention_rate: float | None  # over all origins; beyond-horizon answers count as abstention
    n_near_crossing_origins: int  # origins whose truth is an observed crossing <= 30 d away
    abstention_rate_near_crossing: float | None  # abstaining elsewhere is never penalised
    n_scored: int  # forecasts with an uncensored truth
    mae_days: float | None  # point forecasts are clipped at the horizon before scoring
    median_ae_days: float | None
    n_estimates: int  # Estimates as returned (before the beyond-horizon reclassification)
    n_beyond_horizon: int  # of those: point or upper bound past the horizon (= abstention)
    n_interval: int  # origins counted in coverage: scored + censored with hi <= window
    coverage: float | None  # None = n/a (no intervals); never faked
    n_censored_missed: int  # censored, interval ends inside the window: counted as a MISS
    n_censored_excluded: int  # censored, interval reaches past the window: truly undetermined
    n_missing_interval: int  # in-horizon estimates with no interval (misses if required)
    median_width_days: float | None  # over scored forecasts that carry an interval
    mean_winkler: float | None  # over scored forecasts that carry an interval (winkler_score)
    n_no_crossing_origins: int  # origins with no crossing in the observed window
    n_false_crossing: int  # of those: predicted a crossing inside the window
    false_crossing_rate: float | None
    n_alerts: int
    n_false_alerts: int
    false_alert_rate: float | None
    n_crossings: int  # series with a crossing that an alert could precede
    n_missed_alerts: int
    lead_times_days: list[float] = field(default_factory=list)


def point_error(f: Estimate, truth: float, horizon_days: float = HORIZON_DAYS) -> float:
    """|point - truth| with the point clipped at the horizon: the backtest cannot see (and the
    user is never told) anything past it, so a 5000-day point is "not within the horizon", not a
    5000-day error that dominates the mean."""
    return abs(min(f.point_days, horizon_days) - truth)


def beyond_horizon(f: Forecast, horizon_days: float = HORIZON_DAYS) -> bool:
    """True for an Estimate whose point OR upper bound lies past the horizon. Such an answer says
    "not within 90 days", which is an abstention, and is scored as one (coverage, abstention,
    false crossings); it used to be a free coverage hit (hi = 1e6) on every hard origin."""
    return isinstance(f, Estimate) and (
        f.point_days > horizon_days or (f.hi_days is not None and f.hi_days > horizon_days)
    )


def effective(r: OriginResult, horizon_days: float = HORIZON_DAYS) -> OriginResult:
    """`r` with a beyond-horizon Estimate replaced by Unclear (see beyond_horizon)."""
    if not beyond_horizon(r.forecast, horizon_days):
        return r
    unclear = Unclear("beyond horizon")
    return OriginResult(r.series, r.origin_t, unclear, r.truth_days, r.window_days)


def winkler_score(
    f: Estimate, truth: float, alpha: float = WINKLER_ALPHA, horizon_days: float = HORIZON_DAYS
) -> float | None:
    """Winkler (interval) score, lower is better: width + (2/alpha) x how far the truth falls
    outside [lo, hi]. It prices width and misses on one scale, so padding to buy coverage and
    over-tight intervals both lose. Bounds are clipped into [0, horizon] first (a day count past
    the horizon is not a finer statement). None = no interval or a non-finite bound."""
    if f.lo_days is None or f.hi_days is None:
        return None
    if not (math.isfinite(f.lo_days) and math.isfinite(f.hi_days)):
        return None
    lo = min(max(f.lo_days, 0.0), horizon_days)
    hi = min(max(f.hi_days, 0.0), horizon_days)
    return (hi - lo) + (2.0 / alpha) * (max(lo - truth, 0.0) + max(truth - hi, 0.0))


def winkler_by_origin(results: list[OriginResult]) -> dict[tuple[str, float], float]:
    """{(series, origin_t): Winkler score} over scored (uncensored-truth) estimates with an
    interval."""
    out: dict[tuple[str, float], float] = {}
    for r in results:
        if isinstance(r.forecast, Estimate) and r.truth_days is not None:
            w = winkler_score(r.forecast, r.truth_days)
            if w is not None:
                out[(r.series, r.origin_t)] = w
    return out


def _alert(r: OriginResult, alert_days: float) -> bool:
    f = r.forecast
    if not isinstance(f, Estimate):
        return False
    return (f.point_days if f.alert_days is None else f.alert_days) <= alert_days


def final_run_start(flags: list[bool]) -> int | None:
    """Index where the FINAL run of alerts begins, or None if the last origin has no alert.

    The run must reach the last origin before the crossing (an alert that lapsed before the
    crossing is not a warning that stood). Walking backwards it may bridge ONE non-alert origin
    (a one-day flicker) between alerts; two in a row, or a second flicker, end the run."""
    if not flags or not flags[-1]:
        return None
    start, gap_used = len(flags) - 1, False
    for j in range(len(flags) - 2, -1, -1):
        if flags[j]:
            start = j
        elif not gap_used and j > 0 and flags[j - 1]:
            gap_used = True
        else:
            break
    return start


def _lead_stats(
    results: list[OriginResult], alert_days: float, min_lead_days: float
) -> tuple[int, int, int, int, list[float]]:
    """(crossings, missed, false alerts, alerts, leads) for ONE series' results.

    Lead = crossing minus the start of the final alert run (final_run_start). An alert is FALSE
    if no crossing was observed within alert_days + 7 after it, or, on a series that does cross,
    if it lies before the final run (an earlier alert that then lapsed). "Missed" = no final run
    or a run shorter than min_lead_days."""
    rs = sorted(results, key=lambda r: r.origin_t)
    crossing_t = next(
        (r.origin_t + r.truth_days * DAY_S for r in rs if r.truth_days is not None), None
    )
    flags = [_alert(r, alert_days) for r in rs]
    start = None if crossing_t is None else final_run_start(flags)
    false = 0
    for i, r in enumerate(rs):
        if flags[i] and (
            r.truth_days is None
            or r.truth_days > alert_days + FALSE_ALERT_EXTRA_DAYS
            or (crossing_t is not None and (start is None or i < start))
        ):
            false += 1
    if crossing_t is None:
        return 0, 0, false, sum(flags), []
    lead = None if start is None else (crossing_t - rs[start].origin_t) / DAY_S
    missed = lead is None or lead < min_lead_days
    return 1, int(missed), false, sum(flags), [] if lead is None else [lead]


def interval_outcome(
    r: OriginResult, require_interval: bool = False, horizon_days: float = HORIZON_DAYS
) -> bool | None:
    """Coverage outcome of one origin: True = hit, False = miss, None = not countable.

    A beyond-horizon estimate is an abstention: None. Uncensored truth: inside [lo, hi].
    Censored truth (no crossing in the observed window, so the truth is strictly beyond
    window_days): an interval ending at or before the window end cannot contain it, a MISS; one
    reaching past the window is undetermined, excluded (and counted separately by summarize).
    An Estimate with no interval is None (n/a) unless `require_interval`, when it is a MISS: a
    candidate must state its uncertainty on every answer, not on a self-selected few."""
    f = r.forecast
    if not isinstance(f, Estimate) or beyond_horizon(f, horizon_days):
        return None
    if f.lo_days is None or f.hi_days is None:
        return False if require_interval else None
    if r.truth_days is not None:
        return f.lo_days <= r.truth_days <= f.hi_days
    return False if f.hi_days <= r.window_days else None


def summarize(
    results: list[OriginResult],
    alert_days: float = ALERT_DAYS,
    min_lead_days: float = MIN_LEAD_DAYS,
    horizon_days: float = HORIZON_DAYS,
    require_interval: bool = False,
    near_days: float = NEAR_CROSSING_DAYS,
) -> Summary:
    """Pooled summary of `results` (one series' or several). Alert stats are computed per series
    and summed, so pooling never lets one series' alert mask another's miss. Abstention, coverage
    and false crossings see a beyond-horizon Estimate as Unclear (see effective); MAE, Winkler
    and alerts see it as returned (the point is clipped at the horizon).

    Known asymmetry (review 3 L2, kept deliberately): an Estimate with a point <= 14 d but an
    upper bound past the horizon is a beyond-horizon answer, so it is EXCLUDED from coverage, yet
    it is still an alert and still in MAE. A candidate cannot use that to hide a miss (the
    alert is scored for lead and falsity, the point for MAE) but it can drop a hard origin's
    interval from the coverage denominator; the gate's n_beyond_horizon detail and the
    abstention cap make the volume visible."""
    n = len(results)
    eff = [effective(r, horizon_days) for r in results]
    abstained = [isinstance(r.forecast, Unclear) for r in eff]
    near = [r.truth_days is not None and r.truth_days <= near_days for r in results]
    n_near = sum(near)
    n_abs_near = sum(a and c for a, c in zip(abstained, near, strict=True))
    scored = [
        (r.forecast, r.truth_days)
        for r in results
        if isinstance(r.forecast, Estimate) and r.truth_days is not None
    ]
    errs = [point_error(f, t, horizon_days) for f, t in scored]
    widths = [
        f.hi_days - f.lo_days  # type: ignore[operator]
        for f, _ in scored
        if f.lo_days is not None and f.hi_days is not None
    ]
    wink = list(winkler_by_origin(results).values())
    outcomes = (interval_outcome(r, require_interval, horizon_days) for r in results)
    counted = [o for o in outcomes if o is not None]
    cens_iv = [
        r
        for r in eff
        if r.truth_days is None
        and isinstance(r.forecast, Estimate)
        and r.forecast.lo_days is not None
        and r.forecast.hi_days is not None
    ]
    n_cens_missed = sum(interval_outcome(r, False, horizon_days) is False for r in cens_iv)
    false_cross = sum(
        isinstance(r.forecast, Estimate)
        and r.truth_days is None
        and r.forecast.point_days <= r.window_days
        for r in eff
    )
    by_series: dict[str, list[OriginResult]] = {}
    for r in results:
        by_series.setdefault(r.series, []).append(r)
    cross = missed = false_alerts = alerts = 0
    leads: list[float] = []
    for rs in by_series.values():
        c, m, fa, na, ld = _lead_stats(rs, alert_days, min_lead_days)
        cross, missed, false_alerts, alerts = cross + c, missed + m, false_alerts + fa, alerts + na
        leads += ld
    n_cross = sum(r.truth_days is not None for r in results)
    return Summary(
        n_origins=n,
        abstention_rate=sum(abstained) / n if n else None,
        n_near_crossing_origins=n_near,
        abstention_rate_near_crossing=n_abs_near / n_near if n_near else None,
        n_scored=len(scored),
        mae_days=statistics.fmean(errs) if errs else None,
        median_ae_days=statistics.median(errs) if errs else None,
        n_estimates=sum(isinstance(r.forecast, Estimate) for r in results),
        n_beyond_horizon=sum(beyond_horizon(r.forecast, horizon_days) for r in results),
        n_interval=len(counted),
        coverage=sum(counted) / len(counted) if counted else None,
        n_censored_missed=n_cens_missed,
        n_censored_excluded=len(cens_iv) - n_cens_missed,
        n_missing_interval=sum(
            isinstance(r.forecast, Estimate)
            and (r.forecast.lo_days is None or r.forecast.hi_days is None)
            for r in eff
        ),
        median_width_days=statistics.median(widths) if widths else None,
        mean_winkler=statistics.fmean(wink) if wink else None,
        n_no_crossing_origins=n - n_cross,
        n_false_crossing=false_cross,
        false_crossing_rate=false_cross / (n - n_cross) if n > n_cross else None,
        n_alerts=alerts,
        n_false_alerts=false_alerts,
        false_alert_rate=false_alerts / alerts if alerts else None,
        n_crossings=cross,
        n_missed_alerts=missed,
        lead_times_days=leads,
    )


def common_support_errors(
    results: dict[str, list[OriginResult]], horizon_days: float = HORIZON_DAYS
) -> dict[str, list[float]]:
    """Clipped absolute errors of each forecaster restricted to origins where EVERY forecaster
    gave an estimate and truth is uncensored, so a forecaster cannot win by abstaining on its
    hard origins. Same origins, same order, for every forecaster."""
    keyed = {name: {(r.series, r.origin_t): r for r in rs} for name, rs in results.items()}
    common = set.intersection(*(set(k) for k in keyed.values())) if keyed else set()
    common = {
        k
        for k in common
        if all(
            isinstance(keyed[n][k].forecast, Estimate) and keyed[n][k].truth_days is not None
            for n in keyed
        )
    }
    return {
        name: [
            point_error(k[key].forecast, k[key].truth_days, horizon_days)  # type: ignore[arg-type,union-attr]
            for key in sorted(common)
        ]
        for name, k in keyed.items()
    }


def quantile(xs: list[float], q: float) -> float:
    """Empirical quantile with linear interpolation between order statistics (q in [0, 1])."""
    s = sorted(xs)
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


@dataclass(frozen=True)
class ReferenceInterval:
    """The naive interval a candidate's Winkler score must not exceed: the better baseline's
    point +- its own empirical 10th/90th-percentile signed errors (truth - point), measured on the
    CALIBRATION seeds, never on the seeds the gate verdict is computed over."""

    baseline: str
    lo_offset_days: float  # 10th percentile of (truth - clipped point)
    hi_offset_days: float  # 90th percentile
    n_calibration: int
    seeds: tuple[int, ...]

    def interval(
        self, point_days: float, horizon_days: float = HORIZON_DAYS
    ) -> tuple[float, float]:
        p = min(point_days, horizon_days)
        return p + self.lo_offset_days, p + self.hi_offset_days


def fit_reference(
    results: dict[str, list[OriginResult]], seeds: tuple[int, ...]
) -> ReferenceInterval | None:
    """Calibrate the reference on baseline `results` (every baseline's backtest of the
    calibration seeds): pick the baseline with the lowest MAE on common support, then take the
    10th/90th percentile of its signed errors over all of its scored origins. None if nothing
    is scored."""
    ranked = sorted(
        (statistics.fmean(e), name) for name, e in common_support_errors(results).items() if e
    )
    if not ranked:
        return None
    best = ranked[0][1]
    signed = [
        r.truth_days - min(r.forecast.point_days, HORIZON_DAYS)
        for r in results[best]
        if isinstance(r.forecast, Estimate) and r.truth_days is not None
    ]
    return ReferenceInterval(
        best, quantile(signed, 0.10), quantile(signed, 0.90), len(signed), seeds
    )


def reference_winkler(
    ref: ReferenceInterval, results: list[OriginResult]
) -> dict[tuple[str, float], float]:
    """Winkler scores of the reference interval on the baseline `results` it is built from."""
    out: dict[tuple[str, float], float] = {}
    for r in results:
        if isinstance(r.forecast, Estimate) and r.truth_days is not None:
            lo, hi = ref.interval(r.forecast.point_days)
            w = winkler_score(Estimate(r.forecast.point_days, lo, hi), r.truth_days)
            if w is not None:
                out[(r.series, r.origin_t)] = w
    return out
