from __future__ import annotations

# CLI: runs the baselines through the rolling-origin backtest on the synthetic series and,
# optionally, one real growth.sqlite3, then writes <out>.json and <out>.md (provenance included).
#   python evals/forecast/run_forecast_eval.py --synthetic [--real PATH] --out OUT.json
# No default for --real: the real profile is never read unless a path is named. The report is
# refused unless the code SHA is known and the tree clean (--allow-dirty stamps it "dirty").
import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))  # so `python evals/forecast/run_forecast_eval.py` finds the package

from evals.forecast import backtest as bt  # noqa: E402
from evals.forecast import gate as gt  # noqa: E402
from evals.forecast import metrics as mx  # noqa: E402
from evals.forecast import synthetic  # noqa: E402
from evals.forecast.backtest import OriginResult  # noqa: E402
from evals.forecast.forecaster import LastWeekDelta, LinearTrend7d  # noqa: E402
from evals.forecast.series import (  # noqa: E402
    DAY_S,
    MAX_GAP_S,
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
    """Longest stretch whose consecutive samples are <= MAX_GAP_S apart, in days."""
    best = start = 0.0
    for i in range(len(s)):
        if i and s.t[i] - s.t[i - 1] > MAX_GAP_S:
            start = s.t[i]
        elif i == 0:
            start = s.t[0]
        best = max(best, s.t[i] - start)
    return best / DAY_S


def run_backtests(series: list[Series], frac: float) -> Results:
    """Both baselines over `series`; each history gets an opaque key (s0, s1, ...), not the name."""
    return {
        f.name: {
            s.name: bt.backtest(s, f, threshold_frac=frac, history_key=f"s{i}")
            for i, s in enumerate(series)
        }
        for f in (LinearTrend7d(frac), LastWeekDelta(frac))
    }


def summaries(results: Results) -> dict[str, dict[str, object]]:
    """{baseline: {series: summary, ..., "pooled": summary}} as plain dicts."""
    out: dict[str, dict[str, object]] = {}
    for name, per in results.items():
        out[name] = {s: asdict(mx.summarize(rs)) for s, rs in per.items()}
        out[name]["pooled"] = asdict(mx.summarize([r for rs in per.values() for r in rs]))
    return out


def gate_verdicts(results: Results) -> dict[str, object]:
    """Each baseline run through the gate as if it were the candidate, against the other(s)."""
    out: dict[str, object] = {}
    for name in results:
        v = gt.ship_gate(name, [b for b in results if b != name], results)
        out[name] = {"ship": v.ship, "reasons": v.reasons, "details": v.details}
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
    res = run_backtests([s], frac) if len(s) else {}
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
    "| series | baseline | origins | abstain | abstain on crossings | scored | MAE d "
    "| median AE d | coverage | censored excluded | false crossings | alerts | false alerts "
    "| missed | mean lead d |\n" + "|---" * 15 + "|"
)


def _row(series: str, base: str, m: dict[str, object]) -> str:
    lead: list[float] = m["lead_times_days"]  # type: ignore[assignment]
    return (
        f"| {series} | {base} | {m['n_origins']} | {_fmt(m['abstention_rate'], 2)} "
        f"| {_fmt(m['abstention_rate_on_crossings'], 2)} | {m['n_scored']} "
        f"| {_fmt(m['mae_days'])} | {_fmt(m['median_ae_days'])} | {_fmt(m['coverage'], 2)} "
        f"| {m['n_censored_excluded']} | {m['n_false_crossing']}/{m['n_no_crossing_origins']} "
        f"| {m['n_alerts']} | {m['n_false_alerts']} | {m['n_missed_alerts']}/{m['n_crossings']} "
        f"| {_fmt(sum(lead) / len(lead) if lead else None)} |"
    )


def markdown(rep: dict[str, object]) -> str:
    prov = rep["provenance"]
    syn: dict[str, dict[str, dict[str, object]]] = rep["synthetic"]  # type: ignore[assignment]
    lines = [
        "# Days-to-full forecast eval: baselines",
        "",
        f"Code SHA `{prov['git_sha']}`, seed {prov['seed']}. "  # type: ignore[index]
        "No candidate forecaster yet: the baselines are run through the ship gate as if they "
        "were candidates, and (having no intervals) cannot pass it.",
        "",
        "Definitions. **Lead time** = crossing minus the start of the final run of alerts "
        f"(point <= {prov['alert_days']:g} d) that continues to the last origin before the "  # type: ignore[index]
        "crossing, bridging at most one non-alert day; **missed** = no such run, or one shorter "
        f"than {prov['min_lead_days']:g} d; an alert is **false** if no crossing was observed "  # type: ignore[index]
        "within alert + 7 d, or it precedes the final run. **Coverage** counts a censored origin "
        "whose interval ends inside the observed window as a miss; **censored excluded** are the "
        "origins whose interval reaches past the window (undetermined, left out). Point forecasts "
        f"are clipped at the {prov['horizon_days']:g}-day horizon before scoring; abstention is "  # type: ignore[index]
        "counted only over origins whose truth is a crossing. Origins stop at the first crossing.",
        "",
        "## Synthetic series (per series, per baseline)",
        "",
        HEADER,
    ]
    for name, res in syn.items():
        lines += [_row(name, b, m) for b, m in res["results"].items()]  # type: ignore[attr-defined]
    lines += ["", "## Pooled over all synthetic series", "", HEADER]
    pooled: dict[str, dict[str, object]] = rep["pooled"]  # type: ignore[assignment]
    lines += [_row("pooled", b, m) for b, m in pooled.items()]
    lines += ["", "## Ship gate verdict for each baseline (as candidate vs the other)", ""]
    gates: dict[str, dict[str, object]] = rep["gate"]  # type: ignore[assignment]
    for b, g in gates.items():
        lines.append(f"- `{b}`: ship = **{g['ship']}**")
        lines += [f"  - {r}" for r in g["reasons"]]  # type: ignore[attr-defined]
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
    ap.add_argument("--seed", type=int, default=synthetic.SEED)
    ap.add_argument("--allow-dirty", action="store_true", help="stamp the SHA 'dirty' instead")
    args = ap.parse_args(argv)
    sha, dirty = _git_state()
    if sha is None:
        sys.stderr.write("refusing to write a report: git SHA unknown\n")
        return 2
    if dirty and not args.allow_dirty:
        sys.stderr.write("refusing to write a report: tree is dirty (--allow-dirty to stamp)\n")
        return 2
    frac = THRESHOLD_FRAC
    series = synthetic.all_synthetic(args.seed)
    results = run_backtests(series, frac)
    summ = summaries(results)
    rep: dict[str, object] = {
        "provenance": {
            "git_sha": f"{sha} (dirty)" if dirty else sha,
            "seed": args.seed,
            "threshold_frac": frac,
            "min_history_days": bt.MIN_HISTORY_DAYS,
            "horizon_days": bt.HORIZON_DAYS,
            "origin_step_hours": bt.STEP_S / 3600,
            "alert_days": mx.ALERT_DAYS,
            "min_lead_days": mx.MIN_LEAD_DAYS,
            "nominal_coverage": mx.NOMINAL_COVERAGE,
        },
        "synthetic": {
            s.name: {"params": s.params, "results": {b: summ[b][s.name] for b in summ}}
            for s in series
        },
        "pooled": {b: summ[b]["pooled"] for b in summ},
        "gate": gate_verdicts(results),
    }
    if args.real:
        rep["real"] = real_section(args.real, frac)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    args.out.with_suffix(".md").write_text(markdown(rep), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
