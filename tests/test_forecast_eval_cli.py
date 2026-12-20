from __future__ import annotations

# CLI/report checks: provenance (fail-closed SHA), determinism, report columns, the seed lists and
# the honest "insufficient history" status. Most tests run 3 held-out seeds with stubbed
# calibrations (the gate refuses < 20 seeds, which the report must say); one runs the real 20.
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from evals.forecast import run_forecast_eval as cli
from evals.forecast import synthetic
from evals.forecast.metrics import ReferenceInterval
from evals.forecast.series import DAY_S, Series
from evals.forecast.theil_sen import TheilSenReference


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


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch, clean_tree: None) -> None:
    """Skip the two calibration runs (about 10 s): fixed stand-ins with the right shape."""
    ref = ReferenceInterval("baseline_linear_7d", -20.0, 20.0, 1000, synthetic.CALIBRATION_SEEDS)
    monkeypatch.setattr(cli.heldout, "calibrate_reference", lambda *a, **k: ref)
    monkeypatch.setattr(cli.ev, "calibrate_theil_sen", lambda **k: TheilSenReference(0.6, 1.6))


def test_longest_continuous_days_splits_on_gaps() -> None:
    t = (0.0, DAY_S / 2, DAY_S, 10 * DAY_S, 10.5 * DAY_S)  # 12 h steps, then a 9-day hole
    s = Series("x", t, (1.0,) * 5, (2.0,) * 5)
    assert cli.longest_continuous_days(s) == 1.0


def test_report_has_provenance_seed_lists_is_deterministic_and_real_is_insufficient(
    tmp_path: Path, fast: None
) -> None:
    db = tmp_path / "g.sqlite3"
    _tiny_db(db, [0, 4, 8, 12])
    outs = []
    for name in ("a", "b"):
        out = tmp_path / f"{name}.json"
        argv = ["--synthetic", "--n-seeds", "3", "--real", str(db), "--out", str(out)]
        assert cli.main(argv) == 0
        outs.append(out)
    a, b = (json.loads(o.read_text(encoding="utf-8")) for o in outs)
    assert a == b  # no wall clock, no global RNG
    p = a["provenance"]
    assert p["base_seed"] == 42 and p["git_sha"] == "a" * 40 and p["n_held_out_seeds"] == 3
    assert p["held_out_seeds"] == list(synthetic.derive_seeds(42, 3))
    assert p["calibration_seeds"] == list(synthetic.CALIBRATION_SEEDS)
    assert not set(p["held_out_seeds"]) & set(p["calibration_seeds"])
    assert set(a["scenarios"]) == {s.name for s in synthetic.SPECS}
    assert a["real"]["status"].startswith("insufficient history")
    assert a["real"]["n_points"] == 4
    assert a["real"]["sha256"] == hashlib.sha256(db.read_bytes()).hexdigest()
    md = outs[0].with_suffix(".md").read_text(encoding="utf-8")
    assert "insufficient history" in md and "n/a" in md and a["real"]["sha256"] in md
    assert all(str(s) in md for s in p["held_out_seeds"]) and "Calibration seeds" in md


def test_report_shows_the_review_columns_and_the_baselines_failing_the_gate(
    tmp_path: Path, fast: None
) -> None:
    out = tmp_path / "r.json"
    assert cli.main(["--synthetic", "--n-seeds", "3", "--out", str(out)]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    m = rep["scenarios"]["level_shift"]["results"]["baseline_delta_7d"]
    assert m["median_ae_days"] is not None and m["coverage"] is None  # no intervals: n/a
    assert m["n_beyond_horizon"] >= 0 and m["abstention_rate_near_crossing"] is not None
    assert {"baseline_linear_7d", "baseline_delta_7d"} <= set(rep["pooled"])
    for name in ("baseline_linear_7d", "baseline_delta_7d"):
        assert rep["gate"][name]["ship"] is False
    # fewer than 20 seeds: the gate says so instead of scaling the verdict down
    honest = rep["gate"][rep["honest_reference"]["name"]]
    assert honest["ship"] is False and "3 held-out seeds < 20" in honest["reasons"][0]
    assert rep["reference_interval"]["baseline"] == "baseline_linear_7d"
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    for needle in ("median AE d", "abstain near crossing", "beyond horizon", "final run of alerts"):
        assert needle in md
    assert "ship = **False**" in md and "3 held-out seeds < 20" in md


def test_the_full_report_runs_twenty_held_out_seeds_and_the_honest_reference_gets_a_verdict(
    tmp_path: Path, clean_tree: None
) -> None:
    out = tmp_path / "full.json"
    assert cli.main(["--synthetic", "--seed", "7", "--out", str(out)]) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    name = rep["honest_reference"]["name"]
    assert len(rep["provenance"]["held_out_seeds"]) == 20 and rep["provenance"]["base_seed"] == 7
    assert rep["provenance"]["held_out_seeds"] == list(synthetic.derive_seeds(7))  # --seed is used
    assert [r["seed"] for r in rep["per_seed"]] == rep["provenance"]["held_out_seeds"]
    assert set(rep["per_seed"][0]["forecasters"]) == {
        name,
        "baseline_linear_7d",
        "baseline_delta_7d",
    }
    assert name in rep["pooled"] and name in rep["gate"]
    assert "held-out seeds <" not in " ".join(rep["gate"][name]["reasons"])  # a real verdict
    assert rep["gate"][name]["details"]["n_interval"] > 1000
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert md.count("| " + name + " |") >= 20 and "reference interval" in md.lower()


def test_report_refuses_when_sha_unknown_or_tree_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "r.json"
    argv = ["--synthetic", "--n-seeds", "1", "--out", str(out)]
    monkeypatch.setattr(cli, "_git_state", lambda: (None, True))
    assert cli.main([*argv, "--allow-dirty"]) == 2  # unknown SHA: even --allow-dirty refuses
    monkeypatch.setattr(cli, "_git_state", lambda: ("b" * 40, True))
    assert cli.main(argv) == 2
    assert not out.exists() and not out.with_suffix(".md").exists()


def test_a_dirty_tree_is_stamped_when_allowed(tmp_path: Path, fast: None, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_git_state", lambda: ("b" * 40, True))
    out = tmp_path / "r.json"
    assert cli.main(["--synthetic", "--n-seeds", "1", "--allow-dirty", "--out", str(out)]) == 0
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
