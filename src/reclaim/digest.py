from __future__ import annotations

# Weekly digest (ADR-0053, roadmap 2d): what the cleans of the last 7 days removed and left alone.
# Pure and read-only: it reads the audit log every clean already writes and stores nothing of its
# own. A line that cannot be parsed is skipped; an unreadable log is "no runs", never an error.
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

WINDOW_S = 7 * 86400.0
WINDOW_H = 168
_FUTURE_SKEW_S = 600.0  # a row stamped further ahead than this is a clock error, not this week

# Statuses worth telling the user about, in the words the digest shows. The others (a tool that
# is not installed, nothing old enough to clean) are not a decision anyone can act on.
SKIP_REASONS: Mapping[str, str] = {
    "skipped_browser_running": "the browser was open",
    "skipped_in_use": "it was in use",
    "skipped_no_access": "it needs administrator rights",
    "skipped_excluded": "you excluded it",
    "failed": "it could not be cleaned",
}


@dataclass(frozen=True, slots=True)
class Cleaned:
    label: str
    bytes_removed: int


@dataclass(frozen=True, slots=True)
class Skipped:
    label: str
    reason: str


@dataclass(frozen=True, slots=True)
class CleanDigest:
    runs: int = 0
    last_run_at: float | None = None
    bytes_removed: int = 0
    files_in_use: int = 0
    entries_failed: int = 0
    excluded_entries: int = 0  # a count only: excluded paths are never named here
    cleaned: list[Cleaned] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _rows(path: Path) -> Iterable[dict[str, object]]:
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def clean_digest(audit_log: Path, now: float) -> CleanDigest:
    """Totals over every APPLIED run that started in the last 7 days (dry runs never count).
    Freed bytes add up across runs. What was left alone is taken from the newest run that looked
    at each item: a browser that was open on Sunday and cleaned on Monday was not skipped."""
    items: dict[str, dict[str, dict[str, object]]] = {}  # run id -> item key -> its row
    started: dict[str, float] = {}
    for row in _rows(audit_log):
        ts, run, key = row.get("ts"), row.get("run_id"), row.get("key")
        if row.get("apply") is not True or row.get("summary") or not isinstance(run, str):
            continue
        if isinstance(ts, bool) or not isinstance(ts, int | float) or not math.isfinite(ts):
            continue
        if not isinstance(key, str) or not now - WINDOW_S <= ts <= now + _FUTURE_SKEW_S:
            continue
        items.setdefault(run, {})[key] = row
        started[run] = float(ts)
    if not items:
        return CleanDigest()

    freed: dict[str, int] = {}
    newest: dict[str, dict[str, object]] = {}
    for run in sorted(items, key=lambda r: started[r]):
        for key, row in items[run].items():
            freed[key] = freed.get(key, 0) + _count(row.get("bytes_removed"))
            newest[key] = row
    cleaned = [Cleaned(str(newest[k].get("label") or k), n) for k, n in freed.items() if n > 0]
    skipped = [
        Skipped(str(row.get("label") or key), SKIP_REASONS[str(row.get("status"))])
        for key, row in newest.items()
        if str(row.get("status")) in SKIP_REASONS
    ]
    excluded = [row.get("excluded") for row in newest.values()]
    return CleanDigest(
        runs=len(items),
        last_run_at=max(started.values()),
        bytes_removed=sum(freed.values()),
        files_in_use=sum(_count(r.get("files_skipped_in_use")) for r in newest.values()),
        entries_failed=sum(_count(r.get("entries_failed")) for r in newest.values()),
        excluded_entries=sum(len(e) for e in excluded if isinstance(e, list)),
        cleaned=sorted(cleaned, key=lambda c: (-c.bytes_removed, c.label)),
        skipped=sorted(skipped, key=lambda s: s.label),
    )
