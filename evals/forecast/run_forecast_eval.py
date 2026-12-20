from __future__ import annotations

# CLI: runs the baselines and the honest Theil-Sen reference through the rolling-origin backtest on
# held-out synthetic seeds (derived from the base seed) and, optionally, one real growth.sqlite3,
# then writes <out>.json and <out>.md (provenance included).
#   python evals/forecast/run_forecast_eval.py --synthetic [--real PATH] --out OUT.json
# No default for --real: the real profile is never read unless a path is named. The report is
# refused unless the code SHA is known and the tree clean (--allow-dirty stamps it "dirty").
# The BASE seed is drawn with secrets.randbits(63) and recorded in the report (review 3 B2):
# the 100 held-out seeds are derived from it, so a run cannot be anticipated by guessing small
# seeds. --base-seed N pins it for reproduction (the committed report does). A report is a record
# of one run; a candidate must be gated at a base seed it has never seen. This removes the
# guessable part of the seed only: code in the gate's own process can still read it (gate.py).
import argparse
import hashlib
import json
import secrets
import statistics
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # so `python evals/forecast/run_forecast_eval.py` finds the package

from evals.forecast import backtest as bt  # noqa: E402
from evals.forecast import cluster_bootstrap as cb  # noqa: E402
from evals.forecast import evaluate as ev  # noqa: E402
from evals.forecast import gate as gt  # noqa: E402
from evals.forecast import heldout, synthetic  # noqa: E402
from evals.forecast import metrics as mx  # noqa: E402
from evals.forecast.backtest import OriginResult  # noqa: E402
from evals.forecast.forecaster import LastWeekDelta, LinearTrend7d  # noqa: E402
from evals.forecast.series import (  # noqa: E402
    DAY_S,
    MAX_CONTINUITY_GAP_S,
    THRESHOLD_FRAC,
    Series,
    load_real_series,
)

Results = dict[str, dict[str, list[OriginResult]]]  # results[forecaster][series]


def _git_state() -> tuple[str | None, bool]:
    """(HEAD sha, tree dirty). Fails closed: any git failure is (None, True), never a default."""

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 -- fixed argv, no shell
            ["git", "-C", str(ROOT), *args],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )

    head, status = git("rev-parse", "HEAD"), git("status", "--porcelain")
    if head.returncode or status.returncode or not head.stdout.strip():
        return None, True
    return head.stdout.strip(), bool(status.stdout.strip())


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def longest_continuous_days(s: Series) -> float:
    """Longest stretch whose consecutive samples are <= MAX_CONTINUITY_GAP_S apart, in days."""
    best = start = 0.0
    for i in range(len(s)):
        if i and s.t[i] - s.t[i - 1] > MAX_CONTINUITY_GAP_S:
            start = s.t[i]
        elif i == 0:
            start = s.t[0]
        best = max(best, s.t[i] - start)
    return best / DAY_S


def run_backtests(series: list[Series], frac: float, base_seed: int = 0) -> Results:
    """Both baselines over `series`; each history gets the opaque hash key of (base seed, name)."""
    bases = [LinearTrend7d(frac), LastWeekDelta(frac)]
    return heldout.run_forecasters(bases, series, frac, base_seed)


def summaries(results: Results, candidate: str | None = None) -> dict[str, dict[str, object]]:
    """{forecaster: {scenario: summary, ..., "pooled": summary}} as plain dicts. The candidate's
    summaries require an interval on every estimate (a missing one is a coverage miss)."""
    out: dict[str, dict[str, object]] = {}
    for name, per in results.items():
        need = name == candidate
        by_scen: dict[str, list[OriginResult]] = {}
        for s, rs in per.items():
            by_scen.setdefault(heldout.scenario_of(s), []).extend(rs)
        out[name] = {
            sc: asdict(mx.summarize(rs, require_interval=need)) for sc, rs in by_scen.items()
        }
        flat = [r for rs in per.values() for r in rs]
        out[name]["pooled"] = asdict(mx.summarize(flat, require_interval=need))
    return out


