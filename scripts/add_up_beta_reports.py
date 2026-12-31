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
import re
import statistics
import sys
from bisect import bisect_left
from collections import Counter
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # for `evals`

from evals.forecast import gap_tolerant as gt
from evals.forecast.forecaster import Unclear
from evals.forecast.series import DAY_S, Series
from reclaim.beta_events import EVENTS
from reclaim.feature_use import FEATURES

GB = 1 << 30  # what the app and Windows call a GB
MAX_FILE_BYTES = 5_000_000
MIN_TESTERS = 10  # roadmap 3c
AHEAD_DAYS = 7.0
MIN_WEEKS = 4  # the gates count at week 4
MAX_WEEKS = 26  # what the app sends of its cleans; its snapshots can go back further
MAX_DRIVES = 26
MAX_SNAPSHOTS = 2000  # what the app sends of a drive
# The app takes one every 4 hours. The forecaster compares all pairs, so thousands within a few days
# would keep it busy for hours.
MIN_APART_S = 3 * 3600
MAX_ASKS = 60  # forecasts tried per tester, spread over the drives and the time
FIRST_YEAR, LAST_YEAR = 2026, 2100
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


def _counts(value: object, names: Collection[str]) -> Iterator[tuple[str, int]]:
    """Only names from the app's own lists: a table of ours never shows a stranger's text."""
    for name, count in value.items() if isinstance(value, dict) else ():
        times = _int(count)
        if name in names and times:
            yield name, times


def _printable(name: str) -> str:
    """A file's name can come from a stranger too, and not every console knows every letter."""
    return re.sub(r"[^A-Za-z0-9 ._/()-]", "?", name)[:120]


def _drives(value: object) -> list[Series]:
    out = []
    for n, row in enumerate(_rows(value), 1):
        if n > MAX_DRIVES:
            break
        total, snapshots, points = _int(row.get("total_bytes")), row.get("snapshots"), []
        for pair in snapshots if isinstance(snapshots, list) else ():
            if isinstance(pair, list) and len(pair) == 2:
                t, used = _int(pair[0]), _int(pair[1])
                if t is not None and used is not None:
                    points.append((float(t), float(used)))
        if total and points:
            points = _spread(sorted(points))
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


