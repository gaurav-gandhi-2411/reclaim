from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from reclaim import digest, growth_alerts, notifications
from reclaim.api import digest_api
from reclaim.api.schemas import GrowthRowOut
from reclaim.config import Config
from tests.test_api_growth import _client

# Weekly digest (ADR-0053). Every log and store is under tmp_path.

NOW = 1_800_000_000.0
DAY = 86400.0


def _row(run: str, age_days: float, key: str, status: str = "cleaned", **kw: object) -> dict:
    return {
        "ts": NOW - age_days * DAY,
        "run_id": run,
        "apply": True,
        "key": key,
        "label": f"{key} cache",
        "status": status,
        "bytes_removed": 0,
        "files_skipped_in_use": 0,
        "entries_failed": 0,
        "excluded": [],
        **kw,
    }


def _log(tmp_path: Path, *rows: object) -> Path:
    path = tmp_path / "audit.jsonl"
    path.write_text(
        "".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows), encoding="utf-8"
    )
    return path


def test_freed_bytes_add_up_and_the_newest_run_decides_what_was_skipped(tmp_path: Path) -> None:
    log = _log(
        tmp_path,
        _row("b", 1, "chrome", bytes_removed=500),
        _row("b", 1, "edge", "skipped_browser_running"),
        _row("a", 3, "chrome", "skipped_browser_running", files_skipped_in_use=9),
        _row("a", 3, "npm", bytes_removed=2000, excluded=["C:\\x\\secret :: *secret*"]),
        _row("a", 3, "yarn", "skipped_tool_missing"),
    )
    d = digest.clean_digest(log, NOW)
    assert (d.runs, d.bytes_removed, d.last_run_at) == (2, 2500, NOW - DAY)
    assert [(c.label, c.bytes_removed) for c in d.cleaned] == [
        ("npm cache", 2000),
        ("chrome cache", 500),
    ]
    assert [(s.label, s.reason) for s in d.skipped] == [("edge cache", "the browser was open")]
    assert (d.files_in_use, d.excluded_entries) == (0, 1)
    assert "secret" not in repr(d)


def test_dry_runs_old_runs_future_rows_and_summaries_never_count(tmp_path: Path) -> None:
    log = _log(
        tmp_path,
        _row("dry", 1, "npm", "would_clean", bytes_removed=1, apply=False),
        _row("old", 7.01, "npm", bytes_removed=1),
        _row("future", -1, "npm", bytes_removed=1),
        {"ts": NOW, "run_id": "s", "summary": True, "apply": True, "bytes_removed": 1},
    )
    assert digest.clean_digest(log, NOW) == digest.CleanDigest()


@pytest.mark.parametrize(
    "junk",
    [
        "{not json",
        "[1, 2]",
        "null",
        {"apply": True},
        _row("x", 0, "npm") | {"ts": "yesterday"},
        _row("x", 0, "npm") | {"ts": True},
        _row("x", 0, "npm") | {"ts": float("nan")},
        _row("x", 0, "npm") | {"ts": 10**400},
        _row("x", 0, "npm") | {"run_id": 7},
        _row("x", 0, "npm") | {"key": None},
    ],
)
def test_a_bad_line_is_skipped_and_the_rest_still_counts(tmp_path: Path, junk: object) -> None:
    d = digest.clean_digest(_log(tmp_path, junk, _row("a", 1, "pip", bytes_removed=5)), NOW)
    assert (d.runs, d.bytes_removed) == (1, 5)


def test_foreign_field_types_do_not_raise_or_count(tmp_path: Path) -> None:
    row = _row("a", 1, "pip", bytes_removed="many", excluded="C:\\x", entries_failed=-3)
    d = digest.clean_digest(_log(tmp_path, row), NOW)
    assert (d.runs, d.bytes_removed, d.excluded_entries, d.entries_failed) == (1, 0, 0, 0)


def test_labels_never_carry_a_path_and_always_encode(tmp_path: Path) -> None:
    log = _log(
        tmp_path,
        _row("a", 1, "temp0", bytes_removed=5, label="Old temp files (C:\\t (x86)\\tmp)"),
        _row("a", 1, "temp1", bytes_removed=3, label="Old temp files (D:\\secretproj\\tmp)"),
        _row("a", 1, "crash0", "skipped_excluded", label="Old crash dumps (D:\\secretproj)"),
        _row("a", 1, "temp2", bytes_removed=2, label="Old temp files (secretproj)"),
        _row("a", 1, "npm", bytes_removed=1, label="npm cache (old)\ud800"),
        _row("a", 1, "big", bytes_removed=10**400),
    )
    d = digest.clean_digest(log, NOW)
    assert [(c.label, c.bytes_removed) for c in d.cleaned] == [
        ("Old temp files", 10),
        ("npm cache (old)?", 1),
    ]
    assert [(s.label, s.reason) for s in d.skipped] == [("Old crash dumps", "you excluded it")]


