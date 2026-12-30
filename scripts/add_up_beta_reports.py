"""Adds up the beta reports testers sent (ADR-0057) and sets them beside the gates of roadmap 3c.

    python scripts/add_up_beta_reports.py FOLDER

FOLDER holds one JSON file per report. Several reports of one tester go into one subfolder; the
newest of them counts. A report is a file from a stranger: whatever does not have the expected
shape is left out and counted, never guessed. Prints Markdown, writes nothing.

Two gates cannot come from the reports and are only named: who would pay, and lost data.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # for `evals`

from evals.forecast import gap_tolerant as gt
from evals.forecast.forecaster import Unclear
from evals.forecast.series import DAY_S, Series

GB = 1e9
MAX_FILE_BYTES = 5_000_000
MIN_TESTERS = 10  # roadmap 3c
AHEAD_DAYS = 7.0
MONTH_WEEKS = 365.25 / 12 / 7
_BIG = 1 << 60  # more than any drive holds; larger numbers are not sizes


@dataclass
class Tester:
    name: str  # the file or subfolder, which the owner chose
    created: date
    weekly_clean: bool
    weeks: dict[str, int]  # ISO week -> bytes freed
    first_week: str | None
    alerts: list[bool | None]
    features: Counter[str]
    problems: Counter[str]
    drives: list[Series] = field(default_factory=list)


def _int(value: object, most: int = _BIG) -> int | None:
    return value if type(value) is int and 0 <= value <= most else None


def _rows(value: object) -> Iterator[dict[str, object]]:
    for row in value if isinstance(value, list) else ():
        if isinstance(row, dict):
            yield row


def _is_week(value: object) -> bool:
    try:
        datetime.strptime(f"{value}-1", "%G-W%V-%u").replace(tzinfo=UTC)
    except ValueError:
        return False
    return isinstance(value, str) and len(value) == 8


def _name(value: object) -> str | None:
    """A name from the app's own lists: safe to print."""
    ok = isinstance(value, str) and value.isascii() and value.replace("_", "").replace(".", "")
    return str(value) if ok and str(ok).isalnum() and len(str(value)) <= 60 else None


def _drives(value: object) -> list[Series]:
    out = []
    for n, row in enumerate(_rows(value), 1):
        total, snapshots, points = _int(row.get("total_bytes")), row.get("snapshots"), []
        for pair in snapshots if isinstance(snapshots, list) else ():
            if isinstance(pair, list) and len(pair) == 2:
                t, used = _int(pair[0]), _int(pair[1])
                if t is not None and used is not None:
                    points.append((float(t), float(used)))
        if total and points:
            points.sort()
            out.append(
                Series(
                    f"drive {n}",
                    tuple(t for t, _ in points),
                    tuple(u for _, u in points),
                    (float(total),) * len(points),
                    kind="real",
                )
            )
    return out


