from __future__ import annotations

# Held-out seed machinery. The committed synthetic set could be memorised (a reviewer's candidate
# regenerated it from the public generator and read the true crossing), so a gate verdict is
# computed over N seeds derived from a base seed chosen at gate time, never over one committed
# set. A series' name here is "<scenario>@<seed>": backtest and metrics treat every (scenario,
# seed) as its own series (alerts, crossings and leads are per series), and the gate groups by
# scenario (scenario_of) for its per-scenario floors.
#
# The reference interval the gate compares Winkler scores against is fitted on the CALIBRATION
# seeds, disjoint from every held-out set; check_disjoint is the guard.
from collections.abc import Sequence
from dataclasses import replace

from evals.forecast import backtest as bt
from evals.forecast import synthetic
from evals.forecast.backtest import OriginResult
from evals.forecast.forecaster import Forecaster
from evals.forecast.metrics import ReferenceInterval, fit_reference
from evals.forecast.series import THRESHOLD_FRAC, Series

SCENARIO_SEP = "@"
Results = dict[str, dict[str, list[OriginResult]]]  # results[forecaster][series]


def series_name(scenario: str, seed: int) -> str:
    return f"{scenario}{SCENARIO_SEP}{seed}"


def scenario_of(series: str) -> str:
    """The scenario part of a series name ("steady_growth@123" -> "steady_growth"); a name
    without the separator is its own scenario."""
    return series.split(SCENARIO_SEP, 1)[0]


def seed_series(seeds: Sequence[int]) -> list[Series]:
    """Every scenario at every seed, named "<scenario>@<seed>". Order: seed-major."""
    return [
        replace(s, name=series_name(s.name, seed))
        for seed in seeds
        for s in synthetic.all_synthetic(seed)
    ]


def backtest_forecaster(
    forecaster: Forecaster, series: Sequence[Series], frac: float = THRESHOLD_FRAC
) -> dict[str, list[OriginResult]]:
    """One forecaster over `series`. Each history gets an opaque key (s0, s1, ...) that is the
    same for every forecaster and carries neither the scenario nor the seed."""
    return {
        s.name: bt.backtest(s, forecaster, threshold_frac=frac, history_key=f"s{i}")
        for i, s in enumerate(series)
    }


def run_forecasters(
    forecasters: Sequence[Forecaster], series: Sequence[Series], frac: float = THRESHOLD_FRAC
) -> Results:
    return {f.name: backtest_forecaster(f, series, frac) for f in forecasters}


def calibrate_reference(
    baselines: Sequence[Forecaster],
    seeds: Sequence[int] = synthetic.CALIBRATION_SEEDS,
    frac: float = THRESHOLD_FRAC,
) -> ReferenceInterval | None:
    """Fit the reference interval on `baselines` run over the calibration `seeds` (see
    metrics.fit_reference). None if nothing could be scored."""
    results = run_forecasters(baselines, seed_series(seeds), frac)
    flat = {n: [r for rs in per.values() for r in rs] for n, per in results.items()}
    return fit_reference(flat, tuple(seeds))


def check_disjoint(held_out: Sequence[int], calibration: Sequence[int]) -> str | None:
    """A reason string if the held-out seeds overlap the calibration seeds (the gate would then
    be scoring the data its reference was fitted on), else None."""
    overlap = sorted(set(held_out) & set(calibration))
    return f"held-out seeds overlap the calibration seeds: {overlap}" if overlap else None
