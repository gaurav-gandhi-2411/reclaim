from __future__ import annotations

# The pluggable interface a candidate forecaster implements, plus the two spec baselines.
from dataclasses import dataclass
from typing import Protocol

from evals.forecast.series import DAY_S, THRESHOLD_FRAC, History

MIN_HISTORY_DAYS = 7.0


@dataclass(frozen=True)
class Unclear:
    """ "Growth unclear": the data does not support a forecast. Never scored as an error."""

    reason: str


@dataclass(frozen=True)
class Estimate:
    """Days until the threshold is crossed. lo/hi are the nominal-80% interval; None means the
    forecaster gives no interval (baselines), so coverage is n/a for it, never faked.

    `alert_days` is the figure the alert rule compares with its limit, for a forecaster that wants
    to warn on a cautious figure instead of its best guess; None means the point. What counts as a
    missed or a false alert does not depend on it."""

    point_days: float
    lo_days: float | None = None
    hi_days: float | None = None
    alert_days: float | None = None


Forecast = Unclear | Estimate


class Forecaster(Protocol):
    """Contract: return Unclear when `history.is_stale()` (newest sample > 12 h before
    `history.as_of`); the baselines do, and a candidate that answers from an old anchor is
    answering about a disk that no longer exists. Candidates must also not import
    `evals.forecast.synthetic` (see gate.py)."""

    name: str

    def forecast(self, history: History) -> Forecast: ...


def _days_to_threshold(history: History, slope_per_day: float, frac: float) -> Forecast:
    if slope_per_day <= 0:
        return Unclear("non-positive slope")
    gap = history.total[-1] * frac - history.used[-1]
    return Estimate(max(gap, 0.0) / slope_per_day)


class LinearTrend7d:
    """Baseline (a): OLS slope over the points of the last 7 days, extrapolated from the last
    observed `used` (not the fitted value, so the two baselines share one anchor)."""

    name = "baseline_linear_7d"

    def __init__(self, threshold_frac: float = THRESHOLD_FRAC) -> None:
        self.frac = threshold_frac

    def forecast(self, history: History) -> Forecast:
        if history.is_stale():
            return Unclear("newest sample more than 12 h before the origin")
        if history.continuous_days() < MIN_HISTORY_DAYS:
            return Unclear("continuous history shorter than 7 days")
        cutoff = history.t[-1] - MIN_HISTORY_DAYS * DAY_S
        pts = [(t, u) for t, u in zip(history.t, history.used, strict=True) if t >= cutoff]
        n = len(pts)
        if n < 2:
            return Unclear("fewer than 2 points in the last 7 days")
        mt = sum(t for t, _ in pts) / n
        mu = sum(u for _, u in pts) / n
        sxx = sum((t - mt) ** 2 for t, _ in pts)
        if sxx == 0:
            return Unclear("no time spread in the last 7 days")
        slope = sum((t - mt) * (u - mu) for t, u in pts) / sxx * DAY_S
        return _days_to_threshold(history, slope, self.frac)


class LastWeekDelta:
    """Baseline (b): (used_now - used_7d_ago) per day, where used_7d_ago is the latest sample at
    or before now - 7 days, divided by the ACTUAL time between those two samples (not a fixed 7).

    The continuity requirement (consecutive samples <= 12.5 h apart for >= 7 days) implies the
    anchor sample is at most 7.55 d old and the window has no gap > 12.5 h, so the "anchor older
    than 8 d / gap > 12.5 h => Unclear" rules are enforced by that one check."""

    name = "baseline_delta_7d"

    def __init__(self, threshold_frac: float = THRESHOLD_FRAC) -> None:
        self.frac = threshold_frac

    def forecast(self, history: History) -> Forecast:
        if history.is_stale():
            return Unclear("newest sample more than 12 h before the origin")
        if history.continuous_days() < MIN_HISTORY_DAYS:
            return Unclear("continuous history shorter than 7 days")
        past = history.upto(history.t[-1] - MIN_HISTORY_DAYS * DAY_S)
        elapsed_days = (history.t[-1] - past.t[-1]) / DAY_S
        slope = (history.used[-1] - past.used[-1]) / elapsed_days
        return _days_to_threshold(history, slope, self.frac)
