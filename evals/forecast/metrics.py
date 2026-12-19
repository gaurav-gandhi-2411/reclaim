from __future__ import annotations

# Metrics over backtest results (per series and pooled). The ship gate that consumes them lives
# in gate.py.
import statistics
from dataclasses import dataclass, field

from evals.forecast.backtest import HORIZON_DAYS, OriginResult
from evals.forecast.forecaster import Estimate, Unclear
from evals.forecast.series import DAY_S

ALERT_DAYS = 14.0  # rule: alert when point <= 14 days
FALSE_ALERT_EXTRA_DAYS = 7.0  # an alert is false if no crossing within 14 + 7 days
MIN_LEAD_DAYS = 7.0  # "missed" = no standing alert at least this long before the crossing
NOMINAL_COVERAGE = 0.80


@dataclass(frozen=True)
class Summary:
    n_origins: int
    abstention_rate: float | None
    n_crossing_origins: int  # origins whose truth is an observed crossing
    abstention_rate_on_crossings: float | None  # abstaining where there is no crossing is right
    n_scored: int  # forecasts with an uncensored truth
    mae_days: float | None  # point forecasts are clipped at the horizon before scoring
    median_ae_days: float | None
    n_interval: int  # origins counted in coverage: scored + censored with hi <= window
    coverage: float | None  # None = n/a (no intervals); never faked
    n_censored_missed: int  # censored, interval ends inside the window: counted as a MISS
    n_censored_excluded: int  # censored, interval reaches past the window: truly undetermined
    median_width_days: float | None  # over scored forecasts that carry an interval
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


def _alert(r: OriginResult, alert_days: float) -> bool:
    return isinstance(r.forecast, Estimate) and r.forecast.point_days <= alert_days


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


def interval_outcome(r: OriginResult) -> bool | None:
    """Coverage outcome of one origin: True = hit, False = miss, None = not countable.

    Uncensored truth: inside [lo, hi]. Censored truth (no crossing in the observed window, so
    the truth is strictly beyond window_days): an interval ending at or before the window end
    cannot contain it, a MISS; one reaching past the window is undetermined, excluded (and
    counted separately by summarize)."""
    f = r.forecast
    if not isinstance(f, Estimate) or f.lo_days is None or f.hi_days is None:
        return None
    if r.truth_days is not None:
        return f.lo_days <= r.truth_days <= f.hi_days
    return False if f.hi_days <= r.window_days else None


def summarize(
    results: list[OriginResult],
    alert_days: float = ALERT_DAYS,
    min_lead_days: float = MIN_LEAD_DAYS,
    horizon_days: float = HORIZON_DAYS,
) -> Summary:
    """Pooled summary of `results` (one series' or several). Alert stats are computed per series
    and summed, so pooling never lets one series' alert mask another's miss."""
    n = len(results)
    abstained = [isinstance(r.forecast, Unclear) for r in results]
    crossing = [r.truth_days is not None for r in results]
    n_cross = sum(crossing)
    n_abs_cross = sum(a and c for a, c in zip(abstained, crossing, strict=True))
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
    counted = [o for o in map(interval_outcome, results) if o is not None]
    cens_iv = [
        r
        for r in results
        if r.truth_days is None
        and isinstance(r.forecast, Estimate)
        and r.forecast.lo_days is not None
        and r.forecast.hi_days is not None
    ]
    n_cens_missed = sum(interval_outcome(r) is False for r in cens_iv)
    false_cross = sum(
        isinstance(r.forecast, Estimate)
        and r.truth_days is None
        and r.forecast.point_days <= r.window_days
        for r in results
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
    return Summary(
        n_origins=n,
        abstention_rate=sum(abstained) / n if n else None,
        n_crossing_origins=n_cross,
        abstention_rate_on_crossings=n_abs_cross / n_cross if n_cross else None,
        n_scored=len(scored),
        mae_days=statistics.fmean(errs) if errs else None,
        median_ae_days=statistics.median(errs) if errs else None,
        n_interval=len(counted),
        coverage=sum(counted) / len(counted) if counted else None,
        n_censored_missed=n_cens_missed,
        n_censored_excluded=len(cens_iv) - n_cens_missed,
        median_width_days=statistics.median(widths) if widths else None,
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
