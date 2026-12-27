from __future__ import annotations

# CLI: the gap-tolerant candidate, the baselines and the 14-day reference on PCs that are not always
# on (gaps.PATTERNS) and on the gap-free set, over held-out seeds; writes <out>.json and <out>.md.
#   python evals/forecast/run_gap_eval.py --out OUT.json [--real PATH] [--jobs 4]
# Nothing in the gate is changed or relaxed. The spec's two baselines are run as they are; because
# they need 7 days without a 12.5 h hole they mostly do not answer here, so their arithmetic is also
# run behind the candidate's input rule ("..._gaps") to give the candidate something to beat. The
# gate is applied against that pair, and on the gap-free set against the original pair as well.
# The candidate's two interval ratios are fitted once, on the calibration seeds of every pattern.
import argparse
import json
import secrets
import statistics
import sys
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # so `python evals/forecast/run_gap_eval.py` finds the package

from evals.forecast import backtest as bt  # noqa: E402
from evals.forecast import evaluate as ev  # noqa: E402
from evals.forecast import gap_tolerant as gt  # noqa: E402
from evals.forecast import gaps, heldout, synthetic  # noqa: E402
from evals.forecast import metrics as mx  # noqa: E402
from evals.forecast.backtest import OriginResult  # noqa: E402
from evals.forecast.forecaster import (  # noqa: E402
    Estimate,
    Forecaster,
    LastWeekDelta,
    LinearTrend7d,
)
from evals.forecast.gate import ship_gate  # noqa: E402
from evals.forecast.heldout import Results  # noqa: E402
from evals.forecast.series import Series, load_real_series  # noqa: E402

ALWAYS_ON = "always_on"
SETTINGS = (ALWAYS_ON, *(p.name for p in gaps.PATTERNS))
ORIGINAL = ("baseline_linear_7d", "baseline_delta_7d")
RELAXED = ("baseline_linear_7d_gaps", "baseline_delta_7d_gaps")
CANDIDATE = gt.GapTolerantTheilSen.name
# The alert goes by this quantile of truth / point, picked by `lowest_allowed` on --development
# seeds; a test compares it with the committed development report. The rule was fixed before that
# run. It stays a tenth under the gate's 25% cap, because the rate has to hold on other disks too.
ALERT_QUANTILE = 0.50
MAX_WORST_FALSE_ALERT_RATE = 0.225
CURVE_QUANTILES = (0.5, 0.45, 0.4, 0.35, 0.3, 0.25, 0.2, 0.15, 0.1, 0.05)


def _series(setting: str, seed: int, catch_up: bool) -> list[Series]:
    if setting == ALWAYS_ON:
        return synthetic.all_synthetic(seed)
    pattern = next(p for p in gaps.PATTERNS if p.name == setting)
    return [gaps.generate(spec, seed, pattern, catch_up).series for spec in synthetic.SPECS]


def one_seed(
    setting: str, seed: int, base_seed: int, forecasters: Sequence[Forecaster], catch_up: bool
) -> Results:
    """Every forecaster on one seed's six disks. With gaps, the question is asked at a snapshot."""
    out: Results = {f.name: {} for f in forecasters}
    gapped = setting != ALWAYS_ON
    for s in _series(setting, seed, catch_up):
        name = heldout.series_name(s.name, seed)
        s = replace(s, name=name)
        key = heldout.history_key(base_seed, f"{setting}/{name}")
        for f in forecasters:
            out[f.name][name] = bt.backtest(s, f, history_key=key, after_snapshot=gapped)
    return out


def run(
    pool: ProcessPoolExecutor,
    setting: str,
    seeds: Sequence[int],
    base_seed: int,
    forecasters: Sequence[Forecaster],
    catch_up: bool = True,
) -> Results:
    futures = [pool.submit(one_seed, setting, s, base_seed, forecasters, catch_up) for s in seeds]
    out: Results = {f.name: {} for f in forecasters}
    for fut in futures:
        for name, per in fut.result().items():
            out[name].update(per)
    return out


def flat(results: Results) -> dict[str, list[OriginResult]]:
    return {n: [r for rs in per.values() for r in rs] for n, per in results.items()}


def ratios(rs: list[OriginResult]) -> list[float]:
    """truth / point where the point is inside the horizon (as evaluate.calibrate_theil_sen)."""
    return [
        r.truth_days / r.forecast.point_days
        for r in rs
        if isinstance(r.forecast, Estimate)
        and r.truth_days is not None
        and 0.0 < r.forecast.point_days <= bt.HORIZON_DAYS
    ]


