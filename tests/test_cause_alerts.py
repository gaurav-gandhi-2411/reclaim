from __future__ import annotations

import os
from pathlib import Path

import pytest
import structlog

from reclaim import cause_text, growth
from reclaim.branding import PRODUCT_NAME
from reclaim.config import Config, exclusion_patterns
from reclaim.growth import GrowthRow, Measurement, Root, Snapshot
from reclaim.growth_alerts import (
    growth_anomaly_text,
    maybe_send_growth_toast,
    recent_growth_line,
)
from reclaim.notifications import DiskSpaceCheckResult, disk_space_toast_body

# Cause-named alerts (ADR-0050). Hermetic: stores live under tmp_path, project names are invented,
# the toast sender is an injected fake, no drive is walked.

GIB = growth.GIB
HOUR = 3600.0
NOW = 2_000_000_000.0
VOL = "C:\\"
WORK = "C:\\Users\\g\\work\\"
SCRATCH_DIR = "C:\\Users\\g\\AppData\\Local\\Temp\\claude\\"

windows_only = pytest.mark.skipif(os.name != "nt", reason="volume paths are Windows paths")


def top(name: str, path: str | None = None) -> Root:
    return Root(path or WORK + name, "toplevel", name)


def scratch(project: str, session: str) -> Root:
    return Root(
        f"{SCRATCH_DIR}{project}\\{session}", "scratch", f"{project}\\{session}", project, session
    )


def write_store(
    path: Path,
    volume_up: int,
    keys: dict[Root, int],
    *,
    excluded_up: float | None = None,
    stale_keys: bool = False,
    second_volume: bool = False,
) -> None:
    """Five days of 4-hourly snapshots ending at NOW. From 40 h ago C: used is `volume_up` GiB
    higher and each key `keys[root]` GiB higher. `excluded_up` adds the "Excluded projects"
    aggregate series; `stale_keys` stops sampling the keys 10 h before NOW (stale attribution)."""
    volume = Root(VOL, "volume", VOL)
    total = Root(VOL + growth.TOTAL_SUFFIX, "volume_total", VOL)
    with growth.GrowthStore(path) as store:
        for k in range(30, -1, -1):
            age_h = 4.0 * k
            up = 1 if age_h <= 40.0 else 0
            sizes = [
                Measurement(volume, (100 + up * volume_up) * GIB),
                Measurement(total, 500 * GIB),
            ]
            if not (stale_keys and age_h < 10.0):
                # base 50 GiB so a key can also shrink (negative `inc`)
                sizes += [Measurement(r, (50 + up * inc) * GIB) for r, inc in keys.items()]
            if second_volume:
                sizes += [
                    Measurement(Root("D:\\", "volume", "D:\\"), 100 * GIB),
                    Measurement(
                        Root("D:\\" + growth.TOTAL_SUFFIX, "volume_total", "D:\\"), 500 * GIB
                    ),
                ]
            if excluded_up is not None:
                key = growth.excluded_key(exclusion_patterns(cfg()))
                agg = Root(key, "excluded", "Excluded projects")
                sizes.append(Measurement(agg, int((1 + up * excluded_up) * GIB)))
            store.write(Snapshot(NOW - age_h * HOUR, 120.0, True, sizes))


def cfg(**extra: object) -> Config:
    base: dict[str, object] = {
        "exclusions": {"project_names": ["secretproj"]},
        "growth": {"alert_enabled": True},
    }
    base.update(extra)
    return Config.model_validate(base)


def row(name: str, gib: float, kind: str = "toplevel", project: str = "") -> GrowthRow:
    return GrowthRow("C:\\x\\" + name, kind, name, project, "", int(gib * GIB), 0)


# ---------------------------------------------------------------- the cause rule (pure)


def test_majority_needs_strictly_more_than_half_of_the_volume_growth() -> None:
    total = 20 * GIB
    assert cause_text.classify(total, [row("a", 10.5), row("b", 3)]).kind == "majority"
    exactly_half = cause_text.classify(total, [row("a", 10), row("b", 6)])
    assert exactly_half.kind == "named"  # 10 of 20 is not "mostly"
    assert [r.label for r in exactly_half.items] == ["a", "b"]


