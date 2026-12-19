from __future__ import annotations

# Rolling-origin backtest. At each origin the forecaster sees only samples with t <= origin;
# ground truth is the first observed crossing after it, right-censored when none occurs.
from dataclasses import dataclass

from evals.forecast.forecaster import Forecast, Forecaster
from evals.forecast.series import DAY_S, THRESHOLD_FRAC, Series

STEP_S = DAY_S  # origins every 24 h
MIN_HISTORY_DAYS = 7.0
HORIZON_DAYS = 90.0


@dataclass(frozen=True)
class OriginResult:
    series: str
    origin_t: float
    forecast: Forecast
    truth_days: float | None  # None = censored (no crossing inside the window)
    window_days: float  # how far past the origin the truth could be observed (<= horizon)


def first_crossing(series: Series, after_t: float, frac: float) -> float | None:
    """Time of the first sample strictly after `after_t` with used >= frac * total."""
    for t, u, tot in zip(series.t, series.used, series.total, strict=True):
        if t > after_t and u >= tot * frac:
            return t
    return None


def backtest(
    series: Series,
    forecaster: Forecaster,
    *,
    threshold_frac: float = THRESHOLD_FRAC,
    min_history_days: float = MIN_HISTORY_DAYS,
    horizon_days: float = HORIZON_DAYS,
    history_key: str = "series",
) -> list[OriginResult]:
    """Origins start at t0 + min_history_days and step 24 h until the series' FIRST crossing (or
    its last sample if it never crosses). Nothing after the first crossing is an origin: once
    the disk has been full, "days until it fills" is no longer the question being asked, and
    re-dips would otherwise add origins whose truth is a second, unrelated crossing.

    The forecaster gets a History (t/used/total + the opaque `history_key`), never the Series."""
    if not series.t:
        return []
    first = first_crossing(series, float("-inf"), threshold_frac)
    end = series.t[-1] if first is None else first
    out: list[OriginResult] = []
    origin = series.t[0] + min_history_days * DAY_S
    while origin < end:
        history = series.upto(origin, history_key)
        if history.t and history.t[-1] > origin:
            raise AssertionError("future sample leaked into the forecaster's history")
        window = min(horizon_days, (series.t[-1] - origin) / DAY_S)
        truth = None if first is None else (first - origin) / DAY_S
        if truth is not None and truth > horizon_days:
            truth = None  # beyond the cap: censored at the horizon
        out.append(OriginResult(series.name, origin, forecaster.forecast(history), truth, window))
        origin += STEP_S
    return out
