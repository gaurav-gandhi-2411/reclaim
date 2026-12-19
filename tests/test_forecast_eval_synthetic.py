from __future__ import annotations

# Synthetic series: determinism, shape and known ground truth.
from evals.forecast.backtest import first_crossing
from evals.forecast.series import DAY_S
from evals.forecast.synthetic import SPECS, all_synthetic, generate

GB = 1e9


def test_synthetic_is_deterministic_and_shaped() -> None:
    a, b = all_synthetic(), all_synthetic()
    assert [s.used for s in a] == [s.used for s in b]
    assert [s.name for s in a] == [sp.name for sp in SPECS] and len(a) == 6
    s = a[0]
    assert len(s) == 721 and s.t[1] - s.t[0] == 4 * 3600.0 and s.total[0] == 1000 * GB
    assert generate(SPECS[0], seed=7).used != s.used
    assert s.params["seed"] == 42


def test_synthetic_truth_flat_never_crosses_steady_does() -> None:
    by = {s.name: s for s in all_synthetic()}
    assert first_crossing(by["flat_noise"], by["flat_noise"].t[0], 0.9) is None
    c = first_crossing(by["steady_growth"], by["steady_growth"].t[0], 0.9)
    assert c is not None and 70 < (c - by["steady_growth"].t[0]) / DAY_S < 100
