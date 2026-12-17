from __future__ import annotations

from pathlib import Path

import pytest

from reclaim import task_health
from reclaim.cli import main

# The scheduled runs record their own outcome (reclaim.task_health) next to the state / growth
# store they were pointed at. Every path is under tmp_path; the toast sender is always stubbed.


def _enabled_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[notifications]\nenabled = true\ndisk_threshold_percent = 10.0\n", encoding="utf-8"
    )
    return config_path


def _check(tmp_path: Path, config_path: Path) -> int:
    return main(
        ["check-disk-space", "--config", str(config_path), "--state", str(tmp_path / "state.json")]
    )


def test_check_with_notifications_off_records_a_successful_notifications_off_run(
    tmp_path: Path,
) -> None:
    exit_code = _check(tmp_path, tmp_path / "missing.toml")  # notifications off by default

    assert exit_code == 0
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and rec.ok and rec.result == "notifications_off"


def test_check_below_threshold_with_alerts_on_records_ok_and_percent(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[notifications]\nenabled = true\ndisk_threshold_percent = 100.0\n", encoding="utf-8"
    )
    assert _check(tmp_path, config_path) == 0
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and rec.ok and rec.result == "ok" and rec.percent_used is not None


def test_check_records_an_unmeasurable_disk_as_not_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_anchor: object) -> object:
        raise OSError("no such volume")

    monkeypatch.setattr("reclaim.notifications.shutil.disk_usage", broken)
    assert _check(tmp_path, _enabled_config(tmp_path)) == 0  # the task still exits 0 ...
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and not rec.ok and rec.result == "measurement_failed"  # ... but says so


def test_scheduled_growth_snapshot_with_a_broken_config_records_config_invalid(
    tmp_path: Path,
) -> None:
    bad = tmp_path / "config.toml"
    bad.write_text("this is = = not toml", encoding="utf-8")
    exit_code = main(
        [
            "growth",
            "--config",
            str(bad),
            "--db",
            str(tmp_path / "g.sqlite3"),
            "snapshot",
            "--scheduled",
        ]
    )
    assert exit_code == 1
    rec = task_health.read_record("growth_snapshot", tmp_path)
    assert rec is not None and not rec.ok and rec.result == "config_invalid"


def test_check_records_low_disk_toast_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("reclaim.notifications.send_disk_space_toast", lambda result: True)
    assert _check(tmp_path, _enabled_config(tmp_path)) == 0
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and rec.ok and rec.result == "low_disk_toast_sent"
    assert rec.percent_used is not None


def test_check_records_a_refused_toast_as_not_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("reclaim.notifications.send_disk_space_toast", lambda result: False)
    assert _check(tmp_path, _enabled_config(tmp_path)) == 0
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and not rec.ok and rec.result == "low_disk_toast_not_delivered"


def test_check_with_a_broken_config_records_the_failure(tmp_path: Path) -> None:
    bad = tmp_path / "config.toml"
    bad.write_text("this is = = not toml", encoding="utf-8")
    assert _check(tmp_path, bad) == 1
    rec = task_health.read_record("disk_check", tmp_path)
    assert rec is not None and not rec.ok and rec.result == "config_invalid"


def test_a_failing_record_write_never_stops_the_alert_or_changes_the_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[object] = []
    monkeypatch.setattr(
        "reclaim.notifications.send_disk_space_toast",
        lambda result: sent.append(result) or True,  # type: ignore[func-returns-value]
    )

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    assert _check(tmp_path, _enabled_config(tmp_path)) == 0
    assert len(sent) == 1
    assert task_health.read_record("disk_check", tmp_path) is None


def test_a_check_that_dies_before_finishing_leaves_the_previous_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The six-weeks-dead case: a killed run never reaches the write, so the old record (and its
    age) is what the dashboard sees."""
    task_health.record_run("disk_check", "ok", ok=True, directory=tmp_path)
    before = task_health.read_record("disk_check", tmp_path)

    def killed(*_a: object, **_k: object) -> None:
        raise KeyboardInterrupt  # stands in for the process being terminated

    monkeypatch.setattr("reclaim.notifications.check_disk_space", killed)
    with pytest.raises(KeyboardInterrupt):
        _check(tmp_path, tmp_path / "missing.toml")
    assert task_health.read_record("disk_check", tmp_path) == before


@pytest.mark.parametrize(
    ("growth_enabled", "status", "ok"),
    [
        (True, "taken", True),
        (True, "not_due", True),
        (True, "failed", False),
        (False, "disabled", True),
    ],
)
def test_scheduled_growth_snapshot_records_its_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    growth_enabled: bool,
    status: str,
    ok: bool,
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(f"[growth]\nenabled = {str(growth_enabled).lower()}\n", encoding="utf-8")
    monkeypatch.setattr("reclaim.growth_alerts.scheduled_snapshot", lambda *a, **k: status)
    monkeypatch.setattr("reclaim.growth_alerts.maybe_send_growth_toast", lambda *a, **k: "none")

    exit_code = main(
        [
            "growth",
            "--config",
            str(config_path),
            "--db",
            str(tmp_path / "g.sqlite3"),
            "snapshot",
            "--scheduled",
        ]
    )

    assert exit_code == 0
    rec = task_health.read_record("growth_snapshot", tmp_path)
    assert rec is not None and rec.result == status and rec.ok is ok
