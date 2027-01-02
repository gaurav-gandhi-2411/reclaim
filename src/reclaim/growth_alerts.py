from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import structlog

from reclaim import alert_log, cause_text, growth
from reclaim.config import Config, exclusion_patterns
from reclaim.index import ScanIndex
from reclaim.safety_env import refuse_real_side_effect_under_pytest

logger = structlog.get_logger(__name__)

# The scheduled side of disk growth attribution (spec §1.1 trigger, §1.5 toast; ADR-0046): what
# the 4-hourly `check-disk-space` task does with the growth store. Every entry point NEVER raises
# (a growth failure must not break the disk-space check) and, with `[growth] enabled = false`,
# does no growth IO at all: it does not even open the store.

SnapshotFn = Callable[..., growth.Snapshot]
EnvFactory = Callable[[Config], growth.Environment]


def open_index_read_only(index_path: Path) -> ScanIndex | None:
    """The scan index for the opaque aggregates, opened `mode=ro` (this task must not write to
    it, take its write lock or checkpoint it). None when it cannot be opened: the snapshot is
    then taken without the opaque keys."""
    try:
        return ScanIndex(index_path, busy_timeout_ms=2000, read_only=True)
    except (sqlite3.Error, OSError):
        logger.warning("growth.index_unavailable", exc_info=True)
        return None


# Windows stops the task after 15 minutes: this, the index step's 4 and the waits have to fit.
_MAX_WALK_S = growth.MAX_WALK_S
_LAST_SAVE_WAIT_S = 30.0  # everything is measured by then, so it is worth a wait


def scheduled_snapshot(
    config: Config,
    store_path: Path,
    *,
    index_path: Path | None = None,
    now: float | None = None,
    collect: SnapshotFn = growth.collect_snapshot,
    env_factory: EnvFactory = growth.environment_from_config,
    must_stop: Callable[[], bool] | None = None,
) -> str:
    """Takes one snapshot when `[growth] enabled` and the last one is at least
    `min_interval_hours` old. Returns "disabled" | "not_due" | "taken" | "partial" (the
    dependency folders could not be read in time) | "failed". The snapshot is saved as it goes
    along, so a run that is killed leaves what it had, with the step it was in. It
    is bounded by `[growth] budget_seconds` / `budget_entries` (default 120 s / 3M entries).
    `collect`/`env_factory` are the seams tests replace with fakes."""
    if not config.growth.enabled:
        return "disabled"
    if collect is growth.collect_snapshot and env_factory is growth.environment_from_config:
        # A test must inject fakes: the real sampler would walk this machine's drives.
        refuse_real_side_effect_under_pytest("take a real disk-growth snapshot")
    current = time.time() if now is None else now
    index: ScanIndex | None = None
    try:
        with growth.GrowthStore(store_path) as store:
            if not growth.snapshot_due(store, config.growth.min_interval_hours, current):
                return "not_due"
            env = env_factory(config)
            if index_path is not None and index_path.is_file():
                index = open_index_read_only(index_path)
            saved: list[int] = []

            def save(part: growth.Snapshot) -> None:
                saved[:] = [store.write(part, replaces=saved[0] if saved else None)]

            def save_early(part: growth.Snapshot) -> None:
                try:
                    save(part)
                except sqlite3.Error:  # e.g. held by another program: the next save has it all
                    logger.warning("growth.early_save_failed", exc_info=True)

            snap = collect(
                env,
                last_seen=store.last_seen(),
                cut_off=store.cut_offs(min(config.growth.budget_seconds, _MAX_WALK_S)),
                changes=growth.last_changes(store.load_series()),
                known=store.known_keys(),
                index=index,
                budget_s=min(config.growth.budget_seconds, _MAX_WALK_S),
                budget_entries=config.growth.budget_entries,
                save=save_early,
                **({} if must_stop is None else {"must_stop": must_stop}),
            )
            if index is None and index_path is not None and index_path.is_file():
                snap.stopped = ", ".join(filter(None, (snap.stopped, growth.INDEX_UNREADABLE)))
            store.wait_for_others(_LAST_SAVE_WAIT_S)
            save(snap)
            short = (growth.STOPPED_INDEX, growth.STOPPED_EXCLUSIONS)
            if not any(step in snap.stopped for step in short):
                return "taken"  # a walk that used up its budget is ordinary: see ADR-0046
            logger.warning("growth.snapshot_partial", missing=snap.stopped)
            return "partial"
    except Exception:  # a growth failure must never break the disk-space check
        logger.warning("growth.scheduled_snapshot_failed", exc_info=True)
        return "failed"
    finally:
        if index is not None:
            index.close()


# ---------------------------------------------------------------- toast text (spec §1.5)

RECENT_WINDOW_H = 72  # "the top contributors over the last 3 days"
_FUTURE_SKEW_S = 600.0
_ALERT_STATE_NAME = "growth_alert_state.json"  # the anomaly toast's own debounce, not the 80%'s
GROWTH_TOAST_TITLE = "Your disk is growing fast"


