from __future__ import annotations

# The pluggable interface a candidate forecaster implements, plus the two spec baselines.
from dataclasses import dataclass
from typing import Protocol

from evals.forecast.series import DAY_S, THRESHOLD_FRAC, Series

MIN_HISTORY_DAYS = 7.0


@dataclass(frozen=True)
class Unclear:
    """ "Growth unclear": the data does not support a forecast. Never scored as an error."""

    reason: str


@dataclass(frozen=True)
class Estimate:
    """Days until the threshold is crossed. lo/hi are the nominal-80% interval; None means the
    forecaster gives no interval (baselines), so coverage is n/a for it, never faked."""

    point_days: float
    lo_days: float | None = None
    hi_days: float | None = None


Forecast = Unclear | Estimate


class Forecaster(Protocol):
    name: str

    def forecast(self, history: Series) -> Forecast: ...


def _days_to_threshold(history: Series, slope_per_day: float, frac: float) -> Forecast:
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

    def forecast(self, history: Series) -> Forecast:
        if history.span_days() < MIN_HISTORY_DAYS:
            return Unclear("history shorter than 7 days")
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
    """Baseline (b): (used_now - used_7d_ago) / 7 per day, where used_7d_ago is the latest
    sample at or before now - 7 days."""

    name = "baseline_delta_7d"

    def __init__(self, threshold_frac: float = THRESHOLD_FRAC) -> None:
        self.frac = threshold_frac

    def forecast(self, history: Series) -> Forecast:
        if history.span_days() < MIN_HISTORY_DAYS:
            return Unclear("history shorter than 7 days")
        past = history.upto(history.t[-1] - MIN_HISTORY_DAYS * DAY_S)
        slope = (history.used[-1] - past.used[-1]) / MIN_HISTORY_DAYS
        return _days_to_threshold(history, slope, self.frac)
