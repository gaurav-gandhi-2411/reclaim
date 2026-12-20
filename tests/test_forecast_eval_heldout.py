from __future__ import annotations

# Held-out seed machinery: naming, opaque keys, calibration seeds, disjointness.
from itertools import pairwise

from evals.forecast import synthetic
from evals.forecast.forecaster import Estimate, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.heldout import (
    backtest_forecaster,
    calibrate_reference,
    check_disjoint,
    history_key,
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
    run_forecasters([Spy("a"), Spy("b")], series, base_seed=5)
    assert seen["a"] == seen["b"] == {history_key(5, s.name) for s in series}
    assert len(seen["a"]) == len(series)  # no two series share a key
    assert not any("@" in k or "steady" in k for k in seen["a"])


def _scenario_and_key(base_seed: int, seeds: tuple[int, ...]) -> list[tuple[str, str, int]]:
    """(scenario, key, call position) for every series of a run, in the order it is visited."""
    return [
        (scenario_of(s.name), history_key(base_seed, s.name), i)
        for i, s in enumerate(seed_series(seeds, base_seed))
    ]


def _best_map_accuracy(feature_and_scenario: list[tuple[object, str]]) -> float:
    """How well the best feature -> scenario lookup (majority vote, fitted on the same data, so
    optimistic) names the scenario: 1/6 is chance, 1.0 is a leak."""
    votes: dict[object, dict[str, int]] = {}
    for f, sc in feature_and_scenario:
        votes.setdefault(f, {}).setdefault(sc, 0)
        votes[f][sc] += 1
    return sum(max(v.values()) for v in votes.values()) / len(feature_and_scenario)


def test_the_key_and_the_visiting_order_do_not_predict_the_scenario_review_3_b3() -> None:
    # The old key was "s{i}" with i seed-major: i % 6 named the scenario exactly (accuracy 1.0).
    seeds = synthetic.derive_seeds(7, 100)
    run = _scenario_and_key(7, seeds)
    assert len(run) == 600 and len({k for _, k, _ in run}) == 600
    features: dict[str, list[tuple[object, str]]] = {}
    for m in (2, 3, 6, 12):
        features[f"int(key,16) % {m}"] = [(int(k, 16) % m, sc) for sc, k, _ in run]
        features[f"digits(key) % {m}"] = [
            (int("".join(c for c in k if c.isdigit()) or "0") % m, sc) for sc, k, _ in run
        ]
        features[f"position % {m}"] = [(i % m, sc) for sc, _, i in run]
    features["first hex digit"] = [(k[0], sc) for sc, k, _ in run]
    features["last hex digit"] = [(k[-1], sc) for sc, k, _ in run]
    ranked = {k: r for r, (_, k, _) in enumerate(sorted(run, key=lambda x: x[1]))}
    features["key rank % 6"] = [(ranked[k] % 6, sc) for sc, k, _ in run]
    # Review 4 L3 (mutant V24: shuffle, then re-group by scenario). Residue features (i % m)
    # cannot see a grouped order: where in the run a series sits must not predict its scenario
    # either. A contiguous block of the visiting order is a feature too (blocks of >= 100 series,
    # so a fitted lookup stays near chance when the order is a real shuffle), as is "same scenario
    # as the previous series" (chance 1/6, a grouped order ~1).
    for width in (100, 200, 300):
        features[f"position // {width}"] = [(i // width, sc) for sc, _, i in run]
    for name, rows in features.items():
        assert _best_map_accuracy(rows) < 0.30, name  # chance is 0.167; fitted lookups ~0.2
    same_as_previous = sum(a == b for (a, _, _), (b, _, _) in pairwise(run))
    assert same_as_previous / (len(run) - 1) < 0.25, same_as_previous  # shuffled: ~1/6 = 0.167
    # the order is a shuffle, not seed-major SPECS order
    ordered = [sc for sc, _, _ in run]
    assert ordered != [sp.name for sp in synthetic.SPECS] * 100
    unshuffled = seed_series(seeds)
    assert [scenario_of(s.name) for s in unshuffled[:6]] == [sp.name for sp in synthetic.SPECS]
    assert sorted(s.name for s in unshuffled) == sorted(s.name for s in seed_series(seeds, 7))


def test_keys_and_order_change_with_the_base_seed_and_repeat_for_the_same_one() -> None:
    seeds = synthetic.derive_seeds(7, 4)
    assert history_key(1, "a@1") == history_key(1, "a@1")
    assert history_key(1, "a@1") != history_key(2, "a@1") != history_key(1, "a@2")
    assert [s.name for s in seed_series(seeds, 1)] == [s.name for s in seed_series(seeds, 1)]
    assert [s.name for s in seed_series(seeds, 1)] != [s.name for s in seed_series(seeds, 2)]


def test_a_stateful_forecaster_sees_the_shuffled_order_and_the_same_key_per_series() -> None:
    calls: list[str] = []

    class Spy:
        name = "spy"

        def forecast(self, history: History) -> Unclear:
            if not calls or calls[-1] != history.key:
                calls.append(history.key)
            return Unclear("spy")

    series = seed_series(SEEDS[:2], 3)
    backtest_forecaster(Spy(), series, base_seed=3)
    assert calls == [history_key(3, s.name) for s in series]  # visited in the shuffled order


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
