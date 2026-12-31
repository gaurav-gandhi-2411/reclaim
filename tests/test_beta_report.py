from __future__ import annotations

# ADR-0057: the beta report holds numbers, dates and this program's own names, never a path, a file
# name, a label or a message, whatever the logs contain.
import ast
import json
import re
import time
from pathlib import Path

import pytest
from test_api import _config, _make_app

from reclaim import beta_report, growth, regenerable
from reclaim.beta_events import EVENTS
from reclaim.growth import KeySeries, Root

NOW = 1_798_300_000.0  # 26 Dec 2026
DAY = 86400.0
SECRET = "zzsecret"  # noqa: S105 -- a marker to look for, not a password


def _row(**over: object) -> dict[str, object]:
    row: dict[str, object] = {
        "ts": NOW - DAY,
        "run_id": "r1",
        "apply": True,
        "kind": "aged_temp",
        "key": "temp0",
        "label": f"Old temp files (C:/Users/{SECRET}/Temp)",
        "status": "cleaned",
        "bytes_removed": 100,
        "files_skipped_in_use": 1,
        "skipped_paths": [f"C:/{SECRET}/a"],
        "entries_failed": 2,
        "failed_paths": [f"C:/{SECRET}/b :: denied"],
        "excluded": [f"C:/{SECRET} :: *{SECRET}*"],
        "detail": f"left {SECRET}",
    }
    return {**row, **over}


def _build(tmp_path: Path, rows: list[object], log: list[object] | None = None) -> dict:
    audit, logfile = tmp_path / "audit.jsonl", tmp_path / "app.log"
    audit.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows))
    logfile.write_text("\n".join(json.dumps(r) for r in log or []))
    report = beta_report.build(
        audit_log=audit,
        growth_store=tmp_path / "none.sqlite3",
        alerts_dir=tmp_path,
        features_dir=tmp_path,
        log_path=logfile,
        rules=regenerable.ITEM_KEYS,
        version="1.4.0",
        autoclean_enabled=True,
        now=NOW,
    )
    return json.loads(beta_report.as_text(report))


def test_a_week_is_summed_by_rule(tmp_path: Path) -> None:
    rows = [
        _row(),
        _row(key="chrome", bytes_removed=900),
        _row(run_id="r2", bytes_removed=1),
        {
            "ts": NOW - DAY,
            "run_id": "r2",
            "summary": True,
            "apply": True,
            "bytes_removed": 1001,
            "stopped_at_time_limit": True,
        },
        _row(run_id="dry", apply=False, bytes_removed=10**9),
        _row(run_id="r0", ts=NOW - 8 * DAY, bytes_removed=7),
    ]
    old, new = _build(tmp_path, rows)["weeks"]
    assert (old["week"], old["bytes_removed"]) == ("2026-W51", 7)
    assert new == {
        "week": "2026-W52",
        "cleans": 2,
        "bytes_removed": 1001,
        "bytes_by_rule": {"chrome": 900, "temp0": 101},
        "files_in_use": 3,
        "entries_failed": 6,
        "stopped_at_time_limit": 1,
    }


@pytest.mark.parametrize(
    "name", [SECRET, f"{SECRET}.txt", f"C:/{SECRET}", f"a b {SECRET}", f"{SECRET}\n.x", 7, None]
)
def test_nothing_from_the_logs_is_copied_as_text(tmp_path: Path, name: object) -> None:
    rows = [_row(), _row(key=name, run_id=SECRET), _row(ts=SECRET), f"not json {SECRET}"]
    log = [
        {"level": "warning", "event": "regenerable.item_failed", "path": f"C:/{SECRET}"},
        {"level": "error", "event": name, "error": SECRET},
        {"level": "info", "event": "scan.started", "root": SECRET},
    ]
    report = _build(tmp_path, rows, log)
    assert SECRET not in json.dumps(report)
    assert report["problems"] == {"other": 1, "regenerable.item_failed": 1}
    assert set(report["weeks"][-1]["bytes_by_rule"]) == {"temp0", "other"}


