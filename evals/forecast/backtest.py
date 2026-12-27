from __future__ import annotations

# Rolling-origin backtest. At each origin the forecaster sees only samples with t <= origin;
# ground truth is the first observed crossing after it, right-censored when none occurs.
from collections.abc import Iterator
from dataclasses import dataclass

from evals.forecast.forecaster import Forecast, Forecaster
from evals.forecast.series import DAY_S, THRESHOLD_FRAC, Series

STEP_S = DAY_S  # origins every 24 h
AFTER_SNAPSHOT_STEP_S = 23 * 3600.0  # one a day, though a daily snapshot's time varies a little
MIN_HISTORY_DAYS = 7.0
HORIZON_DAYS = 90.0


@dataclass(frozen=True)
class OriginResult:
    series: str
    origin_t: float
    forecast: Forecast
    truth_days: float | None  # None = censored (no crossing inside the window)
    window_days: float  # how far past the origin the truth could be observed (<= horizon)
    history_days: float = 0.0  # from the first snapshot to the origin


def first_crossing(series: Series, after_t: float, frac: float) -> float | None:
    """Time of the first sample strictly after `after_t` with used >= frac * total."""
    for t, u, tot in zip(series.t, series.used, series.total, strict=True):
        if t > after_t and u >= tot * frac:
            return t
    return None


def _origins(series: Series, start: float, end: float, after_snapshot: bool) -> Iterator[float]:
    if not after_snapshot:
        while start < end:
            yield start
            start += STEP_S
        return
    for t in series.t:
        if start <= t < end:
            yield t
            start = t + AFTER_SNAPSHOT_STEP_S


def backtest(
    series: Series,
    forecaster: Forecaster,
    *,
    threshold_frac: float = THRESHOLD_FRAC,
    min_history_days: float = MIN_HISTORY_DAYS,
    horizon_days: float = HORIZON_DAYS,
    history_key: str = "series",
    after_snapshot: bool = False,
) -> list[OriginResult]:
    """Origins start at t0 + min_history_days and step 24 h until the series' FIRST crossing (or
    its last sample if it never crosses). Nothing after the first crossing is an origin: once
    the disk has been full, "days until it fills" is no longer the question being asked, and
    re-dips would otherwise add origins whose truth is a second, unrelated crossing.

    With `after_snapshot` an origin is the moment of a snapshot, about one a day. That is when the
    app asks; on a PC that is not always on, a fixed hour can fall into the time it is off.

    The forecaster gets a History (t/used/total + the opaque `history_key`), never the Series."""
    if not series.t:
        return []
    first = first_crossing(series, float("-inf"), threshold_frac)
    end = series.t[-1] if first is None else first
    out: list[OriginResult] = []
    start = series.t[0] + min_history_days * DAY_S
    for origin in _origins(series, start, end, after_snapshot):
        history = series.upto(origin, history_key)
        if history.t and history.t[-1] > origin:
            raise AssertionError("future sample leaked into the forecaster's history")
        window = min(horizon_days, (series.t[-1] - origin) / DAY_S)
        truth = None if first is None else (first - origin) / DAY_S
        if truth is not None and truth > horizon_days:
            truth = None  # beyond the cap: censored at the horizon
        age = (origin - series.t[0]) / DAY_S
        answer = forecaster.forecast(history)
        out.append(OriginResult(series.name, origin, answer, truth, window, age))
    return out
