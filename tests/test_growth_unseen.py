from __future__ import annotations

# ADR-0061: the part of a volume's growth that no folder measured in the window accounts for is a
# row of its own, named with the biggest folders that have no figure for the window.
import json
from pathlib import Path

import pytest

from reclaim import growth
from reclaim.api.growth_api import build_growth_response
from tests.test_growth_own_period import NOW, _ks, _state

H = 3600.0
GIB = growth.GIB


def _unseen(*series: tuple[str, growth.KeySeries]) -> list[growth.Unseen]:
    s = dict(series)
    report = growth.growth_report(s, 24 * H, NOW, 6 * H, 6 * H)
    older = growth.older_growth(s, 24 * H, NOW, 6 * H, 6 * H)
    return growth.unseen_growth(report, s, older, 24 * H, NOW, 6 * H, 6 * H)


def test_the_rest_is_the_volume_minus_what_the_folders_account_for() -> None:
    (u,) = _unseen(
        _ks("C:\\", (25, 100), (1, 110), kind="volume"),
        _ks("C:\\in", (25, 1), (1, 3)),
        _ks("C:\\big", (30, 50), kind="toplevel"),  # measured once: no figure for the window
        _ks("C:\\small", (30, 5), kind="toplevel"),
        _ks("C:\\never", kind="toplevel"),  # never measured in full: named first
    )
    assert (u.volume, u.growth) == ("C:\\", 8 * GIB)
    assert u.not_measured == ("never", "big", "small")


def test_no_row_when_the_folders_account_for_all_of_it_or_the_volume_shrank() -> None:
    assert (
        _unseen(_ks("C:\\", (25, 100), (1, 102), kind="volume"), _ks("C:\\in", (25, 1), (1, 3)))
        == []
    )
    assert _unseen(_ks("C:\\", (25, 100), (1, 90), kind="volume")) == []


def test_no_row_for_a_volume_without_a_figure_for_the_window() -> None:
    assert _unseen(_ks("C:\\", (50, 100), (40, 110), kind="volume")) == []


def test_folders_of_another_volume_and_folders_listed_with_their_own_period_are_not_named() -> None:
    (u,) = _unseen(
        _ks("C:\\", (25, 100), (1, 110), kind="volume"),
        _ks("D:\\elsewhere", (30, 50)),
        _ks("C:\\late", (50, 1), (10, 9)),  # in the longer list with its dates already
        _ks("C:\\o", (30, 90), kind="opaque"),  # as old as the last scan
    )
    assert u.not_measured == ()


def test_at_most_five_folders_are_named() -> None:
    (u,) = _unseen(
        _ks("C:\\", (25, 100), (1, 110), kind="volume"),
        *[_ks(f"C:\\d{i}", (30, i)) for i in range(1, 9)],
    )
    assert u.not_measured == ("d8", "d7", "d6", "d5", "d4")


SERIES = [
    _ks("C:\\", (25, 100), (1, 110), kind="volume"),
    _ks("D:\\", (25, 100), (1, 104), kind="volume"),
    _ks("C:\\in", (25, 1), (1, 3)),
    _ks("C:\\secret", (30, 80)),
    _ks("C:\\big", (30, 50)),
]


def test_the_api_ranks_it_with_the_folders_and_never_names_an_excluded_one(
    tmp_path: Path,
) -> None:
    state = _state(tmp_path, dict(SERIES), ["C:/secret"])
    out = build_growth_response(state, "1d", None, NOW)
    assert [(r.kind, r.path, r.growth_bytes) for r in out.unseen_rows] == [
        ("unseen", "C:\\", 8 * GIB),
        ("unseen", "D:\\", 4 * GIB),
    ]
    assert [r.path for r in out.rows] == ["C:\\in"]  # the folder rows keep their contract
    first = out.unseen_rows[0]
    assert first.review_link is None and first.note is not None
    assert "big" in first.note and "excluded folders" in first.note
    assert "secret" not in out.model_dump_json()
    only_d = build_growth_response(state, "1d", "D:\\", NOW)
    assert [r.path for r in only_d.unseen_rows] == ["D:\\"]


def test_the_command_line_says_the_same(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from reclaim import cli

    _state(tmp_path, dict(SERIES), [])
    config = tmp_path / "config.toml"
    config.write_text('[safety]\ndeny = ["C:/secret"]\n', encoding="utf-8")
    monkeypatch.setattr("time.time", lambda: NOW)
    args = ["growth", "--config", str(config), "--db", str(tmp_path / "growth.sqlite3")]
    assert cli.main([*args, "report"]) == 0
    text = capsys.readouterr().out
    assert "C:\\ not in any folder measured in the window" in text
    assert "no figure for the window yet: big" in text and "secret" not in text
    assert cli.main([*args, "report", "--json"]) == 0
    unseen = json.loads(capsys.readouterr().out)["unseen"]
    assert [(u["volume"], u["growth"]) for u in unseen] == [("C:\\", 8 * GIB), ("D:\\", 4 * GIB)]
