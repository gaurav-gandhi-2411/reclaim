from __future__ import annotations

# The script that adds up testers' reports: right sums, and nothing a stranger puts into a file is
# believed, printed as text or able to stop the rest.
import importlib.util
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from reclaim import beta_report, feature_use, regenerable

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "add_up_beta_reports.py"
_spec = importlib.util.spec_from_file_location("add_up_beta_reports", _SCRIPT)
assert _spec is not None and _spec.loader is not None
add_up = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = add_up  # its dataclasses look their module up here
_spec.loader.exec_module(add_up)

CREATED = datetime(2026, 12, 27, tzinfo=UTC)  # a Sunday, the end of week 52
DAY = 86400
GB = 10**9
SECRET = "zz secret|<b>"  # noqa: S105 -- a marker to look for, not a password


def _report(**over: object) -> dict[str, object]:
    return {
        "schema_version": 2,
        "created": "2026-12-27",
        "app_version": "1.4.0",
        "windows_build": 26300,
        "weekly_clean_enabled": True,
        "weeks": [],
        "drives": [],
        "alerts": [],
        "features": [],
        "problems": {},
        **over,
    }


def _save(folder: Path, name: str, report: object) -> None:
    path = folder / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report if isinstance(report, str) else json.dumps(report), "utf-8")


def _drive(days: int, per_day: float, *, turn_at: int | None = None) -> dict[str, object]:
    """Six snapshots a day ending on the report's day, growing `per_day` until `turn_at`."""
    start = int(CREATED.timestamp()) - days * DAY
    used, points = 100.0 * GB, []
    for n in range(days * 6 + 1):
        points.append([start + n * 4 * 3600, round(used)])
        used += 0 if turn_at is not None and n >= turn_at * 6 else per_day / 6
    return {"drive": 1, "total_bytes": 500 * GB, "snapshots": points}


def test_a_report_of_the_app_itself_is_read(tmp_path: Path) -> None:
    now = CREATED.timestamp()
    audit = tmp_path / "audit.jsonl"
    row = {"ts": now - DAY, "run_id": "r", "apply": True, "key": "temp0", "bytes_removed": 7 * GB}
    audit.write_text(json.dumps(row), "utf-8")
    feature_use.record(tmp_path, "scan", now=now)
    report = beta_report.build(
        audit_log=audit,
        growth_store=tmp_path / "none",
        alerts_dir=tmp_path,
        features_dir=tmp_path,
        log_path=tmp_path / "none",
        rules=regenerable.ITEM_KEYS,
        version="1.4.0",
        autoclean_enabled=True,
        now=now,
    )
    _save(tmp_path / "in", "a", beta_report.as_text(report))
    (tester,), bad = add_up.load(tmp_path / "in")
    assert not bad
    assert tester.weeks == {"2026-W52": 7 * GB}
    assert tester.features == {"scan": 1}
    assert tester.weekly_clean is True


def test_the_gates(tmp_path: Path) -> None:
    month = [{"week": f"2026-W{w}", "bytes_removed": 2 * GB} for w in (48, 49, 50, 51, 52)]
    good = {"useful": True}
    _save(tmp_path, "a", _report(weeks=month, alerts=[good, good, {"useful": None}]))
    _save(tmp_path, "b", _report(weeks=month[:1], alerts=[{"useful": False}]))
    _save(tmp_path, "c", _report(weekly_clean_enabled=False))
    text = add_up.summary(*add_up.load(tmp_path))
    assert "Testers: 3." in text
    assert "Too few for the gates" in text
    assert "| 40% | 2 of 3 (66%) |" in text
    assert "2 of 3 (66%), 1 not marked, 2 testers marked any" in text
    # a: 10 GB and b: 2 GB, each over 34 days (from Monday of week 48); the middle is 6 GB.
    assert f"| 5 GB | {6 * 30.4375 / 34:.1f} GB, from 2 of 3 testers |" in text
    assert "0 have less, 1 sent no dated data" in text


def test_a_median_is_not_a_mean_and_young_reports_do_not_count_in_it(tmp_path: Path) -> None:
    for name, week, freed in (("a", 40, 1), ("b", 40, 4), ("c", 40, 90), ("young", 52, 20)):
        _save(
            tmp_path, name, _report(weeks=[{"week": f"2026-W{week}", "bytes_removed": freed * GB}])
        )
    text = add_up.summary(*add_up.load(tmp_path))
    days = (CREATED.date() - datetime(2026, 9, 28, tzinfo=UTC).date()).days
    assert f"| 5 GB | {4 * 30.4375 / days:.1f} GB, from 3 of 4 testers |" in text
    assert "1 have less, 0 sent no dated data" in text