def test_every_text_in_the_report_has_a_known_shape(tmp_path: Path) -> None:
    shapes = re.compile(r"\d{4}-\d\d-\d\d|\d{4}-W\d\d|1\.4\.0")
    report = _build(tmp_path, [_row()], [{"level": "error", "event": "purge.item_failed"}])

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str):
            assert shapes.fullmatch(value), value

    walk(report)
    assert set(report) == {
        "schema_version",
        "created",
        "app_version",
        "windows_build",
        "weekly_clean_enabled",
        "weeks",
        "drives",
        "alerts",
        "features",
        "problems",
    }  # a new field is a decision about what a tester is asked to send


def test_drives_are_numbered_and_folders_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "g.sqlite3"
    store.write_bytes(b"")

    class Fake:
        def __init__(self, *_a: object, **_k: object) -> None: ...
        def __enter__(self) -> Fake:
            return self

        def __exit__(self, *_a: object) -> None: ...
        def load_series(self) -> dict[str, KeySeries]:
            def ks(path: str, kind: str, b: int) -> KeySeries:
                return KeySeries(
                    Root(path=path, kind=kind, label=path), [(-5.0, b), (NOW + 0.7, b), (1e300, b)]
                )

            return {
                "C:\\": ks("C:\\", "volume", 5),
                "C:\\" + growth.TOTAL_SUFFIX: ks("C:\\", "volume_total", 9),
                f"C:\\{SECRET}": ks(f"C:\\{SECRET}", "toplevel", 3),
            }

    monkeypatch.setattr(growth, "GrowthStore", Fake)
    drives = beta_report._drives(store, NOW + 60)
    minute = int(NOW) // 60 * 60
    assert drives == [{"drive": 1, "total_bytes": 9, "snapshots": [[minute, 5]]}]
    assert f"[{minute}, 5]" in beta_report.as_text({"drives": drives})


def test_the_newest_weeks_are_kept_and_an_odd_version_is_not(tmp_path: Path) -> None:
    rows = [_row(ts=NOW - 7 * DAY * n, bytes_removed=n + 1) for n in range(30)]
    weeks = _build(tmp_path, rows)["weeks"]
    assert [w["bytes_removed"] for w in weeks] == list(range(26, 0, -1))
    report = beta_report.build(
        audit_log=tmp_path / "none",
        growth_store=tmp_path / "none",
        alerts_dir=tmp_path,
        features_dir=tmp_path,
        log_path=tmp_path / "none",
        rules=regenerable.ITEM_KEYS,
        version=f"1.4.0 C:/{SECRET}",
        autoclean_enabled=True,
        now=NOW,
    )
    assert report["app_version"] == "unknown"


def test_no_data_and_a_damaged_store_still_give_a_report(tmp_path: Path) -> None:
    assert _build(tmp_path, [])["weeks"] == []
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"not a database at all" * 100)
    assert beta_report._drives(bad, NOW) == []


def test_the_list_of_event_names_is_the_one_in_the_code() -> None:
    names: set[str] = set()
    for file in Path(beta_report.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("warning", "error", "exception", "critical")
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and " " not in node.args[0].value
            ):
                names.add(node.args[0].value)
    assert len(names) > 60
    assert names == EVENTS


def test_the_route_returns_the_file_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = tmp_path / "audit.jsonl"
    audit.write_text(json.dumps(_row(ts=time.time())), encoding="utf-8")
    monkeypatch.setattr(regenerable, "DEFAULT_AUDIT_LOG_PATH", audit)
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    before = {p for p in tmp_path.rglob("*") if "log" not in p.name}
    body = client.get("/api/beta-report").json()
    assert re.fullmatch(r"beta-report-\d{4}-\d\d-\d\d\.json", body["file_name"])
    assert json.loads(body["text"])["weeks"][0]["bytes_removed"] == 100
    assert SECRET not in body["text"] and tmp_path.name not in body["text"]
    assert {p for p in tmp_path.rglob("*") if "log" not in p.name} == before
