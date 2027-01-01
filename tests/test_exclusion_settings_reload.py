from __future__ import annotations

# ADR-0059 decision 5: a change of config.toml by another program counts from the next request.
import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session

from reclaim import autoclean_schedule, exclusion_guard
from reclaim.api import service
from reclaim.api.app import create_app
from reclaim.config import config_signature, load_config, set_autoclean_enabled
from reclaim.mcp.server import build_mcp_server, build_state
from reclaim.safety import directory_is_excluded

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

BASE = '[safety]\ndeny = ["D:/kept"]\n'


@pytest.fixture(autouse=True)
def _no_windows_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    status = autoclean_schedule.TaskStatus(registered=False, task_name="task")
    monkeypatch.setattr(service.autoclean_schedule, "query_task", lambda **_: status)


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
    client = TestClient(app, base_url="http://127.0.0.1:8420")
    client.headers["x-reclaim-csrf-token"] = app.state.reclaim.csrf_token
    return client, config_path


def _excluded(client: TestClient, path: str) -> bool:
    return directory_is_excluded(path, client.app.state.reclaim.safety.exclusion_patterns)


def _touch(path: Path, text: str) -> None:
    """A write as an editor does it, with a later time even on a coarse clock."""
    stamp = path.stat().st_mtime_ns + 2_000_000_000
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(stamp, stamp))


def test_a_folder_added_by_another_program_is_excluded_at_the_next_request(
    tmp_path: Path,
) -> None:
    client, config_path = _app(tmp_path)
    assert not _excluded(client, "D:/new")

    _touch(config_path, '[safety]\ndeny = ["D:/kept", "D:/new"]\n')
    assert client.get("/api/mode").status_code == 200

    assert _excluded(client, "D:/new")


def test_the_weekly_clean_switch_follows_the_file(tmp_path: Path) -> None:
    client, config_path = _app(tmp_path, BASE + "[autoclean]\nenabled = true\n")
    assert client.get("/api/settings/autoclean").json()["enabled"] is True

    set_autoclean_enabled(config_path, enabled=False)  # what the tray does

    assert client.get("/api/settings/autoclean").json()["enabled"] is False


def test_a_switch_of_this_server_does_not_reread_the_file(tmp_path: Path) -> None:
    client, config_path = _app(tmp_path)
    state = client.app.state.reclaim
    loaded = state.config

    response = client.post("/api/settings/growth-alert", json={"enabled": True})

    assert response.status_code == 200
    assert state.config_signature == config_signature(config_path)
    assert state.config.safety is loaded.safety  # changed in memory, not read again

    # someone else wrote first: then the file is read
    _touch(config_path, BASE.replace("D:/kept", "D:/hand"))
    service.update_growth_alert_setting(state, enabled=False)
    client.get("/api/mode")
    assert _excluded(client, "D:/hand")


GATED = [
    ("/api/scan", {"path": "."}),
    ("/api/scan/full-drive", {}),
    ("/api/scan/my-files", None),
    ("/api/candidates/warm", None),
    ("/api/clean/regenerable", {"apply": False}),
    ("/api/apply", {"tier": "A", "dry_run": True}),
    ("/api/ai/analyze", None),
]


@pytest.mark.parametrize(
    "broken",
    ["[safety\n", "", "[safety]\ndeny = []\n", "unknown_key = 1\n", None],
    ids=["syntax", "empty", "no-list", "unknown-key", "gone"],
)
def test_an_unusable_file_keeps_the_list_and_refuses_scan_clean_and_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str | None
) -> None:
    client, config_path = _app(tmp_path)
    monkeypatch.delenv(exclusion_guard.HERMETIC_ENV_VAR)
    if broken is None:
        config_path.unlink()
    else:
        _touch(config_path, broken)

    for route, body in GATED:
        response = client.post(route, json=body)
        assert response.status_code == 409, route
        assert "correct it and try again" in response.json()["detail"], route
    assert client.get("/api/mode").status_code == 200
    assert _excluded(client, "D:/kept")

    # readable again, no restart
    config_path.write_text(BASE, encoding="utf-8")
    response = client.post("/api/candidates/warm")
    assert response.status_code == 202, response.text
    assert client.app.state.reclaim.config_problem is None


def test_the_assistant_server_reads_the_change_and_refuses_while_unreadable(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(BASE, encoding="utf-8")
    state = build_state(
        db_path=tmp_path / "db" / "index.sqlite3",
        config=load_config(config_path),
        config_path=config_path,
        mode_log_path=tmp_path / "mode.jsonl",
    )
    server = build_mcp_server(state)

    async def talk() -> None:
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            _touch(config_path, '[safety]\ndeny = ["D:/kept", "D:/new"]\n')
            listed = (await session.call_tool("list_exclusions", {})).structuredContent
            assert listed["deny_patterns"] == ["D:/kept", "D:/new"]
            assert directory_is_excluded("D:/new", state.safety.exclusion_patterns)

            _touch(config_path, "not toml [")
            refused = await session.call_tool("scan", {"path": str(tmp_path)})
            assert refused.isError
            assert "cannot use its settings file" in refused.content[0].text
            listed = (await session.call_tool("list_exclusions", {})).structuredContent
            assert listed["deny_patterns"] == ["D:/kept", "D:/new"]

    asyncio.run(talk())
    assert state.scan_status.status == "idle"