def system_volume() -> str:
    """The volume the 80% check measures (`notifications._default_drive_anchor`)."""
    return os.environ.get("SYSTEMDRIVE", "C:") + "\\"


def _same(a: str, b: str) -> bool:
    return growth.norm(a) == growth.norm(b)


def _excluded_growth(
    config: Config, store_path: Path, window_s: float, now: float, max_end_age_h: float
) -> tuple[int, int]:
    """`(on this volume, on an unknown volume)`: growth of the single "Excluded projects"
    aggregate over the window, in one of the two places (0 when unknown).
    This number is the only thing an alert may say about excluded projects. The aggregate is one
    series for the whole machine, not per volume: it is reported only when the store tracks
    exactly one volume (then it can only be that volume's); with several it is never shown, and
    only stops a folder from being called the main cause. Only the series of the CURRENT exclusion
    list counts (`growth.excluded_key`), and its samples are as old as the index scan they came
    from: after a change of the list, or without a recent scan, nothing is claimed."""
    g = config.growth
    try:
        with growth.GrowthStore(store_path, read_only=True) as store:
            series = growth.hide_excluded(store.load_series(), exclusion_patterns(config))
    except sqlite3.Error:
        return 0, 0
    one_volume = sum(1 for ks in series.values() if ks.root.kind == "volume") == 1
    for ks in series.values():
        if ks.root.kind == "excluded":
            res = growth.window_growth(
                ks.points, now, window_s, g.max_start_slack_h * 3600.0, max_end_age_h * 3600.0
            )
            grown = max(res[0], 0) if res else 0
            return (grown, 0) if one_volume else (0, grown)
    return 0, 0


def _cause_sentence(
    config: Config,
    store_path: Path,
    series: dict[str, growth.KeySeries],
    volume: str,
    window_h: int,
    now: float,
    total: int,
    *,
    need_cause: bool = False,
    max_end_age_h: float | None = None,
) -> str | None:
    """The cause-named sentence for the net growth `total` of `volume` over `window_h` hours
    (ADR-0050), from the already exclusion-filtered `series`. A folder created inside the window
    counts from zero. With `need_cause`, None when no folder reaches 1 GiB (the 80% line then
    stays silent, as before)."""
    g = config.growth
    end_h = g.max_end_age_h if max_end_age_h is None else max_end_age_h
    try:
        with growth.GrowthStore(store_path, read_only=True) as store:
            complete = store.complete_snapshot_times(exclusion_patterns(config))
    except sqlite3.Error:
        complete = []
    rows = growth.growth_report(
        growth.with_new_folders(series, complete),
        window_h * 3600.0,
        now,
        g.max_start_slack_h * 3600.0,
        end_h * 3600.0,
    ).rows
    positive = sum(r.growth for r in growth.non_nested(rows) if r.growth > 0)
    shrunk = max((-r.growth for r in rows), default=0)
    top = growth.contributors(rows, cause_text.MAX_NAMED)
    if need_cause and not any(c.growth >= cause_text.MIN_ITEM_BYTES for c in top):
        return None
    excluded, unplaced = _excluded_growth(config, store_path, window_h * 3600.0, now, end_h)
    cause = cause_text.classify(
        total, top, positive, excluded=excluded, unplaced=unplaced, shrunk=shrunk
    )
    name = volume.rstrip("\\/") or volume
    return cause_text.describe(name, total, window_h / 24, cause, excluded)


def _load_visible_series(
    config: Config, store_path: Path, volume: str
) -> dict[str, growth.KeySeries] | None:
    """The stored series of `volume` with every excluded path removed, or None when there is no
    store (never created here). Excluded projects are dropped before any text is built, so they
    cannot be named even if an index-sourced row reached the store; only the aggregate label
    "Excluded projects" ever appears, and the toasts do not use it."""
    if not store_path.is_file():
        return None
    try:
        with growth.GrowthStore(store_path, read_only=True) as store:
            series = store.load_series()
    except sqlite3.Error:
        return None  # an empty or foreign file is no data (and is left untouched)
    root = growth.norm(volume.rstrip("\\/") + "\\")
    out: dict[str, growth.KeySeries] = {}
    patterns = exclusion_patterns(config)
    for path, ks in growth.hide_excluded(series, patterns).items():
        if ks.root.kind == "excluded":
            continue
        if ks.root.kind in ("volume", "volume_total"):
            if _same(path.removesuffix(growth.TOTAL_SUFFIX), volume):
                out[path] = ks
        elif growth.is_within(growth.norm(path), root):
            out[path] = ks
    return out


def _anomaly_config(config: Config) -> growth.AnomalyConfig:
    g = config.growth
    return growth.AnomalyConfig(
        abs_floor=int(g.abs_floor_gib * growth.GIB),
        share_floor=g.share_floor_pct / 100.0,
        max_start_slack_h=g.max_start_slack_h,
        max_end_age_h=g.max_end_age_h,
    )