def first_answer_days(rs_by_series: dict[str, list[OriginResult]]) -> list[float]:
    """Per disk: days from its first snapshot to the first forecast."""
    out = []
    for rs in rs_by_series.values():
        first = next((r.history_days for r in rs if isinstance(r.forecast, Estimate)), None)
        if first is not None:
            out.append(first)
    return out


def table(results: Results) -> dict[str, dict[str, object]]:
    out: dict[str, dict[str, object]] = {}
    for name, per in results.items():
        rs = [r for x in per.values() for r in x]
        s = mx.summarize(rs, require_interval=name in (CANDIDATE, "theil_sen_14d"))
        answered = [any(isinstance(r.forecast, Estimate) for r in x) for x in per.values()]
        out[name] = {
            "origins": s.n_origins,
            "answered": s.n_estimates,
            "disks": len(per),
            "disks_answered": sum(answered),
            "scored": s.n_scored,
            "mae_days": s.mae_days,
            "median_ae_days": s.median_ae_days,
            "coverage": s.coverage if name in (CANDIDATE, "theil_sen_14d") else None,
            "median_width_days": s.median_width_days,
            "abstention_near_crossing": s.abstention_rate_near_crossing,
            "false_crossing_rate": s.false_crossing_rate,
            "alerts": s.n_alerts,
            "false_alerts": s.n_false_alerts,
            "missed": s.n_missed_alerts,
            "crossings": s.n_crossings,
            "median_lead_days": statistics.median(s.lead_times_days) if s.lead_times_days else None,
        }
    return out


def common_mae(results: Results, names: Sequence[str]) -> dict[str, object]:
    errs = mx.common_support_errors({n: flat(results)[n] for n in names})
    return {
        "n": len(errs[names[0]]),
        **{n: statistics.fmean(e) if e else None for n, e in errs.items()},
    }


def gate(
    results: Results, bases: Sequence[str], ref: mx.ReferenceInterval | None, base_seed: int
) -> dict[str, object]:
    v = ship_gate(CANDIDATE, list(bases), results, ref, rng_seed=base_seed)
    d = v.details
    keep = ("candidate_mae_common", "baselines_mae_median_common", "winkler_candidate")
    return {
        "against": list(bases),
        "status": v.status,
        "failed": v.reasons,
        "inconclusive": v.inconclusive,
        **{k: d[k] for k in (*keep, "winkler_reference", "coverage_by_scenario") if k in d},
    }


def real(path: Path, candidate: Forecaster) -> dict[str, object]:
    """The candidate on the real snapshots: what it would say now, and what is still missing."""
    out: dict[str, object] = {}
    for drive in ("C:\\", "D:\\"):
        s = load_real_series(path, drive)
        if not len(s):
            continue
        h = s.upto(s.t[-1])
        t = h.t[gt.window_start(h.t) :]
        f = candidate.forecast(h)
        rs = bt.backtest(s, candidate, after_snapshot=True)
        out[drive] = {
            "snapshots": len(s),
            "span_days": round(s.span_days(), 2),
            "observed_days": round(gt.observed_days(t), 2),
            "snapshots_in_window": len(t),
            "used_pct": round(100 * s.used[-1] / s.total[-1], 1),
            "now": asdict(f),
            "origins": len(rs),
            "answered": sum(isinstance(r.forecast, Estimate) for r in rs),
        }
    return out


def alert_curve(rs: list[OriginResult], ratio: dict[str, float]) -> dict[str, dict[str, object]]:
    """Missed and false alerts when the alert goes by each ratio x point, on the same forecasts,
    pooled and for the disk scenario with the most false alerts (the gate caps both)."""

    def score(rows: list[OriginResult], x: float) -> mx.Summary:
        return mx.summarize(
            [
                replace(r, forecast=replace(r.forecast, alert_days=r.forecast.point_days * x))
                if isinstance(r.forecast, Estimate)
                else r
                for r in rows
            ]
        )

    by_scenario: dict[str, list[OriginResult]] = {}
    for r in rs:
        by_scenario.setdefault(heldout.scenario_of(r.series), []).append(r)
    out: dict[str, dict[str, object]] = {}
    for name, x in {"point": 1.0, **ratio}.items():
        s = score(rs, x)
        per = {n: score(rows, x).false_alert_rate or 0.0 for n, rows in by_scenario.items()}
        worst = max(per, key=lambda n: per[n])
        out[name] = {
            "ratio": x,
            "missed": s.n_missed_alerts,
            "crossings": s.n_crossings,
            "false_alerts": s.n_false_alerts,
            "alerts": s.n_alerts,
            "worst_scenario": worst.partition("+")[0],
            "worst_false_alert_rate": per[worst],
            "median_lead_days": statistics.median(s.lead_times_days) if s.lead_times_days else None,
        }
    return out


