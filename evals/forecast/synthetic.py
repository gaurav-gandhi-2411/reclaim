from __future__ import annotations

# Deterministic synthetic disks with known generating parameters, randomised per (seed, name) so
# no candidate can memorise one committed set: every series draws its own start time, disk size
# (256 GB - 4 TB, log-uniform), starting fill, sampling jitter (+-10 min around a 4 h cadence) and
# occasional missing samples. Each series owns its random.Random (no global RNG), so a path is a
# pure function of (spec, seed). The ground truth is the first crossing of the generated path
# itself, noise included (see backtest.first_crossing).
#
# Layout randomisation (review 3 H1). The scenario timeline is not the same for every seed: the
# level shift lands on day 30-70 instead of always day 50, the weekly cleanups run at a random
# phase, and a random prefix of 3-28 days is cropped off every series, so a candidate that
# indexes "days since the first sample" (or keys on t[0]) learns nothing about the scenario. The
# layout draws come from their own Random so they do not disturb the noise stream.
#
# Seed roles. SEED is the base seed of the committed report. The ship gate never scores a single
# seed: it scores N_HELD_OUT seeds derived from a base seed chosen at gate time (derive_seeds),
# and calibrates its reference interval on CALIBRATION_SEEDS, which are disjoint from every
# held-out set (the gate refuses an overlap). N_HELD_OUT is 100: at 20 seeds the false-alert
# rates the gate caps are driven by about 20 series per scenario and a verdict flipped with the
# base seed (review 3 B1).
import hashlib
import math
import random
from dataclasses import dataclass, field

from evals.forecast.series import DAY_S, Series

SEED = 42
N_HELD_OUT = 100  # held-out seeds a gate verdict is computed over (see header)
N_CALIBRATION = 10
GB = 1e9
MIN_TOTAL_GB = 256.0
MAX_TOTAL_GB = 4096.0
STEP_S = 4 * 3600.0
JITTER_S = 600.0  # sample times wobble +-10 min around the 4 h grid
P_MISSING = 0.01  # a sample is dropped with this probability; 3 in a row break continuity
START_JITTER = 0.05  # starting fill moves +-5 points around the scenario's nominal fill
DAYS = 120
SHIFT_DAY_SCALE = (0.6, 1.4)  # level_shift lands on day 30-70 (nominal 50)
CROP_MIN_DAYS = 3.0  # a random prefix of this many days...
CROP_MAX_DAYS = 28.0  # ...to this many is cropped off every series (review 3 H1)
T0_MIN = 1_767_225_600.0  # 2026-01-01; start times are drawn from the 2 years after it


@dataclass(frozen=True)
class Spec:
    """One scenario, in fractions of the disk so it scales with the drawn size."""

    name: str
    start_frac: float  # nominal starting fill; the drawn start is within +-START_JITTER of it
    rate_frac_day: float
    noise_frac: float
    n_bursts: int = 0
    burst_frac: float = 0.02
    cleanup_every_days: float = 0.0
    cleanup_frac: float = 0.0
    shift_day: float = 0.0
    shift_frac: float = 0.0
    notes: str = field(default="", compare=False)


SPECS: tuple[Spec, ...] = (
    Spec(
        "steady_growth", 0.60, 0.0035, 0.005, notes="crosses 90% near day 86 of the uncropped path"
    ),
    Spec("steady_with_bursts", 0.60, 0.0025, 0.005, n_bursts=4, notes="four +2% step downloads"),
    Spec("growth_weekly_cleanup", 0.65, 0.006, 0.005, cleanup_every_days=7, cleanup_frac=0.02),
    Spec("flat_noise", 0.75, 0.0, 0.008, notes="truth: never crosses"),
    Spec(
        "level_shift", 0.64, 0.004, 0.005, shift_day=50, shift_frac=-0.12, notes="cleanup, regrowth"
    ),
    Spec("noisy_high_variance", 0.60, 0.004, 0.02, notes="sd 2% of the disk, like the real C:"),
)


