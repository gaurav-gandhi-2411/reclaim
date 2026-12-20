from __future__ import annotations

# Synthetic series: determinism, per-(seed, name) randomisation, shape and known ground truth.
import random

from evals.forecast.backtest import first_crossing
from evals.forecast.series import DAY_S
from evals.forecast.synthetic import (
    CALIBRATION_SEEDS,
    JITTER_S,
    MAX_TOTAL_GB,
    MIN_TOTAL_GB,
    N_CALIBRATION,
    N_HELD_OUT,
    SPECS,
    STEP_S,
    all_synthetic,
    derive_seeds,
    generate,
)

GB = 1e9
SEEDS = derive_seeds(42)


def test_synthetic_is_deterministic_per_seed_and_name_and_ignores_the_global_rng() -> None:
    a = all_synthetic(7)
    random.seed(1)
    random.random()  # noqa: S311 -- perturb the global RNG: the generator must not read it
    b = all_synthetic(7)
    assert [s.used for s in a] == [s.used for s in b] and [s.t for s in a] == [s.t for s in b]
    assert [s.name for s in a] == [sp.name for sp in SPECS] and len(a) == 6
    assert generate(SPECS[0], seed=7).used != generate(SPECS[0], seed=8).used
    assert a[0].params["seed"] == 7
    # per (seed, name): another scenario at the same seed draws its own start, size and path
    assert a[0].t[0] != a[1].t[0] and a[0].total[0] != a[1].total[0]


def test_every_series_draws_its_own_start_size_fill_cadence_and_gaps() -> None:
    series = [s for seed in SEEDS for s in all_synthetic(seed)]
    totals = [s.total[0] / GB for s in series]
    assert min(totals) >= MIN_TOTAL_GB - 0.5 and max(totals) <= MAX_TOTAL_GB + 0.5
    assert max(totals) / min(totals) > 6  # spread over the range, not one size
    assert len({s.t[0] for s in series}) == len(series)  # no two series share a start time
    assert len({round(s.used[0] / s.total[0], 4) for s in series}) > 100  # fills differ
    for s in series:
        assert len(set(s.total)) == 1
        steps = [b - a for a, b in zip(s.t, s.t[1:], strict=False)]
        assert min(steps) >= STEP_S - 2 * JITTER_S - 1  # jitter is bounded, never reorders
        assert all(st > 0 for st in steps)
    gaps = [b - a for s in series for a, b in zip(s.t, s.t[1:], strict=False)]
    assert sum(g > 1.5 * STEP_S for g in gaps) > 0  # dropped samples occur...
    assert sum(g > 1.5 * STEP_S for g in gaps) < 0.05 * len(gaps)  # ...but occasionally
    assert any(len(s) < 721 for s in series) and all(len(s) > 520 for s in series)


def test_starting_fill_and_cadence_are_jittered_within_their_bounds() -> None:
    series = [s for seed in SEEDS for s in all_synthetic(seed)]
    by = [s for s in series if s.params["name"] == "steady_growth"]
    fills = [s.params["start_frac_drawn"] for s in by]
    assert min(fills) < 0.57 and max(fills) > 0.63  # +-5 points around the nominal 0.60
    assert all(0.55 <= f <= 0.65 for f in fills)  # type: ignore[operator]
    devs = [
        abs((b - a) - STEP_S)
        for s in series
        for a, b in zip(s.t, s.t[1:], strict=False)
        if b - a < 1.5 * STEP_S
    ]
    assert max(devs) > 0.5 * JITTER_S  # sample times really wobble...
    assert max(devs) <= 2 * JITTER_S + 1.0  # ...by at most +-10 min each, so 20 min between two
    # the first retained sample is the first one past the cropped prefix (jittered like the rest)
    for s in series:
        crop_s = float(s.params["crop_days"]) * DAY_S  # type: ignore[arg-type]
        off = s.t[0] - float(s.params["t0"])  # type: ignore[arg-type]
        assert crop_s - JITTER_S - 500 <= off < crop_s + 2 * STEP_S