def test_share_is_of_the_volume_growth_not_of_what_could_be_attributed() -> None:
    # A is 100% of the attributed growth but 20% of what the volume grew: not "mostly A".
    # Nor "spread across many folders": the other 40 GiB have no known cause.
    only_a = cause_text.classify(50 * GIB, [row("a", 10)])
    assert only_a.kind == "none"


def test_named_needs_to_explain_half_otherwise_spread_and_tiny_items_are_ignored() -> None:
    rows = [row(c, 4) for c in "abc"]
    assert cause_text.classify(40 * GIB, rows).kind == "none"  # 12 of 40: not known
    many = cause_text.classify(40 * GIB, rows, positive=24 * GIB)
    assert many.kind == "spread"  # the three biggest are 12, all folders together 24
    assert cause_text.classify(24 * GIB, rows).kind == "named"  # 12 of 24
    assert cause_text.classify(20 * GIB, [row("a", 0.9)]).kind == "none"  # under 1 GiB
    assert cause_text.classify(20 * GIB, []).kind == "none"


def test_a_single_item_at_exactly_half_is_named_with_its_size_not_called_spread() -> None:
    cause = cause_text.classify(20 * GIB, [row("a", 10)])
    assert (cause.kind, [r.label for r in cause.items], cause.offset) == ("named", ["a"], False)
    assert cause_text.describe("C:", 20 * GIB, 3, cause) == "C: grew 20.0 GiB in 3 days: a 10.0 GiB"


def test_growth_that_others_cancelled_is_reported_net_with_the_sizes_never_mostly() -> None:
    # alpha +30, bravo -20, volume +6: "mostly alpha" of 6 GiB would be false.
    cause = cause_text.classify(6 * GIB, [row("alpha", 30)], positive=30 * GIB, shrunk=20 * GIB)
    assert (cause.kind, cause.offset, cause.shrank) == ("named", True, True)
    assert cause_text.describe("C:", 6 * GIB, 3, cause) == (
        "C: grew 6.0 GiB net in 3 days: alpha +30.0 GiB, partly offset by other folders shrinking"
    )


def test_zero_negative_nan_and_missing_volume_deltas_never_crash_or_claim_mostly() -> None:
    a = [row("a", 5)]
    for total in (0, -3 * GIB, float("nan")):
        cause = cause_text.classify(total, a, positive=5 * GIB)  # type: ignore[arg-type]
        assert cause.kind == "named" and cause.offset  # base = positive only
    assert cause_text.classify(0, []).kind == "none"
    assert cause_text.describe(
        "C:", -3 * GIB, 3, cause_text.classify(-3 * GIB, a, shrunk=8 * GIB)
    ) == ("C: changed -3.0 GiB net in 3 days: a +5.0 GiB, offset by other folders shrinking")
    assert cause_text.describe("C:", 0, 3, cause_text.classify(0, a)).startswith(
        "C: changed +0.0 GiB net in 3 days: a +5.0 GiB"
    )


def test_describe_uses_only_attribution_labels_and_never_the_product_name() -> None:
    scratch_row = row("proj\\sess", 18, kind="scratch", project="proj")
    text = cause_text.describe("C:", 20 * GIB, 3, cause_text.Cause("majority", (scratch_row,)))
    assert text == "C: grew 20.0 GiB in 3 days, mostly proj\\sess (agent scratch for proj)"
    cache = row("pip cache", 12, kind="cache")
    assert (
        cause_text.describe("C:", 20 * GIB, 1, cause_text.Cause("majority", (cache,)))
        == "C: grew 20.0 GiB in 1 day, mostly pip cache"
    )
    for kind in ("majority", "named", "spread", "none"):
        out = cause_text.describe("C:", 9 * GIB, 3, cause_text.Cause(kind, (cache, cache)), 2 * GIB)  # type: ignore[arg-type]
        assert PRODUCT_NAME.lower() not in out.lower()


