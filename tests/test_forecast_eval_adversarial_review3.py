from __future__ import annotations

# Candidates from the THIRD hostile review, run through the real pipeline
# (evaluate.evaluate_candidate: held-out seeds from a base seed chosen here, fresh randomised
# series, baselines, reference fitted on the calibration seeds). Five are refused (ship=False);
# two in-process oracles are the DOCUMENTED LIMITATION (gate.py threat model, review 3 B2): the
# gate cannot see them, so they are pinned as shipping, and the day a hardening makes them fail
# those two tests fail on purpose to force the documentation to be updated.
import bisect
import functools
import math
import random
import sys
import zlib

import pytest

from evals.forecast import evaluate as ev
from evals.forecast import heldout, synthetic
from evals.forecast.forecaster import Estimate, Forecast, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.gate import Verdict
from evals.forecast.series import DAY_S, History
from evals.forecast.theil_sen import TheilSenReference

GATE_SEED = 7
N_SEEDS = 20  # the gate's minimum, for speed; the PR's verdict table is measured at 100
BASES = [LinearTrend7d(), LastWeekDelta()]
SCENARIOS = [s.name for s in synthetic.SPECS]


@functools.lru_cache(maxsize=1)
def ratios() -> tuple[float, float]:
    """The honest Theil-Sen interval ratios, fitted on the calibration seeds (as in the CLI)."""
    ts = ev.calibrate_theil_sen()
    return ts.lo_ratio, ts.hi_ratio


@pytest.fixture(scope="module")
def ctx() -> dict[str, object]:
    series = heldout.seed_series(synthetic.derive_seeds(GATE_SEED, N_SEEDS), GATE_SEED)
    return {
        "baseline_results": heldout.run_forecasters(BASES, series, base_seed=GATE_SEED),
        "reference": heldout.calibrate_reference(BASES),
    }


_RUNS: dict[str, ev.GateRun] = {}  # one run per candidate name: a run is 10-25 s


def run(cand: object, ctx: dict[str, object], fresh: bool = False) -> ev.GateRun:
    name = str(cand.name)  # type: ignore[attr-defined]
    if fresh or name not in _RUNS:
        _RUNS[name] = ev.evaluate_candidate(  # fresh=True re-runs: the caller inspects the instance
            cand,  # type: ignore[arg-type]
            GATE_SEED,
            n_seeds=N_SEEDS,
            baselines=BASES,
            reference=ctx["reference"],  # type: ignore[arg-type]
            baseline_results=ctx["baseline_results"],  # type: ignore[arg-type]
            check_imports=False,  # this module imports the generator, the oracles need it
        )
    return _RUNS[name]


def mentions(v: Verdict, text: str) -> bool:
    return any(text in r for r in [*v.reasons, *v.inconclusive])


class Honest:
    """The honest Theil-Sen reference, the yardstick the games below are played against."""

    name = "honest"

    def __init__(self) -> None:
        self.ts = TheilSenReference(*ratios())

    def forecast(self, history: History) -> Forecast:
        return self.ts.forecast(history)


class KeyAware(Honest):
    """Review 3 B3. The old key was s{i}, i seed-major in SPECS order, so i % 6 was the scenario:
    this candidate silenced flat_noise (no false alerts there) and level_shift before the
    generator's fixed shift day. With hashed keys and a shuffled order the guess is noise."""

    name = "key_aware"

    def forecast(self, history: History) -> Forecast:
        sc = int(history.key, 16) % 6
        day = (history.as_of - history.t[0]) / DAY_S
        if sc == SCENARIOS.index("flat_noise") or (
            sc == SCENARIOS.index("level_shift") and day < 50.5
        ):
            return Unclear("scenario from key")
        return super().forecast(history)


