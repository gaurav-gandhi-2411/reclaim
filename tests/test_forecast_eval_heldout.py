from __future__ import annotations

# Held-out seed machinery: naming, opaque keys, calibration seeds, disjointness.
from evals.forecast import synthetic
from evals.forecast.forecaster import Estimate, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.heldout import (
    backtest_forecaster,
    calibrate_reference,
    check_disjoint,
    run_forecasters,
    scenario_of,
    seed_series,
    series_name,
)
from evals.forecast.series import History

SEEDS = synthetic.derive_seeds(42, 3)


def test_series_are_named_scenario_at_seed_and_scenario_of_inverts_it() -> None:
    series = seed_series(SEEDS)
    assert len(series) == 3 * len(synthetic.SPECS)
    assert series[0].name == series_name("steady_growth", SEEDS[0])
    assert {scenario_of(s.name) for s in series} == {sp.name for sp in synthetic.SPECS}
    assert len({s.name for s in series}) == len(series)
    assert scenario_of("plain") == "plain" and scenario_of("a@1@2") == "a"
    assert seed_series(SEEDS)[4].used == series[4].used  # deterministic


def test_histories_carry_one_opaque_key_per_series_shared_by_every_forecaster() -> None:
    seen: dict[str, set[str]] = {}

    class Spy:
        def __init__(self, name: str) -> None:
            self.name = name

        def forecast(self, history: History) -> Unclear:
            seen.setdefault(self.name, set()).add(history.key)
            return Unclear("spy")

    series = seed_series(SEEDS[:1])
    run_forecasters([Spy("a"), Spy("b")], series)
    assert seen["a"] == seen["b"] == {f"s{i}" for i in range(len(series))}
    assert not any("@" in k or "steady" in k for k in seen["a"])


def test_results_are_keyed_by_series_and_pool_across_seeds() -> None:
    series = seed_series(SEEDS)
    res = backtest_forecaster(LinearTrend7d(), series)
    assert list(res) == [s.name for s in series]
    assert all(r.series == name for name, rs in res.items() for r in rs)
    assert any(isinstance(r.forecast, Estimate) for rs in res.values() for r in rs)


def test_the_reference_is_fitted_on_the_calibration_seeds_only() -> None:
    baselines = [LinearTrend7d(), LastWeekDelta()]
    ref = calibrate_reference(baselines)
    assert ref is not None and ref.seeds == tuple(synthetic.CALIBRATION_SEEDS)
    assert ref.baseline in {b.name for b in baselines} and ref.n_calibration > 100
    assert ref.lo_offset_days < ref.hi_offset_days
    other = calibrate_reference(baselines, synthetic.derive_seeds(9, 3, "other"))
    assert other is not None and other.seeds != ref.seeds
    assert (other.lo_offset_days, other.hi_offset_days) != (ref.lo_offset_days, ref.hi_offset_days)
    assert calibrate_reference(baselines) == ref  # deterministic


def test_overlapping_calibration_and_held_out_seeds_are_refused() -> None:
    assert check_disjoint(synthetic.derive_seeds(42), synthetic.CALIBRATION_SEEDS) is None
    msg = check_disjoint([1, 2, 3], [3, 4])
    assert msg is not None and "[3]" in msg