def verdict_dict(v: gt.Verdict) -> dict[str, object]:
    """A verdict as the report stores it: the status (ship / fail / inconclusive), the failed
    terms, the inconclusive ones (rates whose CI straddles a cap) and the numbers."""
    return {
        "ship": v.ship,
        "status": v.status,
        "reasons": v.reasons,
        "inconclusive": v.inconclusive,
        "details": v.details,
    }


def gate_verdicts(
    results: Results, reference: mx.ReferenceInterval | None, base_seed: int = 0
) -> dict[str, object]:
    """Each baseline run through the gate as if it were the candidate, against the other(s)."""
    out: dict[str, object] = {}
    for name in results:
        others = [b for b in results if b != name]
        out[name] = verdict_dict(gt.ship_gate(name, others, results, reference, rng_seed=base_seed))
    return out


def real_section(path: Path, frac: float, base_seed: int = 0) -> dict[str, object]:
    s = load_real_series(path)
    cont = longest_continuous_days(s)
    crossing = bt.first_crossing(s, s.t[0], frac) if len(s) else None
    reasons = []
    if cont < bt.MIN_HISTORY_DAYS + 1:
        reasons.append(
            f"longest continuous history {cont:.1f} d, need >= {bt.MIN_HISTORY_DAYS:.0f}+1"
        )
    if crossing is None:
        reasons.append("no observed crossing (every origin is right-censored; MAE not computable)")
    res = run_backtests([s], frac, base_seed) if len(s) else {}
    return {
        "source": path.name,
        "sha256": _sha256(path),
        "n_points": len(s),
        "calendar_span_days": round(s.span_days(), 2),
        "longest_continuous_days": round(cont, 2),
        "latest_used_pct": round(100 * s.used[-1] / s.total[-1], 1) if len(s) else None,
        "status": "evaluable" if not reasons else "insufficient history: " + "; ".join(reasons),
        "results": {n: v[s.name] for n, v in summaries(res).items()} if res else {},
    }


def _fmt(x: object, nd: int = 1) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}"  # type: ignore[str-format]


HEADER = (
    "| series | forecaster | origins | abstain | abstain near crossing | scored | MAE d "
    "| median AE d | coverage | beyond horizon | false crossings | alerts | false alerts "
    "| missed | median lead d |\n" + "|---" * 15 + "|"
)


def _row(series: str, base: str, m: dict[str, object]) -> str:
    lead: list[float] = m["lead_times_days"]  # type: ignore[assignment]
    median = statistics.median(lead) if lead else None
    return (
        f"| {series} | {base} | {m['n_origins']} | {_fmt(m['abstention_rate'], 2)} "
        f"| {_fmt(m['abstention_rate_near_crossing'], 2)} | {m['n_scored']} "
        f"| {_fmt(m['mae_days'])} | {_fmt(m['median_ae_days'])} | {_fmt(m['coverage'], 2)} "
        f"| {m['n_beyond_horizon']} | {m['n_false_crossing']}/{m['n_no_crossing_origins']} "
        f"| {m['n_alerts']} | {m['n_false_alerts']} | {m['n_missed_alerts']}/{m['n_crossings']} "
        f"| {_fmt(median)} |"
    )


