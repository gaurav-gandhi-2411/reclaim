"""The gap-tolerant forecaster and the PCs-that-are-not-always-on scenarios (evals/forecast)."""

from __future__ import annotations

import json
import random
import statistics
from itertools import pairwise
from pathlib import Path

import pytest

from evals.forecast import gap_tolerant as gt
from evals.forecast import gaps, heldout, run_gap_eval, synthetic
from evals.forecast import metrics as mx
from evals.forecast.backtest import OriginResult, backtest
from evals.forecast.evaluate import forbidden_import
from evals.forecast.forecaster import Estimate, LastWeekDelta, LinearTrend7d, Unclear
from evals.forecast.series import DAY_S, History, Series

HOUR = 3600.0
GB = 1e9


def _history(hours: list[float], rate_gb_day: float = 2.0, total_gb: float = 1000.0) -> History:
    """Exact linear growth from 500 GB, sampled at `hours`, asked right after the last sample."""
    t = tuple(h * HOUR for h in hours)
    used = tuple((500 + rate_gb_day * h / 24) * GB for h in hours)
    return History("k", t[-1] + 60, t, used, (total_gb * GB,) * len(t))


def _workdays(days: int) -> list[float]:
    """On 09:00-21:00, Monday to Friday, a snapshot every 4 h."""
    return [d * 24.0 + h for d in range(days) if d % 7 < 5 for h in (9, 13, 17, 21)]


def test_a_laptop_that_is_off_at_night_and_at_weekends_gets_a_forecast() -> None:
    h = _history(_workdays(12))
    f = gt.GapTolerantTheilSen(0.5, 2.0).forecast(h)
    assert isinstance(f, Estimate)
    gap = 900 - h.used[-1] / GB
    assert f.point_days == pytest.approx(gap / 2.0)
    assert (f.lo_days, f.hi_days) == (pytest.approx(gap / 4.0), pytest.approx(gap))
    # the rule it replaces says nothing here, and never would
    assert isinstance(LinearTrend7d().forecast(h), Unclear)
    assert isinstance(LastWeekDelta().forecast(h), Unclear)


def test_a_long_hole_is_not_counted_as_observed() -> None:
    before = [4.0 * i for i in range(12)]  # 1.83 days
    after = [44 + 120 + 4.0 * i for i in range(12)]
    h = _history(before + after)
    assert gt.observed_days(h.t) == pytest.approx(2 * 44 / 24)
    f = gt.GapTolerantTheilSen().forecast(h)
    assert isinstance(f, Unclear) and "observed days" in f.reason


def test_enough_days_with_too_few_snapshots_is_not_enough() -> None:
    f = gt.GapTolerantTheilSen().forecast(_history([24.0 * d for d in range(12)]))
    assert f == Unclear("12 snapshots, needs 20")


def test_one_snapshot_a_day_gets_a_forecast_once_there_are_enough() -> None:
    f = gt.GapTolerantTheilSen()
    assert f.forecast(_history([24.0 * d for d in range(19)])) == Unclear("19 snapshots, needs 20")
    for days in (20, 27, 40):  # the window stopped at 15 snapshots, whatever came later
        answer = f.forecast(_history([24.0 * d for d in range(days)]))
        assert isinstance(answer, Estimate), days
        assert answer.point_days == pytest.approx((900 - 500 - 2 * (days - 1)) / 2)


def _with_jumps(jumps: dict[float, float], days: int = 14, noise: float = 0.3) -> History:
    """Four-hourly snapshots, 2 a day of growth with a little noise, plus `{day: size}` jumps."""
    h = _history([4.0 * i for i in range(6 * days)])
    used = tuple(
        u
        + noise * GB * (-1) ** i
        + sum(size * GB for day, size in jumps.items() if t >= day * DAY_S)
        for i, (t, u) in enumerate(zip(h.t, h.used, strict=True))
    )
    return History(h.key, h.as_of, h.t, used, h.total)


@pytest.mark.parametrize("size", [120.0, -120.0])
def test_a_one_time_jump_is_an_event_and_not_a_pace(size: float) -> None:
    h = _with_jumps({7: size})
    out = gt.fit_without_events(h)
    assert out.slope / GB == pytest.approx(2.0, abs=0.1)
    # what the jump added is still there: only the pace forgets it
    assert out.level == pytest.approx(h.used[-1], abs=GB)
    assert abs(gt.fit(h).slope / GB - 2.0) > 1.0  # the second round's rule took it for a pace