def _spread(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The newest snapshots, none closer than MIN_APART_S to the one before."""
    kept: list[tuple[float, float]] = []
    for point in points:
        if not kept or point[0] - kept[-1][0] >= MIN_APART_S:
            kept.append(point)
    return kept[-MAX_SNAPSHOTS:]


def read_report(path: Path, name: str) -> Tester | None:
    """None when it is not a beta report."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = json.loads(path.read_text("utf-8-sig"))
        created = date.fromisoformat(data["created"])
        clean = data["weekly_clean_enabled"]
        if (
            not isinstance(clean, bool)
            or data["schema_version"] not in (1, 2)
            or not FIRST_YEAR <= created.year <= LAST_YEAR
        ):
            return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    weeks: dict[str, int] = {}
    for row in _rows(data.get("weeks")):
        freed = _int(row.get("bytes_removed"))
        if _is_week(row.get("week")) and freed is not None and _monday(str(row["week"])) <= created:
            weeks[str(row["week"])] = freed
    features: Counter[str] = Counter()
    used_in: list[str] = []
    for row in _rows(data.get("features")):
        for used, times in _counts(row.get("uses"), FEATURES):
            features[used] += times
            if _is_week(row.get("week")) and _monday(str(row["week"])) <= created:
                used_in.append(str(row["week"]))
    problems = Counter(dict(_counts(data.get("problems"), EVENTS)))
    useful = [r.get("useful") for r in _rows(data.get("alerts"))]
    drives = _drives(data.get("drives"))
    seen = [
        datetime.fromtimestamp(s.t[0], UTC).date()
        for s in drives
        if s.t[0] < 4_000_000_000  # year 2096
    ]
    seen = [day for day in seen if day <= created]
    first = min([_monday(w) for w in [*weeks, *used_in]] + seen, default=None)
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
    testers, bad, known = [], [], {}
    for entry in sorted(folder.iterdir()):
        files = sorted(entry.glob("*.json")) if entry.is_dir() else [entry]
        reports = []
        for file in files:
            if file.suffix.lower() != ".json":
                continue
            shown = _printable(file.relative_to(folder).as_posix())
            report = read_report(file, entry.stem)
            if report is None:
                bad.append(shown)
                continue
            content = file.read_bytes()
            if content in known:  # one tester must not count as two
                bad.append(f"{shown} (the same as {known[content]})")
                continue
            known[content] = shown
            reports.append((report.created, file.stat().st_mtime, report))
        if reports:
            testers.append(max(reports, key=lambda r: r[:2])[2])
    return testers, bad


def weeks_covered(tester: Tester) -> float | None:
    """From the first sign of life to the day of the report, at most what the app sends; None
    without any."""
    if tester.first_week is None:
        return None
    weeks = (tester.created - date.fromisoformat(tester.first_week)).days / 7
    return min(max(weeks, 1.0), MAX_WEEKS)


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


def forecast_pairs(series: Series, most: int = MAX_ASKS) -> list[tuple[float, float]]:
    """(forecast, actual) change in bytes over the next AHEAD_DAYS, asked once a day at a
    snapshot, or on `most` days spread over the whole time when there are more. The forecaster sees
    only the snapshots up to that moment; the drive's size is the one of the report. Its rate counts
    even where it would say "unclear" to a user, as for a drive that empties. Actual is the snapshot
    nearest to that day, at most 12 hours off, and the forecast is for exactly that long."""
    asks: list[tuple[int, int]] = []
    for i, asked in enumerate(series.t):
        if asks and asked < series.t[asks[-1][0]] + DAY_S:
            continue
        if isinstance(gt.not_ready(series.upto(asked)), Unclear):
            continue
        due = asked + AHEAD_DAYS * DAY_S
        at = bisect_left(series.t, due)
        later = min(
            range(max(i, at - 1), min(at + 1, len(series))), key=lambda k: abs(series.t[k] - due)
        )
        if abs(series.t[later] - due) <= DAY_S / 2:
            asks.append((i, later))
    pairs = []
    for i, later in _spread_out(asks, most):
        asked = series.t[i]
        pairs.append(
            (
                gt.fit_without_events(series.upto(asked)).slope * (series.t[later] - asked) / DAY_S,
                series.used[later] - series.used[i],
            )
        )
    return pairs


def _spread_out(asks: list[tuple[int, int]], most: int) -> list[tuple[int, int]]:
    if len(asks) <= most:
        return asks
    return [asks[n * len(asks) // most] for n in range(most)]


def _gb(size: float) -> str:
    """Rounded down: 4.96 must not look like the 5.0 a gate needs."""
    return f"{math.floor(size / GB * 10) / 10:.1f} GB"


def _share(part: int, whole: int) -> str:
    """Rounded down: 39.5% must not look like the 40% a gate needs."""
    return f"{part} of {whole} ({100 * part // whole}%)" if whole else "no data"


def summary(testers: list[Tester], bad: list[str]) -> str:
    n = len(testers)
    out = ["# Beta reports", "", f"Testers: {n}. Files left out: {len(bad)}."]
    out += [f"- not read: `{name}`" for name in bad]
    if not n:
        return "\n".join(out) + "\n"
    old_enough = [t for t in testers if (weeks_covered(t) or 0) >= MIN_WEEKS]
    active = sum(bool(t.weeks or t.features) for t in old_enough)
    if active < MIN_TESTERS:
        out.append(
            f"**Too few for the gates: they need {MIN_TESTERS} active testers at week {MIN_WEEKS}. "
            f"{active} have that much time and cleaned or used anything.**"
        )
    on = sum(t.weekly_clean for t in old_enough)
    months = [m for t in old_enough if (m := freed_per_month(t)) is not None]
    marks = [m for t in old_enough for m in t.alerts]
    marked = [m for m in marks if m is not None]
    own = [[m for m in t.alerts if m is not None] for t in old_enough]
    own = [m for m in own if m]
    mostly = sum(2 * sum(m) > len(m) for m in own)
    freed = _gb(statistics.median(months)) if months else "no data"
    out += [
        "",
        "| Gate (roadmap 3c) | Needs | Reports say |",
        "|---|---|---|",
        f"| Weekly clean still on | 40% | {_share(on, len(old_enough))} |",
        f"| Freed per tester and month, median | 5 GB | {freed}, from {len(months)} testers |",
        f"| Alerts marked useful | 70% | {_share(sum(marked), len(marked))}, "
        f"{len(marks) - len(marked)} not marked; "
        f"by tester: most useful for {_share(mostly, len(own))} |",
        "| Would pay, with a price | 3 testers | not in the reports: ask |",
        "| Lost data | none | not in the reports: ask |",
    ]
    unknown = sum(t.first_week is None for t in testers)
    out += [
        "",
        f"The gates count at week {MIN_WEEKS}, so the first three rows leave out testers with less "
        f"time: {n - len(old_enough) - unknown} have less, {unknown} sent no dated data.",
        "One tester with many alerts weighs more in the 70%; compare it with the figure by tester.",
    ]

    by_tester = [
        [p for s in t.drives for p in forecast_pairs(s, MAX_ASKS // len(t.drives))] for t in testers
    ]
    pairs = [p for own in by_tester for p in own]
    out += ["", f"## Forecast against actual, {AHEAD_DAYS:.0f} days ahead", ""]
    if pairs:
        miss = statistics.median(abs(f - a) for f, a in pairs) / GB
        naive = statistics.median(abs(a) for _, a in pairs) / GB
        with_any = sum(map(bool, by_tester))
        out += [
            f"{len(pairs)} pairs from {with_any} testers. "
            f"Median miss of the forecast: {miss:.2f} GB.",
            f'Saying "nothing changes" misses by {naive:.2f} GB.',
            "Pairs of one drive overlap, so they are not independent, and a tester with a longer "
            "history has more of them.",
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
    from hard_exclusion import require_ready

    require_ready(*sys.argv[1:])
    raise SystemExit(main())
