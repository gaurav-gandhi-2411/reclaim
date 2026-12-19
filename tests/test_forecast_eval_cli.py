from __future__ import annotations

# CLI/report checks: provenance (fail-closed SHA), determinism, report columns, and the honest
# "insufficient history" status.
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from evals.forecast import run_forecast_eval as cli
from evals.forecast import synthetic
from evals.forecast.series import DAY_S, Series


def _tiny_db(path: Path, hours: list[float]) -> None:
    c = sqlite3.connect(path)
    c.executescript(
        "CREATE TABLE keys (id INTEGER PRIMARY KEY, path TEXT, kind TEXT);"
        "CREATE TABLE snapshots (id INTEGER PRIMARY KEY, taken_at REAL, complete INTEGER);"
        "CREATE TABLE sizes (snapshot_id INT, key_id INT, bytes INT, partial INT);"
        "INSERT INTO keys VALUES (1,'C:\\','volume'),(2,'C:\\|total','volume_total');"
    )
    for i, h in enumerate(hours, 1):
        c.execute("INSERT INTO snapshots VALUES (?,?,0)", (i, h * 3600.0))
        c.execute("INSERT INTO sizes VALUES (?,1,750,0),(?,2,1000,0)", (i, i))
    c.commit()
    c.close()


@pytest.fixture
def clean_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_git_state", lambda: ("a" * 40, False))


def test_longest_continuous_days_splits_on_gaps() -> None:
    t = (0.0, DAY_S / 2, DAY_S, 10 * DAY_S, 10.5 * DAY_S)  # 12 h steps, then a 9-day hole
    s = Series("x", t, (1.0,) * 5, (2.0,) * 5)
    assert cli.longest_continuous_days(s) == 1.0


def test_report_has_provenance_is_deterministic_and_real_is_insufficient(
    tmp_path: Path, clean_tree: None
) -> None:
    db = tmp_path / "g.sqlite3"
    _tiny_db(db, [0, 4, 8, 12])
    outs = []
    for name in ("a", "b"):
        out = tmp_path / f"{name}.json"
        assert cli.main(["--synthetic", "--real", str(db), "--out", str(out)]) == 0
        outs.append(out)
    a, b = (json.loads(o.read_text(encoding="utf-8")) for o in outs)
    assert a == b  # no wall clock, no global RNG
    assert a["provenance"]["seed"] == 42 and a["provenance"]["git_sha"] == "a" * 40
    assert len(a["synthetic"]) == 6
    assert a["real"]["status"].startswith("insufficient history")
    assert a["real"]["n_points"] == 4
    assert a["real"]["sha256"] == hashlib.sha256(db.read_bytes()).hexdigest()
    md = outs[0].with_suffix(".md").read_text(encoding="utf-8")
    assert "insufficient history" in md and "n/a" in md and a["real"]["sha256"] in md


def test_report_shows_the_review_columns_and_the_baselines_failing_the_gate(
    tmp_path: Path, clean_tree: None
) -> None:
    out = tmp_path / "r.json"
    assert cli.main(["--synthetic", "--out", str(out)]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    m = rep["synthetic"]["level_shift"]["results"]["baseline_delta_7d"]
    assert m["median_ae_days"] is not None and m["coverage"] is None  # no intervals: n/a
    assert m["n_censored_excluded"] == 0 and m["lead_times_days"] == [pytest.approx(8.83, abs=0.01)]
    assert set(rep["pooled"]) == {"baseline_linear_7d", "baseline_delta_7d"}
    assert all(g["ship"] is False for g in rep["gate"].values())
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    for needle in ("median AE d", "censored excluded", "coverage", "final run of alerts", "pooled"):
        assert needle in md
    assert "ship = **False**" in md and "coverage n/a" in md


def test_report_refuses_when_sha_unknown_or_tree_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "r.json"
    argv = ["--synthetic", "--out", str(out)]
    monkeypatch.setattr(cli, "_git_state", lambda: (None, True))
    assert cli.main([*argv, "--allow-dirty"]) == 2  # unknown SHA: even --allow-dirty refuses
    monkeypatch.setattr(cli, "_git_state", lambda: ("b" * 40, True))
    assert cli.main(argv) == 2
    assert not out.exists() and not out.with_suffix(".md").exists()
    assert cli.main([*argv, "--allow-dirty"]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["provenance"]["git_sha"] == "b" * 40 + " (dirty)"


def test_baseline_histories_carry_opaque_keys_not_series_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []
    real = cli.bt.backtest

    def spy(s: Series, f: object, **kw: object) -> object:
        seen.append((s.name, str(kw["history_key"])))
        return real(s, f, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(cli.bt, "backtest", spy)
    cli.run_backtests(synthetic.all_synthetic()[:2], 0.9)
    assert {k for _, k in seen} == {"s0", "s1"} and not any(n == k for n, k in seen)


def test_git_state_fails_closed_outside_a_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "ROOT", tmp_path)  # not a git repo
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert cli._git_state() == (None, True)