def lowest_allowed(curves: Sequence[dict[str, dict[str, object]]]) -> str:
    """The lowest quantile that, with every quantile above it, stays within the allowed rate of
    false alerts in every usage pattern, pooled and on its worst disk scenario."""
    best = "point"
    for name in (f"q{q:.2f}" for q in CURVE_QUANTILES):
        for m in (c[name] for c in curves):
            pooled = float(m["false_alerts"]) / max(int(m["alerts"]), 1)  # type: ignore[arg-type,call-overload]
            worst = float(m["worst_false_alert_rate"])  # type: ignore[arg-type]
            if max(pooled, worst) > MAX_WORST_FALSE_ALERT_RATE:
                return best
        best = name
    return best


def seeds_for(base_seed: int, n: int, development: bool) -> tuple[str, list[int]]:
    label = "development" if development else "held-out"
    return label, list(synthetic.derive_seeds(base_seed, n, label))


def fmt(x: object, nd: int = 1) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}" if isinstance(x, float) else str(x)


def markdown(rep: dict[str, object]) -> str:
    lines = [
        "# Forecasts on a PC that is not always on",
        "",
        f"Code `{rep['git_sha']}`, base seed {rep['base_seed']}, {rep['n_seeds']} "
        f"{rep['seed_label']} seeds"
        " x 6 disks per setting. With gaps, a forecast is asked for at a snapshot, about once a "
        f"day. Lowest alert quantile within {MAX_WORST_FALSE_ALERT_RATE:.1%} false alerts here: "
        f"{rep['lowest_allowed_quantile']}. MAE is over each "
        "forecaster's own answers; the common-support line compares them on the same origins. "
        "Baselines have no interval, so coverage is n/a.",
    ]
    for setting, sec in rep["settings"].items():  # type: ignore[attr-defined]
        lines += [
            "",
            f"## {setting}",
            "",
            "| forecaster | disks answered | answered | MAE d | median AE d | coverage | width d "
            "| abstain near | false crossing | false alerts | missed | lead d |",
            "|---" * 12 + "|",
        ]
        for n, m in sec["table"].items():
            lines.append(
                f"| `{n}` | {m['disks_answered']}/{m['disks']} | {m['answered']}/{m['origins']} "
                f"| {fmt(m['mae_days'])} | {fmt(m['median_ae_days'])} | {fmt(m['coverage'], 2)} "
                f"| {fmt(m['median_width_days'])} | {fmt(m['abstention_near_crossing'], 2)} "
                f"| {fmt(m['false_crossing_rate'], 3)} | {m['false_alerts']}/{m['alerts']} "
                f"| {m['missed']}/{m['crossings']} | {fmt(m['median_lead_days'])} |"
            )
        lines += [
            "",
            "| alert goes by | x point | missed | false alerts | worst scenario | median lead d |",
            "|---" * 6 + "|",
        ]
        for n, m in sec["alert_curve"].items():
            here = " (used)" if n == rep["alert_quantile"] else ""
            lines.append(
                f"| {n}{here} | {m['ratio']:.2f} "
                f"| {m['missed']}/{m['crossings']} ({m['missed'] / max(m['crossings'], 1):.0%}) "
                f"| {m['false_alerts']}/{m['alerts']} "
                f"({m['false_alerts'] / max(m['alerts'], 1):.0%}) "
                f"| {m['worst_false_alert_rate']:.1%} `{m['worst_scenario']}` "
                f"| {fmt(m['median_lead_days'])} |"
            )
        c = sec["common"]
        same = ", ".join(f"`{k}` {fmt(v)} d" for k, v in c.items() if k != "n")
        lines += ["", f"Same origins (n = {c['n']}): {same}."]
        for g in sec["gate"]:
            lines.append(
                f"\nGate against {', '.join(f'`{b}`' for b in g['against'])}: **{g['status']}**."
            )
            lines += [f"- failed: {r}" for r in g["failed"]]
            lines += [f"- inconclusive: {r}" for r in g["inconclusive"]]
    if "real" in rep:
        lines += ["", "## Real snapshots", ""]
        lines += [f"- {k} {v}" for k, v in rep["real"].items()]  # type: ignore[attr-defined]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    from evals.forecast.run_forecast_eval import _git_state

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--real", type=Path, help="path to a growth.sqlite3 (opened read-only)")
    ap.add_argument("--base-seed", type=int, default=None)
    ap.add_argument("--n-seeds", type=int, default=synthetic.N_HELD_OUT)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--settings", nargs="*", default=list(SETTINGS), choices=SETTINGS)
    ap.add_argument("--no-catch-up", action="store_true", help="only the 4-hourly snapshots")
    ap.add_argument("--allow-dirty", action="store_true")
    ap.add_argument(
        "--development",
        action="store_true",
        help="draw the seeds under another label, for choosing ALERT_QUANTILE; never a verdict",
    )
    ap.add_argument(
        "--keep-events",
        action="store_true",
        help="the second round's rule, where a one-time jump counts as pace (for a comparison)",
    )
    args = ap.parse_args(argv)
    sha, dirty = _git_state()
    if (sha is None or dirty) and not args.allow_dirty:
        sys.stderr.write("refusing to write a report: git SHA unknown or tree dirty\n")
        return 2
    base_seed = args.base_seed if args.base_seed is not None else secrets.randbits(63)
    label, seeds = seeds_for(base_seed, args.n_seeds, args.development)
    if why := heldout.check_disjoint(seeds, synthetic.CALIBRATION_SEEDS):
        sys.stderr.write(why + "\n")
        return 2
    up = not args.no_catch_up
    original: list[Forecaster] = [LinearTrend7d(), LastWeekDelta()]
    relaxed: list[Forecaster] = [gt.LinearTrendGaps(), gt.LastWeekDeltaGaps()]
    rep: dict[str, object] = {
        "git_sha": f"{sha} (dirty)" if dirty else sha,
        "base_seed": base_seed,
        "n_seeds": len(seeds),
        "seed_label": label,
        "alert_quantile": f"q{ALERT_QUANTILE:.2f}",
        "events_left_out": not args.keep_events,
        "catch_up": up,
        "settings": {},
    }
    with ProcessPoolExecutor(args.jobs) as pool:
        cal_seeds = synthetic.CALIBRATION_SEEDS
        plain = gt.GapTolerantTheilSen(events=not args.keep_events)
        cal = {
            s: run(pool, s, cal_seeds, 0, [*original, *relaxed, plain], up) for s in args.settings
        }
        rr = [x for res in cal.values() for x in ratios(flat(res)[plain.name])]
        curve = {f"q{q:.2f}": min(mx.quantile(rr, q), 1.0) for q in CURVE_QUANTILES}
        cand = gt.GapTolerantTheilSen(
            mx.quantile(rr, 0.10),
            mx.quantile(rr, 0.90),
            alert_ratio=mx.quantile(rr, ALERT_QUANTILE),
            events=not args.keep_events,
        )
        rep["interval_ratios"] = [cand.lo_ratio, cand.hi_ratio]
        everyone = [*original, *relaxed, ev.calibrate_theil_sen(), cand]
        for setting in args.settings:
            res = run(pool, setting, seeds, base_seed, everyone, up)
            gates = []
            for names in (ORIGINAL, RELAXED):
                ref = mx.fit_reference({n: flat(cal[setting])[n] for n in names}, cal_seeds)
                if setting == ALWAYS_ON or names is RELAXED:
                    gates.append(gate(res, names, ref, base_seed))
            rep["settings"][setting] = {  # type: ignore[index]
                "table": table(res),
                "alert_curve": alert_curve(flat(res)[CANDIDATE], curve),
                "common": common_mae(res, [*RELAXED, CANDIDATE]),
                "first_answer_median_days": {
                    n: statistics.median(d) if (d := first_answer_days(per)) else None
                    for n, per in res.items()
                },
                "gate": gates,
            }
    curves = [sec["alert_curve"] for sec in rep["settings"].values()]  # type: ignore[attr-defined]
    rep["lowest_allowed_quantile"] = lowest_allowed(curves)
    if args.real:
        rep["real"] = real(args.real, cand)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    args.out.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
