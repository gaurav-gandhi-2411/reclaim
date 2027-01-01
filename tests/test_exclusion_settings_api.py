from __future__ import annotations

# ADR-0059: add, list and remove through the API. An exclusion is in force before the answer.
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_scan_excluded_folders import _touched_inside, tripwire  # noqa: F401 -- a fixture

from reclaim import autoclean_schedule, exclusion_guard
from reclaim.api import exclusions, security, service
from reclaim.api.app import create_app
from reclaim.config import load_config
from reclaim.safety import directory_is_excluded

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

URL = "/api/settings/exclusions"
BASE = '[safety]\ndeny = ["D:/kept"]\n[exclusions]\nproject_names = ["some-name"]\n'


@pytest.fixture(autouse=True)
def _guarded_like_the_product(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(exclusion_guard.HERMETIC_ENV_VAR)
    status = autoclean_schedule.TaskStatus(registered=False, task_name="task")
    monkeypatch.setattr(service.autoclean_schedule, "query_task", lambda **_: status)


@pytest.fixture
def disk(tmp_path: Path) -> Path:
    root = tmp_path / "disk"
    for folder in ("secret-proj/deep", "other"):
        (root / folder).mkdir(parents=True)
    (root / "secret-proj" / "a.log").write_bytes(b"x" * 500)
    (root / "secret-proj" / "deep" / "b.log").write_bytes(b"x" * 700)
    (root / "other" / "c.log").write_bytes(b"x" * 900)
    # the same content twice inside and once outside: a duplicate cluster
    for path in ("secret-proj/d1.bin", "secret-proj/d2.bin", "other/d3.bin"):
        (root / path).write_bytes(b"d" * 2_000_000)
    return root


def _app(tmp_path: Path, text: str = BASE) -> tuple[TestClient, Path]:
    config_path = tmp_path / "config.toml"
    config_path.write_text(text, encoding="utf-8")
    app = create_app(
        db_path=tmp_path / "db" / "index.sqlite3",
        config=load_config(config_path),
        config_path=config_path,
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "vault" / "manifest.jsonl",
        mode_log_path=tmp_path / "mode.jsonl",
        first_run_state_path=tmp_path / "first_run.json",
        growth_db_path=tmp_path / "growth.sqlite3",
    )
    (tmp_path / "db").mkdir(exist_ok=True)
    client = TestClient(app, base_url="http://127.0.0.1:8420")
    client.headers[security.CSRF_HEADER_NAME] = app.state.reclaim.csrf_token
    return client, config_path


def _scan(client: TestClient, root: Path) -> None:
    assert client.post("/api/scan", json={"path": str(root)}).status_code == 202
    assert client.get("/api/scan/status").json()["status"] == "completed"


def _rows_under(tmp_path: Path, folder: Path) -> list[tuple[str, int]]:
    base = folder.as_posix().lower()
    connection = sqlite3.connect(tmp_path / "db" / "index.sqlite3")
    try:
        rows = connection.execute("SELECT path, size + agg_bytes FROM files").fetchall()
    finally:
        connection.close()
    return [
        (path, size)
        for path, size in rows
        if (p := path.replace("\\", "/").lower()) == base or p.startswith(base + "/")
    ]


def _excluded(client: TestClient, path: Path) -> bool:
    patterns = client.app.state.reclaim.safety.exclusion_patterns
    return directory_is_excluded(path.as_posix(), patterns)


def _add(client: TestClient, folder: Path | str) -> dict:
    response = client.post(URL, json={"path": str(folder)})
    assert response.status_code == 200, response.text
    return response.json()


def test_add_list_and_remove(tmp_path: Path, disk: Path) -> None:
    client, config_path = _app(tmp_path)
    folder = disk / "secret-proj"

    added = _add(client, folder)

    assert (added["changed"], added["notes"], added["folder"]) == (True, [], str(folder))
    listed = client.get(URL).json()["entries"]
    assert [(e["shown"], e["removable"]) for e in listed] == [
        ("D:\\kept", True),
        (str(folder), True),
        ("some-name", False),
    ]
    assert _excluded(client, folder / "deep")

    removed = client.post(f"{URL}/remove", json={"entry": listed[1]["entry"]})

    assert removed.status_code == 200
    assert not _excluded(client, folder)
    assert folder.as_posix() not in config_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("url", "body"),
    [(URL, {"path": "D:\\x"}), (f"{URL}/remove", {"entry": "D:/kept"})],
)
def test_a_change_needs_the_token_and_this_origin(
    tmp_path: Path, url: str, body: dict[str, str]
) -> None:
    client, config_path = _app(tmp_path)
    token = client.headers.pop(security.CSRF_HEADER_NAME)

    assert client.post(url, json=body).status_code == 403
    headers = {security.CSRF_HEADER_NAME: token, "origin": "http://evil.example"}
    assert client.post(url, json=body, headers=headers).status_code == 403

    assert config_path.read_text(encoding="utf-8") == BASE


