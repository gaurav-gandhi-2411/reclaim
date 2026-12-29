from __future__ import annotations

# ADR-0057 item 5: which alerts were shown and whether the user called them useful. The record
# holds a kind, a time and a flag, never the alert's text.
import argparse
import json
import time
from pathlib import Path

import pytest
from test_api import _config, _make_app
from test_beta_report import _build
from test_growth_toast import NOW, cfg, write_store

from reclaim import alert_log, cli, growth_alerts, notifications
from reclaim.api import alerts_api, security


def test_a_mark_can_be_given_changed_and_taken_back(tmp_path: Path) -> None:
    alert_log.record_shown(tmp_path, "growth", now=NOW)
    alert_log.record_shown(tmp_path, "low_space", now=NOW + 1)
    path = tmp_path / alert_log.FILE_NAME
    for useful in (True, False, None):
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"marked": int(NOW * 1000), "useful": useful}) + "\n")
        got = [(a.kind, a.useful) for a in alert_log.load(tmp_path, now=NOW + 2)]
        assert got == [("low_space", None), ("growth", useful)]


def test_damaged_and_foreign_lines_are_left_out(tmp_path: Path) -> None:
    ms = int(NOW * 1000)
    rows = [
        {"shown": ms, "kind": "growth"},
        {"shown": ms + 1, "kind": "C:/private"},
        {"shown": ms + 2, "kind": ["growth"]},
        {"shown": True, "kind": "growth"},
        {"shown": float("nan"), "kind": "growth"},
        {"shown": ms + 10**9, "kind": "growth"},
        {"marked": ms, "useful": "yes"},
        {"marked": [ms], "useful": True},
        {"marked": ms + 5, "useful": True},
        [1],
    ]
    text = "\n".join(json.dumps(r) for r in rows) + "\nnot json\n"
    (tmp_path / alert_log.FILE_NAME).write_text(text, encoding="utf-8")
    assert alert_log.load(tmp_path, now=NOW) == [alert_log.Alert(ms, "growth", None)]


@pytest.mark.parametrize("accepted", [True, False])
def test_only_a_growth_alert_windows_accepted_is_recorded(tmp_path: Path, accepted: bool) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, NOW)
    said: list[str] = []

    def send(text: str) -> bool:
        said.append(text)
        return accepted

    state = tmp_path / "data" / "notification_state.json"
    config = cfg(alert_enabled=True)
    result = growth_alerts.maybe_send_growth_toast(
        config, store, state, now=NOW, volume="C:\\", send=send
    )
    assert (result, len(said)) == ("sent" if accepted else "not_delivered", 1)
    assert [a.kind for a in alert_log.load(state.parent, now=NOW)] == ["growth"] * accepted
    if accepted:
        kept = json.loads((state.parent / alert_log.FILE_NAME).read_text(encoding="utf-8"))
        assert set(kept) == {"shown", "kind"}  # not the text: it names a folder


@pytest.mark.parametrize("accepted", [True, False])
def test_only_a_low_space_alert_windows_accepted_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, accepted: bool
) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        "[notifications]\nenabled = true\ndisk_threshold_percent = 1\n[growth]\nenabled = false\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(notifications, "send_disk_space_toast", lambda _result: accepted)
    args = argparse.Namespace(
        config=config,
        state=tmp_path / "s" / "state.json",
        apply_snooze=False,
        growth_db=None,
        reconcile_task=False,
    )
    assert cli._run_check_disk_space(args) == 0
    assert [a.kind for a in alert_log.load(tmp_path / "s")] == ["low_space"] * accepted


def test_a_record_that_cannot_be_written_does_not_stop_the_check(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x", encoding="utf-8")
    alert_log.record_shown(tmp_path / "file" / "below", "growth")


@pytest.mark.parametrize("tail", [b'{"shown": 17', b"\0" * 64])
def test_a_cut_off_last_line_does_not_swallow_the_next(tmp_path: Path, tail: bytes) -> None:
    alert_log.record_shown(tmp_path, "growth", now=NOW - 1)
    path = tmp_path / alert_log.FILE_NAME
    path.write_bytes(path.read_bytes() + tail)
    alert_log.record_shown(tmp_path, "low_space", now=NOW)
    assert [a.kind for a in alert_log.load(tmp_path, now=NOW)] == ["low_space", "growth"]


def test_a_mark_that_did_not_reach_the_file_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alert_log.record_shown(tmp_path, "growth", now=NOW)
    monkeypatch.setattr(time, "time", lambda: NOW + 1)
    assert alert_log.mark(tmp_path, int(NOW * 1000), True) is True
    monkeypatch.setattr(alert_log, "_append", lambda *_a: None)
    with pytest.raises(OSError, match="not in the file"):
        alert_log.mark(tmp_path, int(NOW * 1000), False)


def test_the_page_reads_the_folder_the_scheduled_check_writes_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    written = notifications.DEFAULT_STATE_PATH.parent.resolve()
    assert alerts_api.directory(client.app.state.reclaim).resolve() == written


def test_marking_needs_the_token_and_a_failed_write_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    folder = alerts_api.directory(client.app.state.reclaim)
    alert_log.record_shown(folder, "growth")
    [alert] = alert_log.load(folder)
    body = {"id": alert.id, "useful": True}
    wrong = {security.CSRF_HEADER_NAME: "wrong"}
    assert client.post("/api/alerts/mark", json=body, headers=wrong).status_code == 403

    def refuse(*_a: object) -> None:
        raise PermissionError

    monkeypatch.setattr(alert_log, "_append", refuse)
    assert client.post("/api/alerts/mark", json=body).status_code == 500
    assert alert_log.load(folder) == [alert]


def test_the_page_lists_and_marks_and_the_report_carries_the_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # the default data folder is below the current one
    now = time.time()
    client = _make_app(tmp_path, config=_config(tmp_path / "tree"))
    folder = alerts_api.directory(client.app.state.reclaim)
    assert client.get("/api/alerts").json() == {"days": 30, "alerts": []}
    alert_log.record_shown(folder, "growth", now=now - 40 * 86400)
    alert_log.record_shown(folder, "low_space", now=now - 60)
    [alert] = client.get("/api/alerts").json()["alerts"]
    assert (alert["kind"], alert["useful"]) == ("low_space", None)

    body = {"id": alert["id"], "useful": False}
    assert client.post("/api/alerts/mark", json=body).json()["alerts"][0]["useful"] is False
    assert client.post("/api/alerts/mark", json={"id": 5, "useful": True}).status_code == 404
    assert client.post("/api/alerts/mark", json={**body, "useful": 3}).status_code == 422

    report = json.loads(client.get("/api/beta-report").json()["text"])
    got = [(a["kind"], a["useful"]) for a in report["alerts"]]
    assert got == [("growth", None), ("low_space", False)]
    assert all(a["shown"] % 60 == 0 for a in report["alerts"])


def test_a_report_without_alerts_says_so(tmp_path: Path) -> None:
    assert _build(tmp_path, [])["alerts"] == []