# ---------------------------------------------------------------- end to end from a store


@windows_only
def test_majority_names_the_scratch_session_and_its_project(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {scratch("proj", "sess"): 18, top("minor"): 2})
    expected = "C: grew 20.0 GiB in 3 days, mostly sess (agent scratch for proj)"
    assert growth_anomaly_text(cfg(), store, NOW, VOL) == expected
    assert recent_growth_line(cfg(), store, NOW, VOL) == expected


@windows_only
def test_no_majority_names_the_top_three_with_sizes(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 8, top("bravo"): 7, top("charlie"): 5})
    text = growth_anomaly_text(cfg(), store, NOW, VOL)
    assert text == "C: grew 20.0 GiB in 3 days: alpha 8.0 GiB, bravo 7.0 GiB, charlie 5.0 GiB"


@windows_only
def test_growth_spread_over_many_folders_names_none(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 40, {top(f"dir{i}"): 4 for i in range(10)})
    text = growth_anomaly_text(cfg(), store, NOW, VOL)
    assert text == "C: grew 40.0 GiB in 3 days, spread across many folders"


@windows_only
def test_missing_attribution_is_said_plainly(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {})
    expected = (
        "C: grew 20.0 GiB in 3 days, cause not attributed (the recorded folders do not explain it)"
    )
    assert growth_anomaly_text(cfg(), store, NOW, VOL) == expected
    stale = tmp_path / "stale.sqlite3"
    write_store(stale, 20, {scratch("proj", "sess"): 18}, stale_keys=True)  # keys not sampled
    assert growth_anomaly_text(cfg(), stale, NOW, VOL) == expected
    assert (
        recent_growth_line(cfg(), stale, NOW, VOL) is None
    )  # no cause to name: silent, as on main


@windows_only
def test_80_percent_toast_body_carries_the_cause_sentence(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {scratch("proj", "sess"): 18})
    line = recent_growth_line(cfg(), store, NOW, VOL)
    result = DiskSpaceCheckResult("ok", 85.0, 15.0, 80.0, True, True, "would_notify", line)
    assert disk_space_toast_body(result) == (
        "85% used (15% free) -- above your 80% alert threshold.\n"
        "C: grew 20.0 GiB in 3 days, mostly sess (agent scratch for proj)"
    )


@windows_only
def test_80_percent_line_is_omitted_when_the_volume_barely_grew(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 0, {top("alpha"): 0})
    assert recent_growth_line(cfg(), store, NOW, VOL) is None


# ---------------------------------------------------------------- exclusions


def _all_texts(store: Path, config: Config, tmp_path: Path) -> list[str]:
    """Every user-visible string the feature produces for this store: both texts, the toast
    payload and every log line emitted while building them."""
    sent: list[str] = []
    with structlog.testing.capture_logs() as logs:
        anomaly = growth_anomaly_text(config, store, NOW, VOL)
        line = recent_growth_line(config, store, NOW, VOL)
        maybe_send_growth_toast(
            config,
            store,
            tmp_path / "s.json",
            now=NOW,
            volume=VOL,
            send=lambda t: sent.append(t) or True,
        )
    return [t for t in (anomaly, line, *sent) if t] + [str(entry) for entry in logs]