@pytest.mark.parametrize(
    ("url", "body", "reason"),
    [
        (URL, {"path": "relative\\folder"}, "full path"),
        (URL, {"path": "C:\\"}, "whole drive"),
        (URL, {"path": "{tmp}\\missing"}, "no folder at"),
        (f"{URL}/remove", {"entry": "some-name"}, "set in config.toml"),
        (f"{URL}/remove", {"entry": "D:/never-there"}, "not on the list"),
    ],
)
def test_a_refused_change_says_why_and_writes_nothing(
    tmp_path: Path, url: str, body: dict[str, str], reason: str
) -> None:
    client, config_path = _app(tmp_path)

    response = client.post(
        url, json={k: v.replace("{tmp}", str(tmp_path)) for k, v in body.items()}
    )

    assert response.status_code == 400
    assert reason in response.json()["detail"]
    assert config_path.read_text(encoding="utf-8") == BASE


def test_nothing_in_the_folder_is_shown_and_nothing_inside_it_is_touched(
    tmp_path: Path,
    disk: Path,
    tripwire: list[str],  # noqa: F811
) -> None:
    client, _ = _app(tmp_path)
    folder = disk / "secret-proj"
    _scan(client, disk)
    size_before = sum(size for path, size in _rows_under(tmp_path, folder) if path.endswith(".log"))
    assert size_before == 1200
    assert client.post("/api/candidates/warm").status_code == 202
    views = (
        "/api/summary",
        "/api/treemap",
        "/api/candidates?tier=both",
        "/api/duplicate-clusters/review",
        "/api/growth?window=7d",
        "/api/ai/suggestions",
    )
    assert "d1.bin" in client.get("/api/duplicate-clusters/review").text

    tripwire.clear()
    added = _add(client, folder)

    assert added["notes"] == []
    rows = _rows_under(tmp_path, folder)
    assert [path.lower() for path, _ in rows] == [folder.as_posix().lower()]
    assert rows[0][1] >= 4_001_200
    assert _touched_inside(tripwire) == []
    assert client.post("/api/candidates/warm").status_code == 202
    for view in views:
        response = client.get(view)
        assert response.status_code == 200, (view, response.text)
        body = response.text.replace("\\\\", "/").lower()
        assert "secret-proj/" not in body, view
        assert "d1.bin" not in body, view
    assert _touched_inside(tripwire) == []


def test_an_apply_chosen_before_the_exclusion_deletes_nothing_in_the_folder(
    tmp_path: Path, disk: Path
) -> None:
    client, _ = _app(tmp_path)
    _scan(client, disk)
    client.post("/api/candidates/warm")
    offered = client.get("/api/candidates?tier=both").json()
    paths = [str(disk / "secret-proj" / name) for name in ("a.log", "d2.bin")]
    assert "d2.bin" in str(offered) or "d1.bin" in str(offered)

    _add(client, disk / "secret-proj")
    response = client.post(
        "/api/apply", json={"tier": "both", "paths": paths, "dry_run": False, "method": "vault"}
    )

    assert response.status_code in (202, 400, 404, 409), response.text
    assert all(Path(path).is_file() for path in paths)
    assert (disk / "secret-proj" / "d1.bin").is_file()


def _locked(*_args: object, **_kwargs: object) -> None:
    raise sqlite3.OperationalError("database is locked")