def test_a_share_is_never_rounded_up_to_a_gate() -> None:
    assert add_up._share(79, 200) == "79 of 200 (39%)"
    assert add_up._share(0, 0) == "no data"


def test_a_year_of_use_is_divided_by_the_weeks_the_app_sends(tmp_path: Path) -> None:
    weeks = [{"week": f"2026-W{w}", "bytes_removed": 2 * GB} for w in range(27, 53)]
    _save(tmp_path, "a", _report(weeks=weeks, drives=[_drive(300, 0)]))
    (tester,), _ = add_up.load(tmp_path)
    freed = add_up.freed_per_month(tester)
    assert freed is not None and freed == pytest.approx(2 * GB * 30.4375 / 7, rel=0.05)


def test_a_week_after_the_report_does_not_count(tmp_path: Path) -> None:
    weeks = [{"week": w, "bytes_removed": GB} for w in ("2026-W40", "2027-W02", "9999-W01")]
    _save(tmp_path, "a", _report(weeks=weeks))
    (tester,), _ = add_up.load(tmp_path)
    assert list(tester.weeks) == ["2026-W40"]


def test_thousands_of_snapshots_do_not_keep_it_busy(tmp_path: Path) -> None:
    end = int(CREATED.timestamp())
    crowd = [[end - n * 60, GB + n] for n in range(4000)]
    _save(tmp_path, "a", _report(drives=[{"total_bytes": 9 * GB, "snapshots": crowd}] * 40))
    (tester,), _ = add_up.load(tmp_path)
    assert len(tester.drives) == add_up.MAX_DRIVES
    assert all(len(d) <= 4000 * 60 / add_up.MIN_APART_S + 1 for d in tester.drives)


def test_a_file_that_is_too_big_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(tmp_path, "a", _report())
    monkeypatch.setattr(add_up, "MAX_FILE_BYTES", 10)
    assert add_up.load(tmp_path) == ([], ["a.json"])


def test_the_same_file_twice_is_one_tester_and_the_newer_of_a_day_counts(tmp_path: Path) -> None:
    _save(tmp_path, "a", _report())
    _save(tmp_path, "b", _report())
    testers, bad = add_up.load(tmp_path)
    assert (len(testers), bad) == (1, ["b.json (the same as a.json)"])
    _save(tmp_path, "c/2-new", _report(weekly_clean_enabled=False))
    _save(tmp_path, "c/1-old", _report(app_version="1.3.9"))
    os.utime(tmp_path / "c" / "1-old.json", (1, 1))
    assert add_up.load(tmp_path)[0][-1].weekly_clean is False


def test_a_file_name_cannot_carry_text_or_stop_the_output(tmp_path: Path) -> None:
    name = "`x` ![a](http:‮evil) अ".replace(":", "_").replace("/", "_")
    _save(tmp_path, name, "[]")
    text = add_up.summary(*add_up.load(tmp_path))
    text.encode("cp1252")
    assert "![" not in text and text.count("`") == 2


def test_doing_nothing_is_compared_right(tmp_path: Path) -> None:
    _save(tmp_path, "a", _report(drives=[_drive(30, 2 * GB)]))
    text = add_up.summary(*add_up.load(tmp_path))
    assert "Median miss of the forecast: 0.00 GB." in text
    assert 'Saying "nothing changes" misses by 14.00 GB.' in text


def test_idle_weeks_count(tmp_path: Path) -> None:
    """Freed once and never again is not a monthly habit."""
    _save(tmp_path, "a", _report(weeks=[{"week": "2026-W40", "bytes_removed": 12 * GB}]))
    (tester,), _ = add_up.load(tmp_path)
    freed = add_up.freed_per_month(tester)
    assert freed is not None and 3.5 * GB < freed < 4.5 * GB


def test_the_newest_report_of_a_tester_counts(tmp_path: Path) -> None:
    _save(tmp_path, "anna/first", _report(created="2026-12-01"))
    _save(tmp_path, "anna/second", _report(weekly_clean_enabled=False))
    _save(tmp_path, "ben", _report())
    testers, _ = add_up.load(tmp_path)
    assert [(t.name, t.weekly_clean) for t in testers] == [("anna", False), ("ben", True)]


def test_a_steady_drive_is_forecast_right(tmp_path: Path) -> None:
    _save(tmp_path, "a", _report(drives=[_drive(30, 2 * GB)]))
    (tester,), _ = add_up.load(tmp_path)
    pairs = add_up.forecast_pairs(tester.drives[0])
    assert 14 <= len(pairs) <= 17  # after 7 days of history, until 7 days before the end
    for forecast, actual in pairs:
        assert forecast == pytest.approx(14 * GB, rel=0.03)
        assert forecast == pytest.approx(actual, rel=0.001)


