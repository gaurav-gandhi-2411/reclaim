from __future__ import annotations

# ADR-0052: the tray's READ-ONLY view of the state the scheduled tasks and the app already
# produce. Nothing here scans, lists a folder tree, writes or deletes. The sources:
#   - free space: one `shutil.disk_usage` call on the system drive;
#   - recent growth: the volume's own `used` series in `data/growth.sqlite3`, opened `mode=ro`
#     (written by the growth-snapshot task);
#   - last weekly clean: `data/autoclean_state.json` (written by `auto-clean --scheduled`);
#   - auto-clean on/off and the alert threshold: `config.toml`, read with `tomllib` (the app's
#     pydantic Config is deliberately not imported: it would cost the tray RAM it must not use).
# Every reader returns None on a missing, corrupt or foreign file and never raises, so the tray
# shows "unknown" instead of dying. growth.py is not imported either: it pulls in the scanner.
import json
import logging
import os
import shutil
import sqlite3
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from reclaim.app_paths import data_root
from reclaim.safety_env import assert_not_real_profile_under_pytest
from reclaim.tray_state import (
    DEFAULT_WARN_PERCENT,
    LAST_CLEAN_UNREADABLE,
    DiskUsage,
    GrowthSummary,
    LastClean,
    TrayInputs,
)

GROWTH_STORE_NAME = "growth.sqlite3"
AUTOCLEAN_STATE_NAME = "autoclean_state.json"
CONFIG_NAME = "config.toml"

# Recent growth is read over at most the last 7 days of snapshots. It needs a span of at least a
# day to mean anything and a newest snapshot no older than the task-health staleness limit (12 h,
# `task_health.STALE_AFTER_HOURS`): older than that the snapshot task is not running, and a
# number built on it would be a stale one.
GROWTH_WINDOW_S = 7 * 86400.0
GROWTH_MIN_SPAN_S = 86400.0
GROWTH_MAX_NEWEST_AGE_S = 12 * 3600.0
_FUTURE_SKEW_S = 600.0

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConfigFlags:
    auto_clean_enabled: bool | None
    warn_percent: float


def system_volume() -> str:
    """ "C:" on a normal install (the SystemDrive environment variable)."""
    return os.environ.get("SystemDrive", "C:")  # noqa: SIM112 -- Windows' own variable name


def read_disk(
    volume: str, usage_fn: Callable[[str], tuple[int, int, int]] = shutil.disk_usage
) -> DiskUsage | None:
    try:
        total, used, _free = usage_fn(volume + "\\")
    except (OSError, ValueError):
        return None
    if total <= 0 or used < 0:
        return None
    return DiskUsage(volume, total, used)


def read_growth(store_path: Path, volume: str, now: float) -> GrowthSummary | None:
    """Net change of the volume's `used` bytes across snapshots in the last 7 days, or None when
    the store is absent/unreadable/foreign or does not support a number (see the limits above)."""
    if not store_path.is_file():
        return None
    try:
        assert_not_real_profile_under_pytest(store_path, operation="read the growth store at")
        conn = sqlite3.connect(f"{store_path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute(
                "SELECT s.taken_at, z.bytes, z.observed_at FROM sizes z "
                "JOIN keys k ON k.id = z.key_id JOIN snapshots s ON s.id = z.snapshot_id "
                "WHERE k.kind = 'volume' AND lower(rtrim(k.path, '\\/:')) = ? AND z.partial = 0 "
                "AND s.taken_at >= ? AND s.taken_at <= ? ORDER BY s.taken_at",
                (volume.lower().rstrip("\\/:"), now - GROWTH_WINDOW_S, now + _FUTURE_SKEW_S),
            ).fetchall()
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError):
        return None
    points = [
        (float(observed if observed is not None else taken), int(size))
        for taken, size, observed in rows
        if isinstance(size, int)
        and isinstance(taken, int | float)
        and isinstance(observed, int | float | None)
        # one snapshot taken while the clock was wrong must not hide the others
        and (observed is None or observed <= now + _FUTURE_SKEW_S)
    ]
    if len(points) < 2:
        return None
    (t0, b0), (t1, b1) = points[0], points[-1]
    if t1 - t0 < GROWTH_MIN_SPAN_S or now - t1 > GROWTH_MAX_NEWEST_AGE_S:
        return None
    return GrowthSummary(b1 - b0, (t1 - t0) / 86400.0)


