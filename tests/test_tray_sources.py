from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from reclaim import growth, tray_sources
from reclaim.tray_state import DEFAULT_WARN_PERCENT, LAST_CLEAN_UNREADABLE

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
DAY = 86400.0
GIB = 1024**3


def write_store(path: Path, points: list[tuple[float, int]], volume: str = "C:\\") -> None:
    """Real snapshots through the real store, so the schema is the one the app writes."""
    with growth.GrowthStore(path) as store:
        for taken_at, used in points:
            snap = growth.Snapshot(taken_at=taken_at, budget_s=1.0, complete=True)
            snap.sizes.append(growth.Measurement(growth.Root(volume, "volume", volume), used))
            store.write(snap)


def test_read_disk_ok_and_failures() -> None:
    usage = tray_sources.read_disk("C:", lambda _p: (1000, 400, 600))
    assert usage is not None
    assert (usage.volume, usage.total, usage.used) == ("C:", 1000, 400)

    def boom(_p: str) -> tuple[int, int, int]:
        raise OSError("gone")

    assert tray_sources.read_disk("C:", boom) is None
    assert tray_sources.read_disk("C:", lambda _p: (0, 0, 0)) is None


def test_read_growth_over_a_week_of_snapshots(tmp_path: Path) -> None:
    store = tmp_path / "growth.sqlite3"
    now = NOW.timestamp()
    write_store(
        store, [(now - 6 * DAY, 100 * GIB), (now - 3 * DAY, 102 * GIB), (now - 3600, 104 * GIB)]
    )
    summary = tray_sources.read_growth(store, "C:", now)
    assert summary is not None
    assert summary.delta_bytes == 4 * GIB
    assert 5.9 < summary.span_days < 6.0


def test_read_growth_needs_a_day_of_history_and_a_fresh_newest_snapshot(tmp_path: Path) -> None:
    now = NOW.timestamp()
    short = tmp_path / "short.sqlite3"
    write_store(short, [(now - 3600 * 5, 100 * GIB), (now - 3600, 101 * GIB)])
    assert tray_sources.read_growth(short, "C:", now) is None  # span < 1 day

    stale = tmp_path / "stale.sqlite3"
    write_store(stale, [(now - 5 * DAY, 100 * GIB), (now - 2 * DAY, 101 * GIB)])
    assert tray_sources.read_growth(stale, "C:", now) is None  # newest is 2 days old

    single = tmp_path / "single.sqlite3"
    write_store(single, [(now - 3600, 100 * GIB)])
    assert tray_sources.read_growth(single, "C:", now) is None


def test_read_growth_ignores_other_volumes_and_old_snapshots(tmp_path: Path) -> None:
    store = tmp_path / "growth.sqlite3"
    now = NOW.timestamp()
    write_store(
        store, [(now - 20 * DAY, 10 * GIB), (now - 2 * DAY, 90 * GIB), (now - 60, 92 * GIB)]
    )
    summary = tray_sources.read_growth(store, "C:", now)
    assert summary is not None
    assert summary.delta_bytes == 2 * GIB  # the 20-day-old point is outside the 7-day window
    assert tray_sources.read_growth(store, "D:", now) is None


def test_read_growth_missing_corrupt_and_foreign_files(tmp_path: Path) -> None:
    now = NOW.timestamp()
    assert tray_sources.read_growth(tmp_path / "absent.sqlite3", "C:", now) is None

    garbage = tmp_path / "garbage.sqlite3"
    garbage.write_bytes(b"this is not a database" * 50)
    assert tray_sources.read_growth(garbage, "C:", now) is None

    foreign = tmp_path / "foreign.sqlite3"
    conn = sqlite3.connect(foreign)
    conn.execute("CREATE TABLE unrelated (x)")
    conn.commit()
    conn.close()
    assert tray_sources.read_growth(foreign, "C:", now) is None
    # read-only: the foreign file was not given the app's schema
    conn = sqlite3.connect(foreign)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    assert tables == {"unrelated"}


