from __future__ import annotations

# Gap scenarios: the same synthetic disks, on a PC that is not always on. While it is off nothing
# is written and no snapshot is taken, so the disk stands still during a hole. For the regular
# patterns (nights, weekends) use is squeezed into the hours the PC is on, so the weekly rate stays
# the scenario's own; a 5-day hole is time lost. The off hours come from their own Random, so the
# disks themselves are the ones the gap-free harness scores.
import math
import random
from bisect import bisect_right
from dataclasses import dataclass

from evals.forecast import synthetic as syn
from evals.forecast.series import Series

HOUR = 3600.0
WAKE_H = (7.0, 10.0)  # nights off: switched on at a time in here, drawn per day...
ON_H = (12.0, 16.0)  # ...for this long
CATCH_UP_DELAY_H = (1 / 60, 1 / 6)  # the catch-up snapshot runs 1-10 minutes after wake or sign-in
MIN_INTERVAL_H = 3.5  # a snapshot is taken only when the last one is this old (the app: 3.0)


@dataclass(frozen=True)
class Pattern:
    name: str
    nights: bool = False
    weekends: bool = False
    hole_days: float = 0.0
    wake_h: tuple[float, float] = WAKE_H
    on_h: tuple[float, float] = ON_H

    @property
    def speed(self) -> float:
        """Days of use per day switched on, from the habits alone (a hole is not made up for)."""
        on = sum(self.on_h) / 2 / 24 if self.nights else 1.0
        duty = on * (5 / 7 if self.weekends else 1.0)
        return 1 / duty


PATTERNS = (
    Pattern("nights_off", nights=True),
    Pattern("weekends_off", weekends=True),
    Pattern("five_day_hole", hole_days=5.0),
    Pattern("laptop", nights=True, weekends=True, hole_days=5.0),
    # On for 2 to 3.4 hours at the same time every evening: shorter than MIN_INTERVAL_H, so one
    # snapshot a day, about 24 h after the last. 14 observed days are then only 15 snapshots.
    Pattern("one_a_day", nights=True, wake_h=(18.0, 18.2), on_h=(2.0, 3.4)),
)


def on_periods(p: Pattern, days: int, rng: random.Random) -> list[tuple[float, float]]:
    """The [start, end) hours, from day 0, during which the PC is on."""
    first_weekend = rng.randrange(7)
    h0 = rng.uniform(0.25, 0.65) * days * 24.0 if p.hole_days else math.inf
    h1 = h0 + p.hole_days * 24.0
    out: list[tuple[float, float]] = []
    for d in range(days):
        if p.weekends and (d - first_weekend) % 7 < 2:
            continue
        a, b = d * 24.0, (d + 1) * 24.0
        if p.nights:
            a += rng.uniform(*p.wake_h)
            b = min(a + rng.uniform(*p.on_h), b)
        for x, y in ((a, min(b, h0)), (max(a, h1), b)):
            if y <= x:
                continue
            if out and x <= out[-1][1]:
                out[-1] = (out[-1][0], y)
            else:
                out.append((x, y))
    return out


@dataclass(frozen=True)
class GapSeries:
    series: Series
    on: tuple[tuple[float, float], ...]  # epoch seconds

    def is_on(self, t: float) -> bool:
        """Switched on, and past the minutes in which the catch-up snapshot is taken: the app
        makes a forecast after a snapshot, never in the moments before the first one."""
        i = bisect_right(self.on, (t, math.inf)) - 1
        return i >= 0 and self.on[i][0] + CATCH_UP_DELAY_H[1] * HOUR <= t < self.on[i][1]


def generate(spec: syn.Spec, seed: int, p: Pattern, catch_up: bool = True) -> GapSeries:
    disk = syn.draw(spec, seed)
    rng = random.Random(f"{seed}/{spec.name}/{p.name}/gaps")  # noqa: S311 -- simulation, not crypto
    on = on_periods(p, syn.DAYS, rng)
    ts: list[float] = []
    used: list[float] = []
    hours_on, last = 0.0, -math.inf
    for a, b in on:
        grid = range(math.ceil(a / 4), math.ceil(b / 4))
        times = [4.0 * i + rng.uniform(-1, 1) * syn.JITTER_S / HOUR for i in grid]
        if catch_up:
            times.append(a + rng.uniform(*CATCH_UP_DELAY_H))
        for h in sorted(times):
            if not a <= h < b or h - last < MIN_INTERVAL_H or rng.random() < syn.P_MISSING:
                continue
            last = h
            level = disk.level((hours_on + h - a) * p.speed / 24.0)
            level += rng.gauss(0.0, spec.noise_frac)
            if h / 24.0 >= disk.crop_days:
                ts.append(disk.t0 + h * HOUR)
                used.append(min(max(level, 0.0), 1.0) * disk.total)
        hours_on += b - a
    params: dict[str, object] = {"seed": seed, "pattern": p.name, "catch_up": catch_up}
    total = (disk.total,) * len(ts)
    s = Series(f"{spec.name}+{p.name}", tuple(ts), tuple(used), total, "synthetic", params)
    return GapSeries(s, tuple((disk.t0 + a * HOUR, disk.t0 + b * HOUR) for a, b in on))