def _gate_lines(name: str, g: dict[str, object]) -> list[str]:
    d: dict[str, object] = g["details"]  # type: ignore[assignment]
    status = str(g.get("status", "fail"))
    words = {"ship": "ship", "fail": "refused", "inconclusive": "INCONCLUSIVE: run more seeds"}
    lines = [f"- `{name}`: ship = **{g['ship']}** ({words.get(status, status)})"]
    lines += [f"  - refused: {r}" for r in g["reasons"]]  # type: ignore[attr-defined]
    lines += [f"  - {r}" for r in g.get("inconclusive", [])]  # type: ignore[attr-defined]
    keys = (
        ("candidate_mae_common", "MAE on common support"),
        ("coverage_pooled", "pooled coverage"),
        ("n_interval", "countable intervals"),
        ("n_estimates", "estimates"),
        ("winkler_candidate", "mean Winkler"),
        ("winkler_reference", "reference mean Winkler"),
        ("abstention_near_crossings", "abstention near crossings"),
        ("abstention_cap", "abstention cap"),
        ("missed_alerts", "missed alerts"),
        ("best_baseline_missed_alerts", "best baseline missed alerts"),
        ("median_lead_days", "median lead d"),
    )
    shown = [f"{label} {_fmt(d[k], 3)}" for k, label in keys if k in d]
    if shown:
        lines.append("  - numbers: " + "; ".join(shown))
    cov = d.get("coverage_by_scenario")
    if cov:
        lines.append(
            "  - coverage by scenario: " + ", ".join(f"{k} {_fmt(v, 2)}" for k, v in cov.items())  # type: ignore[attr-defined]
        )
    terms: list[dict[str, object]] = d.get("rate_terms", [])  # type: ignore[assignment]
    if terms:
        lines.append("  - bootstrapped rates (95% series-cluster CI; cap/floor; outcome):")
        for t in terms:
            op = "<=" if t["kind"] == "max" else ">="
            outcome = str(t["outcome"])
            if outcome == "inconclusive" and t.get("point_beyond"):
                outcome += ", point over cap" if t["kind"] == "max" else ", point under floor"
            lines.append(
                f"    - {t['scope']} {str(t['term']).replace('_', ' ')}: {_fmt(t['point'], 3)} "
                f"[{_fmt(t['lo'], 3)}, {_fmt(t['hi'], 3)}] over {t['n_series']} series, must be "
                f"{op} {_fmt(t['bound'], 3)}: **{outcome}**"
            )
    return lines


