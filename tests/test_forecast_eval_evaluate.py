from __future__ import annotations

# The honest Theil-Sen reference candidate, the import check, and the held-out evaluation entry.
import dataclasses
import sys
import types

import pytest

from evals.forecast import backtest, heldout, synthetic
from evals.forecast import evaluate as ev
from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Estimate, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.series import DAY_S, History
from evals.forecast.theil_sen import TheilSenReference, theil_sen_slope

GB = 1e9


def ramp(days: float, rate_gb: float = 10.0, start_gb: float = 500.0, as_of_extra: float = 0.0):
    """History sampled every 12 h on a noiseless ramp; `as_of_extra` seconds after the last one."""
    ts = tuple(i * DAY_S / 2 for i in range(int(days * 2) + 1))
    used = tuple((start_gb + rate_gb * t / DAY_S) * GB for t in ts)
    return History("k", ts[-1] + as_of_extra, ts, used, (1000 * GB,) * len(ts))


def test_theil_sen_slope_is_the_median_pairwise_slope_and_ignores_an_outlier() -> None:
    assert theil_sen_slope([0.0, 1.0, 2.0, 3.0], [0.0, 2.0, 4.0, 6.0]) == pytest.approx(2.0)
    assert theil_sen_slope([0.0, 1.0, 2.0, 3.0, 4.0], [0.0, 1.0, 2.0, 3.0, 400.0]) == 1.0
    assert theil_sen_slope([1.0, 1.0], [0.0, 5.0]) is None  # no time spread
    assert theil_sen_slope([1.0], [0.0]) is None


def test_reference_extrapolates_a_ramp_and_widens_by_its_calibrated_ratios() -> None:
    h = ramp(20)  # 700 GB at the end, 10 GB/d, threshold 900: gap 200 GB = 20 d
    f = TheilSenReference(0.5, 1.5).forecast(h)
    assert isinstance(f, Estimate) and f.point_days == pytest.approx(20.0)
    assert (f.lo_days, f.hi_days) == (pytest.approx(10.0), pytest.approx(30.0))
    # the interval always contains its own point, whatever the calibration said
    g = TheilSenReference(1.2, 0.9).forecast(h)
    assert isinstance(g, Estimate) and g.lo_days == g.point_days == g.hi_days


def test_reference_abstains_when_stale_short_flat_or_falling() -> None:
    ts = TheilSenReference(0.5, 1.5)
    assert isinstance(ts.forecast(ramp(20, as_of_extra=12 * 3600 + 1)), Unclear)  # stale anchor
    assert isinstance(ts.forecast(ramp(20, as_of_extra=12 * 3600)), Estimate)  # exactly 12 h: ok
    assert isinstance(ts.forecast(ramp(13.5)), Unclear)  # < 14 continuous days
    assert isinstance(ts.forecast(ramp(14.0)), Estimate)
    assert isinstance(ts.forecast(ramp(20, rate_gb=0.0)), Unclear)
    assert isinstance(ts.forecast(ramp(20, rate_gb=-1.0)), Unclear)
    assert ts.forecast(ramp(20, start_gb=900.0)) == Estimate(0.0, 0.0, 0.0)  # already over


def test_the_level_is_the_robust_intercept_not_the_last_sample() -> None:
    h = ramp(20)  # 700 GB at the end; the last sample alone is a 30 GB burst
    spiked = dataclasses.replace(h, used=(*h.used[:-1], h.used[-1] + 30 * GB))
    f = TheilSenReference(0.5, 1.5).forecast(spiked)
    assert isinstance(f, Estimate) and f.point_days == pytest.approx(20.0)  # not 17 d


def _from_module(monkeypatch: pytest.MonkeyPatch, **attrs: object) -> object:
    """An instance whose class lives in a throwaway module holding exactly `attrs`."""
    mod = types.ModuleType("fake_candidate_module")
    vars(mod).update(attrs)
    monkeypatch.setitem(sys.modules, "fake_candidate_module", mod)
    return type("C", (), {"__module__": "fake_candidate_module", "name": "c"})()


def test_forbidden_import_catches_each_forbidden_module_alone_by_import_or_from_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    syn, ho = "evals.forecast.synthetic", "evals.forecast.heldout"
    assert ev.forbidden_import(_from_module(monkeypatch, syn=synthetic)) == syn
    assert ev.forbidden_import(_from_module(monkeypatch, generate=synthetic.generate)) == syn
    assert ev.forbidden_import(_from_module(monkeypatch, h=heldout)) == ho
    assert ev.forbidden_import(_from_module(monkeypatch, s=heldout.seed_series)) == ho
    assert ev.forbidden_import(_from_module(monkeypatch, x=1, y="synthetic")) is None
    assert ev.forbidden_import(_from_module(monkeypatch)) is None
    assert ev.forbidden_import(_from_module(monkeypatch, bt=backtest)) is None  # helpers are fine