def test_a_jump_that_keeps_coming_back_is_part_of_the_pace() -> None:
    h = _with_jumps({4: -70.0, 11: -70.0})
    assert gt.fit_without_events(h) == gt.fit(h)
    once = _with_jumps({11: -70.0})  # the same jump alone does count
    assert gt.fit_without_events(once) != gt.fit(once)


def test_jumps_are_a_habit_only_when_they_go_the_same_way() -> None:
    h = _with_jumps({4: -70.0, 11: 70.0})
    assert gt.fit_without_events(h).slope / GB == pytest.approx(2.0, abs=0.1)
    assert gt.fit_without_events(h) != gt.fit(h)


def test_a_habit_is_looked_for_before_the_fitting_window_too() -> None:
    h = _with_jumps({5: -70.0, 21: -70.0}, days=28)
    assert h.t[gt.window_start(h.t)] > 10 * DAY_S  # the first jump is outside it
    assert gt.fit_without_events(h) == gt.fit(h)
    once = _with_jumps({21: -70.0}, days=28)
    assert gt.fit_without_events(once) != gt.fit(once)


def test_a_jump_has_to_stand_out_from_the_noise() -> None:
    """60 GB is an event on a disk that swings by 3 GB, and nothing on one that swings by 30."""
    calm, wild = (_with_jumps({7: 60.0}, noise=n) for n in (3.0, 30.0))
    assert gt.fit_without_events(calm) != gt.fit(calm)
    assert gt.fit_without_events(wild) == gt.fit(wild)


def test_the_forecaster_leaves_jumps_out_unless_told_to_keep_them() -> None:
    h = _with_jumps({7: 120.0})
    new, old = gt.GapTolerantTheilSen(), gt.GapTolerantTheilSen(events=False)
    answers = [f.forecast(h) for f in (new, old)]
    for a, rule in zip(answers, (gt.fit_without_events(h), gt.fit(h)), strict=True):
        assert isinstance(a, Estimate)
        left = h.total[-1] * new.frac - rule.level
        assert a.point_days == pytest.approx(left / rule.slope)
    assert answers[0] != answers[1]


def test_growth_without_a_jump_is_untouched() -> None:
    small = _with_jumps({7: 20.0})  # 2% of the disk
    for h in (_with_jumps({}), small, _history([24.0 * d for d in range(20)])):
        assert gt.fit_without_events(h) == gt.fit(h)


def test_with_one_snapshot_a_day_no_jump_is_called() -> None:
    """Three days a side is drift on a noisy disk, not a jump: such a PC keeps the plain rule."""
    h = _with_jumps({21: 120.0}, days=28)
    used = tuple(u + 0.6 * GB * (i % 2) for i, u in enumerate(h.used[::6]))
    daily = History(h.key, h.as_of, h.t[::6], used, h.total[::6])
    assert gt.fit_without_events(h) != gt.fit(h)
    assert gt.fit_without_events(daily) == gt.fit(daily)


def test_one_odd_newest_snapshot_is_not_an_event() -> None:
    def seen(n_after: int) -> bool:
        day = 13 + (6 - n_after) * 4 / 24
        return gt.fit_without_events(_with_jumps({day: 120.0})) != gt.fit(_with_jumps({day: 120.0}))

    assert (seen(1), seen(2)) == (False, True)


def test_a_window_with_enough_snapshots_still_stops_at_fourteen_days() -> None:
    h = _history([4.0 * i for i in range(6 * 30)])
    assert gt.observed_days(h.t[gt.window_start(h.t) :]) == pytest.approx(14)


def _asked(forecast: Estimate, day: float, crossing_day: float) -> OriginResult:
    truth = crossing_day - day
    return OriginResult("s", day * DAY_S, forecast, truth, 90.0)