def test_the_forecast_is_for_as_long_as_the_actual(tmp_path: Path) -> None:
    """Every 5 hours no snapshot falls on the seventh day exactly; the nearest is 2 hours later."""
    end = int(CREATED.timestamp())
    points = [[end - (150 - n) * 5 * 3600, 100 * GB + n * GB] for n in range(151)]
    _save(tmp_path, "a", _report(drives=[{"total_bytes": 500 * GB, "snapshots": points}]))
    (tester,), _ = add_up.load(tmp_path)
    pairs = add_up.forecast_pairs(tester.drives[0])
    assert pairs and all(f == pytest.approx(34 * GB) and a == 34 * GB for f, a in pairs)


def test_the_forecast_does_not_know_the_future(tmp_path: Path) -> None:
    """Growth stops on day 15: asked before that, it must still say 14 GB, and be wrong."""
    _save(tmp_path, "a", _report(drives=[_drive(30, 2 * GB, turn_at=15)]))
    (tester,), _ = add_up.load(tmp_path)
    before = add_up.forecast_pairs(tester.drives[0])[:8]
    assert all(forecast == pytest.approx(14 * GB, rel=0.001) for forecast, _ in before)
    assert before[-1][1] < 4 * GB
    assert "Median miss" in add_up.summary(*add_up.load(tmp_path))


def test_a_pc_that_was_off_on_the_day_gives_no_pair(tmp_path: Path) -> None:
    drive = _drive(30, 2 * GB)
    points = drive["snapshots"]
    assert isinstance(points, list)
    drive["snapshots"] = points[:60] + points[-1:]  # ten days, then nothing for twenty
    _save(tmp_path, "a", _report(drives=[drive]))
    (tester,), _ = add_up.load(tmp_path)
    assert len(add_up.forecast_pairs(tester.drives[0])) <= 4
    assert all(actual < 15 * GB for _, actual in add_up.forecast_pairs(tester.drives[0]))


@pytest.mark.parametrize(
    "content",
    [
        "",
        "[]",
        "null",
        "[" * 100_000,
        json.dumps({"created": "2026-12-27"}),
        json.dumps(_report(schema_version=99)),
        json.dumps(_report(created="yesterday")),
        json.dumps(_report(created="0001-01-03")),
        json.dumps(_report(weekly_clean_enabled="yes")),
    ],
    ids=["empty", "list", "null", "deep", "cut", "version", "date", "year", "flag"],
)
def test_what_is_no_report_is_named_and_the_rest_still_counts(tmp_path: Path, content: str) -> None:
    _save(tmp_path, "bad", content)
    _save(tmp_path, "good", _report())
    testers, bad = add_up.load(tmp_path)
    assert (len(testers), bad) == (1, ["bad.json"])


def test_odd_values_are_left_out_and_no_text_gets_through(tmp_path: Path) -> None:
    odd: list[object] = [SECRET, -5, 1e400, True, None, [], {}, 1 << 90]
    _save(
        tmp_path,
        "a",
        json.dumps(
            _report(
                weeks=[
                    SECRET,
                    *({"week": "2026-W52", "bytes_removed": v} for v in odd),
                    {"week": SECRET, "bytes_removed": 5},
                    {"week": "2026-W51", "bytes_removed": 3 * GB},
                ],
                drives=[
                    SECRET,
                    {"total_bytes": SECRET, "snapshots": [[1, 2]]},
                    {"total_bytes": 9, "snapshots": SECRET},
                    {
                        "total_bytes": 9,
                        "snapshots": [SECRET, [1], [SECRET, 2], *([v, v] for v in odd)],
                    },
                ],
                alerts=[SECRET, {"useful": SECRET}, {"useful": True}],
                features=[{"uses": {SECRET: 3, "scan": SECRET, "restore": 2}}, {"uses": SECRET}],
                problems={SECRET: 1, "www.example.com": 9, "api.apply_failed": 2, "x": SECRET},
            )
        ),
    )
    testers, bad = add_up.load(tmp_path)
    assert not bad
    assert testers[0].weeks == {"2026-W51": 3 * GB}
    assert testers[0].features == {"restore": 2}
    assert testers[0].problems == {"api.apply_failed": 2}
    text = add_up.summary(testers, bad)
    assert "secret" not in text and "<b>" not in text
    assert re.search(r"^\| api\.apply_failed \| 1 of 1 \(100%\) \| 2 \|$", text, re.MULTILINE)


def test_no_reports_and_no_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert add_up.main([str(tmp_path)]) == 0
    assert "Testers: 0." in capsys.readouterr().out
    assert add_up.main([str(tmp_path / "none")]) == 2