def derive_seeds(base_seed: int, n: int = N_HELD_OUT, label: str = "held-out") -> tuple[int, ...]:
    """`n` distinct 48-bit seeds derived from (label, base_seed) by hashing. Held-out sets for
    different base seeds are (with overwhelming probability) disjoint, and none contains the
    base seed itself, so a table built from `generate(spec, base_seed)` never matches."""
    return tuple(
        int.from_bytes(hashlib.sha256(f"{label}/{base_seed}/{i}".encode()).digest()[:6], "big")
        for i in range(n)
    )


CALIBRATION_SEEDS = derive_seeds(0, N_CALIBRATION, "calibration")


@dataclass(frozen=True)
class Disk:
    """What one (spec, seed) draws before any sample is taken."""

    spec: Spec
    total: float
    t0: float
    start: float
    burst_days: tuple[float, ...]
    shift_day: float
    cleanup_phase: float
    crop_days: float

    def level(self, day: float) -> float:
        """The noise-free fill (fraction of the disk) after `day` days of use."""
        spec = self.spec
        level = self.start + spec.rate_frac_day * day
        level += spec.burst_frac * sum(day >= b for b in self.burst_days)
        if spec.cleanup_every_days:
            level -= spec.cleanup_frac * int((day + self.cleanup_phase) // spec.cleanup_every_days)
        if self.shift_day and day >= self.shift_day:
            level += spec.shift_frac
        return level


def _rng(spec: Spec, seed: int) -> random.Random:
    return random.Random(f"{seed}/{spec.name}")  # noqa: S311 -- simulation, not crypto; str seed is sha512-deterministic


def _draw(spec: Spec, seed: int, rng: random.Random) -> Disk:
    total = round(math.exp(rng.uniform(math.log(MIN_TOTAL_GB), math.log(MAX_TOTAL_GB)))) * GB
    t0 = T0_MIN + rng.uniform(0.0, 2 * 365 * DAY_S)
    start = min(max(spec.start_frac + rng.uniform(-START_JITTER, START_JITTER), 0.05), 0.85)
    burst_days = tuple(sorted(rng.uniform(5, DAYS - 5) for _ in range(spec.n_bursts)))
    layout = random.Random(f"{seed}/{spec.name}/layout")  # noqa: S311 -- simulation, not crypto
    shift_scale = layout.uniform(*SHIFT_DAY_SCALE)
    cleanup_phase = layout.uniform(0.0, spec.cleanup_every_days)
    crop_days = layout.uniform(CROP_MIN_DAYS, CROP_MAX_DAYS)
    shift_day = spec.shift_day * shift_scale
    return Disk(spec, total, t0, start, burst_days, shift_day, cleanup_phase, crop_days)


def draw(spec: Spec, seed: int) -> Disk:
    """The disk behind generate(spec, seed), without its samples (the gap scenarios use it)."""
    return _draw(spec, seed, _rng(spec, seed))


def generate(spec: Spec, seed: int = SEED) -> Series:
    """One series from `spec`, a pure function of (spec, seed)."""
    rng = _rng(spec, seed)
    disk = _draw(spec, seed, rng)
    total, t0 = disk.total, disk.t0
    ts: list[float] = []
    used: list[float] = []
    for i in range(DAYS * 6 + 1):
        day = i * STEP_S / DAY_S
        level = disk.level(day) + rng.gauss(0.0, spec.noise_frac)
        jitter = rng.uniform(-JITTER_S, JITTER_S) if i else 0.0
        dropped = i > 0 and rng.random() < P_MISSING
        if not dropped and day >= disk.crop_days:  # the cropped prefix is generated, then discarded
            ts.append(t0 + i * STEP_S + jitter)
            used.append(min(max(level, 0.0), 1.0) * total)
    params: dict[str, object] = {k: v for k, v in vars(spec).items() if k != "notes"}
    params.update(
        seed=seed,
        total_gb=total / GB,
        t0=t0,
        start_frac_drawn=round(disk.start, 4),
        burst_days=[round(b, 2) for b in disk.burst_days],
        shift_day_drawn=round(disk.shift_day, 2),
        cleanup_phase_days=round(disk.cleanup_phase, 2),
        crop_days=round(disk.crop_days, 2),
    )
    return Series(spec.name, tuple(ts), tuple(used), (total,) * len(ts), "synthetic", params)


def all_synthetic(seed: int = SEED) -> list[Series]:
    return [generate(s, seed) for s in SPECS]