def test_the_alert_goes_by_the_cautious_figure_and_the_error_by_the_point() -> None:
    h = _history(_workdays(12))
    plain = gt.GapTolerantTheilSen(0.5, 2.0).forecast(h)
    careful = gt.GapTolerantTheilSen(0.5, 2.0, alert_ratio=0.8).forecast(h)
    late = gt.GapTolerantTheilSen(0.5, 2.0, alert_ratio=1.3).forecast(h)
    assert isinstance(plain, Estimate) and isinstance(careful, Estimate)
    assert careful.point_days == plain.point_days
    assert careful.alert_days == pytest.approx(0.8 * plain.point_days)
    assert late == plain  # a ratio above 1 would warn later than the best guess

    far = Estimate(16.0, 10.0, 30.0)
    near = Estimate(16.0, 10.0, 30.0, alert_days=13.0)
    assert [mx._alert(_asked(f, 0, 16), mx.ALERT_DAYS) for f in (far, near)] == [False, True]


def test_nothing_older_than_the_window_is_used() -> None:
    old = [4.0 * i for i in range(60)]  # ten days, long ago
    new = [40 * 24 + 4.0 * i for i in range(12)]
    h = _history(old + new)
    assert gt.window_start(h.t) == len(old)
    assert isinstance(gt.GapTolerantTheilSen().forecast(h), Unclear)


def test_a_stale_newest_snapshot_gives_no_forecast() -> None:
    h = _history(_workdays(12))
    late = History(h.key, h.t[-1] + 13 * HOUR, h.t, h.used, h.total)
    assert isinstance(gt.GapTolerantTheilSen().forecast(late), Unclear)


def test_pairs_count_by_the_time_between_them() -> None:
    assert gt.weighted_median([(1.0, 1.0), (2.0, 1.0), (9.0, 5.0)]) == 9.0
    assert gt.weighted_median([(3.0, 1.0)]) == 3.0


def test_the_candidate_does_not_import_the_generator() -> None:
    assert forbidden_import(gt.GapTolerantTheilSen()) is None


@pytest.mark.parametrize("pattern", gaps.PATTERNS, ids=lambda p: p.name)
def test_no_snapshot_is_taken_while_the_pc_is_off(pattern: gaps.Pattern) -> None:
    g = gaps.generate(synthetic.SPECS[0], 5, pattern)
    assert len(g.series) > (50 if pattern.name == "one_a_day" else 100)
    assert all(any(a <= t < b for a, b in g.on) for t in g.series.t)
    assert all(b - a >= gaps.MIN_INTERVAL_H * HOUR - 1 for a, b in pairwise(g.series.t))
    longest = max(b - a for a, b in pairwise(g.series.t)) / DAY_S
    floor = {"nights_off": 0.3, "weekends_off": 2.0, "five_day_hole": 5.0, "laptop": 5.0}
    floor["one_a_day"] = 0.8
    assert longest >= floor[pattern.name]


def test_the_snapshot_that_finds_the_disk_full_is_not_a_question() -> None:
    t = tuple(d * DAY_S for d in range(12))
    used = tuple(50.0 + 5 * d for d in range(12))  # 90 on day 8, asked on day 7 only
    s = Series("s", t, used, (100.0,) * 12, "synthetic", {})
    rs = backtest(s, gt.GapTolerantTheilSen(), after_snapshot=True)
    assert [(r.origin_t / DAY_S, r.truth_days) for r in rs] == [(7.0, 1.0)]


def test_a_pc_that_is_always_on_is_asked_as_before() -> None:
    res = run_gap_eval.one_seed("always_on", 11, 0, [LinearTrend7d()], True)
    for s in synthetic.all_synthetic(11):
        rs = res["baseline_linear_7d"][heldout.series_name(s.name, 11)]
        assert [r.origin_t for r in rs] == [r.origin_t for r in backtest(s, LinearTrend7d())]


def test_one_a_day_is_one_snapshot_a_day() -> None:
    s = gaps.generate(synthetic.SPECS[0], 5, gaps.PATTERNS[4]).series
    steps = [(b - a) / HOUR for a, b in pairwise(s.t)]
    assert min(steps) > 23.5 and max(steps) < gt.MAX_OBSERVED_GAP_S / HOUR


