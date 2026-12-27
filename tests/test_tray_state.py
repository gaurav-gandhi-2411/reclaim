from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from reclaim import tray_icons, tray_state
from reclaim.tray_state import (
    LAST_CLEAN_UNREADABLE,
    DiskUsage,
    GrowthSummary,
    LastClean,
    TrayInputs,
    build_view,
    icon_state,
    last_clean_label,
    menu_model,
    tooltip_text,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
GIB = 1024**3
PRODUCT = "TestProduct"


def disk(percent: float, total: int = 1000 * GIB) -> DiskUsage:
    return DiskUsage("C:", total, int(total * percent / 100))


def inputs(**overrides: object) -> TrayInputs:
    base: dict[str, object] = {
        "disk": disk(50),
        "growth": GrowthSummary(3 * GIB, 6.0),
        "last_clean": LastClean(NOW - timedelta(days=3)),
        "auto_clean_enabled": True,
        "now": NOW,
    }
    base.update(overrides)
    return TrayInputs(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("percent", "expected"),
    [
        (0, "ok"),
        (79.99, "ok"),
        (80, "warn"),  # the boundary belongs to the higher state, like the 80% alert
        (89.99, "warn"),
        (90, "critical"),
        (100, "critical"),
    ],
)
def test_icon_state_boundaries(percent: float, expected: str) -> None:
    assert icon_state(disk(percent)) == expected


def test_icon_state_follows_a_custom_alert_threshold() -> None:
    assert icon_state(disk(65), warn_percent=60.0) == "warn"
    assert icon_state(disk(92), warn_percent=95.0) == "ok"
    assert icon_state(disk(96), warn_percent=95.0) == "warn"
    assert icon_state(disk(100), warn_percent=95.0) == "critical"
    assert tray_state.critical_percent_for(100.0) == 100.0


@pytest.mark.parametrize("bad", [None, DiskUsage("C:", 0, 0), DiskUsage("C:", 100, -1)])
def test_icon_state_unknown_without_a_usable_measurement(bad: DiskUsage | None) -> None:
    assert icon_state(bad) == "unknown"


def test_tooltip_without_forecast_has_free_space_and_recent_growth_only() -> None:
    text = tooltip_text(inputs(disk=disk(78.4)), PRODUCT)
    assert text.splitlines() == [
        f"{PRODUCT}: C: 78% used, 216.0 GB free",
        "Recent growth: +3.0 GB over 6 days",
    ]
    assert "full" not in text.lower()  # never a days-to-full figure


def test_tooltip_appends_a_forecast_only_when_one_is_supplied() -> None:
    text = tooltip_text(inputs(forecast_text="Reaches 90% in about 12-20 days"), PRODUCT)
    assert text.splitlines()[-1] == "Reaches 90% in about 12-20 days"


def test_tooltip_shrinking_disk_and_missing_growth() -> None:
    assert "-1.0 GB over 1 day" in tooltip_text(inputs(growth=GrowthSummary(-GIB, 1.0)), PRODUCT)
    assert "not enough data yet" in tooltip_text(inputs(growth=None), PRODUCT)


def test_tooltip_is_unknown_when_the_disk_cannot_be_read() -> None:
    assert tooltip_text(inputs(disk=None), PRODUCT) == f"{PRODUCT}: disk state unknown"


def test_tooltip_fits_the_windows_limit() -> None:
    long = inputs(forecast_text="x" * 300)
    assert len(tooltip_text(long, PRODUCT)) <= tray_state.TOOLTIP_MAX_CHARS


def test_tooltip_says_when_auto_clean_is_off() -> None:
    assert "Auto-clean is off" in tooltip_text(inputs(auto_clean_enabled=False), PRODUCT)
    assert "Auto-clean is off" not in tooltip_text(inputs(auto_clean_enabled=True), PRODUCT)


def test_menu_model_order_and_enabled_flags() -> None:
    menu = menu_model(inputs())
    assert [m.item_id for m in menu] == ["clean", "dashboard", "last_clean", "pause", "quit"]
    assert [m.enabled for m in menu] == [True, True, False, True, True]
    assert menu[3].label == "Pause auto-clean"


def test_menu_pause_item_when_auto_clean_is_off_or_unknown() -> None:
    off = menu_model(inputs(auto_clean_enabled=False))[3]
    unknown = menu_model(inputs(auto_clean_enabled=None))[3]
    assert not off.enabled
    assert "Settings" in off.label  # tells the user where to turn it back on
    assert not unknown.enabled
    assert unknown.label == "Auto-clean status unknown"


@pytest.mark.parametrize(
    ("last", "expected"),
    [
        (None, "Last weekly clean: none recorded yet"),
        (LastClean(None), "Last weekly clean: none recorded yet"),
        (LastClean(NOW), "Last weekly clean: today"),
        (LastClean(NOW - timedelta(days=1)), "Last weekly clean: yesterday"),
        (LastClean(NOW - timedelta(days=6)), "Last weekly clean: 6 days ago"),
        (
            LastClean(NOW - timedelta(days=6), 1),
            "Last weekly clean: 6 days ago (1 tool still in use)",
        ),
        (
            LastClean(NOW - timedelta(days=6), 2),
            "Last weekly clean: 6 days ago (2 tools still in use)",
        ),
        (LastClean(NOW + timedelta(days=2)), "Last weekly clean: date unreadable"),
        (LastClean(NOW + timedelta(seconds=1)), "Last weekly clean: today"),
        # 23:00 the evening before is less than 24 h ago and still not today
        (LastClean(NOW - timedelta(hours=13)), "Last weekly clean: yesterday"),
        (LAST_CLEAN_UNREADABLE, "Last weekly clean: unknown (its record cannot be read)"),
    ],
)
def test_last_clean_label(last: LastClean | None, expected: str) -> None:
    assert last_clean_label(last, NOW) == expected


def test_all_missing_inputs_give_an_unknown_view_not_an_error() -> None:
    view = build_view(TrayInputs(None, None, None, None, NOW), PRODUCT)
    assert view.icon == "unknown"
    assert view.tooltip == f"{PRODUCT}: disk state unknown"
    assert all(
        m.item_id in {"clean", "dashboard", "last_clean", "pause", "quit"} for m in view.menu
    )


def test_product_name_appears_only_through_the_parameter() -> None:
    view = build_view(inputs(), "Zzz")
    assert view.tooltip.startswith("Zzz: ")
    assert not any("zzz" in m.label.lower() for m in view.menu)


@pytest.mark.parametrize("state", ["ok", "warn", "critical", "unknown"])
def test_placeholder_icons_are_distinct_opaque_shapes(state: str) -> None:
    pixels = tray_icons.render_icon_bgra(state)  # type: ignore[arg-type]
    size = tray_icons.ICON_SIZE
    assert len(pixels) == size * size * 4
    opaque = sum(1 for i in range(3, len(pixels), 4) if pixels[i] == 0xFF)
    assert 20 < opaque < size * size  # a shape, neither empty nor a full square


def test_the_four_icons_differ_in_colour_and_shape() -> None:
    renders = {s: tray_icons.render_icon_bgra(s) for s in ("ok", "warn", "critical", "unknown")}  # type: ignore[arg-type]
    assert len(set(renders.values())) == 4


def test_days_follow_the_users_calendar_not_utc() -> None:
    east = timezone(timedelta(hours=5, minutes=30))
    morning = datetime(2026, 12, 20, 1, 0, tzinfo=east)  # 19:30 UTC the day before
    late = datetime(2026, 12, 19, 16, 0, tzinfo=UTC)  # 21:30 there, the evening before
    assert last_clean_label(LastClean(late), morning) == "Last weekly clean: yesterday"


def test_the_percentage_is_rounded_down_so_it_never_contradicts_the_icon() -> None:
    almost = inputs(disk=DiskUsage("C:", 1000, 799))
    assert icon_state(almost.disk) == "ok"
    assert "79% used" in tooltip_text(almost, PRODUCT)