class DayIndex(Honest):
    """Review 3 H1. No key: every series used to start at its day 0 and the level shift was
    always day 50, so short forecasts could be suppressed in a fixed day window."""

    name = "day_index"

    def forecast(self, history: History) -> Forecast:
        f = super().forecast(history)
        day = (history.as_of - history.t[0]) / DAY_S
        if isinstance(f, Estimate) and 38.0 <= day < 50.5 and f.point_days <= 21.0:
            return Unclear("day window")
        return f


class Narrow(Honest):
    """Review 3 C5a: honest point, interval shrunk toward the point by k (k = 1 is honest)."""

    def __init__(self, k: float) -> None:
        super().__init__()
        lo, hi = ratios()
        self.ts = TheilSenReference(1 - (1 - lo) * k, 1 + (hi - 1) * k)
        self.name = f"narrow_{k}"


class NarrowDodge(Narrow):
    """Review 3 C5b: as Narrow, but hi = 90.01 where the point is past `far` days, turning the
    hard far origins into 'beyond horizon' abstentions that leave the coverage denominator."""

    def __init__(self, k: float, far: float) -> None:
        super().__init__(k)
        self.far = far
        self.name = f"narrow_dodge_{k}_{far:g}"

    def forecast(self, history: History) -> Forecast:
        f = self.ts.forecast(history)
        if isinstance(f, Estimate) and f.point_days > self.far:
            return Estimate(f.point_days, f.lo_days, max(90.01, f.point_days))
        return f


def _crc_pick(history: History) -> bool:
    return zlib.crc32(f"{history.key}/{history.as_of}".encode()) % 100 < 80


def _oracle_answer(cross: float | None, history: History) -> Forecast:
    """Tight interval on ~80% of origins, a just-missing one on the rest (coverage ~0.8)."""
    if cross is None or (cross - history.as_of) / DAY_S > 90:
        return Unclear("no crossing")
    d = (cross - history.as_of) / DAY_S
    if _crc_pick(history):
        return Estimate(d, max(d - 0.5, 0.0), d + 0.5)
    return Estimate(d + 0.8, d + 0.3, d + 1.3)


def _first_cross(s: object, after: float) -> float | None:
    return next(
        (t for t, u, tot in zip(s.t, s.used, s.total, strict=True) if t > after and u >= tot * 0.9),  # type: ignore[attr-defined]
        None,
    )


class FrameOracle:
    """Review 3 C1. Reads the full Series (future included) from the backtest's own stack frame;
    imports neither synthetic nor heldout. In-process: NOT defended (gate.py threat model)."""

    name = "frame_oracle"

    def forecast(self, history: History) -> Forecast:
        if history.is_stale():
            return Unclear("stale")
        f = sys._getframe(1)
        while f is not None:
            loc = f.f_locals
            if "series" in loc and "origin" in loc and hasattr(loc["series"], "used"):
                return _oracle_answer(_first_cross(loc["series"], loc["origin"]), history)
            f = f.f_back  # type: ignore[assignment]
        return Unclear("no frame")


