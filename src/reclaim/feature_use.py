from __future__ import annotations

# How often each feature was used per week (ADR-0057 item 6), for the beta report. One small file,
# `data/logs/features.json`: week -> feature -> count. A feature is a name from the list below, never
# anything the user typed or picked. It stays on this PC unless the user sends a beta report.
import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import structlog

from reclaim.safety_env import assert_not_real_profile_under_pytest

logger = structlog.get_logger(__name__)

FILE_NAME = "features.json"
MAX_WEEKS = 26

# (method, route) of an accepted request -> the feature it means. Only what a click starts: the
# page asks for most lists and states by itself.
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
    ("POST", "/api/mcp-channel/approvals"): "assistant",
}
FEATURES = frozenset(_BY_ROUTE.values())

_lock = threading.Lock()  # one dashboard per PC writes this file, from several threads


def of_request(method: str, route: str, status: int) -> str | None:
    """The feature an answered request stands for, or None. A refused one is not a use."""
    if not 200 <= status < 300:
        return None
    if route == "/api/clean/regenerable" and status != 202:
        return None  # 200 is the preview, which the page asks for by itself
    return _BY_ROUTE.get((method, route))


def week_of(now: float) -> str:
    iso = datetime.fromtimestamp(now, UTC).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load(directory: Path) -> dict[str, dict[str, int]]:
    """Week -> feature -> count, oldest first. Whatever does not have that shape is left out."""
    try:
        data = json.loads((directory / FILE_NAME).read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    weeks: dict[str, dict[str, int]] = {}
    for week, counts in sorted(data.items()) if isinstance(data, dict) else ():
        if not _is_week(week) or not isinstance(counts, dict):
            continue
        weeks[week] = {
            f: n for f, n in sorted(counts.items()) if f in FEATURES and type(n) is int and n > 0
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
    path = directory / FILE_NAME
    assert_not_real_profile_under_pytest(path, operation="write the feature counts")
    week = week_of(time.time() if now is None else now)
    try:
        with _lock:
            weeks = load(directory)
            counts = weeks.setdefault(week, {})
            counts[feature] = counts.get(feature, 0) + 1
            kept = {w: weeks[w] for w in sorted(weeks)[-MAX_WEEKS:]}
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_suffix(".tmp")
            fresh.write_text(json.dumps(kept), "utf-8")
            os.replace(fresh, path)  # noqa: PTH105 -- readers see the old file or the new one
    except OSError:
        logger.info("features.record_failed", exc_info=True)
