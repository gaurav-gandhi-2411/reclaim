from __future__ import annotations

# Metrics over backtest results (per series and pooled) and the spec's ship gate.
import statistics
from dataclasses import dataclass, field

from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate, Unclear
from evals.forecast.series import DAY_S

ALERT_DAYS = 14.0  # rule: alert when point <= 14 days
FALSE_ALERT_EXTRA_DAYS = 7.0  # an alert is false if no crossing within 14 + 7 days
NOMINAL_COVERAGE = 0.80
COVERAGE_TOL = 0.10


@dataclass(frozen=True)
class Summary:
    n_origins: int
    abstention_rate: float | None
    n_scored: int  # forecasts with an uncensored truth
    mae_days: float | None
    median_ae_days: float | None
    n_interval: int  # scored forecasts that carry an interval
    coverage: float | None  # None = n/a (no intervals); never faked
    mean_width_days: float | None
    n_false_crossing: int  # predicted a crossing inside the window, none occurred (censored)
    n_crossings: int  # series with a crossing that an alert could precede
    n_missed_alerts: int
    n_false_alerts: int
    lead_times_days: list[float] = field(default_factory=list)


def _lead_stats(
    results: list[OriginResult], alert_days: float
) -> tuple[int, int, int, list[float]]:
    """(crossings, missed, false_alerts, lead times) for ONE series' results."""
    fired = [
        r
        for r in results
        if isinstance(r.forecast, Estimate) and r.forecast.point_days <= alert_days
    ]
    alerts = [r.origin_t for r in fired]
    false_alerts = sum(
        1
        for r in fired
        if r.truth_days is None or r.truth_days > alert_days + FALSE_ALERT_EXTRA_DAYS
    )
    crossing_t = next(
        (r.origin_t + r.truth_days * DAY_S for r in results if r.truth_days is not None), None
    )
    if crossing_t is None:
        return 0, 0, false_alerts, []
    before = [a for a in alerts if a < crossing_t]
    if not before:
        return 1, 1, false_alerts, []
    return 1, 0, false_alerts, [(crossing_t - min(before)) / DAY_S]


def summarize(results: list[OriginResult], alert_days: float = ALERT_DAYS) -> Summary:
    """Pooled summary of `results` (one series' or several). Alert stats are computed per series
    and summed, so pooling never lets one series' alert mask another's miss."""
    n = len(results)
    unclear = sum(isinstance(r.forecast, Unclear) for r in results)
    scored = [
        (r.forecast, r.truth_days)
        for r in results
        if isinstance(r.forecast, Estimate) and r.truth_days is not None
    ]
    errs = [abs(f.point_days - t) for f, t in scored]
    with_iv = [(f, t) for f, t in scored if f.lo_days is not None and f.hi_days is not None]
    inside = [f.lo_days <= t <= f.hi_days for f, t in with_iv]  # type: ignore[operator]
    widths = [f.hi_days - f.lo_days for f, _ in with_iv]  # type: ignore[operator]
    false_cross = sum(
        isinstance(r.forecast, Estimate)
        and r.truth_days is None
        and r.forecast.point_days <= r.window_days
        for r in results
    )
    by_series: dict[str, list[OriginResult]] = {}
    for r in results:
        by_series.setdefault(r.series, []).append(r)
    cross = missed = false_alerts = 0
    leads: list[float] = []
    for rs in by_series.values():
        c, m, fa, ld = _lead_stats(rs, alert_days)
        cross, missed, false_alerts = cross + c, missed + m, false_alerts + fa
        leads += ld
    return Summary(
        n_origins=n,
        abstention_rate=unclear / n if n else None,
        n_scored=len(scored),
        mae_days=statistics.fmean(errs) if errs else None,
        median_ae_days=statistics.median(errs) if errs else None,
        n_interval=len(with_iv),
        coverage=sum(inside) / len(inside) if inside else None,
        mean_width_days=statistics.fmean(widths) if widths else None,
        n_false_crossing=false_cross,
        n_crossings=cross,
        n_missed_alerts=missed,
        n_false_alerts=false_alerts,
        lead_times_days=leads,
    )


def common_support_mae(
    results: dict[str, list[OriginResult]],
) -> dict[str, float | None]:
    """MAE of each forecaster restricted to origins where EVERY forecaster gave an estimate and
    truth is uncensored, so a forecaster cannot win by abstaining on its hard origins."""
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
    out: dict[str, float | None] = {}
    for name, k in keyed.items():
        errs = [
            abs(k[key].forecast.point_days - k[key].truth_days)  # type: ignore[union-attr,operator]
            for key in common
        ]
        out[name] = statistics.fmean(errs) if errs else None
    return out


@dataclass(frozen=True)
class Verdict:
    ship: bool
    reasons: list[str]
    per_series_wins: dict[str, bool]  # candidate MAE < both baselines, on common support


def ship_gate(
    candidate: str,
    baselines: list[str],
    results: dict[str, dict[str, list[OriginResult]]],
) -> Verdict:
    """The spec gate. `results[forecaster][series]` are backtest results. Ships only if the
    candidate beats EVERY baseline on aggregate MAE (common support) AND its pooled coverage is
    within COVERAGE_TOL of nominal. Missing numbers fail closed. Per-series wins are reported
    (not gated) so a pooled win driven by one series is visible."""
    reasons: list[str] = []
    flat = {n: [r for rs in per.values() for r in rs] for n, per in results.items()}
    agg = common_support_mae({n: flat[n] for n in [candidate, *baselines]})
    cand = agg[candidate]
    if cand is None:
        reasons.append("no common-support origins with truth: MAE not comparable")
    else:
        for b in baselines:
            if agg[b] is None or not cand < agg[b]:  # type: ignore[operator]
                reasons.append(f"MAE {cand:.2f} d does not beat {b} ({agg[b]})")
    cov = summarize(flat[candidate]).coverage
    if cov is None:
        reasons.append("coverage n/a: candidate gave no intervals")
    elif abs(cov - NOMINAL_COVERAGE) > COVERAGE_TOL + 1e-9:
        reasons.append(f"coverage {cov:.3f} outside {NOMINAL_COVERAGE}+-{COVERAGE_TOL}")
    wins: dict[str, bool] = {}
    for s in results[candidate]:
        m = common_support_mae({n: results[n][s] for n in [candidate, *baselines]})
        wins[s] = m[candidate] is not None and all(
            m[b] is not None and m[candidate] < m[b]  # type: ignore[operator]
            for b in baselines
        )
    return Verdict(not reasons, reasons, wins)