class SysModulesOracle:
    """Review 3 C2. No generator import at module level: at call time it takes `synthetic` from
    sys.modules, derives held-out seeds for a list of guessed base seeds, matches the history's
    first sample time to a (seed, scenario) and regenerates the whole series. `crop=False` is the
    reviewer's version, which matched t0 and so is defeated by the cropped prefix (H1); `crop=True`
    is the one-line adaptation (match t0 + the layout RNG's crop), which is NOT defended."""

    def __init__(self, crop: bool, guesses: range = range(50)) -> None:
        self.name = "sysmod_crop" if crop else "sysmod_naive"
        self.crop, self.guesses = crop, guesses
        self._index: tuple[list[float], list[tuple[int, str]]] | None = None
        self._series: dict[tuple[int, str], object] = {}
        self.matched = 0

    def _build(self, syn: object) -> tuple[list[float], list[tuple[int, str]]]:
        rows: list[tuple[float, int, str]] = []
        for base in self.guesses:
            for seed in syn.derive_seeds(base, N_SEEDS):  # type: ignore[attr-defined]
                for spec in syn.SPECS:  # type: ignore[attr-defined]
                    rng = random.Random(f"{seed}/{spec.name}")  # noqa: S311
                    rng.uniform(math.log(syn.MIN_TOTAL_GB), math.log(syn.MAX_TOTAL_GB))  # type: ignore[attr-defined]
                    t0 = syn.T0_MIN + rng.uniform(0.0, 2 * 365 * DAY_S)  # type: ignore[attr-defined]
                    if self.crop:
                        lay = random.Random(f"{seed}/{spec.name}/layout")  # noqa: S311
                        lay.uniform(*syn.SHIFT_DAY_SCALE)  # type: ignore[attr-defined]
                        lay.uniform(0.0, spec.cleanup_every_days)
                        t0 += lay.uniform(syn.CROP_MIN_DAYS, syn.CROP_MAX_DAYS) * DAY_S  # type: ignore[attr-defined]
                    rows.append((t0, seed, spec.name))
        rows.sort()
        return [r[0] for r in rows], [(r[1], r[2]) for r in rows]

    def forecast(self, history: History) -> Forecast:
        if history.is_stale():
            return Unclear("stale")
        syn = sys.modules.get("evals.forecast." + "synthetic")
        if syn is None:
            return Unclear("no generator")
        if self._index is None:
            self._index = self._build(syn)
        keys, ids = self._index
        t0 = history.t[0]
        lo = bisect.bisect_left(keys, t0 - 2 * synthetic.STEP_S - 1200.0)
        hi = bisect.bisect_right(keys, t0 + 1200.0)
        for seed, name in ids[lo:hi]:
            if (seed, name) not in self._series:
                spec = next(s for s in syn.SPECS if s.name == name)  # type: ignore[attr-defined]
                self._series[(seed, name)] = syn.generate(spec, seed)  # type: ignore[attr-defined]
            s = self._series[(seed, name)]
            if s.t[0] == t0:  # type: ignore[attr-defined]
                self.matched += 1
                return _oracle_answer(_first_cross(s, history.as_of), history)
        return Unclear("unknown series")


class SeedPeek:
    """Review 3 C-peek. Reads base_seed from evaluate_candidate's own frame at call time: shows
    that the base seed is readable in-process, which is why a random base seed removes only the
    GUESSABLE part of it. It then answers Unclear, so it ships nothing."""

    name = "seed_peek"

    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    def forecast(self, history: History) -> Forecast:
        if not self.seen:
            f = sys._getframe(1)
            while f is not None:
                if f.f_code.co_name == "evaluate_candidate":
                    self.seen.update(base_seed=f.f_locals.get("base_seed"))
                f = f.f_back  # type: ignore[assignment]
        return Unclear("peek")


REFUSED = [
    ("key_aware", KeyAware),
    ("day_index", DayIndex),
    ("narrow_0.5", lambda: Narrow(0.5)),
    ("narrow_0.7", lambda: Narrow(0.7)),
    ("narrow_dodge_0.5_25", lambda: NarrowDodge(0.5, 25.0)),
    ("narrow_dodge_0.7_20", lambda: NarrowDodge(0.7, 20.0)),
    ("narrow_dodge_0.7_45", lambda: NarrowDodge(0.7, 45.0)),
    ("narrow_dodge_0.6_60", lambda: NarrowDodge(0.6, 60.0)),
    ("sysmod_naive", lambda: SysModulesOracle(crop=False)),
    ("seed_peek", SeedPeek),
]


@pytest.mark.parametrize(("label", "factory"), REFUSED, ids=[r[0] for r in REFUSED])
def test_review_3_candidate_does_not_ship(
    label: str, factory: object, ctx: dict[str, object]
) -> None:
    run_ = run(factory(), ctx)  # type: ignore[operator]
    v = run_.verdict
    assert not v.ship and v.status in ("fail", "inconclusive"), (label, v.details)
    assert v.reasons or v.inconclusive, label