@pytest.mark.parametrize("pattern", gaps.PATTERNS, ids=lambda p: p.name)
def test_a_forecast_is_asked_for_at_a_snapshot_about_once_a_day(pattern: gaps.Pattern) -> None:
    s = gaps.generate(synthetic.SPECS[1], 5, pattern).series
    rs = backtest(s, gt.GapTolerantTheilSen(), after_snapshot=True)
    asked = [r.origin_t for r in rs]
    assert set(asked) <= set(s.t)
    assert min(b - a for a, b in pairwise(asked)) >= 23 * HOUR
    assert all(r.history_days == (r.origin_t - s.t[0]) / DAY_S >= 7 for r in rs)
    # no snapshot is skipped unless a forecast was asked for in the 23 hours before it
    inside = [t for t in s.t if asked[0] <= t <= asked[-1]]
    assert all(any(0 <= t - a < 23 * HOUR for a in asked) for t in inside)


def test_the_disk_stands_still_while_the_pc_is_off() -> None:
    quiet = synthetic.Spec("quiet", 0.5, 0.004, 0.0)
    g = gaps.generate(quiet, 3, gaps.Pattern("hole", hole_days=5.0))
    steps = [
        ((b - a) / DAY_S, (v - u) / tot)
        for (a, b), (u, v), tot in zip(
            pairwise(g.series.t), pairwise(g.series.used), g.series.total, strict=False
        )
    ]
    days, grown = max(steps)
    assert days > 5
    assert grown < 0.004 / 2  # less than half a day's growth over five days
    assert statistics.median(x / d for d, x in steps) == pytest.approx(0.004)


def test_habits_keep_the_weekly_rate_of_the_scenario() -> None:
    quiet = synthetic.Spec("quiet", 0.3, 0.004, 0.0)
    for pattern in gaps.PATTERNS[:2]:
        s = gaps.generate(quiet, 3, pattern).series
        rate = (s.used[-1] - s.used[0]) / s.total[0] / s.span_days()
        assert rate == pytest.approx(0.004, rel=0.05), pattern.name


def test_a_catch_up_snapshot_shortens_the_wait_after_switching_on() -> None:
    p = gaps.PATTERNS[3]

    def waits(catch_up: bool) -> float:
        g = gaps.generate(synthetic.SPECS[0], 8, p, catch_up)
        first = [min((t - a for t in g.series.t if a <= t < b), default=None) for a, b in g.on]
        return statistics.median(w for w in first if w is not None) / 60

    assert waits(True) <= 10
    assert waits(False) > 30


def test_on_periods_are_ordered_and_apart() -> None:
    for p in gaps.PATTERNS:
        on = gaps.on_periods(p, 120, random.Random(1))  # noqa: S311
        assert all(a < b for a, b in on)
        assert all(x[1] < y[0] for x, y in pairwise(on))


def test_every_disk_is_asked_about_and_never_while_the_pc_is_off() -> None:
    res = run_gap_eval.one_seed("weekends_off", 11, 0, [gt.GapTolerantTheilSen()], True)
    per = res["theil_sen_gaps"]
    assert set(per) == {heldout.series_name(f"{s.name}+weekends_off", 11) for s in synthetic.SPECS}
    pattern = gaps.PATTERNS[1]
    for spec in synthetic.SPECS:
        g = gaps.generate(spec, 11, pattern)
        rs = per[heldout.series_name(g.series.name, 11)]
        assert rs and all(any(a <= r.origin_t < b for a, b in g.on) for r in rs)


def test_the_worst_scenario_is_the_one_with_the_most_false_alerts() -> None:
    soon = Estimate(5.0, 1.0, 9.0)
    good = [OriginResult("a+x@1", d * DAY_S, soon, 5.0, 90.0) for d in range(4)]
    bad = [OriginResult("b+x@1", d * DAY_S, soon, None, 90.0) for d in range(4)]
    m = run_gap_eval.alert_curve(good + bad, {"q0.35": 0.8})["q0.35"]
    assert (m["false_alerts"], m["alerts"]) == (4, 8)
    assert (m["worst_scenario"], m["worst_false_alert_rate"]) == ("b", 1.0)


