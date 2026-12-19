from __future__ import annotations

# Deterministic synthetic disks with known generating parameters. 4-hourly samples like the real
# store, 1 TB total. Each series owns its random.Random (no global RNG). The ground truth is the
# first crossing of the generated path itself, noise included (see backtest.first_crossing).
import random
from dataclasses import dataclass, field

from evals.forecast.series import DAY_S, Series

SEED = 42
GB = 1e9
TOTAL_BYTES = 1000 * GB
STEP_S = 4 * 3600.0
DAYS = 120
T0 = 1_797_000_000.0  # fixed epoch start (mid Dec 2026): output never depends on the wall clock


@dataclass(frozen=True)
class Spec:
    name: str
    start_gb: float
    rate_gb_day: float
    noise_gb: float
    n_bursts: int = 0
    burst_gb: float = 20.0
    cleanup_every_days: float = 0.0
    cleanup_gb: float = 0.0
    shift_day: float = 0.0
    shift_gb: float = 0.0
    notes: str = field(default="", compare=False)


SPECS: tuple[Spec, ...] = (
    Spec("steady_growth", 600, 3.5, 5, notes="crosses 90% near day 86"),
    Spec("steady_with_bursts", 600, 2.5, 5, n_bursts=4, notes="four +20 GB step downloads"),
    Spec("growth_weekly_cleanup", 650, 6.0, 5, cleanup_every_days=7, cleanup_gb=20),
    Spec("flat_noise", 750, 0.0, 8, notes="truth: never crosses"),
    Spec("level_shift", 640, 4.0, 5, shift_day=50, shift_gb=-120, notes="cleanup then regrowth"),
    Spec("noisy_high_variance", 600, 4.0, 20, notes="sd 20 GB, like the real C: (+-20 GB/day)"),
)


def generate(spec: Spec, seed: int = SEED) -> Series:
    """One series from `spec`. Burst days come from the series' own RNG, so the path is a pure
    function of (spec, seed)."""
    rng = random.Random(f"{seed}/{spec.name}")  # noqa: S311 -- simulation, not crypto; str seed is sha512-deterministic
    burst_days = sorted(rng.uniform(5, DAYS - 5) for _ in range(spec.n_bursts))
    ts: list[float] = []
    used: list[float] = []
    for i in range(DAYS * 6 + 1):
        day = i * STEP_S / DAY_S
        level = spec.start_gb + spec.rate_gb_day * day
        level += spec.burst_gb * sum(day >= b for b in burst_days)
        if spec.cleanup_every_days:
            level -= spec.cleanup_gb * int(day // spec.cleanup_every_days)
        if spec.shift_day and day >= spec.shift_day:
            level += spec.shift_gb
        level += rng.gauss(0.0, spec.noise_gb)
        ts.append(T0 + i * STEP_S)
        used.append(min(max(level, 0.0) * GB, TOTAL_BYTES))
    params: dict[str, object] = {k: v for k, v in vars(spec).items() if k != "notes"}
    params.update(
        seed=seed, total_gb=TOTAL_BYTES / GB, burst_days=[round(b, 2) for b in burst_days]
    )
    return Series(spec.name, tuple(ts), tuple(used), (TOTAL_BYTES,) * len(ts), "synthetic", params)


def all_synthetic(seed: int = SEED) -> list[Series]:
    return [generate(s, seed) for s in SPECS]
