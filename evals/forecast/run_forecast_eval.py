from __future__ import annotations

# CLI: runs the baselines through the rolling-origin backtest on the synthetic series and,
# optionally, one real growth.sqlite3, then writes <out>.json and <out>.md (provenance included).
#   python evals/forecast/run_forecast_eval.py --synthetic [--real PATH] --out OUT.json
# No default for --real: the real profile is never read unless a path is named.
import argparse
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # so `python evals/forecast/run_forecast_eval.py` finds the package

from evals.forecast import backtest as bt  # noqa: E402
from evals.forecast import metrics as mx  # noqa: E402
from evals.forecast import synthetic  # noqa: E402
from evals.forecast.forecaster import LastWeekDelta, LinearTrend7d  # noqa: E402
from evals.forecast.series import DAY_S, THRESHOLD_FRAC, Series, load_real_series  # noqa: E402

MAX_GAP_S = 12 * 3600.0  # a longer hole ends a continuous stretch of snapshots


def _git_sha() -> str:
    r = subprocess.run(  # noqa: S603 -- fixed argv, no shell
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return r.stdout.strip() or "unknown"


def longest_continuous_days(s: Series) -> float:
    """Longest stretch whose consecutive samples are <= MAX_GAP_S apart, in days."""
    best = start = 0.0
    for i in range(len(s)):
        if i and s.t[i] - s.t[i - 1] > MAX_GAP_S:
            start = s.t[i]
        elif i == 0:
            start = s.t[0]
        best = max(best, s.t[i] - start)
    return best / DAY_S


def evaluate(s: Series, frac: float) -> dict[str, object]:
    out: dict[str, object] = {}
    for f in (LinearTrend7d(frac), LastWeekDelta(frac)):
        out[f.name] = asdict(mx.summarize(bt.backtest(s, f, threshold_frac=frac)))
    return out


def real_section(path: Path, frac: float) -> dict[str, object]:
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
    return {
        "source": path.name,
        "n_points": len(s),
        "calendar_span_days": round(s.span_days(), 2),
        "longest_continuous_days": round(cont, 2),
        "latest_used_pct": round(100 * s.used[-1] / s.total[-1], 1) if len(s) else None,
        "status": "evaluable" if not reasons else "insufficient history: " + "; ".join(reasons),
        "results": evaluate(s, frac) if len(s) else {},
    }


def _fmt(x: object, nd: int = 1) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}"  # type: ignore[str-format]


def markdown(rep: dict[str, object]) -> str:
    prov = rep["provenance"]
    lines = [
        "# Days-to-full forecast eval: baselines",
        "",
        f"Code SHA `{prov['git_sha']}` (HEAD when generated), seed {prov['seed']}. "  # type: ignore[index]
        "No candidate forecaster yet, so the ship gate was not run. "
        "Coverage is n/a for baselines (they give no interval).",
        "",
        "## Synthetic series (per series, per baseline)",
        "",
        "| series | baseline | origins | abstain | scored | MAE d | median AE d | false crossings "
        "| missed alerts | false alerts | mean lead d |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, res in rep["synthetic"].items():  # type: ignore[attr-defined]
        for base, m in res["results"].items():
            lead = m["lead_times_days"]
            lines.append(
                f"| {name} | {base} | {m['n_origins']} | {_fmt(m['abstention_rate'], 2)} "
                f"| {m['n_scored']} | {_fmt(m['mae_days'])} | {_fmt(m['median_ae_days'])} "
                f"| {m['n_false_crossing']} | {m['n_missed_alerts']} | {m['n_false_alerts']} "
                f"| {_fmt(sum(lead) / len(lead) if lead else None)} |"
            )
    if "real" in rep:
        r = rep["real"]
        lines += [
            "",
            "## Real snapshots",
            "",
            f"- source `{r['source']}`: {r['n_points']} points over {r['calendar_span_days']} d "  # type: ignore[index]
            f"({r['longest_continuous_days']} d continuous), C: {r['latest_used_pct']}% used",  # type: ignore[index]
            f"- status: **{r['status']}**",  # type: ignore[index]
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--synthetic", action="store_true", required=True)
    ap.add_argument("--real", type=Path, help="path to a growth.sqlite3 (opened read-only)")
    ap.add_argument("--out", type=Path, required=True, help="report .json path (.md alongside)")
    ap.add_argument("--seed", type=int, default=synthetic.SEED)
    args = ap.parse_args(argv)
    frac = THRESHOLD_FRAC
    rep: dict[str, object] = {
        "provenance": {
            "git_sha": _git_sha(),
            "seed": args.seed,
            "threshold_frac": frac,
            "min_history_days": bt.MIN_HISTORY_DAYS,
            "horizon_days": bt.HORIZON_DAYS,
            "origin_step_hours": bt.STEP_S / 3600,
            "alert_days": mx.ALERT_DAYS,
            "nominal_coverage": mx.NOMINAL_COVERAGE,
        },
        "synthetic": {
            s.name: {"params": s.params, "results": evaluate(s, frac)}
            for s in synthetic.all_synthetic(args.seed)
        },
    }
    if args.real:
        rep["real"] = real_section(args.real, frac)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    args.out.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
