from __future__ import annotations

# The beta report (ADR-0057, roadmap 3a): what a tester can choose to send. It is built only when
# asked for, shown in full, and saved by the user; nothing is sent. Every value is a number, date,
# flag, or a name from this program's own code. Nothing is copied from the logs as text, so no path,
# file name, label or error message can get in: strings pass an allow-list or are left out.
import json
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path

from reclaim import alert_log, feature_use, growth
from reclaim.beta_events import EVENTS
from reclaim.digest import _count, _rows

SCHEMA_VERSION = 2  # 2: `features` added
MAX_WEEKS = 26
MAX_ALERTS = 400
MAX_SNAPSHOTS = 2000  # about 11 months at 6 a day
_VERSION = re.compile(r"[0-9A-Za-z.+-]{1,32}")


def _when(ts: object, now: float) -> datetime | None:
    if isinstance(ts, bool) or not isinstance(ts, int | float) or not 0 < ts <= now + 600:
        return None  # NaN fails the comparison
    return datetime.fromtimestamp(ts, UTC)


def _week(day: datetime) -> str:
    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _cleans(audit_log: Path, now: float, rules: Collection[str]) -> list[dict[str, object]]:
    """Per ISO week (UTC): how many cleans ran and what they freed, by rule key."""
    weeks: dict[str, dict[str, object]] = {}
    runs: dict[str, set[str]] = {}
    freed: dict[str, Counter[str]] = {}
    for row in _rows(audit_log):
        day, run, key = _when(row.get("ts"), now), row.get("run_id"), row.get("key")
        if row.get("apply") is not True or day is None or not isinstance(run, str):
            continue
        week = _week(day)
        w = weeks.setdefault(
            week, {"files_in_use": 0, "entries_failed": 0, "stopped_at_time_limit": 0}
        )
        if row.get("summary"):
            w["stopped_at_time_limit"] = _count(w["stopped_at_time_limit"]) + (
                row.get("stopped_at_time_limit") is True
            )
            if row.get("stopped_exclusions_changed") is True:  # ADR-0059: a count, no names
                w["stopped_exclusions_changed"] = _count(w.get("stopped_exclusions_changed")) + 1
            continue
        runs.setdefault(week, set()).add(run)
        w["files_in_use"] = _count(w["files_in_use"]) + _count(row.get("files_skipped_in_use"))
        w["entries_failed"] = _count(w["entries_failed"]) + _count(row.get("entries_failed"))
        rule = key if isinstance(key, str) and key in rules else "other"
        freed.setdefault(week, Counter())[rule] += _count(row.get("bytes_removed"))
    return [
        {
            "week": week,
            "cleans": len(runs.get(week, ())),
            "bytes_removed": sum(freed.get(week, Counter()).values()),
            "bytes_by_rule": {k: n for k, n in sorted(freed.get(week, Counter()).items()) if n},
            **weeks[week],
        }
        for week in sorted(weeks)[-MAX_WEEKS:]
    ]


def _drives(store_path: Path, now: float) -> list[dict[str, object]]:
    """Used and total bytes of each drive over time, drives numbered instead of named."""
    if not store_path.is_file():
        return []
    try:
        with growth.GrowthStore(store_path, read_only=True) as store:
            series = store.load_series()
    except sqlite3.Error:
        return []
    totals = {
        path.removesuffix(growth.TOTAL_SUFFIX): ks.points
        for path, ks in series.items()
        if ks.root.kind == "volume_total"
    }
    used = sorted((p, ks.points) for p, ks in series.items() if ks.root.kind == "volume")
    return [
        {
            "drive": n,
            "total_bytes": totals[path][-1][1] if totals.get(path) else None,
            "snapshots": [
                [int(t) // 60 * 60, b] for t, b in points[-MAX_SNAPSHOTS:] if _when(t, now)
            ],
        }
        for n, (path, points) in enumerate(used, 1)
    ]


def _problems(log_path: Path) -> dict[str, int]:
    """How often each warning or error was logged, by event name only."""
    seen: Counter[str] = Counter()
    for row in _rows(log_path):
        event = row.get("event")
        if row.get("level") not in ("warning", "error", "critical"):
            continue
        seen[event if isinstance(event, str) and event in EVENTS else "other"] += 1
    return dict(sorted(seen.items()))


def build(
    *,
    audit_log: Path,
    growth_store: Path,
    alerts_dir: Path,
    features_dir: Path,
    log_path: Path,
    rules: Collection[str],
    version: str,
    autoclean_enabled: bool,
    now: float,
) -> dict[str, object]:
    cleans = _cleans(audit_log, now, rules)
    drives = _drives(growth_store, now)
    return {
        "schema_version": SCHEMA_VERSION,
        "created": datetime.fromtimestamp(now, UTC).date().isoformat(),
        "app_version": version if _VERSION.fullmatch(version) else "unknown",
        "windows_build": sys.getwindowsversion().build if sys.platform == "win32" else None,
        "weekly_clean_enabled": autoclean_enabled,
        "weeks": cleans,
        "drives": drives,
        "alerts": [
            {"kind": a.kind, "shown": a.id // 60_000 * 60, "useful": a.useful}
            for a in reversed(alert_log.load(alerts_dir, now=now)[:MAX_ALERTS])
        ],
        "features": [
            {"week": week, "uses": uses}
            for week, uses in feature_use.load(features_dir).items()
            if uses and week <= _week(datetime.fromtimestamp(now, UTC))
        ],
        "problems": _problems(log_path),
    }


def as_text(report: dict[str, object]) -> str:
    """The exact text of the file: what is shown is what is saved."""
    text = json.dumps(report, indent=2, ensure_ascii=True)
    # A snapshot is a pair; one per line instead of four.
    return re.sub(r"\[\s+(\d+),\s+(\d+)\s+\]", r"[\1, \2]", text) + "\n"