def test_the_interval_ratios_are_the_10th_and_90th_percentiles_of_truth_over_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ratios 0.5, 0.6, ..., 1.5 on in-horizon points -> q10 0.6, q90 1.4. Excluded: a censored
    # origin and a point beyond the 90-day horizon (ratio 0.1 would drag q10 down).
    rows = [OriginResult("s", float(i), Estimate(10.0), 5.0 + i, 30.0) for i in range(11)]
    rows += [OriginResult("s", 99.0, Estimate(10.0), None, 30.0)]
    rows += [OriginResult("s", 98.0, Estimate(100.0), 10.0, 30.0)]
    monkeypatch.setattr(ev.heldout, "backtest_forecaster", lambda *a, **k: {"s": rows})
    ts = ev.calibrate_theil_sen()
    assert (ts.lo_ratio, ts.hi_ratio) == (pytest.approx(0.6), pytest.approx(1.4))


def test_forbidden_import_sees_the_generator_and_the_heldout_wrapper_only() -> None:
    class Oracle:  # defined here, in a module that imports the generator and heldout
        name = "o"

    assert ev.forbidden_import(Oracle()) in ev.FORBIDDEN_IMPORTS
    assert ev.forbidden_import(TheilSenReference()) is None
    assert ev.forbidden_import(LinearTrend7d()) is None and ev.forbidden_import(object()) is None


def test_calibration_reads_only_the_calibration_seeds(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[int, ...]] = []
    real = heldout.seed_series

    def spy(seeds: list[int]):  # type: ignore[no-untyped-def]
        seen.append(tuple(seeds))
        return real(seeds)

    monkeypatch.setattr(heldout, "seed_series", spy)
    ref = ev.calibrate_theil_sen()
    assert seen == [tuple(synthetic.CALIBRATION_SEEDS)]
    assert 0 < ref.lo_ratio <= 1.0 <= ref.hi_ratio  # point-only answers were calibrated, not tuned


def test_the_held_out_run_reports_every_seed_and_never_scores_the_calibration_seeds() -> None:
    bases = [LinearTrend7d(), LastWeekDelta()]
    ref_cand = ev.calibrate_theil_sen()
    run = ev.evaluate_candidate(ref_cand, base_seed=7, baselines=bases, n_seeds=20)
    assert run.seeds == synthetic.derive_seeds(7, 20) and len(run.seeds) == 20
    assert set(run.results) == {ref_cand.name, *(b.name for b in bases)}  # kept for the report
    assert not set(run.seeds) & set(run.reference.seeds)  # type: ignore[union-attr]
    assert [row["seed"] for row in run.per_seed] == list(run.seeds)
    assert set(run.per_seed[0]["forecasters"]) == {ref_cand.name, *(b.name for b in bases)}  # type: ignore[arg-type]
    cand_row = run.per_seed[0]["forecasters"][ref_cand.name]  # type: ignore[index]
    assert cand_row["coverage"] is not None  # the candidate row requires intervals
    assert run.per_seed[0]["forecasters"]["baseline_linear_7d"]["coverage"] is None  # type: ignore[index]
    # the verdict is whatever it is (the reference is a finding, not a goal); it is deterministic
    again = ev.evaluate_candidate(
        ref_cand, base_seed=7, baselines=bases, reference=run.reference, n_seeds=20
    )
    assert again.verdict == run.verdict and again.per_seed == run.per_seed


def test_the_default_is_one_hundred_held_out_seeds_and_twenty_is_the_floor() -> None:
    import inspect

    assert synthetic.N_HELD_OUT == 100
    assert inspect.signature(ev.evaluate_candidate).parameters["n_seeds"].default == 100
    assert ev.MIN_HELD_OUT_SEEDS == 20
    few = ev.evaluate_candidate(TheilSenReference(), 3, n_seeds=19)
    assert not few.verdict.ship and "19 held-out seeds < 20" in few.verdict.reasons[0]


def test_evaluate_passes_the_base_seed_to_the_gate_as_its_bootstrap_seed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    got: list[object] = []
    real = ev.ship_gate

    def spy(*a: object, **k: object) -> object:
        got.append(k.get("rng_seed"))
        return real(*a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(ev, "ship_gate", spy)
    ev.evaluate_candidate(LinearTrend7d(), 31, n_seeds=20, check_imports=False, reference=None)
    assert got == [31]


def test_the_base_seed_keys_the_histories_orders_the_series_and_seeds_the_bootstrap() -> None:
    seen: list[str] = []

    class Spy:
        name = "spy"

        def forecast(self, history: History) -> Unclear:
            if not seen or seen[-1] != history.key:
                seen.append(history.key)
            return Unclear("spy")

    run = ev.evaluate_candidate(Spy(), 11, n_seeds=20, check_imports=False, reference=None)
    order = heldout.seed_series(run.seeds, 11)
    assert seen == [heldout.history_key(11, s.name) for s in order]  # keys AND visiting order
    assert not run.verdict.ship  # an all-Unclear candidate is refused, whatever else
    other = ev.evaluate_candidate(Spy(), 12, n_seeds=20, check_imports=False, reference=None)
    assert other.seeds != run.seeds
