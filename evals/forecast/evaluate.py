from __future__ import annotations

# One call from a candidate to a ship verdict over held-out seeds:
#   evaluate_candidate(candidate, base_seed=<chosen at gate time>)
# derives N_HELD_OUT seeds from the base seed, generates fresh randomised series for them, runs
# the baselines and the candidate, fits the reference interval on the calibration seeds, and
# hands the lot to gate.ship_gate. The base seed is meant to be picked when the gate is run (the
# CLI draws it with secrets.randbits); the committed report records the one it used, which
# therefore does not help the NEXT run. The default is N_HELD_OUT = 100 seeds: fewer leave the
# bootstrapped rates inconclusive more often (and < 20 is refused). Threat model: see gate.py; in
# short, randomisation defeats OFFLINE knowledge, it does not defeat an oracle that runs in this
# process, and the import check below is a shallow tripwire for the obvious one.
import inspect
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

from evals.forecast import heldout, synthetic
from evals.forecast.backtest import HORIZON_DAYS, OriginResult
from evals.forecast.forecaster import Estimate, Forecaster, LastWeekDelta, LinearTrend7d
from evals.forecast.gate import Verdict, ship_gate
from evals.forecast.heldout import Results, check_disjoint
from evals.forecast.metrics import ReferenceInterval, quantile, summarize
from evals.forecast.series import THRESHOLD_FRAC
from evals.forecast.theil_sen import TheilSenReference

MIN_HELD_OUT_SEEDS = 20  # a verdict over fewer seeds is refused, not scaled down
FORBIDDEN_IMPORTS = ("evals.forecast.synthetic", "evals.forecast.heldout")


def forbidden_import(candidate: object) -> str | None:
    """The name of a forbidden module (the generator, or the held-out machinery that wraps it)
    that the candidate's own module has imported, or None. Shallow by design: it sees `import
    evals.forecast.synthetic [as x]` and `from ... import name` at the top of the candidate's
    module, not an indirect import or a copied generator, and not a generator fetched from
    sys.modules or a backtest frame read at call time. It is a TRIPWIRE: it states the contract
    and catches the obvious oracle. It is not a defence against an oracle in the gate's own
    process (nothing here can be; see gate.py for the threat model and the hardening path)."""
    module = sys.modules.get(type(candidate).__module__)
    if module is None:
        return None
    for value in vars(module).values():
        home = value.__name__ if inspect.ismodule(value) else getattr(value, "__module__", None)
        if home in FORBIDDEN_IMPORTS:
            return str(home)
    return None


def calibrate_theil_sen(
    seeds: Sequence[int] = synthetic.CALIBRATION_SEEDS, frac: float = THRESHOLD_FRAC
) -> TheilSenReference:
    """The honest reference candidate with its interval ratios (10th/90th percentile of
    truth / point on scored origins whose point is inside the horizon) taken from the
    CALIBRATION seeds. Nothing here reads a held-out seed."""
    point_only = TheilSenReference(threshold_frac=frac)
    res = heldout.backtest_forecaster(point_only, heldout.seed_series(seeds), frac)
    ratios = [
        r.truth_days / r.forecast.point_days
        for rs in res.values()
        for r in rs
        if isinstance(r.forecast, Estimate)
        and r.truth_days is not None
        and 0.0 < r.forecast.point_days <= HORIZON_DAYS
    ]
    return TheilSenReference(quantile(ratios, 0.10), quantile(ratios, 0.90), threshold_frac=frac)


@dataclass(frozen=True)
class GateRun:
    base_seed: int
    seeds: tuple[int, ...]
    verdict: Verdict
    reference: ReferenceInterval | None
    per_seed: list[dict[str, object]]  # one row per held-out seed: candidate + baselines
    results: Results = field(default_factory=dict)  # every forecaster's backtest, for the report


def _row(results: list[OriginResult], is_candidate: bool) -> dict[str, object]:
    s = summarize(results, require_interval=is_candidate)
    return {
        "n_scored": s.n_scored,
        "mae_days": s.mae_days,
        "coverage": s.coverage,
        "mean_winkler": s.mean_winkler,
        "abstention_near_crossing": s.abstention_rate_near_crossing,
        "n_crossings": s.n_crossings,
        "n_missed_alerts": s.n_missed_alerts,
        "median_lead_days": statistics.median(s.lead_times_days) if s.lead_times_days else None,
        "n_alerts": s.n_alerts,
        "n_false_alerts": s.n_false_alerts,
        "n_false_crossing": s.n_false_crossing,
    }


def per_seed_table(
    candidate: str, results: Results, seeds: Sequence[int]
) -> list[dict[str, object]]:
    """Each forecaster's own numbers on each seed's six series, so a verdict carried by one
    lucky seed is visible in the committed report."""
    rows: list[dict[str, object]] = []
    for seed in seeds:
        suffix = f"{heldout.SCENARIO_SEP}{seed}"
        rows.append(
            {
                "seed": seed,
                "forecasters": {
                    n: _row(
                        [r for s, rs in per.items() if s.endswith(suffix) for r in rs],
                        n == candidate,
                    )
                    for n, per in results.items()
                },
            }
        )
    return rows


def evaluate_candidate(
    candidate: Forecaster,
    base_seed: int,
    *,
    baselines: Sequence[Forecaster] | None = None,
    n_seeds: int = synthetic.N_HELD_OUT,
    reference: ReferenceInterval | None = None,
    baseline_results: Results | None = None,
    check_imports: bool = True,
    frac: float = THRESHOLD_FRAC,
) -> GateRun:
    """The gate verdict over `n_seeds` (default 100, >= 20) held-out seeds derived from `base_seed`.
    `base_seed` also keys the opaque history keys, the visiting order and the bootstrap RNG.

    `reference` is fitted on the calibration seeds when not given; `baseline_results` lets a
    caller that gates many candidates reuse one baseline run for the same (base_seed, n_seeds).
    `check_imports=False` is for tests whose candidates live in a module that legitimately
    imports the generator; production use leaves it on."""
    bases = list(baselines) if baselines is not None else [LinearTrend7d(frac), LastWeekDelta(frac)]
    seeds = synthetic.derive_seeds(base_seed, n_seeds)
    ref = reference if reference is not None else heldout.calibrate_reference(bases, frac=frac)
    early: list[str] = []
    if n_seeds < MIN_HELD_OUT_SEEDS:
        early.append(f"{n_seeds} held-out seeds < {MIN_HELD_OUT_SEEDS}: verdict refused")
    if ref is not None and (overlap := check_disjoint(seeds, ref.seeds)):
        early.append(overlap)
    if check_imports and (bad := forbidden_import(candidate)):
        early.append(f"candidate module imports {bad}: it could regenerate the held-out data")
    if early:
        return GateRun(base_seed, seeds, Verdict(False, early), ref, [])
    series = heldout.seed_series(seeds, base_seed)
    results: Results = (
        dict(baseline_results)
        if baseline_results is not None
        else heldout.run_forecasters(bases, series, frac, base_seed)
    )
    results[candidate.name] = heldout.backtest_forecaster(candidate, series, frac, base_seed)
    verdict = ship_gate(candidate.name, [b.name for b in bases], results, ref, rng_seed=base_seed)
    table = per_seed_table(candidate.name, results, seeds)
    return GateRun(base_seed, seeds, verdict, ref, table, results)
