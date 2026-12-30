from __future__ import annotations

# ADR-0055: a scheduled clean stops itself before Task Scheduler would, between two files, and says
# so; and the TEMP step reads each folder once without changing what it deletes.
import dataclasses
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import pytest

from reclaim import autoclean_state, digest
from reclaim import regenerable as rg
from reclaim.api import service
from reclaim.cli import main
from reclaim.config import exclusion_patterns, load_config
from reclaim.safety import subtree_exclusion_match

DAY = 86400.0
NOW = 2_000_000_000.0
PATTERNS = ("*zzexclproj*",)


class Clock:
    """Seconds that pass only when something is deleted or a tool runs."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _file(path: Path, age_days: float = 30.0, size: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (NOW - age_days * DAY,) * 2)
    return path


def _age_dirs(root: Path, age_days: float = 30.0) -> None:
    for folder, _dirs, _files in os.walk(root, topdown=False):
        os.utime(folder, (NOW - age_days * DAY,) * 2)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    temp = tmp_path / "home" / "AppData" / "Local" / "Temp"
    for d in range(4):
        for i in range(5):
            _file(temp / f"old{d}" / f"f{i}.bin")
    cache = tmp_path / "home" / "AppData" / "Local" / "Google" / "Chrome" / "User Data" / "Default"
    for i in range(6):
        _file(cache / "Cache" / f"c{i}")
    _age_dirs(temp)
    for tool in rg.NATIVE_TOOLS:
        base = tmp_path / "home"
        if tool.cache_root_relative_to == "local_appdata":
            base = base / "AppData" / "Local"
        (base / tool.cache_root_tail).mkdir(parents=True, exist_ok=True)
    return tmp_path / "home"


def _env(home: Path, clock: Clock, budget: float | None, **over: object) -> rg.RegenerableEnv:
    def probe(_path: str) -> bool:
        clock.t += 1.0  # every file costs one second
        return False

    local = home / "AppData" / "Local"
    base: dict[str, object] = {
        "home": home,
        "local_appdata": local,
        "temp_roots": (local / "Temp",),
        "crash_dump_roots": (),
        "now": lambda: NOW,
        "running_process_names": lambda: frozenset(),
        "which": lambda _n: None,
        "run_command": lambda *_a: rg.CommandResult(0, "", ""),
        "has_open_handle": probe,
        "excluded_patterns": PATTERNS,
        "monotonic": clock,
        "time_budget_seconds": budget,
    }
    base.update(over)
    return rg.RegenerableEnv(**base)  # type: ignore[arg-type]


def _run(env: rg.RegenerableEnv, tmp_path: Path) -> tuple[rg.RegenerableReport, list[dict], dict]:
    report = rg.run_regenerable_clean(env, apply=True, audit_log_path=tmp_path / "audit.jsonl")
    lines = (tmp_path / "deletion_manifests" / f"{report.run_id}.jsonl").read_text("utf-8")
    entries = [json.loads(line) for line in lines.splitlines()]
    return report, entries[1:-1], entries[-1]


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


# --- the limit ------------------------------------------------------------------------------------


@pytest.mark.parametrize("budget", [0.5, 1, 7, 12, 19.5, 23])
def test_the_limit_stops_between_two_files_and_the_manifest_lists_exactly_what_went(
    home: Path, tmp_path: Path, budget: float
) -> None:
    before = _files(home)
    clock = Clock()
    report, entries, footer = _run(_env(home, clock, budget), tmp_path)
    gone = before - _files(home)
    listed = {Path(e["path"]) for e in entries if e["kind"] == "file"}
    assert listed == gone  # nothing deleted without a record, nothing recorded that is still here
    assert len(gone) == int(-(-budget // 1))  # the file under way is finished, the next not started
    assert clock.t < budget + 1.0
    assert footer["footer"] is True
    assert footer["stopped_at_time_limit"] is True
    assert footer["files_deleted"] == len(gone)
    stopped = [k for k, v in footer["items"].items() if v == "stopped_time_limit"]
    assert stopped == report.unfinished_keys != []
    assert report.bytes_removed == 10 * len(gone)


def test_an_item_that_was_finished_before_the_limit_counts_as_finished(
    home: Path, tmp_path: Path
) -> None:
    report, _entries, footer = _run(_env(home, Clock(), 22), tmp_path)
    status = {i.key: i.status for i in report.items}
    assert status["temp0"] == "cleaned"  # 20 files
    assert status["chrome"] == "stopped_time_limit"
    assert footer["items"] == status
    chrome = next(i for i in report.items if i.key == "chrome")
    assert chrome.files_removed == 2
    assert chrome.detail.startswith(rg.TIME_LIMIT_DETAIL)


def test_a_stop_inside_the_last_pytest_folder_is_reported_as_a_stop(
    home: Path, tmp_path: Path
) -> None:
    # The loop ended by itself after the last folder, so a stop inside it was reported as "in use".
    root = home / "pytest-of-someone"
    for i in range(5):
        _file(root / "pytest-3" / f"f{i}")
    _age_dirs(root)
    env = _env(
        home,
        Clock(),
        2.5,
        temp_roots=(),
        pytest_temp_roots=(root,),
        pytest_temp_mode="delete",
        has_open_handle=lambda _p: False,
    )
    clock = env.monotonic
    assert isinstance(clock, Clock)
    real = rg._delete_one_file

    def slow(*args: object, **kw: object) -> object:
        clock.t += 1.0
        return real(*args, **kw)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(rg, "_delete_one_file", slow)
        report, _entries, footer = _run(env, tmp_path)
    left = _files(root)
    assert 0 < len(left) < 5
    assert footer["items"]["pytest0"] == "stopped_time_limit" and footer["stopped_at_time_limit"]
    assert "pytest0" in report.unfinished_keys


@pytest.mark.parametrize("budget", [4.5, 9.5, 14.5])
def test_the_pytest_step_stops_while_it_is_still_looking(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: float
) -> None:
    """Its walks and the open-file probe did not look at the clock: with a large folder the step
    ran past the limit, and then said "only partly removed" about a folder it had not touched."""
    root = home / "pytest-of-someone"
    for i in range(5):
        _file(root / "pytest-3" / f"d{i}" / "f")
    _age_dirs(root)
    clock = Clock()
    real_lstat = rg._is_reparse

    def slow(st: object) -> bool:
        clock.t += 0.5  # every entry looked at costs time
        return real_lstat(st)  # type: ignore[arg-type]

    env = _env(
        home,
        clock,
        budget,
        temp_roots=(),
        pytest_temp_roots=(root,),
        pytest_temp_mode="delete",
        has_open_handle=lambda _p: False,
    )
    monkeypatch.setattr(rg, "_is_reparse", slow)
    env = dataclasses.replace(env, deadline=budget)
    result = rg._run_pytest_temp(root, "pytest0", "x", env, apply=True)
    assert clock.t <= budget + 1.0
    assert result.status == "stopped_time_limit"
    assert result.files_removed == 0 and len(_files(root)) == 5
    assert "partly removed" not in result.detail


def test_no_limit_and_an_unused_limit_give_the_same_result(home: Path, tmp_path: Path) -> None:
    report, _e, footer = _run(_env(home, Clock(), 10_000), tmp_path)
    assert report.unfinished_keys == []
    assert footer["stopped_at_time_limit"] is False
    assert sum(i.files_removed for i in report.items) == 26
    assert not [p for p in _files(home)]
    row = json.loads((tmp_path / "audit.jsonl").read_text("utf-8").splitlines()[-1])
    assert row["stopped_at_time_limit"] is False


def test_a_tool_is_not_started_when_the_limit_could_catch_it_mid_delete(
    home: Path, tmp_path: Path
) -> None:
    ran: list[tuple[str, float]] = []
    clock = Clock()

    def run(argv: object, timeout: float, _env: dict[str, str]) -> rg.CommandResult:
        ran.append((argv[0], timeout))  # type: ignore[index]
        return rg.CommandResult(0, "", "")

    env = _env(
        home,
        clock,
        299.0,
        which=lambda n: n if n in {"pip", "npm", "uv"} else None,
        run_command=run,
    )
    report, _e, _f = _run(env, tmp_path)
    assert ran == []
    assert {"pip", "npm", "uv"} <= set(report.unfinished_keys)
    assert {i.key: i.status for i in report.items}["temp0"] == "cleaned"  # small steps still run


@pytest.mark.parametrize(
    ("budget", "lock_wait"), [(2280.0, 1354), (1026.0, 100), (926.5, 0.5), (925.0, None)]
)
def test_uv_waits_only_as_long_as_its_prune_still_fits(
    home: Path, tmp_path: Path, budget: float, lock_wait: float | None
) -> None:
    # 26 files are deleted first, one second each; uv runs last.
    seen: list[tuple[float, str]] = []

    def run(argv: object, timeout: float, child: dict[str, str]) -> rg.CommandResult:
        seen.append((timeout, child["UV_LOCK_TIMEOUT"]))
        return rg.CommandResult(0, "", "")

    env = _env(home, Clock(), budget, which=lambda n: n if n == "uv" else None, run_command=run)
    report, _e, _f = _run(env, tmp_path)
    if lock_wait is None:
        assert seen == []
        assert report.unfinished_keys == ["uv"]
        return
    ((timeout, told),) = seen
    assert told == str(int(lock_wait))
    assert timeout == budget - 26  # everything that is left, and nothing past the limit


def test_the_limit_also_ends_a_long_walk_and_then_deletes_nothing(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    real = os.scandir

    def slow(path: object) -> object:
        clock.t += 1.0
        return real(path)  # type: ignore[call-overload]

    for d in range(40):
        _file(home / "AppData" / "Local" / "Temp" / "old0" / f"sub{d}" / "x")
    _age_dirs(home / "AppData" / "Local" / "Temp")
    before = _files(home)
    monkeypatch.setattr(os, "scandir", slow)
    report, entries, _f = _run(_env(home, clock, 20.0), tmp_path)
    monkeypatch.setattr(os, "scandir", real)
    assert "temp0" in report.unfinished_keys
    assert clock.t <= 22.0
    assert {Path(e["path"]) for e in entries if e["kind"] == "file"} == before - _files(home)


def test_the_task_limit_leaves_seven_minutes_after_the_run_stops_itself() -> None:
    from reclaim import autoclean_schedule

    text = Path(autoclean_schedule.__file__).read_text(encoding="utf-8")
    minutes = re.findall(r"<ExecutionTimeLimit>PT(\d+)M</ExecutionTimeLimit>", text)
    assert minutes == ["45"]
    assert int(minutes[0]) * 60 == rg.SCHEDULED_RUN_BUDGET_SECONDS + 7 * 60


# --- what the user and the next run are told ------------------------------------------------------


def test_the_state_file_may_name_every_item_a_run_can_produce() -> None:
    env = rg.RegenerableEnv.from_os_environment(PATTERNS)
    env.pytest_temp_mode = "delete"
    assert {p.key for p in rg._plan_all_items(env, apply=False)} == set(rg.ITEM_KEYS)


def _scheduled(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, budget: float
) -> tuple[int, list[tuple[tuple, dict]]]:
    toasts: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(rg, "SCHEDULED_RUN_BUDGET_SECONDS", budget)
    monkeypatch.setattr(service, "regenerable_clean_env", lambda _p: _env(home, Clock(), None))
    monkeypatch.setattr(rg, "DEFAULT_AUDIT_LOG_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr(
        "reclaim.notifications.send_autoclean_toast", lambda *a, **k: toasts.append((a, k))
    )
    config = tmp_path / "config.toml"
    config.write_text(
        "[exclusions]\nproject_names = ['zzexclproj']\n[autoclean]\nenabled = true\n",
        encoding="utf-8",
    )
    argv = ["auto-clean", "--apply", "--scheduled", "--notify", "--config", str(config)]
    return main(argv), toasts


def test_a_stopped_scheduled_run_says_so_and_the_next_sign_in_finishes_it_once(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def state() -> autoclean_state.AutoCleanState:
        return autoclean_state.read_state(
            autoclean_state.default_state_path(), known_tools=rg.ITEM_KEYS
        )

    code, toasts = _scheduled(home, tmp_path, monkeypatch, 22)
    assert code == 0
    assert toasts[0][1] == {"stopped": True}
    assert "chrome" in state().pending_tools
    assert "temp0" not in state().pending_tools
    assert len(_files(home)) == 4

    code, toasts = _scheduled(home, tmp_path, monkeypatch, 1)  # the retry is stopped as well
    assert code == 0
    assert toasts[0][1] == {"stopped": True}
    assert len(_files(home)) == 3
    assert state().pending_tools == frozenset()  # so the sign-in after that does nothing

    code, toasts = _scheduled(home, tmp_path, monkeypatch, 1000)
    assert (code, toasts, len(_files(home))) == (0, [], 3)


def test_the_digest_reports_the_stop_until_a_later_run_finishes_the_item(
    home: Path, tmp_path: Path
) -> None:
    _run(_env(home, Clock(), 22), tmp_path)
    log = tmp_path / "audit.jsonl"
    done = digest.clean_digest(log, NOW)
    assert done.unfinished >= 1
    assert "the clean reached its time limit first" in {s.reason for s in done.skipped}
    rg.run_regenerable_clean(
        _env(home, Clock(), None, now=lambda: NOW + 60), apply=True, audit_log_path=log
    )
    assert digest.clean_digest(log, NOW + 60).unfinished == 0


def test_the_toast_text_for_a_stopped_run() -> None:
    from reclaim.notifications import autoclean_toast_body, autoclean_toast_title

    assert autoclean_toast_title(5, 0, stopped=True).endswith("did not finish cleaning")
    body = autoclean_toast_body(2 * 1024**3, 71.0, 0, stopped=True)
    assert body == (
        "Freed 2.0 GB, C: now 71% used. Stopped at the time limit; "
        "the rest is left for the next clean."
    )
    assert "time limit" not in autoclean_toast_body(1, None)


def test_only_a_scheduled_apply_run_has_a_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[float | None] = []

    def stop(**kwargs: object) -> object:
        seen.append(kwargs["time_budget_seconds"])  # type: ignore[arg-type]
        raise service.RegenerableCleanBusyError("x")

    monkeypatch.setattr(service, "regenerable_clean_response", stop)
    config = tmp_path / "config.toml"
    config.write_text(
        "[exclusions]\nproject_names = ['a1']\n[autoclean]\nenabled = true\n",
        encoding="utf-8",
    )
    for extra in ([], ["--apply"], ["--scheduled"], ["--apply", "--scheduled"]):
        main(["auto-clean", *extra, "--config", str(config)])
    assert seen == [None, None, None, rg.SCHEDULED_RUN_BUDGET_SECONDS]
    assert exclusion_patterns(load_config(config)) == ["*a1*"]


# --- one read per folder, same decisions ----------------------------------------------------------


def _random_tree(root: Path, rng: random.Random) -> None:
    for i in range(12):
        top = root / f"t{i}"
        if rng.random() < 0.2:
            _file(top, rng.choice([1, 6.99, 7.01, 30]))
            continue
        for _ in range(rng.randint(1, 8)):
            parts = [f"d{rng.randint(0, 3)}" for _ in range(rng.randint(0, 3))]
            if rng.random() < 0.08:
                parts.append(rng.choice([".git", "node_modules", "zzexclproj"]))
            _file(top.joinpath(*parts, f"f{rng.randint(0, 9)}"), rng.choice([1, 8, 9, 30, 90]))
        _age_dirs(top, rng.choice([1, 8, 40, 40, 40]))


@pytest.mark.parametrize("seed", range(25))
def test_reading_less_never_changes_what_is_deleted(tmp_path: Path, seed: int) -> None:
    root = tmp_path / "Temp"
    root.mkdir()
    _random_tree(root, random.Random(42 + seed))  # noqa: S311
    env = _env(tmp_path, Clock(), None, temp_roots=(root,))

    # The rule as it was: every entry read in full, exclusions first.
    doomed, size = set(), 0
    for child in root.iterdir():
        if subtree_exclusion_match(child, PATTERNS) is not None:
            continue
        info = rg._scan_tree(str(child))
        if NOW - info.newest_mtime >= env.min_age_seconds and not info.guarded:
            doomed.add(child)
            size += info.size
    everything = set(root.rglob("*"))
    dry = rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=False)
    assert dry.bytes_removed == size
    rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=True)
    gone = everything - set(root.rglob("*"))
    assert {p for p in gone if p.parent == root} == doomed
    assert all(any(p == d or d in p.parents for d in doomed) for p in gone)


def test_a_young_tree_is_not_read_to_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Temp"
    for d in range(50):
        _file(root / "busy" / f"d{d}" / "f", 1)
    _age_dirs(root)
    listed: list[str] = []
    real = os.scandir
    env = _env(tmp_path, Clock(), None, temp_roots=(root,))
    monkeypatch.setattr(os, "scandir", lambda p: (listed.append(str(p)), real(p))[1])
    rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=False)
    # TEMP, the bounded first look, the whole exclusion walk, then two folders of the age walk
    assert len(listed) <= 1 + rg._FIRST_LOOK_FOLDERS + 51 + 2


@pytest.mark.parametrize("guard", [".git", "node_modules", ".venv", "pyvenv.cfg"])
def test_a_folder_that_holds_a_repository_is_left_without_reading_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guard: str
) -> None:
    root = tmp_path / "Temp"
    _file(root / "test-1a2b" / "repo" / guard / "x")
    for d in range(60):
        _file(root / "test-1a2b" / "repo" / "src" / f"d{d}" / "f")
    _age_dirs(root)
    before = _files(root)
    env = _env(tmp_path, Clock(), None, temp_roots=(root,))
    listed: list[str] = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: (listed.append(str(p)), real(p))[1])
    result = rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=True)
    monkeypatch.setattr(os, "scandir", real)
    assert len(listed) == 4  # TEMP, the entry, the repository, the guarded folder itself
    assert _files(root) == before
    assert "git repo / virtualenv / node_modules for review: test-1a2b" in result.detail


def test_an_excluded_name_beside_the_repository_is_still_reported_as_excluded(
    tmp_path: Path,
) -> None:
    root = tmp_path / "Temp"
    _file(root / "mixed" / ".git" / "x")
    _file(root / "mixed" / "zzexclproj" / "x")
    _age_dirs(root)
    env = _env(tmp_path, Clock(), None, temp_roots=(root,))
    result = rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=True)
    assert len(result.excluded) == 1
    assert len(_files(root)) == 2


def test_an_excluded_entry_is_not_listed_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Temp"
    _file(root / "zzexclproj" / ".git" / "x")
    env = _env(tmp_path, Clock(), None, temp_roots=(root,))
    listed: list[str] = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: (listed.append(str(p)), real(p))[1])
    rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=True)
    assert listed == [str(root)]


# --- what the independent review found ------------------------------------------------------------


@pytest.mark.parametrize("category", ["temp", "pytest"])
def test_an_old_file_copied_in_during_a_cut_run_is_never_deleted_by_the_next_one(
    tmp_path: Path, category: str
) -> None:
    # A copy keeps its source's date: the folder's new date is the only sign of it. The dates here
    # are the machine's own: with a pretended "now" far ahead, any folder touched today looks old.
    now = time.time()
    root = tmp_path / ("Temp" if category == "temp" else "pytest-of-someone")
    top = root / ("old" if category == "temp" else "pytest-3")
    for d in range(3):
        for i in range(3):
            _file(top / f"d{d}" / f"f{i}")
    for folder, _dirs, names in os.walk(top, topdown=False):
        for path in (*(Path(folder, n) for n in names), folder):
            os.utime(path, (now - 40 * DAY,) * 2)
    clock = Clock()
    real = rg._delete_one_file
    precious: list[Path] = []

    def slow(path: str, *args: object, **kw: object) -> object:
        clock.t += 1.0
        done = real(path, *args, **kw)  # type: ignore[arg-type]
        if not precious:  # the user copies an old document into the folder being emptied
            precious.append(Path(rg.to_display(path)).parent / "precious.txt")
            precious[0].write_bytes(b"mine")
            os.utime(precious[0], (now - 40 * DAY,) * 2)
        return done

    where: dict[str, object] = (
        {"temp_roots": (root,)}
        if category == "temp"
        else {"temp_roots": (), "pytest_temp_roots": (root,), "pytest_temp_mode": "delete"}
    )
    over = {"now": time.time, "has_open_handle": lambda _p: False, **where}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(rg, "_delete_one_file", slow)
        first, _e, _f = _run(_env(tmp_path, clock, 3.5, **over), tmp_path)
    key = "temp0" if category == "temp" else "pytest0"
    assert key in first.unfinished_keys
    if category == "pytest":
        detail = next(i.detail for i in first.items if i.key == key)
        assert "in use by a process" not in detail and "only partly removed" in detail
    left = _files(root)
    assert precious[0] in left and len(left) == 6
    _run(_env(tmp_path, Clock(), None, **over), tmp_path)
    assert _files(root) == left


def _uv_env(home: Path, clock: Clock, budget: float | None, run: object) -> rg.RegenerableEnv:
    which = lambda n: n if n == "uv" else None  # noqa: E731
    return _env(home, clock, budget, which=which, run_command=run, temp_roots=())


def test_a_prune_that_outlasts_the_limit_is_reported_as_a_stop_not_as_a_busy_lock(
    home: Path, tmp_path: Path
) -> None:
    clock = Clock()

    def run(_argv: object, timeout: float, _env: dict[str, str]) -> rg.CommandResult:
        clock.t += timeout
        return rg.CommandResult(-1, "", "timed out", timed_out=True)

    report, _e, footer = _run(_uv_env(home, clock, 2280.0, run), tmp_path)
    uv = next(i for i in report.items if i.key == "uv")
    assert uv.status == footer["items"]["uv"] == "stopped_time_limit"
    assert "lock" not in uv.detail
    assert "uv" in report.unfinished_keys


def test_measuring_a_cache_after_its_tool_gives_up_two_minutes_past_the_limit(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    cache = rg._tool_cache_root(
        _env(home, clock, None), next(t for t in rg.NATIVE_TOOLS if t.key == "uv")
    )
    for d in range(400):
        (cache / f"d{d}").mkdir()
    real = os.scandir

    def run(_argv: object, timeout: float, _env: dict[str, str]) -> rg.CommandResult:
        clock.t += timeout - 1

        def slow(path: object) -> object:
            clock.t += 1.0
            return real(path)  # type: ignore[call-overload]

        monkeypatch.setattr(os, "scandir", slow)
        return rg.CommandResult(0, "", "")

    report, _e, _f = _run(_uv_env(home, clock, 2280.0, run), tmp_path)
    uv = next(i for i in report.items if i.key == "uv")
    assert uv.status == "cleaned"  # it ran to its end; "nothing to clean" would be wrong
    assert uv.bytes_removed == 0 and "was not measured" in uv.detail
    assert clock.t < 2280.0 + rg._MEASURE_OVERRUN_SECONDS + 5


def test_a_tools_timeout_holds_even_while_its_child_keeps_the_output_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The shape of npm.cmd: a parent that starts a child, which outlives the parent's end.
    monkeypatch.setattr(rg, "refuse_real_side_effect_under_pytest", lambda _w: None)
    child = "import time; time.sleep(6)"
    parent = f"import subprocess,sys; subprocess.run([sys.executable, '-c', {child!r}])"
    started = time.monotonic()
    out = rg._run_command([sys.executable, "-c", parent], 1.0, dict(os.environ))
    assert out.timed_out
    assert time.monotonic() - started < 4.5


def test_a_tools_output_and_exit_code_are_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg, "refuse_real_side_effect_under_pytest", lambda _w: None)
    code = "import sys; print('one'); print('two', file=sys.stderr); sys.exit(3)"
    out = rg._run_command([sys.executable, "-c", code], 30.0, dict(os.environ))
    assert (out.returncode, out.stdout, out.stderr) == (3, "one\n", "two\n")
    missing = rg._run_command(["zz-no-such-tool"], 5.0, dict(os.environ))
    assert missing.returncode == -1 and "FileNotFoundError" in missing.stderr


def test_an_item_that_no_longer_exists_does_not_stay_pending_for_ever() -> None:
    now = autoclean_state.utc_now()
    left = autoclean_state.AutoCleanState(now, frozenset({"pytest0", "uv"}))
    retry = autoclean_state.decide_scheduled_run(left, now)
    after = autoclean_state.state_after_run(
        left, retry, [("uv", "skipped_in_use")], rg.ITEM_KEYS, now
    )
    assert after.pending_tools == {"uv"}
    full = autoclean_state.ScheduledRunPlan("full", None, "x")
    after = autoclean_state.state_after_run(left, full, [("uv", "cleaned")], rg.ITEM_KEYS, now)
    assert after.pending_tools == frozenset()


def test_the_first_look_never_goes_through_a_link(tmp_path: Path) -> None:
    # A repository behind a junction is not in this folder: following the link would read, and
    # judge by, a place the clean has no business in (it could be an excluded one).
    import _winapi

    elsewhere = tmp_path / "elsewhere"
    _file(elsewhere / "repo" / ".git" / "x")
    top = tmp_path / "Temp" / "old"
    _file(top / "f")
    _winapi.CreateJunction(str(elsewhere), str(top / "link"))
    assert rg._guarded_near_top(str(top), PATTERNS) is False
    listed: list[str] = []
    real = os.scandir
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "scandir", lambda p: (listed.append(str(p)), real(p))[1])
        rg._guarded_near_top(str(top), PATTERNS)
    assert len(listed) == 1 and "link" not in listed[0]
    assert (elsewhere / "repo" / ".git" / "x").exists()


@pytest.mark.parametrize(("age_days", "gone"), [(6.999, False), (7.001, True)])
def test_the_age_limit_is_the_same_after_reading_less(
    tmp_path: Path, age_days: float, gone: bool
) -> None:
    root = tmp_path / "Temp"
    _file(root / "a" / "f", age_days)
    _age_dirs(root)
    env = _env(tmp_path, Clock(), None, temp_roots=(root,))
    assert env.min_age_seconds == 7 * DAY
    rg._aged_children(root, env, "aged_temp", "temp0", "x", apply=True)
    assert (root / "a").exists() is not gone


@pytest.mark.parametrize(
    ("stderr", "status"),
    [
        ("error: failed to remove block file: connection timeout", "failed"),
        ("error: Timeout (1s) when waiting for lock on cache", "skipped_in_use"),
    ],
)
def test_only_a_lock_timeout_counts_as_in_use(
    home: Path, tmp_path: Path, stderr: str, status: str
) -> None:
    env = _uv_env(home, Clock(), None, lambda *_a: rg.CommandResult(2, "", stderr))
    report, _e, _f = _run(env, tmp_path)
    assert {i.key: i.status for i in report.items}["uv"] == status