def recent_growth_line(
    config: Config,
    store_path: Path,
    now: float,
    volume: str,
    *,
    window_h: int = RECENT_WINDOW_H,
    max_end_age_h: float | None = None,
) -> str | None:
    """`C: grew 18.0 GiB in 3 days, mostly <folder> (agent scratch for <project>)` for the 80%
    toast and, over 7 days, the weekly digest
    (the cause rule is `cause_text.classify`, ADR-0050), or None when the store has no
    fresh enough window (the alert's freshness limits unless the caller passes `max_end_age_h`:
    the digest is a view and passes the view's) or no folder grew >= 1 GiB
    (a net-zero volume with a growing folder still gets its line, as on main).
    Never raises."""
    if not config.growth.enabled:
        return None
    try:
        series = _load_visible_series(config, store_path, volume)
        if series is None:
            return None
        g = config.growth
        end_h = g.max_end_age_h if max_end_age_h is None else max_end_age_h
        report = growth.growth_report(
            series,
            window_h * 3600.0,
            now,
            g.max_start_slack_h * 3600.0,
            end_h * 3600.0,
        )
        delta = next(
            (v for v in report.volumes if v.status == "ok" and _same(v.volume, volume)), None
        )
        if delta is None:  # no figure for the drive itself: the folders' sum is not one
            return None
        return _cause_sentence(
            config,
            store_path,
            series,
            volume,
            window_h,
            now,
            delta.delta,
            need_cause=True,
            max_end_age_h=end_h,
        )
    except Exception:
        logger.warning("growth.recent_line_failed", exc_info=True)
        return None


def growth_anomaly_text(config: Config, store_path: Path, now: float, volume: str) -> str | None:
    """The volume-level anomaly sentence (`C: grew 20.0 GiB in 3 days, mostly X (...)`), or
    None. Never raises."""
    if not config.growth.enabled:
        return None
    try:
        series = _load_visible_series(config, store_path, volume)
        if series is None:
            return None
        used = next((ks for ks in series.values() if ks.root.kind == "volume"), None)
        total = next((ks for ks in series.values() if ks.root.kind == "volume_total"), None)
        if used is None or total is None or not total.points:
            return None
        keys = {p: ks for p, ks in series.items() if ks.root.kind not in ("volume", "volume_total")}
        found = growth.detect_anomalies(
            keys, used.root.path, used.points, total.points[-1][1], now, _anomaly_config(config)
        )
        volume_level = [a for a in found if a.scope == "volume"]
        if not volume_level:
            return None
        worst = max(volume_level, key=lambda a: a.growth)
        # `explanation` is the detector's own text (kept for the eval and the dashboard); the
        # alert words the cause by the ADR-0050 rule instead.
        return _cause_sentence(
            config, store_path, series, volume, worst.window_h, now, worst.growth
        )
    except Exception:
        logger.warning("growth.anomaly_check_failed", exc_info=True)
        return None


def maybe_send_growth_toast(
    config: Config,
    store_path: Path,
    state_path: Path,
    *,
    now: float | None = None,
    volume: str | None = None,
    send: Callable[[str], bool] | None = None,
) -> str:
    """The growth-anomaly toast (spec §1.5), with its own debounce file beside `state_path`.
    Returns "disabled" | "snoozed" | "debounced" | "none" | "sent" | "not_delivered" | "failed".
    Opt-in and off by default (owner decision 2026-11-02): gated by `[growth] enabled` (the
    history it reads) AND `[growth] alert_enabled` (the Settings toggle). `[notifications] enabled`
    is deliberately NOT required: that is the separate low-disk-space alert, and the explicit
    opt-in here is the user's consent, so turning this toggle on must not silently do nothing
    because the other alert is off. The 80% toast's snooze is honoured, its debounce is not
    shared. As for the 80% toast, the debounce is only recorded once Windows accepted the toast.
    Never raises."""
    from reclaim import notifications

    if not (config.growth.enabled and config.growth.alert_enabled):
        return "disabled"
    try:
        current = time.time() if now is None else now
        if notifications.is_snoozed(notifications.load_state(state_path), now=current):
            return "snoozed"
        alert_state_path = state_path.with_name(_ALERT_STATE_NAME)
        last = notifications.load_state(alert_state_path).last_notified_at
        renotify_s = config.notifications.renotify_after_hours * 3600.0
        # a time in the future (a corrected clock, a damaged file) must not silence it for good
        if last is not None and last <= current + _FUTURE_SKEW_S and current - last < renotify_s:
            return "debounced"
        text = growth_anomaly_text(config, store_path, current, volume or system_volume())
        if text is None:
            return "none"
        sender = send if send is not None else notifications.send_growth_toast
        if not sender(text):
            return "not_delivered"
        notifications.record_notified(alert_state_path, now=current)
        alert_log.record_shown(state_path.parent, "growth", now=current)
    except Exception:
        logger.warning("growth.toast_failed", exc_info=True)
        return "failed"
    return "sent"
