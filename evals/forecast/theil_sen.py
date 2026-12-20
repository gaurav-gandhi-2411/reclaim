from __future__ import annotations

# An honest reference candidate, for documentation only (it is NOT shipped in src/): it shows
# what passing the gate takes, and what an ordinary robust forecaster scores. It must not be
# tuned on the held-out seeds; the only fitted numbers are the two interval ratios, which
# evaluate.calibrate_theil_sen takes from the calibration seeds. Like every candidate, this
# module must not import evals.forecast.synthetic (see gate.py).
#
# Method: Theil-Sen slope (median of all pairwise slopes) over the last 14 continuous days; level
# = median of (used - slope * dt) at the newest sample (robust to a single burst); days to the
# threshold = gap / slope; interval = point x [q10, q90] of the calibration seeds' truth / point.
import statistics

from evals.forecast.forecaster import Estimate, Forecast, Unclear
from evals.forecast.series import DAY_S, THRESHOLD_FRAC, History

WINDOW_DAYS = 14.0


def theil_sen_slope(t_days: list[float], used: list[float]) -> float | None:
    """Median of the pairwise slopes (bytes per day); None without two distinct times."""
    slopes = [
        (used[j] - used[i]) / (t_days[j] - t_days[i])
        for i in range(len(t_days))
        for j in range(i + 1, len(t_days))
        if t_days[j] > t_days[i]
    ]
    return statistics.median(slopes) if slopes else None


class TheilSenReference:
    name = "theil_sen_14d"

    def __init__(
        self,
        lo_ratio: float = 1.0,
        hi_ratio: float = 1.0,
        window_days: float = WINDOW_DAYS,
        threshold_frac: float = THRESHOLD_FRAC,
    ) -> None:
        # the interval must contain its own point whatever the calibration said
        self.lo_ratio, self.hi_ratio = min(lo_ratio, 1.0), max(hi_ratio, 1.0)
        self.window_days, self.frac = window_days, threshold_frac

    def forecast(self, history: History) -> Forecast:
        if history.is_stale():
            return Unclear("newest sample more than 12 h before the origin")
        if history.continuous_days() < self.window_days:
            return Unclear(f"continuous history shorter than {self.window_days:g} days")
        end = history.t[-1]
        cutoff = end - self.window_days * DAY_S
        idx = [i for i, t in enumerate(history.t) if t >= cutoff]
        td = [(history.t[i] - end) / DAY_S for i in idx]
        us = [history.used[i] for i in idx]
        slope = theil_sen_slope(td, us)
        if slope is None or slope <= 0:
            return Unclear("non-positive slope")
        level = statistics.median(u - slope * t for t, u in zip(td, us, strict=True))
        gap = history.total[-1] * self.frac - level
        if gap <= 0:
            return Estimate(0.0, 0.0, 0.0)
        p = gap / slope
        return Estimate(p, p * self.lo_ratio, p * self.hi_ratio)
