from __future__ import annotations

# Data model for the days-to-full forecast eval (roadmap Phase 2b): a series of (time, used,
# total) samples plus the real-snapshot loader. Pure stdlib; nothing here touches src/reclaim.
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

DAY_S = 86400.0
THRESHOLD_FRAC = 0.90  # "C: reaches 90%": the parameter every function takes, never a literal


MAX_GAP_S = 12 * 3600.0  # the newest sample may be at most this old at the origin (staleness)
# A longer hole between consecutive samples ends a continuous stretch. 12.5 h, not 12: two dropped
# samples on a 4 h cadence leave a 12 h gap that sampling jitter (+-10 min each) stretches to
# 12 h 20 min at worst, and that routine loss must not break continuity (review 3 L1).
MAX_CONTINUITY_GAP_S = 12.5 * 3600.0


@dataclass(frozen=True)
class History:
    """All a forecaster may see at an origin: samples with t <= origin and nothing else.

    Deliberately NOT a Series: no generator `params` and no series `name` (both identify the
    synthetic series and let a candidate read the answer). `key` is an opaque label chosen by the
    backtest caller, only there so a stateful forecaster can tell histories apart."""

    key: str
    as_of: float  # the origin: the moment the forecast is asked for (>= every t)
    t: tuple[float, ...]
    used: tuple[float, ...]
    total: tuple[float, ...]

    def __len__(self) -> int:
        return len(self.t)

    def upto(self, origin: float) -> History:
        """The sub-history with t <= origin (and as_of = origin)."""
        n = bisect_right(self.t, origin)
        return History(self.key, origin, self.t[:n], self.used[:n], self.total[:n])

    def is_stale(self, max_gap_s: float = MAX_GAP_S) -> bool:
        """True when there is no sample or the newest one is more than max_gap_s before `as_of`.
        A forecast anchored on such a sample answers a question about a disk state that is a day,
        or a month, old (a 29-day hole in the data once gave 25-day-old anchors full marks), so
        every forecaster, baselines and candidates alike, must return Unclear when this holds."""
        return not self.t or self.as_of - self.t[-1] > max_gap_s

    def continuous_days(self, max_gap_s: float = MAX_CONTINUITY_GAP_S) -> float:
        """Length in days of the trailing stretch (ending at the last sample) whose consecutive
        samples are all <= max_gap_s apart. A long calendar span with holes does not count."""
        if not self.t:
            return 0.0
        start = len(self.t) - 1
        while start > 0 and self.t[start] - self.t[start - 1] <= max_gap_s:
            start -= 1
        return (self.t[-1] - self.t[start]) / DAY_S


@dataclass(frozen=True)
class Series:
    """Time-ordered samples. `t` is epoch seconds, `used`/`total` are bytes."""

    name: str
    t: tuple[float, ...]
    used: tuple[float, ...]
    total: tuple[float, ...]
    kind: str = "synthetic"  # "synthetic" | "real"
    params: dict[str, object] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        if not (len(self.t) == len(self.used) == len(self.total)):
            raise ValueError("t, used and total must have the same length")
        if any(b < a for a, b in zip(self.t, self.t[1:], strict=False)):
            raise ValueError("timestamps must be non-decreasing")

    def __len__(self) -> int:
        return len(self.t)

    def upto(self, origin: float, key: str = "series") -> History:
        """The history visible at `origin`: samples with t <= origin only, stripped of the
        series' name and params (see History)."""
        n = bisect_right(self.t, origin)
        return History(key, origin, self.t[:n], self.used[:n], self.total[:n])

    def span_days(self) -> float:
        return (self.t[-1] - self.t[0]) / DAY_S if self.t else 0.0


def threshold_bytes(total: float, frac: float = THRESHOLD_FRAC) -> float:
    return total * frac


def load_real_series(db_path: Path, drive: str = "C:\\") -> Series:
    """Reads one volume's used/total history from a growth.sqlite3, strictly read-only.

    `db_path` is required (no default: this must never silently pick the real profile). Rows are
    filtered on `sizes.partial = 0`, NOT on `snapshots.complete`: volume figures come from the OS
    and the real store has complete=0 on every snapshot (the scan budget flag, unrelated to them).
    """
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        rows = conn.execute(
            "SELECT s.taken_at, u.bytes, t.bytes FROM snapshots s "
            "JOIN keys ku ON ku.kind = 'volume' AND ku.path = ? "
            "JOIN sizes u ON u.snapshot_id = s.id AND u.key_id = ku.id AND u.partial = 0 "
            "JOIN keys kt ON kt.kind = 'volume_total' AND kt.path = ? "
            "JOIN sizes t ON t.snapshot_id = s.id AND t.key_id = kt.id AND t.partial = 0 "
            "ORDER BY s.taken_at",
            (drive, f"{drive}|total"),
        ).fetchall()
    finally:
        conn.close()
    return Series(
        f"real:{drive}",
        tuple(float(r[0]) for r in rows),
        tuple(float(r[1]) for r in rows),
        tuple(float(r[2]) for r in rows),
        kind="real",
        params={"source": db_path.name, "drive": drive},
    )
