from __future__ import annotations

import itertools
import math

# The gap-tolerant candidate. A laptop sleeps, is switched off at night and stays in a bag at the
# weekend, so a rule that wants 7-14 days without a hole means most people never get a forecast.
#
# Input: the time-weighted differences between whatever snapshots exist. Every pair of snapshots in
# the window gives a rate (bytes per calendar day) and counts by the time between the two, so a hole
# is simply a long pair; the rate is the weighted median. Instead of continuous days it asks for a
# minimum of OBSERVED days and of snapshots. Calendar days are the right clock: "full in N days" is
# a date, and days switched off are part of how this machine is used.
#
# Like every candidate, this module must not import the generator (see gate.py).
import statistics
from dataclasses import dataclass

from evals.forecast.forecaster import Estimate, Forecast, Unclear
from evals.forecast.series import DAY_S, THRESHOLD_FRAC, History

# Two snapshots about a day apart still say what happened that day. A longer hole counts as nothing
# observed: Friday evening to Monday morning adds a long pair, not three observed days.
MAX_OBSERVED_GAP_S = 24.5 * 3600.0
MIN_OBSERVED_DAYS = 7.0  # as much evidence as the baselines want, holes allowed
MIN_SNAPSHOTS = 20  # about 3 a day over 7 days; a PC that is on 12 h a day gets 3 to 4
WINDOW_OBSERVED_DAYS = 14.0  # as much observed time as the 14-day reference uses...
MAX_WINDOW_DAYS = 28.0  # ...but nothing older than this: a month-old rate is another rate


def observed_days(t: tuple[float, ...], max_gap_s: float = MAX_OBSERVED_GAP_S) -> float:
    """Days covered by consecutive snapshots at most `max_gap_s` apart; longer holes add nothing."""
    return sum(b - a for a, b in itertools.pairwise(t) if b - a <= max_gap_s) / DAY_S


def window_start(t: tuple[float, ...]) -> int:
    """Index of the oldest snapshot used: back until WINDOW_OBSERVED_DAYS are observed AND there are
    MIN_SNAPSHOTS, over at most MAX_WINDOW_DAYS of calendar time. Stopping at the days alone left
    a PC with one snapshot a day at 15 snapshots, so it never got a forecast."""
    i, seen, oldest = len(t) - 1, 0.0, t[-1] - MAX_WINDOW_DAYS * DAY_S
    while (
        i > 0
        and t[i - 1] >= oldest
        and (seen < WINDOW_OBSERVED_DAYS * DAY_S or len(t) - i < MIN_SNAPSHOTS)
    ):
        gap = t[i] - t[i - 1]
        seen += gap if gap <= MAX_OBSERVED_GAP_S else 0.0
        i -= 1
    return i


def weighted_median(pairs: list[tuple[float, float]]) -> float:
    """Median of (value, weight) pairs: the value at which half of the weight is reached."""
    ordered = sorted(pairs)
    half, seen = sum(w for _, w in ordered) / 2, 0.0
    for value, weight in ordered:
        seen += weight
        if seen >= half:
            return value
    return ordered[-1][0]


def not_ready(history: History) -> Unclear | None:
    """Why there is too little to go on, or None. Shared with the gap-tolerant baselines."""
    if history.is_stale():
        return Unclear("newest sample more than 12 h before the origin")
    t = history.t[window_start(history.t) :]
    observed = observed_days(t)
    if observed < MIN_OBSERVED_DAYS:
        return Unclear(f"{observed:.1f} observed days, needs {MIN_OBSERVED_DAYS:g}")
    if len(t) < MIN_SNAPSHOTS:
        return Unclear(f"{len(t)} snapshots, needs {MIN_SNAPSHOTS}")
    return None


@dataclass(frozen=True)
class Fit:
    slope: float  # bytes per calendar day
    level: float  # bytes at the newest snapshot, robust to one odd snapshot


def _slope(td: list[float], used: list[float], within: float = math.inf) -> float:
    """Over the pairs at most `within` days apart; over all of them when there is none."""
    rates = [
        ((used[b] - used[a]) / (td[b] - td[a]), td[b] - td[a])
        for a in range(len(td))
        for b in range(a + 1, len(td))
        if td[b] > td[a]
    ]
    return weighted_median([r for r in rates if r[1] <= within] or rates)


