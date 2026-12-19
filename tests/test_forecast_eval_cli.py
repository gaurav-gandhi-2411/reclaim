from __future__ import annotations

# CLI/report checks: provenance, determinism, and the honest "insufficient history" status.
import json
import sqlite3
from pathlib import Path

from evals.forecast import run_forecast_eval as cli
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


def test_longest_continuous_days_splits_on_gaps() -> None:
    t = (0.0, DAY_S / 2, DAY_S, 10 * DAY_S, 10.5 * DAY_S)  # 12 h steps, then a 9-day hole
    s = Series("x", t, (1.0,) * 5, (2.0,) * 5)
    assert cli.longest_continuous_days(s) == 1.0


def test_report_has_provenance_is_deterministic_and_real_is_insufficient(tmp_path: Path) -> None:
    db = tmp_path / "g.sqlite3"
    _tiny_db(db, [0, 4, 8, 12])
    outs = []
    for name in ("a", "b"):
        out = tmp_path / f"{name}.json"
        assert cli.main(["--synthetic", "--real", str(db), "--out", str(out)]) == 0
        outs.append(out)
    a, b = (json.loads(o.read_text(encoding="utf-8")) for o in outs)
    assert a == b  # no wall clock, no global RNG
    assert a["provenance"]["seed"] == 42 and a["provenance"]["git_sha"]
    assert len(a["synthetic"]) == 6
    assert a["real"]["status"].startswith("insufficient history")
    assert a["real"]["n_points"] == 4
    md = outs[0].with_suffix(".md").read_text(encoding="utf-8")
    assert "insufficient history" in md and "n/a" in md