@windows_only
@pytest.mark.parametrize(
    "excluded_root",
    [
        top("secretproj"),  # exact name
        top("SecretProj"),  # a different case than the (lower-cased) pattern
        top("SECRETPROJ-notes"),  # the pattern is a *name* glob
        Root(WORK + "x1", "toplevel", "SecretProj-notes"),  # path is clean, only the label has it
    ],
    ids=["exact", "case", "glob", "label-only"],
)
def test_excluded_project_is_never_named_and_appears_only_as_one_aggregate_line(
    tmp_path: Path, excluded_root: Root
) -> None:
    store = tmp_path / "g.sqlite3"
    biggest = {excluded_root: 30, top("alpha"): 8, top("bravo"): 7, top("charlie"): 5}
    write_store(store, 20, biggest, excluded_up=30)
    texts = _all_texts(store, cfg(), tmp_path)
    assert len(texts) >= 3
    for text in texts:
        assert "secretproj" not in text.lower()
    anomaly = growth_anomaly_text(cfg(), store, NOW, VOL)
    assert anomaly == (
        "C: grew 20.0 GiB net in 3 days: alpha +8.0 GiB, bravo +7.0 GiB, charlie +5.0 GiB, "
        "which is more than the drive itself grew. "  # nothing recorded shrank, so not claimed
        "Excluded projects: +30.0 GiB (not itemised)"
    )
    assert anomaly.count("Excluded") == 1  # one aggregate line, no per-project breakdown


@windows_only
def test_excluded_scratch_project_is_never_named_even_as_the_project_of_a_session(
    tmp_path: Path,
) -> None:
    store = tmp_path / "g.sqlite3"
    # The scratch path itself does not carry the name; only its project field does.
    hidden = Root(f"{SCRATCH_DIR}p9\\s1", "scratch", "p9\\s1", "SecretProj", "s1")
    write_store(store, 20, {hidden: 18, top("alpha"): 2})
    for text in _all_texts(store, cfg(), tmp_path):
        assert "secretproj" not in text.lower()
    # Dropped, so the visible 2 GiB cannot make a false "mostly", nor a false "many folders".
    assert growth_anomaly_text(cfg(), store, NOW, VOL) == (
        "C: grew 20.0 GiB in 3 days, cause not attributed (the recorded folders do not explain it)"
    )


@windows_only
def test_deny_list_patterns_hide_paths_and_their_names(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    glob_hidden = top("zeta", "C:\\Users\\g\\work\\Hidden\\zeta")
    regex_hidden = top("omega", "C:\\Users\\g\\vault\\omega")
    write_store(store, 20, {glob_hidden: 15, regex_hidden: 3, top("alpha"): 2})
    config = Config.model_validate(
        {
            "safety": {"deny": ["*/work/hidden/*", r"re:(?i)\\vault\\"]},
            "growth": {"alert_enabled": True},
        }
    )
    for text in _all_texts(store, config, tmp_path):
        assert "zeta" not in text.lower()
        assert "omega" not in text.lower()


@windows_only
def test_excluded_growth_under_a_gib_is_not_mentioned(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {scratch("proj", "sess"): 18}, excluded_up=0)
    assert "Excluded" not in (growth_anomaly_text(cfg(), store, NOW, VOL) or "")


@windows_only
@pytest.mark.parametrize(
    ("config_kw", "slug"),
    [
        ({"exclusions": {"project_names": ["secret_proj"]}}, "C--work-secret-proj"),
        ({"safety": {"deny": ["*/work/secretproj/*"]}}, "C--Users-g-work-secretproj"),
    ],
    ids=["underscore-name", "deny-path-glob"],
)
def test_claude_slug_forms_of_an_excluded_project_are_never_named(
    tmp_path: Path, config_kw: dict[str, object], slug: str
) -> None:
    store = tmp_path / "g.sqlite3"
    hidden = Root(f"{SCRATCH_DIR}{slug}\\s1", "scratch", f"{slug}\\s1", slug, "s1")
    shown = Root(f"{SCRATCH_DIR}C--work-other-proj\\s2", "scratch", "x", "C--work-other-proj", "s2")
    write_store(store, 20, {hidden: 12, shown: 6})  # the excluded one would be "mostly"
    config = Config.model_validate({**config_kw, "growth": {"alert_enabled": True}})
    texts = _all_texts(store, config, tmp_path)
    assert len(texts) >= 3
    for text in texts:
        assert "secret" not in text.lower()
        assert slug.lower() not in text.lower()
    # the control: a slug that is not excluded is named, so the check is not blanket-blocking
    control = tmp_path / "control.sqlite3"
    write_store(control, 20, {shown: 12})
    assert "C--work-other-proj" in (growth_anomaly_text(config, control, NOW, VOL) or "")


@windows_only
def test_a_name_that_cannot_be_checked_is_not_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: object, **_k: object) -> bool:
        raise RuntimeError("cannot check")

    monkeypatch.setattr(growth, "slug_excluded", broken)
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 18})
    text = growth_anomaly_text(cfg(), store, NOW, VOL)
    assert text is not None and "alpha" not in text  # fail closed: dropped, honestly unattributed