def test_read_last_clean(tmp_path: Path) -> None:
    path = tmp_path / "autoclean_state.json"
    path.write_text(
        '{"schema_version": 1, "last_full_run_utc": "2026-12-14T10:00:00+00:00", '
        '"pending_tools": ["uv", "npm"]}',
        encoding="utf-8",
    )
    last = tray_sources.read_last_clean(path)
    assert last is not None
    assert last.last_full_run_utc == datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    assert last.pending_tools == 2


def test_read_last_clean_missing_corrupt_or_wrong_shaped(tmp_path: Path) -> None:
    assert tray_sources.read_last_clean(tmp_path / "absent.json") is None
    for text in (
        "{not json",
        "[]",
        "null",
        "[" * 5000,
        '{"last_full_run_utc": "garbage"}',
        '{"last_full_run_utc": "2026-12-14T10:00:00"}',
        '{"last_full_run_utc": "0001-01-01T00:00:00+05:00"}',
    ):  # naive timestamp: untrusted
        path = tmp_path / "state.json"
        path.write_text(text, encoding="utf-8")
        assert tray_sources.read_last_clean(path) == LAST_CLEAN_UNREADABLE, text
    path.write_text('{"last_full_run_utc": null, "pending_tools": "oops"}', encoding="utf-8")
    last = tray_sources.read_last_clean(path)
    assert last is not None
    assert (last.last_full_run_utc, last.pending_tools) == (None, 0)


