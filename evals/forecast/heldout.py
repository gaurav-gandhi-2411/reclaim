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
#
# Nothing in a history may say which scenario it is (review 3 B3, H1). The history key is a hash of
# (base seed, series name), not an index: the old "s{i}" key was seed-major in SPECS order, so
# i % 6 WAS the scenario. The series are also visited in a per-run shuffled order, so the order of
# calls (for a stateful candidate) carries nothing either, and generate() randomises the level
# shift day, the cleanup phase and the cropped prefix so "days since the first sample" does not.
#
# Threat model, stated exactly (review 3 B2). The party being guarded against is the candidate's
# AUTHOR, who is the project itself: a well-meaning mistake or a self-serving shortcut, not a
# hostile third party. What this randomisation defeats is OFFLINE knowledge: a table, a fitted
# lookup or a regenerated copy of the committed set or of any earlier run, and inference from
# labels, order and day indices. It does NOT defeat an oracle running in the gate's own process
# (one that reads the backtest's stack frame, takes the generator out of sys.modules, or
# brute-forces small base seeds): such code sees the same data the gate does and nothing in
# this package can stop it. The base seed being random per CLI run only removes the guessable
# part. Hardening path, not built: run each candidate in a subprocess that is handed histories
# over a pipe and never the generator, the seeds or the series.
import hashlib
import random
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


def history_key(base_seed: int, name: str) -> str:
    """The opaque label a forecaster sees on a series' histories: a hash of (base seed, series
    name), 16 hex digits. Identical for every forecaster of a run (a stateful one can tell its
    histories apart), different between runs, and unrelated to the scenario, the seed or the
    position in the run. Run-level, not per-process: it is a pure function of its arguments."""
    return hashlib.sha256(f"key/{base_seed}/{name}".encode()).hexdigest()[:16]


def seed_series(seeds: Sequence[int], base_seed: int | None = None) -> list[Series]:
    """Every scenario at every seed, named "<scenario>@<seed>". Seed-major (and in SPECS order
    within a seed) when `base_seed` is None, which is how calibration reads them; with a base
    seed the list is shuffled, deterministically per base seed, so the order in which a stateful
    candidate sees the series says nothing about the scenario (review 3 B3)."""
    out = [
        replace(s, name=series_name(s.name, seed))
        for seed in seeds
        for s in synthetic.all_synthetic(seed)
    ]
    if base_seed is not None:
        random.Random(f"order/{base_seed}").shuffle(out)  # noqa: S311 -- not crypto
    return out


def backtest_forecaster(
    forecaster: Forecaster,
    series: Sequence[Series],
    frac: float = THRESHOLD_FRAC,
    base_seed: int = 0,
) -> dict[str, list[OriginResult]]:
    """One forecaster over `series`, visited in the given order. Each history gets the opaque
    key history_key(base_seed, name): the same for every forecaster of a run, and carrying
    neither the scenario nor the seed nor the position."""
    return {
        s.name: bt.backtest(
            s, forecaster, threshold_frac=frac, history_key=history_key(base_seed, s.name)
        )
        for s in series
    }


def run_forecasters(
    forecasters: Sequence[Forecaster],
    series: Sequence[Series],
    frac: float = THRESHOLD_FRAC,
    base_seed: int = 0,
) -> Results:
    return {f.name: backtest_forecaster(f, series, frac, base_seed) for f in forecasters}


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