def test_seed_roles_held_out_sets_are_distinct_and_never_the_calibration_set() -> None:
    assert len(SEEDS) == N_HELD_OUT == 100 and len(set(SEEDS)) == 100
    assert len(CALIBRATION_SEEDS) == N_CALIBRATION and len(set(CALIBRATION_SEEDS)) == N_CALIBRATION
    assert not set(SEEDS) & set(CALIBRATION_SEEDS)
    assert not set(SEEDS) & set(derive_seeds(43))  # another base seed: another held-out set
    # base seed 0 is the one that derives the calibration set: its held-out seeds must still differ
    assert not set(derive_seeds(0)) & set(CALIBRATION_SEEDS)
    assert 42 not in SEEDS and derive_seeds(42) == SEEDS  # base seed is never itself a seed


def test_synthetic_truth_flat_never_crosses_steady_does_on_every_held_out_seed() -> None:
    for seed in SEEDS:
        by = {s.name: s for s in all_synthetic(seed)}
        assert first_crossing(by["flat_noise"], by["flat_noise"].t[0], 0.9) is None
        c = first_crossing(by["steady_growth"], by["steady_growth"].t[0], 0.9)
        assert c is not None and 30 < (c - by["steady_growth"].t[0]) / DAY_S < 110


def _by_name(name: str) -> list:  # type: ignore[type-arg]
    return [s for seed in SEEDS for s in all_synthetic(seed) if s.name == name]


def test_the_scenario_timeline_is_randomised_per_series_review_3_h1() -> None:
    shifts = [float(s.params["shift_day_drawn"]) for s in _by_name("level_shift")]  # type: ignore[arg-type]
    assert all(30.0 <= d <= 70.0 for d in shifts)
    assert min(shifts) < 36 and max(shifts) > 64 and len({round(d, 1) for d in shifts}) > 80
    phases = [float(s.params["cleanup_phase_days"]) for s in _by_name("growth_weekly_cleanup")]  # type: ignore[arg-type]
    assert all(0.0 <= p < 7.0 for p in phases) and min(phases) < 1 and max(phases) > 6
    crops = [float(s.params["crop_days"]) for s in all_series()]  # type: ignore[arg-type]
    assert all(3.0 - 0.01 <= c <= 28.0 + 0.01 for c in crops)
    assert min(crops) < 5 and max(crops) > 26 and len({round(c, 1) for c in crops}) > 150
    # scenarios without a shift / cleanup draw none
    assert {s.params["shift_day_drawn"] for s in _by_name("flat_noise")} == {0.0}
    assert {s.params["cleanup_phase_days"] for s in _by_name("steady_growth")} != set()


def test_the_level_shift_really_happens_on_its_drawn_day_not_on_day_50() -> None:
    drops_at_drawn = drops_at_50 = 0
    for s in _by_name("level_shift"):
        t0, day = float(s.params["t0"]), float(s.params["shift_day_drawn"])  # type: ignore[arg-type]
        frac = [((t - t0) / DAY_S, u / tot) for t, u, tot in zip(s.t, s.used, s.total, strict=True)]

        def jump(at: float, frac: list = frac) -> float:  # type: ignore[type-arg]
            before = [f for d, f in frac if at - 4 <= d < at]
            after = [f for d, f in frac if at <= d < at + 4]
            return sum(after) / len(after) - sum(before) / len(before)

        drops_at_drawn += jump(day) < -0.06
        drops_at_50 += jump(50.0) < -0.06 and abs(day - 50.0) > 8.0
    assert drops_at_drawn >= 97  # -12 points of shift against ~+3 of growth and 0.5% noise
    assert drops_at_50 == 0  # a series whose shift is far from day 50 shows nothing there


def test_the_cropped_prefix_is_gone_and_nothing_else_changes() -> None:
    for seed in SEEDS[:5]:
        for s in all_synthetic(seed):
            crop = float(s.params["crop_days"])  # type: ignore[arg-type]
            t0 = float(s.params["t0"])  # type: ignore[arg-type]
            assert all((t - t0) / DAY_S >= crop - 0.01 for t in s.t)
            assert s.t[0] != t0  # t[0] is never the generator's day 0


def all_series() -> list:  # type: ignore[type-arg]
    return [s for seed in SEEDS for s in all_synthetic(seed)]
