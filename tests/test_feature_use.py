from __future__ import annotations

# ADR-0057 item 6: which features were used how often per week, by name and number only.
import asyncio
import inspect
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send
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
        pytest.param('{"2026-W52": {"scan": ' + "9" * 4300 + "}}", id="too big"),
        '{"2026-W52": {"scan": 1e999}, "2027-W10": {"scan": -5}}',
    ],
)
def test_a_damaged_or_foreign_file_gives_nothing_and_is_replaced(tmp_path: Path, text: str) -> None:
    (tmp_path / feature_use.FILE_NAME).write_text(text, "utf-8")
    assert all(not counts for counts in feature_use.load(tmp_path).values())
    feature_use.record(tmp_path, "scan", now=NOW)
    weeks = {w: c for w, c in feature_use.load(tmp_path).items() if c}
    assert weeks == {"2026-W52": {"scan": 1}}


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
    assert of("POST", "/api/ai/analyze", 202) == "ai_suggestions"
    assert of("POST", "/api/ai/analyze", 200) is None, "the AI parts are not installed"
    assert of("POST", "/api/scan/my-files", 202) == "scan"
    assert of("POST", "/api/scan/full-drive", 202) == "scan"
    assert of("POST", "/api/restore/{batch_id}", 202) == "restore"
    assert of("POST", "/api/relocate/move", 202) == "move_to_another_drive"
    assert of("POST", "/api/apply", 202) == "clean_from_list"
    assert of("POST", "/api/apply", 202, preview=True) is None
    assert of("GET", "/api/scan/status", 200) is None, "asked for every second"
    assert of("POST", "/api/mcp-channel/approvals", 201) is None, "an assistant asks by itself"
    assert of("GET", "/api/mcp/approvals", 200) is None
    assert of("POST", "/api/mcp/approvals/{approval_id}/approve", 200) == "assistant"
    assert of("POST", "/api/mcp/approvals/{approval_id}/decline", 200) is None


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


@pytest.mark.parametrize(
    ("headers", "counted"),
    [
        ({"Sec-Fetch-Dest": "document"}, True),
        ({"Sec-Fetch-Dest": "image"}, False),
        ({"Sec-Fetch-Dest": "document", "Sec-Purpose": "prefetch;prerender"}, False),
    ],
)
def test_only_the_user_opening_the_page_counts(
    tmp_path: Path, headers: dict[str, str], counted: bool
) -> None:
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    assert client.get("/", headers=headers).status_code == 200
    report = json.loads(client.get("/api/beta-report").json()["text"])
    assert bool(report["features"]) is counted


def test_the_answer_does_not_wait_for_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer is complete before the count starts, and the count is off the event loop."""
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    order: list[str] = []

    def count(*_a: object) -> None:
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        order.append("count")

    async def watched(scope: Scope, receive: Receive, send: Send) -> None:
        async def note(message: Message) -> None:
            if message["type"] == "http.response.body" and not message.get("more_body"):
                order.append("answered")
            await send(message)

        await client.app(scope, receive, note)

    monkeypatch.setattr(feature_use, "record", count)
    assert TestClient(watched, base_url=str(client.base_url)).get("/").status_code == 200
    assert order == ["answered", "count"]


def test_a_clock_that_makes_no_sense_does_not_raise(tmp_path: Path) -> None:
    for now in (1e18, -1e18, float("nan"), float("inf")):
        feature_use.record(tmp_path, "scan", now=now)
    assert feature_use.load(tmp_path) == {}


def test_a_week_is_the_same_wherever_the_user_lives() -> None:
    assert feature_use.week_of(1_798_416_000.0 - 1) == "2026-W52"  # Sunday 23:59:59 UTC
    assert feature_use.week_of(1_798_416_000.0) == "2026-W53"
    assert "UTC" in inspect.getsource(feature_use.week_of), "a PC on UTC shows no difference"


def test_a_request_from_another_page_is_not_counted(tmp_path: Path) -> None:
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    answer = client.post(
        "/api/scan", json={"path": "C:/"}, headers={"Origin": "https://example.com"}
    )
    assert answer.status_code == 403
    assert json.loads(client.get("/api/beta-report").json()["text"])["features"] == []


@pytest.mark.parametrize(
    ("day", "week"),
    [("2026-12-31", "2026-W53"), ("2027-01-03", "2026-W53"), ("2027-01-04", "2027-W01")],
)
def test_the_first_days_of_a_year_can_belong_to_the_last_week(day: str, week: str) -> None:
    assert feature_use.week_of(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()) == week


def test_weeks_from_a_wrong_clock_do_not_push_the_present_out(tmp_path: Path) -> None:
    ahead = {f"2030-W{n:02d}": {"scan": 1} for n in range(1, 31)}
    (tmp_path / feature_use.FILE_NAME).write_text(json.dumps(ahead), "utf-8")
    feature_use.record(tmp_path, "scan", now=NOW)
    weeks = feature_use.load(tmp_path)
    assert weeks["2026-W52"] == {"scan": 1} and len(weeks) == feature_use.MAX_WEEKS


def test_a_file_that_cannot_be_read_for_a_moment_keeps_its_weeks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feature_use.record(tmp_path, "scan", now=NOW - WEEK)
    before = (tmp_path / feature_use.FILE_NAME).read_text("utf-8")

    def held(_path: Path) -> object:
        raise PermissionError("somebody has it open")

    with monkeypatch.context() as patch:
        patch.setattr(feature_use, "_read_json", held)
        feature_use.record(tmp_path, "scan", now=NOW)
        assert feature_use.load(tmp_path) == {}
    assert (tmp_path / feature_use.FILE_NAME).read_text("utf-8") == before


def test_a_write_that_is_cut_off_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feature_use.record(tmp_path, "scan", now=NOW)

    def cut(self: Path, _target: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", cut)
    feature_use.record(tmp_path, "scan", now=NOW)
    assert feature_use.load(tmp_path) == {"2026-W52": {"scan": 1}}
    assert [p.name for p in tmp_path.iterdir()] == [feature_use.FILE_NAME]


def test_a_preview_in_the_review_queue_is_not_a_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    monkeypatch.setattr(
        service, "resolve_apply_selection", lambda _s, p: ([], "recycle_bin", not p.dry_run)
    )
    monkeypatch.setattr(
        service, "run_apply", lambda state, *_a, **_k: setattr(state, "apply_status", idle)
    )
    idle = client.app.state.reclaim.apply_status  # type: ignore[attr-defined]
    for dry_run, counted in ((True, []), (False, [{"clean_from_list": 1}])):
        answer = client.post("/api/apply", json={"tier": "both", "paths": [], "dry_run": dry_run})
        assert answer.status_code == 202, answer.text
        report = json.loads(client.get("/api/beta-report").json()["text"])
        assert [w["uses"] for w in report["features"]] == counted


def test_a_week_that_is_still_to_come_is_not_in_the_report(tmp_path: Path) -> None:
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    log_dir = client.app.state.reclaim.log_path.parent  # type: ignore[attr-defined]
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / feature_use.FILE_NAME).write_text('{"2126-W10": {"scan": 1}}', "utf-8")
    assert json.loads(client.get("/api/beta-report").json()["text"])["features"] == []
