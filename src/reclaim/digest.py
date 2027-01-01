from __future__ import annotations

# Weekly digest (ADR-0053, roadmap 2d): what the cleans of the last 7 days removed and left alone.
# Pure and read-only: it reads the audit log every clean already writes and stores nothing of its
# own. A line that cannot be parsed is skipped; an unreadable log is "no runs", never an error.
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

WINDOW_S = 7 * 86400.0
WINDOW_H = 168
_PATH_SUFFIX = re.compile(r"\s*\([^()]*[\\/].*\)\s*$", re.DOTALL)
# The items whose label ends in the folder they clean, whatever that folder looks like.
_FOLDER_ITEM = re.compile(
    r"^(Old (?:temp files|crash dumps|pytest temp folders))\s*\(.*\)\s*$", re.DOTALL
)
_FUTURE_SKEW_S = 600.0  # a row stamped further ahead than this is a clock error, not this week

# Statuses worth telling the user about, in the words the digest shows. The others (a tool that
# is not installed, nothing old enough to clean) are not a decision anyone can act on.
SKIP_REASONS: Mapping[str, str] = {
    "skipped_browser_running": "the browser was open",
    "skipped_in_use": "it was in use",
    "skipped_no_access": "it needs administrator rights",
    "skipped_excluded": "you excluded it",
    "stopped_time_limit": "the clean reached its time limit first",
    "stopped_exclusions_changed": "your excluded folders changed during the clean",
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
    unfinished: int = 0  # items the time limit left for the next clean
    stopped_for_exclusions: int = 0  # items left because the exclusions changed (ADR-0059)
    excluded_entries: int = 0  # a count only: excluded paths are never named here
    cleaned: list[Cleaned] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)


def _count(value: object) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**63
    return value if ok else 0  # type: ignore[return-value]  # narrowed by `ok`


def _label(row: Mapping[str, object], key: str) -> str:
    """The item's label without the folder some labels carry ("Old temp files (D:\\x\\tmp)"):
    that folder can be an excluded one, and the digest never shows a path. Characters that
    cannot be sent as UTF-8 become "?"."""
    text = _FOLDER_ITEM.sub(r"\1", str(row.get("label") or key))
    text = _PATH_SUFFIX.sub("", text)
    return text.encode("utf-8", "replace").decode("utf-8")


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
        if isinstance(ts, bool) or not isinstance(ts, int | float):  # NaN fails the range below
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
    by_label: dict[str, int] = {}  # two temp folders are one line once their paths are gone
    for k, n in freed.items():
        if n > 0:
            name = _label(newest[k], k)
            by_label[name] = by_label.get(name, 0) + n
    skipped = {
        Skipped(_label(row, key), SKIP_REASONS[str(row.get("status"))])
        for key, row in newest.items()
        if str(row.get("status")) in SKIP_REASONS
    }
    excluded = [row.get("excluded") for row in newest.values()]
    return CleanDigest(
        runs=len(items),
        last_run_at=max(started.values()),
        bytes_removed=sum(freed.values()),
        files_in_use=sum(_count(r.get("files_skipped_in_use")) for r in newest.values()),
        entries_failed=sum(_count(r.get("entries_failed")) for r in newest.values()),
        unfinished=sum(r.get("status") == "stopped_time_limit" for r in newest.values()),
        stopped_for_exclusions=sum(
            r.get("status") == "stopped_exclusions_changed" for r in newest.values()
        ),
        excluded_entries=sum(len(e) for e in excluded if isinstance(e, list)),
        cleaned=sorted(
            (Cleaned(name, n) for name, n in by_label.items()),
            key=lambda c: (-c.bytes_removed, c.label),
        ),
        skipped=sorted(skipped, key=lambda s: (s.label, s.reason)),
    )