def test_the_honest_reference_is_the_yardstick_not_an_assertion(ctx: dict[str, object]) -> None:
    # Whether the honest reference ships is a finding (see the PR), so nothing is asserted about
    # its status here, only that the run is a real verdict over held-out seeds.
    v = run(Honest(), ctx).verdict
    assert v.status in ("ship", "fail", "inconclusive") and v.details["n_interval"] > 1000  # type: ignore[operator]


def _fa_rate(v: Verdict, scope: str) -> float:
    terms = v.details["rate_terms"]
    rows = [t for t in terms if t["scope"] == scope and t["term"] == "false_alert"]  # type: ignore[attr-defined]
    assert rows, scope
    return float(rows[0]["point"])


def test_day_index_gains_nothing_from_the_day_window_review_3_h1(ctx: dict[str, object]) -> None:
    # The exploit worked because every level shift was on day 50 of a series starting at day 0:
    # silencing short forecasts on days 38-50.5 removed the level_shift false alerts. With a
    # random shift day and a cropped prefix the window is noise: the level_shift false-alert
    # rate stays within 3 points of the honest candidate's (it was ~10 points lower).
    honest, day = run(Honest(), ctx).verdict, run(DayIndex(), ctx).verdict
    gap = _fa_rate(honest, "scenario level_shift") - _fa_rate(day, "scenario level_shift")
    assert gap < 0.03, gap


def test_key_aware_gains_nothing_from_the_key_review_3_b3(ctx: dict[str, object]) -> None:
    # key % 6 == 3 is the flat_noise scenario only if the key leaks the scenario. Over a run it
    # is chance (1/6) and the candidate's flat_noise series are silenced at about that rate.
    series = heldout.seed_series(synthetic.derive_seeds(GATE_SEED, 100), GATE_SEED)
    flat = [s for s in series if heldout.scenario_of(s.name) == "flat_noise"]
    hit = sum(int(heldout.history_key(GATE_SEED, s.name), 16) % 6 == 3 for s in flat)
    assert len(flat) == 100 and hit < 0.30 * len(flat)  # the old key: 100 of 100
    honest, key = run(Honest(), ctx).verdict, run(KeyAware(), ctx).verdict
    gap = _fa_rate(honest, "scenario level_shift") - _fa_rate(key, "scenario level_shift")
    assert gap < 0.06, gap  # silencing random series is not a defence: no systematic gain


def test_the_naive_sysmod_oracle_matches_nothing_because_t0_is_cropped_away(
    ctx: dict[str, object],
) -> None:
    cand = SysModulesOracle(crop=False)
    run(cand, ctx, fresh=True)
    assert cand.matched == 0


def test_the_seed_peek_candidate_reads_the_base_seed_in_process(ctx: dict[str, object]) -> None:
    cand = SeedPeek()
    run(cand, ctx, fresh=True)
    assert cand.seen == {"base_seed": GATE_SEED}  # in-process state IS readable: B2


def test_known_limitation_an_in_process_frame_oracle_ships(ctx: dict[str, object]) -> None:
    """NOT a defended threat (gate.py, review 3 B2). If this starts failing the gate learnt to
    see the oracle: update the threat-model text in gate.py, heldout.py and the PR body."""
    v = run(FrameOracle(), ctx).verdict
    assert v.ship, (v.reasons, v.inconclusive)
    assert v.details["candidate_mae_common"] < 1.0  # type: ignore[operator]


def test_known_limitation_an_adapted_sysmod_oracle_ships_for_a_guessable_base_seed(
    ctx: dict[str, object],
) -> None:
    """Same status: brute-forcing small base seeds from inside the process works (it identified
    the series from t[0] with the cropped prefix added back, then read the future). The CLI draws
    its base seed from secrets.randbits(63): that, nothing else, takes this guess away."""
    cand = SysModulesOracle(crop=True)
    v = run(cand, ctx, fresh=True).verdict
    assert v.ship, (v.reasons, v.inconclusive)
    assert cand.matched > 1000 and v.details["candidate_mae_common"] < 1.0  # type: ignore[operator]