# ---------------------------------------------------------------- net vs gross growth


@windows_only
def test_growth_offset_by_cleanups_is_reported_net_not_as_mostly(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 6, {top("alpha"): 30, top("bravo"): -20})
    expected = (
        "C: grew 6.0 GiB net in 3 days: alpha +30.0 GiB, partly offset by other folders shrinking"
    )
    assert growth_anomaly_text(cfg(), store, NOW, VOL) == expected
    assert recent_growth_line(cfg(), store, NOW, VOL) == expected


@windows_only
def test_80_percent_line_keeps_a_cause_when_cleanup_and_regrowth_net_to_zero(
    tmp_path: Path,
) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 0, {top("alpha"): 15, top("bravo"): -15})
    line = recent_growth_line(cfg(), store, NOW, VOL)
    assert line == (
        "C: changed +0.0 GiB net in 3 days: alpha +15.0 GiB, offset by other folders shrinking"
    )


# ---------------------------------------------------------------- the excluded aggregate


@windows_only
def test_growth_only_in_excluded_projects_is_not_called_unattributed(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {}, excluded_up=18)
    text = growth_anomaly_text(cfg(), store, NOW, VOL)
    assert (
        text == "C: grew 20.0 GiB in 3 days, mostly in excluded projects (+18.0 GiB, not itemised)"
    )
    assert "not attributed" not in text


@windows_only
def test_the_excluded_aggregate_is_omitted_when_the_store_tracks_several_volumes(
    tmp_path: Path,
) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 18}, excluded_up=30, second_volume=True)
    text = growth_anomaly_text(cfg(), store, NOW, VOL) or ""
    assert "alpha" in text
    assert "Excluded" not in text and "excluded" not in text  # not attributable to C:


@windows_only
def test_half_a_gib_of_excluded_growth_prints_no_line(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {scratch("proj", "sess"): 18}, excluded_up=0.5)
    assert "xcluded" not in (growth_anomaly_text(cfg(), store, NOW, VOL) or "")


# ---------------------------------------------------------------- opt-in is unchanged


@windows_only
def test_growth_alert_stays_opt_in_with_its_default_thresholds(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {scratch("proj", "sess"): 18})
    default = Config.model_validate({})
    assert default.growth.alert_enabled is False
    sent: list[str] = []
    result = maybe_send_growth_toast(
        default,
        store,
        tmp_path / "s.json",
        now=NOW,
        volume=VOL,
        send=lambda t: sent.append(t) or True,
    )
    assert result == "disabled"
    assert sent == []
    g = default.growth
    # Pinned: this change must not move them (the 4-week evaluation runs on these values).
    assert (g.abs_floor_gib, g.share_floor_pct, g.max_start_slack_h, g.max_end_age_h) == (
        5.0,
        2.0,
        6.0,
        1.0,
    )


# ---------------------------------------------------------------- release review, 26 Dec 2026


def test_excluded_growth_stops_a_folder_from_being_called_the_main_cause() -> None:
    a = [row("alpha", 6)]
    assert cause_text.classify(10 * GIB, a).kind == "majority"
    on_volume = cause_text.classify(10 * GIB, a, excluded=25 * GIB)
    assert (on_volume.kind, on_volume.offset) == ("named", True)
    elsewhere = cause_text.classify(10 * GIB, a, unplaced=25 * GIB)
    assert (elsewhere.kind, elsewhere.offset) == ("named", False)