def _raises(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("collapse failed")


@pytest.mark.parametrize("failure", [_locked, _raises])
def test_a_failed_collapse_keeps_the_exclusion_and_is_done_before_the_next_list(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch, failure: object
) -> None:
    client, config_path = _app(tmp_path)
    folder = disk / "secret-proj"
    _scan(client, disk)
    real = exclusions.collapse_excluded_rows
    monkeypatch.setattr(exclusions, "collapse_excluded_rows", failure)

    added = _add(client, folder)

    assert added["notes"] == [exclusions.INDEX_NOT_UPDATED]
    assert _excluded(client, folder)
    assert folder.as_posix() in config_path.read_text(encoding="utf-8")
    refused = client.get("/api/summary")  # never shown uncollapsed
    assert refused.json()["detail"] == exclusions.TIDYING

    monkeypatch.setattr(exclusions, "collapse_excluded_rows", real)
    assert exclusions.TIDYING not in client.get("/api/summary").text
    assert len(_rows_under(tmp_path, folder)) == 1


def test_a_scan_that_does_not_stop_in_time_keeps_the_exclusion(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    monkeypatch.setattr(exclusions, "CANCEL_WAIT_SECONDS", 0.0)
    state.scan_status = state.scan_status.__class__(status="running")

    added = _add(client, disk / "secret-proj")

    assert state.cancel_scan_event.is_set()
    assert exclusions.STILL_RUNNING in added["notes"]
    assert _excluded(client, disk / "secret-proj")
    assert client.get("/api/summary").json()["detail"] == exclusions.TIDYING


def test_a_running_scan_is_cancelled(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.scan_status = state.scan_status.__class__(status="running")

    def stops_when_asked(_seconds: float) -> None:
        assert state.cancel_scan_event.is_set()
        state.scan_status = state.scan_status.__class__(status="cancelled")

    monkeypatch.setattr(exclusions.time, "sleep", stops_when_asked)

    added = _add(client, disk / "secret-proj")

    assert added["notes"] == []
    assert state.cancel_scan_event.is_set()


def test_a_running_analysis_is_stopped_and_its_results_are_gone(
    tmp_path: Path, disk: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.ai_status = state.ai_status.__class__(status="running")
    state.ai_clusters = ["found with the old list"]

    def stops_when_asked(_seconds: float) -> None:
        assert state.ai_cancel_event.is_set()
        state.ai_status = state.ai_status.__class__(status="failed")

    monkeypatch.setattr(exclusions.time, "sleep", stops_when_asked)

    added = _add(client, disk / "secret-proj")

    assert added["notes"] == []
    assert state.ai_cancel_event.is_set()
    assert state.ai_clusters == []


# Requests that start no scan, clean or apply and show no rows of the index. They still bring a
# changed config.toml into use, but are not refused while it cannot be read.
_NOT_REFUSED = {
    "/api/scan/cancel",
    "/api/scan/full-drive/confirm-intent",
    "/api/candidates/warm/cancel",
    "/api/restore/{batch_id}",  # puts files back; the restore has its own checks
    "/api/mode/power",
    "/api/mode/safe",
    "/api/first-run/acknowledge",
    "/api/settings/categories/{category}",
    "/api/settings/exclusions",
    "/api/settings/exclusions/remove",
    "/api/settings/notifications",
    "/api/settings/growth-alert",
    "/api/settings/autoclean",
    "/api/settings/anthropic-key",
    "/api/settings/anthropic-key/test",
    "/api/alerts/mark",
    "/api/mcp-channel/approvals",
    "/api/mcp-channel/approvals/{approval_id}/finish",
    "/api/mcp/approvals/{approval_id}/decline",
    "/api/relocate/{move_id}/rollback",  # puts a moved folder back
}


def test_every_request_that_changes_something_was_looked_at(tmp_path: Path) -> None:
    """A new one is refused while config.toml cannot be read, or is added to the list above."""
    client, _ = _app(tmp_path)
    paths = client.app.openapi()["paths"]
    changing = {p for p, methods in paths.items() if set(methods) - {"get"}}
    assert len(changing) > 20  # the list of routes was really read
    free = {p for p in changing if exclusions.kind_of_request("POST", p) != "work"}
    assert free == _NOT_REFUSED
