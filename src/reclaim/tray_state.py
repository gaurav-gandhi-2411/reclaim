from __future__ import annotations

# ADR-0052: the pure half of the tray app. Everything here is a function of its inputs: the icon
# state, the tooltip text and the menu model. It imports nothing from the scanner, the executor or
# any deletion module, does no I/O and reads no clock (`now` is an input), so it is trivially
# testable and the tray can never scan or delete through it. Reading the state files is
# `reclaim.tray_sources`; drawing is `reclaim.tray_win32`.
#
# The product name is NOT in this module: every string takes it as a parameter so the rename
# touches one constant (`reclaim.branding.PRODUCT_NAME`).
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

IconState = Literal["ok", "warn", "critical", "unknown"]

# Same default as `[notifications] disk_threshold_percent`, the 80% alert: the icon turns amber
# exactly when that alert would fire. Critical is a fixed step above it.
DEFAULT_WARN_PERCENT = 80.0
DEFAULT_CRITICAL_PERCENT = 90.0
# Windows truncates NOTIFYICONDATA.szTip at 128 UTF-16 units including the terminator.
TOOLTIP_MAX_CHARS = 127

# Menu item ids (stable strings; the UI maps them to command numbers).
ITEM_CLEAN = "clean"
ITEM_DASHBOARD = "dashboard"
ITEM_LAST_CLEAN = "last_clean"
ITEM_PAUSE = "pause"
ITEM_QUIT = "quit"

_GIB = 1024**3


@dataclass(frozen=True, slots=True)
class DiskUsage:
    volume: str  # e.g. "C:"
    total: int
    used: int

    @property
    def free(self) -> int:
        return max(self.total - self.used, 0)

    @property
    def percent_used(self) -> float:
        return 100.0 * self.used / self.total


@dataclass(frozen=True, slots=True)
class GrowthSummary:
    """Net change of the volume's used bytes across the stored snapshots, over `span_days`.
    Observed history, not a prediction."""

    delta_bytes: int
    span_days: float


@dataclass(frozen=True, slots=True)
class LastClean:
    """What the weekly task left in `autoclean_state.json`. The file records WHEN the last full
    run happened and which tools are still waiting; it records no freed-bytes figure."""

    last_full_run_utc: datetime | None
    pending_tools: int = 0
    readable: bool = True


LAST_CLEAN_UNREADABLE = LastClean(None, readable=False)


@dataclass(frozen=True, slots=True)
class TrayInputs:
    """None for a source means "missing or unreadable": the view says "unknown", never guesses."""

    disk: DiskUsage | None
    growth: GrowthSummary | None
    last_clean: LastClean | None
    # [autoclean] enabled: True = the weekly clean runs; False = off or paused; None = the
    # config file could not be read.
    auto_clean_enabled: bool | None
    now: datetime
    warn_percent: float = DEFAULT_WARN_PERCENT
    # Reserved for the 2b forecast. Today nothing passes it: the forecast is not shown by
    # default, so the tooltip carries free space and recent growth only. Never invent one here.
    forecast_text: str | None = None


@dataclass(frozen=True, slots=True)
class MenuItem:
    item_id: str
    label: str
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class TrayView:
    icon: IconState
    tooltip: str
    menu: tuple[MenuItem, ...]


def critical_percent_for(warn_percent: float) -> float:
    """90 by default; always above `warn_percent` so a high custom alert threshold still leaves a
    distinct critical band (capped at 100)."""
    if warn_percent < DEFAULT_CRITICAL_PERCENT:
        return DEFAULT_CRITICAL_PERCENT
    return min(100.0, warn_percent + 5.0)


def icon_state(disk: DiskUsage | None, warn_percent: float = DEFAULT_WARN_PERCENT) -> IconState:
    if disk is None or disk.total <= 0 or disk.used < 0:
        return "unknown"
    percent = disk.percent_used
    if percent >= critical_percent_for(warn_percent):
        return "critical"
    if percent >= warn_percent:
        return "warn"
    return "ok"