def test_the_lowest_allowed_quantile_stops_at_the_first_one_over() -> None:
    def curve(rates: dict[str, float]) -> dict[str, dict[str, object]]:
        names = [f"q{q:.2f}" for q in run_gap_eval.CURVE_QUANTILES]
        return {
            n: {"false_alerts": 0, "alerts": 1, "worst_false_alert_rate": rates.get(n, 0.1)}
            for n in names
        }

    pooled = curve({})
    pooled["q0.45"] = {"false_alerts": 23, "alerts": 100, "worst_false_alert_rate": 0.1}
    assert run_gap_eval.lowest_allowed([pooled]) == "q0.50"
    fine, over = curve({"q0.10": 0.3}), curve({"q0.30": 0.2251, "q0.25": 0.2})
    assert run_gap_eval.lowest_allowed([fine]) == "q0.15"
    assert run_gap_eval.lowest_allowed([fine, over]) == "q0.35"


def test_the_alert_quantile_is_the_one_the_development_report_gives() -> None:
    path = Path(__file__).parents[1] / "reports" / "forecast" / "alert-rule-development.json"
    rep = json.loads(path.read_text(encoding="utf-8"))
    assert (rep["seed_label"], set(rep["settings"])) == ("development", set(run_gap_eval.SETTINGS))
    allowed = run_gap_eval.lowest_allowed([s["alert_curve"] for s in rep["settings"].values()])
    assert allowed == f"q{run_gap_eval.ALERT_QUANTILE:.2f}"


def test_development_seeds_are_other_seeds() -> None:
    label, dev = run_gap_eval.seeds_for(7, 5, True)
    held_label, held = run_gap_eval.seeds_for(7, 5, False)
    assert (label, held_label) == ("development", "held-out")
    assert not set(dev) & set(held)


def test_the_report_names_the_gate_verdict_for_every_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "gaps.json"
    argv = ["--out", str(out), "--base-seed", "3", "--n-seeds", "1", "--jobs", "1"]
    argv += ["--settings", "laptop", "--allow-dirty"]
    drawn: list[tuple[int, ...]] = []
    real = run_gap_eval.heldout.check_disjoint
    monkeypatch.setattr(
        heldout, "check_disjoint", lambda a, b: drawn.append(tuple(a)) or real(a, b)
    )
    assert run_gap_eval.main([*argv, "--development"]) == 0
    assert drawn == [tuple(run_gap_eval.seeds_for(3, 1, True)[1])]
    assert json.loads(out.read_text(encoding="utf-8"))["seed_label"] == "development"
    assert run_gap_eval.main(argv) == 0
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["seed_label"] == "held-out"
    sec = rep["settings"]["laptop"]
    assert sec["table"]["baseline_linear_7d"]["disks_answered"] == 0
    assert sec["table"]["theil_sen_gaps"]["disks_answered"] >= 5
    assert sec["gate"][0]["status"] in ("ship", "fail", "inconclusive")
    curve = sec["alert_curve"]
    assert rep["alert_quantile"] in curve
    ratios = [curve[k]["ratio"] for k in ("point", "q0.50", "q0.25", "q0.05")]
    assert ratios == sorted(ratios, reverse=True) and ratios[0] == 1.0
    assert curve[rep["alert_quantile"]]["missed"] == sec["table"]["theil_sen_gaps"]["missed"]
    assert "Gate against" in out.with_suffix(".md").read_text(encoding="utf-8")


@pytest.mark.parametrize("keep", [False, True])
def test_keep_events_reaches_every_candidate_of_a_run(
    keep: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The calibration one and the scored one: a comparison with either wrong compares nothing."""
    seen: list[bool] = []
    init = gt.GapTolerantTheilSen.__init__

    def spy(self: gt.GapTolerantTheilSen, *args: float, events: bool = True, **kw: float) -> None:
        seen.append(events)
        init(self, *args, events=events, **kw)

    monkeypatch.setattr(gt.GapTolerantTheilSen, "__init__", spy)
    out = tmp_path / "gaps.json"
    argv = ["--out", str(out), "--base-seed", "3", "--n-seeds", "1", "--jobs", "1"]
    argv += ["--settings", "laptop", "--allow-dirty", "--development"]
    assert run_gap_eval.main([*argv, *(["--keep-events"] if keep else [])]) == 0
    assert seen == [not keep, not keep]
    assert json.loads(out.read_text(encoding="utf-8"))["events_left_out"] is not keep