def read_last_clean(path: Path) -> LastClean | None:
    """None when the weekly task has never written its state; `LAST_CLEAN_UNREADABLE` when the
    file is there but cannot be trusted (that is not "no clean ever ran")."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return LAST_CLEAN_UNREADABLE
    if not isinstance(data, dict):
        return LAST_CLEAN_UNREADABLE
    raw = data.get("last_full_run_utc")
    last: datetime | None = None
    if isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return LAST_CLEAN_UNREADABLE
        if parsed.tzinfo is None:
            return LAST_CLEAN_UNREADABLE
        try:
            last = parsed.astimezone(UTC)
        except OverflowError:  # year 1 or 9999 with an offset
            return LAST_CLEAN_UNREADABLE
    pending = data.get("pending_tools", [])
    count = len(pending) if isinstance(pending, list) else 0
    return LastClean(last, count)


def read_config_flags(path: Path) -> ConfigFlags:
    """`[autoclean] enabled` (default OFF, ADR-0034) and `[notifications] disk_threshold_percent`.
    A missing file means defaults; an unreadable one means "unknown" (None) for the on/off flag."""
    if not path.exists():
        return ConfigFlags(False, DEFAULT_WARN_PERCENT)
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError, RecursionError):  # ValueError: bad TOML or not UTF-8
        return ConfigFlags(None, DEFAULT_WARN_PERCENT)
    auto = data.get("autoclean")
    enabled = auto.get("enabled", False) if isinstance(auto, dict) else False
    notif = data.get("notifications")
    warn = notif.get("disk_threshold_percent") if isinstance(notif, dict) else None
    if not isinstance(warn, int | float) or isinstance(warn, bool) or not 1 <= warn <= 100:
        warn = DEFAULT_WARN_PERCENT
    return ConfigFlags(enabled if isinstance(enabled, bool) else None, float(warn))


def _or[T, F](read: Callable[[], T], fallback: F) -> T | F:
    try:
        return read()
    except Exception:  # deliberately broad: see `gather_inputs`
        logger.warning("tray.source_failed", exc_info=True)
        return fallback


def gather_inputs(
    *,
    root: Path | None = None,
    volume: str | None = None,
    now: datetime | None = None,
    usage_fn: Callable[[str], tuple[int, int, int]] = shutil.disk_usage,
) -> TrayInputs:
    """One refresh: every source read independently, so one bad file costs only its own line,
    also when it is bad in a way its reader did not expect."""
    base = root if root is not None else data_root()
    vol = volume if volume is not None else system_volume()
    # local time: the menu says "today" and "yesterday" by the user's calendar
    moment = now if now is not None else datetime.now(UTC).astimezone()
    unknown_flags = ConfigFlags(None, DEFAULT_WARN_PERCENT)
    flags = _or(lambda: read_config_flags(base / CONFIG_NAME), unknown_flags)
    return TrayInputs(
        disk=_or(lambda: read_disk(vol, usage_fn), None),
        growth=_or(
            lambda: read_growth(base / "data" / GROWTH_STORE_NAME, vol, moment.timestamp()), None
        ),
        last_clean=_or(
            lambda: read_last_clean(base / "data" / AUTOCLEAN_STATE_NAME), LAST_CLEAN_UNREADABLE
        ),
        auto_clean_enabled=flags.auto_clean_enabled,
        now=moment,
        warn_percent=flags.warn_percent,
    )