def read_report(path: Path, name: str) -> Tester | None:
    """None when it is not a beta report."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = json.loads(path.read_text("utf-8"))
        created = date.fromisoformat(data["created"])
        clean = data["weekly_clean_enabled"]
        if not isinstance(clean, bool) or data["schema_version"] not in (1, 2):
            return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    weeks: dict[str, int] = {}
    for row in _rows(data.get("weeks")):
        freed = _int(row.get("bytes_removed"))
        if _is_week(row.get("week")) and freed is not None:
            weeks[str(row["week"])] = freed
    features: Counter[str] = Counter()
    for row in _rows(data.get("features")):
        uses = row.get("uses")
        for key, count in uses.items() if isinstance(uses, dict) else ():
            known, times = _name(key), _int(count)
            if known and times:
                features[known] += times
    problems: Counter[str] = Counter()
    logged = data.get("problems")
    for key, count in logged.items() if isinstance(logged, dict) else ():
        known, times = _name(key), _int(count)
        if known and times:
            problems[known] += times
    useful = [r.get("useful") for r in _rows(data.get("alerts"))]
    drives = _drives(data.get("drives"))
    seen = [
        datetime.fromtimestamp(s.t[0], UTC).date()
        for s in drives
        if s.t[0] < 4_000_000_000  # year 2096
    ]
    first = min([_monday(w) for w in weeks] + seen, default=None)
    return Tester(
        name=name,
        created=created,
        weekly_clean=clean,
        weeks=weeks,
        first_week=None if first is None else first.isoformat(),
        alerts=[u if isinstance(u, bool) else None for u in useful],
        features=features,
        problems=problems,
        drives=drives,
    )


def _monday(week: str) -> date:
    return datetime.strptime(f"{week}-1", "%G-W%V-%u").replace(tzinfo=UTC).date()


def load(folder: Path) -> tuple[list[Tester], list[str]]:
    """The newest report of each tester, and the names of what could not be read."""
    testers, bad = [], []
    for entry in sorted(folder.iterdir()):
        files = sorted(entry.glob("*.json")) if entry.is_dir() else [entry]
        reports = []
        for file in files:
            if file.suffix.lower() != ".json":
                continue
            report = read_report(file, entry.stem)
            if report is None:
                bad.append(file.relative_to(folder).as_posix())
            else:
                reports.append(report)
        if reports:
            testers.append(max(reports, key=lambda r: r.created))
    return testers, bad


def weeks_covered(tester: Tester) -> float | None:
    """From the first sign of life to the day of the report; None without any."""
    if tester.first_week is None:
        return None
    return max((tester.created - date.fromisoformat(tester.first_week)).days / 7, 1.0)


def freed_per_month(tester: Tester) -> float | None:
    """Bytes freed per month, over the time covered, idle weeks included."""
    covered = weeks_covered(tester)
    if covered is None:
        return None
    start = _week_of(tester.created - timedelta(weeks=covered))
    end = _week_of(tester.created)
    total = sum(freed for week, freed in tester.weeks.items() if start <= week <= end)
    return total / covered * MONTH_WEEKS


def _week_of(day: date) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def forecast_pairs(series: Series, ahead_days: float = AHEAD_DAYS) -> list[tuple[float, float]]:
    """(forecast, actual) change in bytes over the next `ahead_days`, asked once a day at a
    snapshot. The forecaster sees only what was there at that moment, and answers only where it
    would answer in the app. Actual is the snapshot nearest to that day, at most 12 hours off."""
    pairs, next_ask = [], -math.inf
    for i, asked in enumerate(series.t):
        if asked < next_ask:
            continue
        history = series.upto(asked)
        if isinstance(gt.not_ready(history), Unclear):
            continue
        due = asked + ahead_days * DAY_S
        later = min(range(i, len(series)), key=lambda k: abs(series.t[k] - due))
        if abs(series.t[later] - due) > DAY_S / 2:
            continue
        next_ask = asked + DAY_S
        pairs.append(
            (gt.fit_without_events(history).slope * ahead_days, series.used[later] - series.used[i])
        )
    return pairs


def _share(part: int, whole: int) -> str:
    return f"{part} of {whole} ({100 * part / whole:.0f}%)" if whole else "none"


def summary(testers: list[Tester], bad: list[str]) -> str:
    n = len(testers)
    out = ["# Beta reports", "", f"Testers: {n}. Files that are no beta report: {len(bad)}."]
    out += [f"- not read: `{name}`" for name in bad]
    if not n:
        return "\n".join(out) + "\n"
    if n < MIN_TESTERS:
        out.append(f"**Too few for the gates: they need {MIN_TESTERS} active testers.**")
    on = sum(t.weekly_clean for t in testers)
    months = [m for t in testers if (m := freed_per_month(t)) is not None]
    marks = [m for t in testers for m in t.alerts]
    marked = [m for m in marks if m is not None]
    per_tester = Counter(sum(m is not None for m in t.alerts) for t in testers)
    freed = f"{statistics.median(months) / GB:.1f} GB" if months else "no data"
    out += [
        "",
        "| Gate (roadmap 3c) | Needs | Reports say |",
        "|---|---|---|",
        f"| Weekly clean still on | 40% | {_share(on, n)} |",
        f"| Freed per tester and month, median | 5 GB | {freed}, from {len(months)} testers |",
        f"| Alerts marked useful | 70% | {_share(sum(marked), len(marked))}, "
        f"{len(marks) - len(marked)} not marked, {n - per_tester[0]} testers marked any |",
        "| Would pay, with a price | 3 testers | not in the reports: ask |",
        "| Lost data | none | not in the reports: ask |",
    ]
    covered = [w for t in testers if (w := weeks_covered(t)) is not None]
    if covered:
        early = sum(w < 4 for w in covered)
        out += ["", f"The gates count at week 4: {early} of {len(covered)} reports are younger."]

    pairs = [p for t in testers for s in t.drives for p in forecast_pairs(s)]
    out += ["", f"## Forecast against actual, {AHEAD_DAYS:.0f} days ahead", ""]
    if pairs:
        miss = statistics.median(abs(f - a) for f, a in pairs) / GB
        naive = statistics.median(abs(a) for _, a in pairs) / GB
        with_any = sum(any(forecast_pairs(s) for s in t.drives) for t in testers)
        out += [
            f"{len(pairs)} pairs from {with_any} testers. "
            f"Median miss of the forecast: {miss:.2f} GB.",
            f'Saying "nothing changes" misses by {naive:.2f} GB.',
            "Pairs of one drive overlap, so they are not independent.",
        ]
    else:
        out.append("No drive has enough history yet.")

    for title, counters in (
        ("Features used", [t.features for t in testers]),
        ("Problems logged", [t.problems for t in testers]),
    ):
        out += ["", f"## {title}", ""]
        names = sorted(
            {k for c in counters for k in c}, key=lambda k: (-sum(k in c for c in counters), k)
        )
        if not names:
            out.append("None.")
            continue
        out += ["| Name | Testers | Times |", "|---|---|---|"]
        out += [
            f"| {k} | {_share(sum(k in c for c in counters), n)} | {sum(c[k] for c in counters)} |"
            for k in names
        ]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args(argv).folder
    if not folder.is_dir():
        print(f"no such folder: {folder}", file=sys.stderr)
        return 2
    print(summary(*load(folder)), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