def test_a_missing_log_is_no_runs(tmp_path: Path) -> None:
    assert digest.clean_digest(tmp_path / "none.jsonl", NOW).runs == 0


def test_every_skip_reason_is_a_status_the_cleaner_can_write() -> None:
    from typing import get_args

    from reclaim.regenerable import ItemStatus

    assert set(digest.SKIP_REASONS) <= set(get_args(ItemStatus))


@pytest.mark.skipif(os.name != "nt", reason="volume paths are Windows paths")
def test_endpoint_reports_the_week_and_never_names_an_excluded_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = _log(tmp_path, _row("a", 1, "npm", bytes_removed=7))
    monkeypatch.setattr(digest_api.regenerable, "DEFAULT_AUDIT_LOG_PATH", log)
    monkeypatch.setattr(digest_api.time, "time", lambda: NOW)
    monkeypatch.setattr(
        growth_alerts,
        "recent_growth_line",
        lambda *_a, **kw: f"{kw['window_h']} {kw['max_end_age_h']}",
    )

    def _r(label: str, link: str | None) -> GrowthRowOut:
        return GrowthRowOut(
            path=f"C:\\t\\{label}",
            label=label,
            kind="scratch",
            project=label,
            session="",
            growth_bytes=10,
            partial=False,
            review_link=link,
        )

    real = digest_api.growth_api.build_growth_response

    def grown(*a: object) -> object:
        rows = [_r("secret-proj", "/l"), _r("nolink", None), *(_r(f"p{i}", "/l") for i in range(5))]
        return real(*a).model_copy(update={"rows": rows})  # type: ignore[arg-type]

    monkeypatch.setattr(digest_api.growth_api, "build_growth_response", grown)
    config = Config()
    config.safety.deny.append("*secret_proj*")
    body = _client(tmp_path, tmp_path / "none.sqlite3", config).get("/api/digest").json()
    assert (body["runs"], body["bytes_removed"]) == (1, 7)
    assert body["growth"] == "168 6.0"  # the view limit, not the alert's
    assert [r["label"] for r in body["review"]] == ["p0", "p1", "p2"]
    assert body["forecast"].startswith("No forecast yet")
    assert "secret" not in json.dumps(body)


@pytest.mark.parametrize("line", ["C: grew 18.0 GiB in 7 days, mostly x", None])
def test_the_toast_carries_the_growth_line_only_when_there_is_one(
    monkeypatch: pytest.MonkeyPatch, line: str | None
) -> None:
    import sys
    import types

    shown: list[list[str]] = []
    fake = types.ModuleType("windows_toasts")
    fake.InteractableWindowsToaster = lambda *_a: object()  # type: ignore[attr-defined]
    fake.Toast = lambda texts: shown.append(texts)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "windows_toasts", fake)
    monkeypatch.setattr(notifications, "ensure_toast_aumid", lambda: True)
    monkeypatch.setattr(notifications, "_show_toast_checked", lambda *_a: True)
    assert notifications.send_autoclean_toast(2048, 61.4, 0, 0, line)
    assert shown[0][2:] == ([line] if line else [])


def test_rows_from_a_slightly_wrong_clock_count_and_far_ones_do_not(tmp_path: Path) -> None:
    near, far = _row("a", 0, "npm", bytes_removed=5), _row("b", 0, "uv", bytes_removed=7)
    near["ts"], far["ts"] = NOW + 300, NOW + 3600
    assert digest.clean_digest(_log(tmp_path, near, far), NOW).bytes_removed == 5


def test_the_review_list_is_a_week_of_the_system_drive_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from reclaim import growth

    monkeypatch.setattr(growth_alerts, "system_volume", lambda: "C:\\")
    gib = growth.GIB
    store = tmp_path / "g.sqlite3"
    with growth.GrowthStore(store) as db:
        # c-old grew 5 days ago and not since: it belongs in a week, not in a day
        for age_days, c_old, d_new in ((7.1, 1, 1), (4.0, 9, 1), (1.1, 9, 1), (0.01, 9, 40)):
            db.write(
                growth.Snapshot(
                    NOW - age_days * DAY,
                    1.0,
                    True,
                    [
                        growth.Measurement(growth.Root("C:\\", "volume", "C:\\"), c_old * gib),
                        growth.Measurement(growth.Root("D:\\", "volume", "D:\\"), d_new * gib),
                        growth.Measurement(
                            growth.Root("C:\\t\\s", "scratch", "c-old", "p", "s"), c_old * gib
                        ),
                        growth.Measurement(
                            growth.Root("D:\\t\\s", "scratch", "d-new", "p", "s"), d_new * gib
                        ),
                    ],
                )
            )
    state = _client(tmp_path, store).app.state.reclaim  # type: ignore[attr-defined]
    out = digest_api.build_digest(state, NOW, audit_log=tmp_path / "none.jsonl")
    assert [r.label for r in out.review] == ["c-old"]
    assert out.growth_as_of is not None
