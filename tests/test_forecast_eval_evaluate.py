from __future__ import annotations

# The honest Theil-Sen reference candidate, the import check, and the held-out evaluation entry.
import pytest

from evals.forecast import evaluate as ev
from evals.forecast import heldout, synthetic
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
    run = ev.evaluate_candidate(ref_cand, base_seed=7, baselines=bases)
    assert run.seeds == synthetic.derive_seeds(7) and len(run.seeds) == 20
    assert set(run.results) == {ref_cand.name, *(b.name for b in bases)}  # kept for the report
    assert not set(run.seeds) & set(run.reference.seeds)  # type: ignore[union-attr]
    assert [row["seed"] for row in run.per_seed] == list(run.seeds)
    assert set(run.per_seed[0]["forecasters"]) == {ref_cand.name, *(b.name for b in bases)}  # type: ignore[arg-type]
    cand_row = run.per_seed[0]["forecasters"][ref_cand.name]  # type: ignore[index]
    assert cand_row["coverage"] is not None  # the candidate row requires intervals
    assert run.per_seed[0]["forecasters"]["baseline_linear_7d"]["coverage"] is None  # type: ignore[index]
    # the verdict is whatever it is (the reference is a finding, not a goal); it is deterministic
    again = ev.evaluate_candidate(ref_cand, base_seed=7, baselines=bases, reference=run.reference)
    assert again.verdict == run.verdict and again.per_seed == run.per_seed