def test_read_config_flags(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert tray_sources.read_config_flags(path) == tray_sources.ConfigFlags(
        False, DEFAULT_WARN_PERCENT
    )  # no file = the defaults: auto-clean is opt-in, OFF
    path.write_text("[autoclean]\nenabled = true\n[notifications]\ndisk_threshold_percent = 85\n")
    assert tray_sources.read_config_flags(path) == tray_sources.ConfigFlags(True, 85.0)
    path.write_text("[autoclean]\nenabled = false\n")
    assert tray_sources.read_config_flags(path) == tray_sources.ConfigFlags(
        False, DEFAULT_WARN_PERCENT
    )


def test_read_config_flags_corrupt_or_odd_values(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[autoclean\nenabled = ", encoding="utf-8")
    assert tray_sources.read_config_flags(path).auto_clean_enabled is None
    path.write_text('[autoclean]\nenabled = "yes"\n', encoding="utf-8")
    assert tray_sources.read_config_flags(path).auto_clean_enabled is None
    path.write_text("[notifications]\ndisk_threshold_percent = 500\n", encoding="utf-8")
    assert tray_sources.read_config_flags(path).warn_percent == DEFAULT_WARN_PERCENT


def test_gather_inputs_with_an_empty_data_folder_is_all_unknown_not_an_error(
    tmp_path: Path,
) -> None:
    got = tray_sources.gather_inputs(
        root=tmp_path, volume="C:", now=NOW, usage_fn=lambda _p: (1000, 500, 500)
    )
    assert got.disk is not None
    assert (got.growth, got.last_clean) == (None, None)
    assert got.auto_clean_enabled is False


def test_gather_inputs_reads_every_source(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    now = NOW.timestamp()
    write_store(data / "growth.sqlite3", [(now - 4 * DAY, 50 * GIB), (now - 600, 52 * GIB)])
    stamp = (NOW - timedelta(days=2)).isoformat()
    (data / "autoclean_state.json").write_text(
        f'{{"last_full_run_utc": "{stamp}", "pending_tools": []}}', encoding="utf-8"
    )
    (tmp_path / "config.toml").write_text("[autoclean]\nenabled = true\n", encoding="utf-8")
    got = tray_sources.gather_inputs(
        root=tmp_path, volume="C:", now=NOW, usage_fn=lambda _p: (1000, 500, 500)
    )
    assert got.growth is not None
    assert got.growth.delta_bytes == 2 * GIB
    assert got.last_clean is not None
    assert got.last_clean.last_full_run_utc == NOW - timedelta(days=2)
    assert got.auto_clean_enabled is True


def test_read_growth_skips_a_row_with_text_in_a_time_column(tmp_path: Path) -> None:
    store = tmp_path / "growth.sqlite3"
    now = NOW.timestamp()
    write_store(store, [(now - 6 * DAY, 1 * GIB), (now - 3 * DAY, 2 * GIB), (now - 60, 4 * GIB)])
    conn = sqlite3.connect(store)
    conn.execute("UPDATE sizes SET observed_at = 'junk' WHERE bytes = ?", (2 * GIB,))
    conn.commit()
    conn.close()
    summary = tray_sources.read_growth(store, "C:", now)
    assert summary is not None
    assert summary.delta_bytes == 3 * GIB


def test_a_config_that_is_not_utf8_costs_only_its_own_line(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_bytes(b"[autoclean]\nenabled = true # caf\xe9\n")
    got = tray_sources.gather_inputs(
        root=tmp_path, volume="C:", now=NOW, usage_fn=lambda _p: (1000, 500, 500)
    )
    assert got.auto_clean_enabled is None
    assert got.disk is not None and got.disk.percent_used == 50


def test_a_source_that_fails_unexpectedly_costs_only_its_own_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: object) -> None:
        raise RuntimeError("unexpected")

    for name in ("read_growth", "read_last_clean", "read_config_flags"):
        monkeypatch.setattr(tray_sources, name, broken)
    got = tray_sources.gather_inputs(
        root=tmp_path, volume="C:", now=NOW, usage_fn=lambda _p: (1000, 900, 100)
    )
    assert got.disk is not None
    assert (got.growth, got.auto_clean_enabled) == (None, None)
    assert got.last_clean == LAST_CLEAN_UNREADABLE


def test_one_snapshot_from_a_wrong_clock_does_not_hide_the_others(tmp_path: Path) -> None:
    store = tmp_path / "growth.sqlite3"
    now = NOW.timestamp()
    good = [(now - 6 * DAY, 1 * GIB), (now - 60, 4 * GIB)]
    write_store(store, [*good, (now + 30 * DAY, 99 * GIB)])
    summary = tray_sources.read_growth(store, "C:", now)
    assert summary is not None and summary.delta_bytes == 3 * GIB


def test_growth_needs_a_newest_snapshot_within_twelve_hours(tmp_path: Path) -> None:
    now = NOW.timestamp()
    for hours, shown in ((11, True), (13, False)):
        store = tmp_path / f"{hours}.sqlite3"
        write_store(store, [(now - 6 * DAY, 1 * GIB), (now - hours * 3600, 4 * GIB)])
        assert (tray_sources.read_growth(store, "C:", now) is not None) is shown


def test_a_cut_off_measurement_is_never_used(tmp_path: Path) -> None:
    store = tmp_path / "growth.sqlite3"
    now = NOW.timestamp()
    write_store(store, [(now - 6 * DAY, 1 * GIB), (now - 120, 4 * GIB), (now - 60, 2 * GIB)])
    conn = sqlite3.connect(store)
    conn.execute("UPDATE sizes SET partial = 1 WHERE bytes = ?", (2 * GIB,))
    conn.commit()
    conn.close()
    summary = tray_sources.read_growth(store, "C:", now)
    assert summary is not None and summary.delta_bytes == 3 * GIB


def test_the_growth_store_is_opened_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "growth.sqlite3"
    write_store(store, [(NOW.timestamp() - 60, GIB)])
    uris: list[str] = []
    real = sqlite3.connect

    def connect(target: str, **kw: object) -> sqlite3.Connection:
        uris.append(target)
        return real(target, **kw)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(tray_sources.sqlite3, "connect", connect)
    tray_sources.read_growth(store, "C:", NOW.timestamp())
    assert uris and all(u.endswith("?mode=ro") for u in uris)