def _level(td: list[float], used: list[float], slope: float) -> float:
    return statistics.median(u - slope * x for x, u in zip(td, used, strict=True))


def fit(history: History) -> Fit:
    i = window_start(history.t)
    end = history.t[-1]
    td = [(x - end) / DAY_S for x in history.t[i:]]
    used = list(history.used[i:])
    slope = _slope(td, used)
    return Fit(slope, _level(td, used, slope))


# A one-time jump (a big download, a cleanup) is an event, not a pace.
EVENT_MIN_SIDE = 3  # snapshots needed on each side before a jump is called one
EVENT_SIDE = 12  # and at most this many are averaged...
# ...from at most this long: twelve daily snapshots are twelve days, in which a noisy disk drifts
# enough to look like a jump. Twelve four-hourly ones span 1.83 days, three daily ones 2.0: with
# one snapshot a day no jump is ever called.
EVENT_SIDE_DAYS = 1.9
EVENT_PACE_DAYS = 2.0  # the pace a jump is measured against comes from pairs this close
EVENT_MIN_Z = 6.0  # the jump in standard errors of those two averages
# Of the disk. On 40 development seeds and four patterns, false alerts were 8.8% without this rule,
# and 8.5%, 8.5% and 8.0% with 1%, 3% and 5%; missed: 157, then 147, 146, 146 of 800 (ADR-0056).
EVENT_MIN_FRAC = 0.05
HABIT_EVENTS = 2  # as many jumps the same way are a habit (a weekly cleanup): part of the pace


@dataclass(frozen=True)
class Event:
    index: int  # first snapshot after the jump
    size: float  # bytes, signed


def _sides(td: list[float]) -> list[tuple[int, int, int]]:
    """(a, k, b): a jump just before snapshot k is judged by snapshots a..k-1 against k..b-1."""
    out = []
    for k in range(EVENT_MIN_SIDE, len(td) - EVENT_MIN_SIDE + 1):
        before = [
            j for j in range(max(0, k - EVENT_SIDE), k) if td[k - 1] - td[j] <= EVENT_SIDE_DAYS
        ]
        after = [
            j for j in range(k, min(len(td), k + EVENT_SIDE)) if td[j] - td[k] <= EVENT_SIDE_DAYS
        ]
        if min(len(before), len(after)) >= EVENT_MIN_SIDE:
            out.append((before[0], k, after[-1] + 1))
    return out


def find_events(td: list[float], used: list[float], total: float) -> list[Event]:
    """The jumps in a series, largest first. Each is taken out before the next is looked for."""
    if len(td) < 2 * EVENT_MIN_SIDE:
        return []
    # From short pairs only: a jump is in few of them, but in half of the long ones, and a pace
    # that holds part of the jump would hide that part.
    slope = _slope(td, used, EVENT_PACE_DAYS)
    flat = [u - slope * x for x, u in zip(td, used, strict=True)]
    steps = [abs(b - a) for a, b in itertools.pairwise(flat)]
    noise = statistics.median(steps) / 0.6745 / 2**0.5
    sides = _sides(td)
    out: list[Event] = []
    while len(out) < len(td) // EVENT_SIDE + 1:
        best = Event(0, 0.0)
        best_z = 0.0
        for a, k, b in sides:
            before, after = flat[a:k], flat[k:b]
            size = statistics.median(after) - statistics.median(before)
            error = noise * (1 / len(before) + 1 / len(after)) ** 0.5
            z = abs(size) / error if error else abs(size)
            if z > best_z:
                best, best_z = Event(k, size), z
        if best_z < EVENT_MIN_Z or abs(best.size) < EVENT_MIN_FRAC * total:
            break
        out.append(best)
        flat = [u - best.size if j >= best.index else u for j, u in enumerate(flat)]
    return out