def format_bytes(value: int) -> str:
    """Binary units labelled GB/MB like the rest of the app's plain-language text."""
    size = abs(value)
    if size >= _GIB:
        return f"{size / _GIB:.1f} GB"
    return f"{size / (1024**2):.0f} MB"


def growth_text(growth: GrowthSummary | None) -> str:
    if growth is None:
        return "Recent growth: not enough data yet"
    days = max(round(growth.span_days), 1)
    unit = "day" if days == 1 else "days"
    sign = "+" if growth.delta_bytes >= 0 else "-"
    return f"Recent growth: {sign}{format_bytes(growth.delta_bytes)} over {days} {unit}"


def tooltip_text(inputs: TrayInputs, product_name: str) -> str:
    """Free space, recent growth and (only when supplied) the forecast. At most 127 characters."""
    disk = inputs.disk
    if disk is None or disk.total <= 0:
        return f"{product_name}: disk state unknown"
    # Rounded down: 79.6% is not yet the 80% at which the icon and the alert change.
    head = (
        f"{product_name}: {disk.volume} {int(disk.percent_used)}% used, "
        f"{format_bytes(disk.free)} free"
    )
    lines = [head, growth_text(inputs.growth)]
    if inputs.forecast_text:
        lines.append(inputs.forecast_text)
    if inputs.auto_clean_enabled is False:
        lines.append("Auto-clean is off")
    text = "\n".join(lines)
    if len(text) > TOOLTIP_MAX_CHARS:
        text = text[: TOOLTIP_MAX_CHARS - 1] + "\u2026"
    return text


def _age_text(then: datetime, now: datetime) -> str:
    """By calendar day in `now`'s own time zone (the caller passes local time): a clean at 23:00 is
    "yesterday" the next morning, not "today"."""
    if then > now + timedelta(minutes=10):  # a small clock correction is not an error
        return "date unreadable"
    days = (now.date() - then.astimezone(now.tzinfo).date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"


def last_clean_label(last: LastClean | None, now: datetime) -> str:
    if last is not None and not last.readable:
        return "Last weekly clean: unknown (its record cannot be read)"
    if last is None or last.last_full_run_utc is None:
        return "Last weekly clean: none recorded yet"
    label = f"Last weekly clean: {_age_text(last.last_full_run_utc, now)}"
    if last.pending_tools:
        noun = "tool" if last.pending_tools == 1 else "tools"
        label += f" ({last.pending_tools} {noun} still in use)"
    return label


def pause_item(auto_clean_enabled: bool | None) -> MenuItem:
    """Pause = switch `[autoclean] enabled` off (the flag the scheduled run re-reads every time).
    There is no tray-side "resume": whether the user ever opted in cannot be told from that flag
    alone, so turning it back on stays in the dashboard's Settings toggle."""
    if auto_clean_enabled is True:
        return MenuItem(ITEM_PAUSE, "Pause auto-clean")
    if auto_clean_enabled is False:
        return MenuItem(ITEM_PAUSE, "Auto-clean is off (turn it on in Settings)", enabled=False)
    return MenuItem(ITEM_PAUSE, "Auto-clean status unknown", enabled=False)


def menu_model(inputs: TrayInputs) -> tuple[MenuItem, ...]:
    return (
        MenuItem(ITEM_CLEAN, "One-click clean..."),
        MenuItem(ITEM_DASHBOARD, "Open dashboard"),
        MenuItem(ITEM_LAST_CLEAN, last_clean_label(inputs.last_clean, inputs.now), enabled=False),
        pause_item(inputs.auto_clean_enabled),
        MenuItem(ITEM_QUIT, "Quit"),
    )


def build_view(inputs: TrayInputs, product_name: str) -> TrayView:
    return TrayView(
        icon=icon_state(inputs.disk, inputs.warn_percent),
        tooltip=tooltip_text(inputs, product_name),
        menu=menu_model(inputs),
    )