def test_many_small_folders_are_spread_and_mostly_excluded_growth_is_not() -> None:
    thin = [row(f"f{i}", 0.3) for i in range(3)]
    cause = cause_text.classify(30 * GIB, thin, positive=30 * GIB)
    assert cause_text.describe("C:", 30 * GIB, 3, cause) == (
        "C: grew 30.0 GiB in 3 days, spread across many folders"
    )
    assert cause_text.classify(30 * GIB, thin, positive=2 * GIB).kind == "none"
    hidden = cause_text.classify(30 * GIB, thin, positive=5 * GIB, excluded=25 * GIB)
    assert "mostly in excluded projects" in cause_text.describe("C:", 30 * GIB, 3, hidden, 25 * GIB)


@windows_only
@pytest.mark.parametrize("second_volume", [False, True])
def test_no_sentence_says_mostly_when_excluded_projects_grew_more(
    tmp_path: Path, second_volume: bool
) -> None:
    db = tmp_path / "growth.sqlite3"
    write_store(db, 10, {top("alpha"): 6}, excluded_up=25, second_volume=second_volume)
    line = recent_growth_line(cfg(), db, NOW, VOL)
    assert line is not None and "mostly" not in line and "alpha" in line
    assert ("Excluded projects: +25.0 GiB" in line) is not second_volume


@windows_only
def test_the_view_limit_keeps_the_line_between_two_snapshots(tmp_path: Path) -> None:
    db = tmp_path / "growth.sqlite3"
    write_store(db, 10, {top("alpha"): 9})
    later = NOW + 3.9 * HOUR
    assert recent_growth_line(cfg(), db, later, VOL) is None  # the alert's 1 h limit
    line = recent_growth_line(cfg(), db, later, VOL, max_end_age_h=6.0)
    assert line == "C: grew 10.0 GiB in 3 days, mostly alpha"


# ---------------------------------------------------------------- review of 2026-12-26


def test_a_small_difference_between_the_sums_is_not_called_shrinking() -> None:
    # 20.6 GiB of folders against a 20.0 GiB drive: measured minutes apart, nothing shrank.
    near = cause_text.classify(20 * GIB, [row("a", 15)], positive=int(20.6 * GIB))
    assert (near.kind, near.offset) == ("majority", False)
    beyond = cause_text.classify(20 * GIB, [row("a", 15)], positive=int(21.1 * GIB))
    assert (beyond.kind, beyond.offset, beyond.shrank) == ("named", True, False)
    assert "shrinking" not in cause_text.describe("C:", 20 * GIB, 3, beyond)
    # 5% of a big figure is more than 1 GiB
    assert not cause_text.classify(100 * GIB, [row("a", 90)], positive=104 * GIB).offset


def test_a_tiny_negative_change_is_not_printed_as_minus_zero() -> None:
    cause = cause_text.classify(-1, [row("a", 5)], shrunk=5 * GIB)
    assert cause_text.describe("C:", -1, 3, cause).startswith("C: changed +0.0 GiB net")


@windows_only
def test_adding_an_exclusion_is_not_reported_as_growth_of_excluded_projects(
    tmp_path: Path,
) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 18}, excluded_up=30)
    assert "Excluded projects" in (growth_anomaly_text(cfg(), store, NOW, VOL) or "")
    longer = cfg(exclusions={"project_names": ["secretproj", "another"]})
    text = growth_anomaly_text(longer, store, NOW, VOL)
    assert text == "C: grew 20.0 GiB in 3 days, mostly alpha"