def fit_without_events(history: History) -> Fit:
    """`fit`, with one-time jumps taken out of the pace. The level stays today's: what a download
    added is still on the disk, it is only not expected again."""
    i = window_start(history.t)
    end = history.t[-1]
    # Habits are looked for as far back as anything is used, not only in the window.
    j = next(k for k, x in enumerate(history.t) if x >= end - MAX_WINDOW_DAYS * DAY_S)
    td = [(x - end) / DAY_S for x in history.t[j:]]
    used = list(history.used[j:])
    events = find_events(td, used, history.total[-1])
    for sign in (1, -1):
        same_way = [e for e in events if e.size * sign > 0]
        if len(same_way) >= HABIT_EVENTS:
            continue
        for e in same_way:
            used = [u + e.size if k < e.index else u for k, u in enumerate(used)]
    td, used = td[i - j :], used[i - j :]
    slope = _slope(td, used)
    return Fit(slope, _level(td, used, slope))


class GapTolerantTheilSen:
    name = "theil_sen_gaps"

    def __init__(
        self,
        lo_ratio: float = 1.0,
        hi_ratio: float = 1.0,
        threshold_frac: float = THRESHOLD_FRAC,
        alert_ratio: float = 1.0,
        events: bool = True,
    ) -> None:
        # the interval must contain its own point whatever the calibration said
        self.lo_ratio, self.hi_ratio = min(lo_ratio, 1.0), max(hi_ratio, 1.0)
        self.frac = threshold_frac
        # A low quantile of truth / point from the calibration seeds: the alert goes by "it could
        # be this soon", the dashboard by the point. Never later than the point.
        self.alert_ratio = min(alert_ratio, 1.0)
        # False is the second round's rule, kept to measure what leaving events out changes
        self.fit = fit_without_events if events else fit

    def forecast(self, history: History) -> Forecast:
        if (why := not_ready(history)) is not None:
            return why
        f = self.fit(history)
        if f.slope <= 0:
            return Unclear("non-positive slope")
        gap = history.total[-1] * self.frac - f.level
        if gap <= 0:
            return Estimate(0.0, 0.0, 0.0, 0.0)
        p = gap / f.slope
        return Estimate(p, p * self.lo_ratio, p * self.hi_ratio, p * self.alert_ratio)


def _extrapolate(history: History, slope: float, frac: float) -> Forecast:
    if slope <= 0:
        return Unclear("non-positive slope")
    return Estimate(max(history.total[-1] * frac - history.used[-1], 0.0) / slope)


class LinearTrendGaps:
    """Baseline (a)'s arithmetic (OLS over the last 7 calendar days) behind the relaxed rule."""

    name = "baseline_linear_7d_gaps"

    def __init__(self, threshold_frac: float = THRESHOLD_FRAC) -> None:
        self.frac = threshold_frac

    def forecast(self, history: History) -> Forecast:
        if (why := not_ready(history)) is not None:
            return why
        cutoff = history.t[-1] - 7 * DAY_S
        pts = [(t, u) for t, u in zip(history.t, history.used, strict=True) if t >= cutoff]
        mt = statistics.fmean(t for t, _ in pts)
        mu = statistics.fmean(u for _, u in pts)
        sxx = sum((t - mt) ** 2 for t, _ in pts)
        if sxx == 0:
            return Unclear("no time spread in the last 7 days")
        slope = sum((t - mt) * (u - mu) for t, u in pts) / sxx * DAY_S
        return _extrapolate(history, slope, self.frac)


class LastWeekDeltaGaps:
    """Baseline (b)'s arithmetic (latest sample at least 7 days old) behind the relaxed rule."""

    name = "baseline_delta_7d_gaps"

    def __init__(self, threshold_frac: float = THRESHOLD_FRAC) -> None:
        self.frac = threshold_frac

    def forecast(self, history: History) -> Forecast:
        if (why := not_ready(history)) is not None:
            return why
        past = history.upto(history.t[-1] - 7 * DAY_S)
        if not past.t:
            return Unclear("no sample 7 days ago")
        elapsed = (history.t[-1] - past.t[-1]) / DAY_S
        return _extrapolate(history, (history.used[-1] - past.used[-1]) / elapsed, self.frac)
