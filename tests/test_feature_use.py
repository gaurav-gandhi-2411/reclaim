from __future__ import annotations

# ADR-0057 item 6: which features were used how often per week, by name and number only.
import json
import re
import threading
from pathlib import Path

import pytest
from test_api import _config, _make_app

from reclaim import feature_use
from reclaim.api import service
from reclaim.api.app import create_app

NOW = 1_798_300_000.0  # Saturday 26 Dec 2026, in week 52
WEEK = 7 * 86400.0


def test_uses_are_counted_per_week(tmp_path: Path) -> None:
    for feature, at in (("scan", NOW), ("restore", NOW), ("scan", NOW), ("scan", NOW - WEEK)):
        feature_use.record(tmp_path, feature, now=at)
    assert feature_use.load(tmp_path) == {
        "2026-W51": {"scan": 1},
        "2026-W52": {"restore": 1, "scan": 2},
    }
    assert [p.name for p in tmp_path.iterdir()] == [feature_use.FILE_NAME]


def test_the_newest_weeks_are_kept(tmp_path: Path) -> None:
    for n in range(30, -1, -1):
        feature_use.record(tmp_path, "scan", now=NOW - n * WEEK)
    weeks = list(feature_use.load(tmp_path))
    assert len(weeks) == feature_use.MAX_WEEKS
    assert weeks[-1] == "2026-W52"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[1, 2]",
        '{"C:/secret": {"scan": 1}}',
        '{"2026-W52": ["scan"]}',
        '{"2026-W52": {"C:/secret": 4, "scan": "secret", "restore": true, "assistant": -1}}',
        '{"2026-W99": {"scan": 1}, "2026-W5": {"scan": 1}, "2026-W52x": {"scan": 1}}',
        pytest.param("[" * 100_000, id="too deep"),
    ],
)
def test_a_damaged_or_foreign_file_gives_nothing_and_is_replaced(tmp_path: Path, text: str) -> None:
    (tmp_path / feature_use.FILE_NAME).write_text(text, "utf-8")
    assert all(not counts for counts in feature_use.load(tmp_path).values())
    feature_use.record(tmp_path, "scan", now=NOW)
    assert feature_use.load(tmp_path) == {"2026-W52": {"scan": 1}}


def test_a_count_that_cannot_be_written_is_only_logged(tmp_path: Path) -> None:
    (tmp_path / "data").write_text("a file where the folder should be", "utf-8")
    feature_use.record(tmp_path / "data", "scan", now=NOW)
    assert feature_use.load(tmp_path / "data") == {}


def test_uses_at_the_same_moment_are_all_counted(tmp_path: Path) -> None:
    def ten() -> None:
        for _ in range(10):
            feature_use.record(tmp_path, "scan", now=NOW)

    threads = [threading.Thread(target=ten) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert feature_use.load(tmp_path) == {"2026-W52": {"scan": 80}}


def test_every_counted_route_exists(tmp_path: Path) -> None:
    config = _config(tmp_path / "tree")
    app = create_app(db_path=tmp_path / "i.sqlite3", config=config, log_path=tmp_path / "app.log")
    routes = {
        (method.upper(), path)
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }
    routes.add(("GET", "/"))  # the page itself; the test of the dashboard below opens it
    assert set(feature_use._BY_ROUTE) <= routes
    assert all(re.fullmatch(r"[a-z_]{4,30}", name) for name in feature_use.FEATURES)


def test_only_what_the_user_started_and_the_app_accepted_counts() -> None:
    of = feature_use.of_request
    assert of("POST", "/api/scan", 202) == "scan"
    assert of("POST", "/api/scan", 409) is None
    assert of("GET", "/api/scan", 200) is None
    assert of("GET", "/api/summary", 200) is None
    assert of("POST", "/api/clean/regenerable", 202) == "one_click_clean"
    assert of("POST", "/api/clean/regenerable", 200) is None, "the preview"


def test_the_dashboard_counts_and_the_report_shows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "tree").mkdir()
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    monkeypatch.setattr(service, "run_scan", lambda *_a, **_k: None)
    assert client.get("/").status_code == 200
    started = client.post("/api/scan", json={"path": str(tmp_path / "tree")})
    assert started.status_code == 202, started.text
    refused = client.post("/api/scan", json={"path": str(tmp_path / "tree")})
    assert refused.status_code == 409, refused.text
    assert client.get("/api/summary").status_code < 500
    (week,) = json.loads(client.get("/api/beta-report").json()["text"])["features"]
    assert week["uses"] == {"dashboard_opened": 1, "scan": 1}


def test_a_request_from_another_page_is_not_counted(tmp_path: Path) -> None:
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    answer = client.post(
        "/api/scan", json={"path": "C:/"}, headers={"Origin": "https://example.com"}
    )
    assert answer.status_code == 403
    assert json.loads(client.get("/api/beta-report").json()["text"])["features"] == []