def markdown(rep: dict[str, object]) -> str:
    prov: dict[str, object] = rep["provenance"]  # type: ignore[assignment]
    scen: dict[str, dict[str, dict[str, object]]] = rep["scenarios"]  # type: ignore[assignment]
    ref: dict[str, object] | None = rep["reference_interval"]  # type: ignore[assignment]
    lines = [
        "# Days-to-full forecast eval: baselines and the honest reference",
        "",
        f"Code SHA `{prov['git_sha']}`, base seed {prov['base_seed']}. Every number below is over "
        f"{prov['n_held_out_seeds']} held-out seeds derived from the base seed (listed under "
        "Seeds), 6 scenarios each, every series drawing its own start time, disk size "
        "(256 GB - 4 TB), starting fill, cadence jitter and dropped samples. The baselines are run "
        "through the ship gate as if they were candidates (having no intervals they cannot pass); "
        f"`{rep['honest_reference']['name']}` is an honest Theil-Sen reference candidate "  # type: ignore[index]
        "for documentation only: it is not in `src/` and was not tuned on these seeds (its two "
        "interval ratios come from the calibration seeds).",
        "",
        "Definitions. **Lead time** = crossing minus the start of the final run of alerts "
        f"(point <= {prov['alert_days']:g} d) that continues to the last origin before the "
        "crossing, bridging at most one non-alert day; **missed** = no such run, or one shorter "
        f"than {prov['min_lead_days']:g} d; an alert is **false** if no crossing was observed "
        "within alert + 7 d, or it precedes the final run. **Coverage** counts a censored origin "
        "whose interval ends inside the observed window as a miss and (for a candidate) a "
        "missing interval as a miss; a point or upper bound past the "
        f"{prov['horizon_days']:g}-day horizon is an abstention, **beyond horizon** counts them. "
        "**Abstain near crossing** is measured only on origins whose crossing is within "
        f"{prov['near_crossing_days']:g} d. Point forecasts are clipped at the horizon before "
        "scoring. Origins stop at the first crossing. The Winkler score uses alpha "
        f"{prov['winkler_alpha']:.1f}. A beyond-horizon estimate is excluded from coverage but is "
        "still an alert and still in MAE (an estimate with point <= 14 d and an upper bound past "
        "the horizon is both). **Verdict outcomes**: each bootstrapped rate (false-crossing, "
        "false-alert, missed-alert, per-scenario coverage floor) is judged on a "
        f"{prov['bootstrap_ci_level']:.0%} series-cluster bootstrap CI "
        f"({prov['bootstrap_resamples']} "
        "resamples, RNG seeded from the base seed): FAIL when the whole CI is beyond its cap, PASS "
        "when wholly inside, INCONCLUSIVE when it straddles (run more seeds); only an all-PASS "
        "verdict ships; an inconclusive term whose point estimate is already beyond its bound is "
        "labelled `point over cap` (`point under floor`). The false-alert cap is the absolute "
        f"{prov['max_false_alert_rate']} (no baseline-relative cap), pooled and per scenario; "
        "per-scenario terms apply only where at least "
        f"{prov['min_scenario_series']} distinct series stand behind the denominator.",
        "",
        "## Scenarios (pooled over the held-out seeds)",
        "",
        HEADER,
    ]
    for name, res in scen.items():
        lines += [_row(name, b, m) for b, m in res["results"].items()]  # type: ignore[attr-defined]
    lines += ["", "## Pooled over every scenario and seed", "", HEADER]
    pooled: dict[str, dict[str, object]] = rep["pooled"]  # type: ignore[assignment]
    lines += [_row("pooled", b, m) for b, m in pooled.items()]
    if ref:
        lines += [
            "",
            "## Reference interval (for the Winkler term)",
            "",
            f"Better baseline on the calibration seeds: `{ref['baseline']}`; its empirical "
            "10th/90th "
            f"percentile errors (truth - point) are {ref['lo_offset_days']:+.2f} d / "
            f"{ref['hi_offset_days']:+.2f} d over {ref['n_calibration']} scored origins. A "
            "candidate's mean Winkler score must not exceed this interval's.",
        ]
    lines += ["", "## Ship gate verdicts", ""]
    gates: dict[str, dict[str, object]] = rep["gate"]  # type: ignore[assignment]
    for b, g in gates.items():
        lines += _gate_lines(b, g)
    lines += [
        "",
        "## Seeds and per-seed results",
        "",
        f"Base seed {prov['base_seed']}. Held-out seeds: "
        + ", ".join(str(s) for s in prov["held_out_seeds"])  # type: ignore[attr-defined]
        + ". Calibration seeds (disjoint; reference interval and the honest reference's ratios "
        "only): "
        + ", ".join(str(s) for s in prov["calibration_seeds"])  # type: ignore[attr-defined]
        + ".",
        "",
        "| seed | forecaster | scored | MAE d | coverage | Winkler | abstain near | alerts "
        "| false alerts | missed | median lead d |\n" + "|---" * 11 + "|",
    ]
    for row in rep["per_seed"]:  # type: ignore[attr-defined]
        for name, m in row["forecasters"].items():
            lines.append(
                f"| {row['seed']} | {name} | {m['n_scored']} | {_fmt(m['mae_days'])} "
                f"| {_fmt(m['coverage'], 2)} | {_fmt(m['mean_winkler'])} "
                f"| {_fmt(m['abstention_near_crossing'], 2)} | {m['n_alerts']} "
                f"| {m['n_false_alerts']} | {m['n_missed_alerts']}/{m['n_crossings']} "
                f"| {_fmt(m['median_lead_days'])} |"
            )
    if "real" in rep:
        r = rep["real"]
        lines += [
            "",
            "## Real snapshots",
            "",
            f"- source `{r['source']}` (sha256 `{r['sha256']}`): {r['n_points']} points over "  # type: ignore[index]
            f"{r['calendar_span_days']} d "  # type: ignore[index]
            f"({r['longest_continuous_days']} d continuous), C: {r['latest_used_pct']}% used",  # type: ignore[index]
            f"- status: **{r['status']}**",  # type: ignore[index]
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--synthetic", action="store_true", required=True)
    ap.add_argument("--real", type=Path, help="path to a growth.sqlite3 (opened read-only)")
    ap.add_argument("--out", type=Path, required=True, help="report .json path (.md alongside)")
    ap.add_argument(
        "--base-seed",
        "--seed",
        dest="base_seed",
        type=int,
        default=None,
        help="pin the base seed (reproduction); default secrets.randbits(63), recorded",
    )
    ap.add_argument(
        "--n-seeds",
        type=int,
        default=synthetic.N_HELD_OUT,
        help="held-out seeds (the gate refuses fewer than 20; smaller values are for tests)",
    )
    ap.add_argument("--allow-dirty", action="store_true", help="stamp the SHA 'dirty' instead")
    args = ap.parse_args(argv)
    sha, dirty = _git_state()
    if sha is None:
        sys.stderr.write("refusing to write a report: git SHA unknown\n")
        return 2
    if dirty and not args.allow_dirty:
        sys.stderr.write("refusing to write a report: tree is dirty (--allow-dirty to stamp)\n")
        return 2
    explicit = args.base_seed is not None
    base_seed: int = args.base_seed if explicit else secrets.randbits(63)  # recorded below
    frac = THRESHOLD_FRAC
    bases = [LinearTrend7d(frac), LastWeekDelta(frac)]
    ref = heldout.calibrate_reference(bases, frac=frac)
    honest = ev.calibrate_theil_sen(frac=frac)
    run = ev.evaluate_candidate(
        honest, base_seed, baselines=bases, n_seeds=args.n_seeds, reference=ref, frac=frac
    )
    base_results = {b.name: run.results[b.name] for b in bases} if run.results else {}
    if not base_results:  # the honest reference was refused before any backtest ran
        series = heldout.seed_series(run.seeds, base_seed)
        base_results = heldout.run_forecasters(bases, series, frac, base_seed)
    results = {**base_results, **({honest.name: run.results[honest.name]} if run.results else {})}
    summ = summaries(results, honest.name)
    scenarios = {
        sc: {
            "n_series": len(run.seeds),
            "results": {n: summ[n][sc] for n in summ},
        }
        for sc in (s.name for s in synthetic.SPECS)
    }
    gate = gate_verdicts(base_results, ref, base_seed)
    gate[honest.name] = verdict_dict(run.verdict)
    rep: dict[str, object] = {
        "provenance": {
            "git_sha": f"{sha} (dirty)" if dirty else sha,
            "base_seed": base_seed,
            "base_seed_source": "--base-seed (pinned)" if explicit else "secrets.randbits(63)",
            "n_held_out_seeds": len(run.seeds),
            "held_out_seeds": list(run.seeds),
            "calibration_seeds": list(synthetic.CALIBRATION_SEEDS),
            "threshold_frac": frac,
            "min_history_days": bt.MIN_HISTORY_DAYS,
            "horizon_days": bt.HORIZON_DAYS,
            "origin_step_hours": bt.STEP_S / 3600,
            "alert_days": mx.ALERT_DAYS,
            "min_lead_days": mx.MIN_LEAD_DAYS,
            "near_crossing_days": mx.NEAR_CROSSING_DAYS,
            "nominal_coverage": mx.NOMINAL_COVERAGE,
            "winkler_alpha": mx.WINKLER_ALPHA,
            "bootstrap_resamples": cb.N_BOOT,
            "bootstrap_ci_level": cb.CI_LEVEL,
            "max_false_crossing_rate": gt.MAX_FALSE_CROSSING_RATE,
            "max_false_alert_rate": gt.MAX_FALSE_ALERT_RATE,
            "min_scenario_series": gt.MIN_SCENARIO_SERIES,
            "max_missed_frac": gt.MAX_MISSED_FRAC,
            "min_scenario_coverage": gt.MIN_SCENARIO_COVERAGE,
        },
        "reference_interval": asdict(ref) if ref else None,
        "honest_reference": {
            "name": honest.name,
            "lo_ratio": honest.lo_ratio,
            "hi_ratio": honest.hi_ratio,
            "window_days": honest.window_days,
        },
        "scenarios": scenarios,
        "pooled": {b: summ[b]["pooled"] for b in summ},
        "per_seed": run.per_seed,
        "gate": gate,
    }
    if args.real:
        rep["real"] = real_section(args.real, frac, base_seed)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    args.out.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
