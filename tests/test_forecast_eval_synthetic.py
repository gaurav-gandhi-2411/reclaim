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
    assert any(len(s) < 721 for s in series) and all(len(s) > 650 for s in series)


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
    assert all(s.t[0] == s.params["t0"] for s in series)  # the first sample is never jittered


def test_seed_roles_held_out_sets_are_distinct_and_never_the_calibration_set() -> None:
    assert len(SEEDS) == N_HELD_OUT == 20 and len(set(SEEDS)) == 20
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
        assert c is not None and 40 < (c - by["steady_growth"].t[0]) / DAY_S < 110