@windows_only
def test_a_folder_created_in_the_window_is_named_as_new(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 0}, excluded_up=0)
    with growth.GrowthStore(store) as db:
        conn = db._conn
        conn.execute(
            "INSERT INTO keys(path, kind, label) VALUES (?, 'toplevel', 'fresh')", (WORK + "fresh",)
        )
        key = conn.execute("SELECT id FROM keys WHERE label = 'fresh'").fetchone()[0]
        for (snap,) in conn.execute(
            "SELECT id FROM snapshots WHERE taken_at >= ?", (NOW - 40 * HOUR,)
        ).fetchall():
            conn.execute("INSERT INTO sizes VALUES (?,?,?,0,NULL)", (snap, key, 18 * GIB))
        conn.commit()
    expected = "C: grew 20.0 GiB in 3 days, mostly fresh (new folder)"
    assert growth_anomaly_text(cfg(), store, NOW, VOL) == expected
    # an unfinished snapshot, or one under another exclusion list, proves nothing about absence
    with growth.GrowthStore(store) as db:
        db._conn.execute("UPDATE snapshots SET complete = 0")
        db._conn.commit()
    assert "fresh" not in (growth_anomaly_text(cfg(), store, NOW, VOL) or "")


@windows_only
def test_no_line_when_the_drive_itself_has_no_figure(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 18})
    with growth.GrowthStore(store) as db:
        db._conn.execute("UPDATE keys SET path = 'E:\\' WHERE kind = 'volume'")
        db._conn.commit()
    assert recent_growth_line(cfg(), store, NOW, VOL) is None  # a sum of folders is not the drive


@windows_only
@pytest.mark.parametrize("last", [NOW + 10 * 86400, float("inf")])
def test_a_debounce_time_in_the_future_does_not_silence_the_alert(
    tmp_path: Path, last: float
) -> None:
    from reclaim import notifications

    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 18})
    notifications.record_notified(tmp_path / "growth_alert_state.json", now=last)
    sent: list[str] = []
    out = maybe_send_growth_toast(
        cfg(),
        store,
        tmp_path / "s.json",
        now=NOW,
        volume=VOL,
        send=lambda t: sent.append(t) or True,
    )
    assert out == "sent" and len(sent) == 1


@windows_only
def test_folders_of_another_volume_never_explain_this_one(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    keys = {top("lake", "D:\\lake"): 50, top("alpha"): 12}
    write_store(store, 20, keys, second_volume=True)
    text = growth_anomaly_text(cfg(), store, NOW, VOL)
    assert text == "C: grew 20.0 GiB in 3 days, mostly alpha"


@pytest.mark.parametrize(
    "root",
    [
        Root("C:\\x", "scratch", "ok", "ok", "secretproj-1"),
        Root("C:\\x", "scratch", "ok", "secretproj", "ok"),
        Root("C:\\x", "scratch", "ok\\hidden", "ok", "ok"),
        Root("C:\\x", "scratch", "ok/hidden", "ok", "ok"),
    ],
    ids=["session", "project", "label-part", "label-part-slash"],
)
def test_every_displayed_text_and_each_part_of_a_label_is_checked(root: Root) -> None:
    patterns = ["*secretproj*", "hidden"]  # `hidden` matches a whole part only
    assert growth.names_excluded(root, patterns)
    assert not growth.names_excluded(root, ["*something-else*"])


@windows_only
def test_excluded_growth_older_than_the_limit_is_not_reported(tmp_path: Path) -> None:
    store = tmp_path / "g.sqlite3"
    write_store(store, 20, {top("alpha"): 18}, excluded_up=30)
    with growth.GrowthStore(store) as db:  # the index has not been scanned for five hours
        db._conn.execute(
            "UPDATE sizes SET observed_at = ? WHERE key_id = (SELECT id FROM keys "
            "WHERE kind = 'excluded') AND snapshot_id = (SELECT MAX(id) FROM snapshots)",
            (NOW - 5 * HOUR,),
        )
        db._conn.execute(
            "DELETE FROM sizes WHERE key_id = (SELECT id FROM keys WHERE kind = 'excluded') "
            "AND snapshot_id = (SELECT MAX(id) - 1 FROM snapshots)"
        )
        db._conn.commit()
    assert "Excluded" not in (growth_anomaly_text(cfg(), store, NOW, VOL) or "")
    week = recent_growth_line(cfg(), store, NOW, VOL, max_end_age_h=6.0)
    assert "Excluded projects: +30.0 GiB" in (week or "")
