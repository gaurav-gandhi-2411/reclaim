from __future__ import annotations

# How often each feature was used per week (ADR-0057 item 6), for the beta report. One small file,
# `data/logs/features.json`: week -> feature -> count. A feature is a name from the list below,
# never anything the user typed or picked. It stays on this PC unless the user sends a beta report.
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import structlog

from reclaim.task_health import _atomic_write, _read_json

logger = structlog.get_logger(__name__)

FILE_NAME = "features.json"
MAX_WEEKS = 26
MAX_COUNT = 1_000_000  # a week has 604,800 seconds

# (method, route) of an accepted request -> the feature it means. Only what the user starts: the
# page asks for most lists and states by itself, and an assistant asks without the user, so what
# counts there is the user's yes. Opening the page counts each time it is loaded.
_BY_ROUTE = {
    ("GET", "/"): "dashboard_opened",
    ("POST", "/api/scan"): "scan",
    ("POST", "/api/scan/my-files"): "scan",
    ("POST", "/api/scan/full-drive"): "scan",
    ("POST", "/api/clean/regenerable"): "one_click_clean",
    ("POST", "/api/apply"): "clean_from_list",
    ("POST", "/api/restore/{batch_id}"): "restore",
    ("POST", "/api/ai/analyze"): "ai_suggestions",
    ("POST", "/api/relocate/move"): "move_to_another_drive",
    ("POST", "/api/mcp/approvals/{approval_id}/approve"): "assistant",
}
FEATURES = frozenset(_BY_ROUTE.values())
_STARTS_WORK = frozenset({"/api/clean/regenerable", "/api/ai/analyze"})  # 202 when they do

_lock = threading.Lock()  # one dashboard per PC writes this file, from several threads


def of_request(method: str, route: str, status: int, *, preview: bool = False) -> str | None:
    """The feature an answered request stands for, or None. A refused one is not a use, nor is a
    preview, which the page wants before every real run."""
    if preview or not 200 <= status < 300:
        return None
    if method == "POST" and status == 200 and route in _STARTS_WORK:
        return None  # nothing was started: a preview, or the AI parts are not installed
    return _BY_ROUTE.get((method, route))


def week_of(now: float) -> str:
    iso = datetime.fromtimestamp(now, UTC).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load(directory: Path) -> dict[str, dict[str, int]]:
    """Week -> feature -> count, oldest first. Whatever does not have that shape is left out, and
    a file that cannot be read gives nothing."""
    try:
        return _load(directory)
    except OSError:
        return {}


def _load(directory: Path) -> dict[str, dict[str, int]]:
    """`load`, but a file that is there and cannot be read raises: writing would then lose it."""
    try:
        data = _read_json(directory / FILE_NAME)
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    weeks: dict[str, dict[str, int]] = {}
    for week, counts in sorted(data.items()) if isinstance(data, dict) else ():
        if not _is_week(week) or not isinstance(counts, dict):
            continue
        weeks[week] = {
            f: n
            for f, n in sorted(counts.items())
            if f in FEATURES and type(n) is int and 0 < n <= MAX_COUNT
        }
    return weeks


def _is_week(text: str) -> bool:
    try:
        datetime.strptime(text + "-1", "%G-W%V-%u").replace(tzinfo=UTC)
    except ValueError:
        return False
    return len(text) == 8


def record(directory: Path, feature: str, *, now: float | None = None) -> None:
    """Counts one use. A count that is lost must not fail what the user asked for."""
    try:
        week = week_of(time.time() if now is None else now)
        with _lock:
            weeks = _load(directory)
            counts = weeks.setdefault(week, {})
            counts[feature] = min(counts.get(feature, 0) + 1, MAX_COUNT)
            # Weeks after this one come from a clock that was wrong, now or then: they go first.
            newest = sorted(weeks, key=lambda w: (w <= week, w))[-MAX_WEEKS:]
            kept = {w: weeks[w] for w in sorted(newest)}
            _atomic_write(directory / FILE_NAME, json.dumps(kept))
    except (OSError, ValueError, OverflowError):
        logger.info("features.record_failed", exc_info=True)
