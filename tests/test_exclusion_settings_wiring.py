# ruff: noqa: F811 -- fixtures imported from another test file are named again as parameters
from __future__ import annotations

# ADR-0059: that each piece is really connected. Every test here fails when one line that connects
# them is taken out (planted faults of the review).
import asyncio
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_gates import BrokerGate
from test_exclusion_settings_api import (  # noqa: F401 -- fixtures
    URL,
    _add,
    _app,
    _excluded,
    _scan,
    disk,
)
from test_exclusion_settings_config import BASE, _config, _folder
from test_exclusion_settings_running_clean import _candidate, _old_files, _write_config
from test_mcp import _build_power_mode_state, _build_tree
from test_mcp_approval import _RULE, _click_when_pending, _delete_args, _selection

from reclaim import autoclean_schedule, cli, exclusion_guard, executor, regenerable
from reclaim import config as config_module
from reclaim.ai import cancel as analysis_cancel
from reclaim.api import ai_orchestration, exclusions, service
from reclaim.config import ConfigEditError, ExclusionChangeError, add_excluded_folder
from reclaim.mcp.server import build_mcp_server

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

KEPT = '[safety]\ndeny = ["D:/kept"]\n'


@pytest.fixture(autouse=True)
def _guarded_like_the_product(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(exclusion_guard.HERMETIC_ENV_VAR)
    status = autoclean_schedule.TaskStatus(registered=False, task_name="task")
    monkeypatch.setattr(service.autoclean_schedule, "query_task", lambda **_: status)


def _deny(folder: Path) -> str:
    return f'[safety]\ndeny = ["D:/kept", "{folder.as_posix()}"]\n'


def _env(tmp_path: Path, probe: object, **kwargs: object) -> regenerable.RegenerableEnv:
    kwargs.setdefault("which", lambda _name: None)
    kwargs.setdefault("excluded_patterns", ("D:/kept",))
    return regenerable.RegenerableEnv(
        home=tmp_path / "home",
        local_appdata=tmp_path / "local",
        temp_roots=(tmp_path / "temp",),
        crash_dump_roots=(),
        running_process_names=lambda: frozenset(),
        has_open_handle=probe,
        **kwargs,
    )


def _excluding_probe(config_path: Path, folder: Path) -> object:
    """An open-handle probe during which the folder is excluded, at the second file."""
    probed: list[str] = []

    def probe(path: str) -> bool:
        probed.append(path)
        if len(probed) == 2:
            _write_config(config_path, _deny(folder))
        return False

    return probe


def _after_first(monkeypatch: pytest.MonkeyPatch, owner: object, name: str, then: object) -> None:
    real = getattr(owner, name)
    done: list[int] = []

    def call(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)
        if not done:
            done.append(1)
            then()

    monkeypatch.setattr(owner, name, call)


# --- every clean is given the watch -----------------------------------------------------------


def test_the_weekly_clean_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT + "[autoclean]\nenabled = true\n")
    folder = tmp_path / "temp" / "old"
    files = _old_files(folder, 5)
    probe = _excluding_probe(config_path, folder)
    monkeypatch.setattr(
        service, "regenerable_clean_env", lambda p: _env(tmp_path, probe, excluded_patterns=p)
    )
    real = service.regenerable_clean_response
    monkeypatch.setattr(
        service,
        "regenerable_clean_response",
        lambda **kw: real(**kw, audit_log_path=tmp_path / "audit.jsonl"),
    )

    cli.main(["auto-clean", "--apply", "--config", str(config_path)])

    assert sum(f.exists() for f in files) == 4


def test_a_one_click_clean_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, config_path = _app(tmp_path)
    folder = tmp_path / "temp" / "old"
    files = _old_files(folder, 5)
    probe = _excluding_probe(config_path, folder)
    monkeypatch.setattr(service, "regenerable_clean_env", lambda _p: _env(tmp_path, probe))

    service.start_regenerable_clean(client.app.state.reclaim, audit_log_path=tmp_path / "a.jsonl")
    for _ in range(400):
        if service.get_regenerable_status().status != "running":
            break
        time.sleep(0.05)

    assert sum(f.exists() for f in files) == 4


def _two_files(tmp_path: Path) -> list[Path]:
    return [_old_files(tmp_path / "m" / n, 1)[0] for n in "ab"]


def _fake_recycle_bin(monkeypatch: pytest.MonkeyPatch, after_first: object = None) -> None:
    """Stands in for the Recycle Bin."""
    gone: list[str] = []

    def recycle(path: str) -> None:
        Path(path).unlink()
        gone.append(path)
        if len(gone) == 1 and after_first is not None:
            after_first()

    monkeypatch.setattr(executor.send2trash, "send2trash", recycle)


def test_a_dashboard_apply_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, config_path = _app(tmp_path, KEPT)
    state = client.app.state.reclaim
    files = _two_files(tmp_path)
    monkeypatch.setattr(service, "resolve_allowed_apply_roots", lambda _s: [tmp_path])
    _fake_recycle_bin(monkeypatch, lambda: _write_config(config_path, _deny(tmp_path / "m" / "b")))

    service.run_apply(state, [_candidate(f) for f in files], "recycle_bin", True, time.time())

    assert [f.exists() for f in files] == [False, True]


def test_a_dashboard_apply_sees_a_hand_edit_made_while_the_items_are_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, config_path = _app(tmp_path, KEPT)
    files = _two_files(tmp_path)
    (tmp_path / "db").mkdir(exist_ok=True)
    _fake_recycle_bin(monkeypatch)
    monkeypatch.setattr(service, "resolve_allowed_apply_roots", lambda _s: [tmp_path])

    def choose(_state: object, _request: object) -> tuple[list[object], str, bool]:
        chosen = [_candidate(f) for f in files]
        _write_config(config_path, _deny(tmp_path / "m" / "b"))  # no request reads it
        return chosen, "recycle_bin", True

    monkeypatch.setattr(service, "resolve_apply_selection", choose)

    assert client.post("/api/apply", json={"tier": "A", "dry_run": False}).status_code == 202

    assert [f.exists() for f in files] == [False, True]


def test_an_assistant_delete_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    state = _build_power_mode_state(tmp_path, config=config_module.load_config(config_path))
    state.config_path = config_path
    state.config_signature = config_module.config_signature(config_path)
    files = _two_files(tmp_path)
    monkeypatch.setattr(service, "resolve_allowed_apply_roots", lambda _s: [tmp_path])
    _after_first(
        monkeypatch,
        executor,
        "_atomic_move",
        lambda: _write_config(config_path, _deny(tmp_path / "m" / "b")),
    )

    service.mcp_execute_delete(state, [_candidate(f) for f in files])

    assert [f.exists() for f in files] == [False, True]


def test_reclaim_apply_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.toml"
    _write_config(config_path, KEPT)
    files = _two_files(tmp_path)
    db = tmp_path / "index.sqlite3"
    assert (
        cli.main(["scan", str(tmp_path / "m"), "--db", str(db), "--config", str(config_path)]) == 0
    )
    monkeypatch.setattr(cli, "generate_candidates", lambda *_a: [_candidate(f) for f in files])
    _fake_recycle_bin(monkeypatch, lambda: _write_config(config_path, _deny(tmp_path / "m" / "b")))

    cli.main(
        [
            "apply",
            str(tmp_path),
            "--apply",
            "--tier",
            "both",
            "--db",
            str(db),
            "--config",
            str(config_path),
            "--vault-dir",
            str(tmp_path / "vault"),
            "--manifest",
            str(tmp_path / "vault" / "m.jsonl"),
            "--mode-log",
            str(tmp_path / "mode.jsonl"),
        ]
    )

    assert [f.exists() for f in files] == [False, True]


# --- the assistant server ---------------------------------------------------------------------


def _assistant(tmp_path: Path) -> tuple[object, Path, dict[str, Path], str]:
    config_path = tmp_path / "config.toml"
    _write_config(
        config_path, KEPT + "[categories.dev_artifacts]\nenabled = true\nretention_days = 30\n"
    )
    paths = _build_tree(tmp_path / "tree")
    state = _build_power_mode_state(tmp_path, config=config_module.load_config(config_path))
    state.config_path = config_path
    state.config_signature = config_module.config_signature(config_path)
    service.run_scan(state, [tmp_path / "tree"], time.time())
    return state, config_path, paths, service.scan_id_for_state(state)


def _delete_through_the_tool(state: object, scan_id: str, check: object) -> object:
    digest, count = _selection(state, scan_id)
    assert count == 1
    gate = BrokerGate()
    server = build_mcp_server(state, approval_gate=gate)

    async def talk() -> object:
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            click = asyncio.create_task(_click_when_pending(gate, approve=True, check=check))
            result = await session.call_tool("delete", _delete_args(scan_id, digest))
            await click
            return result

    return asyncio.run(talk())


def test_the_assistant_looks_at_the_file_again_after_the_click(tmp_path: Path) -> None:
    state, config_path, paths, scan_id = _assistant(tmp_path)

    result = _delete_through_the_tool(
        state, scan_id, lambda: _write_config(config_path, "not toml [")
    )

    assert result.isError and "cannot use its settings file" in str(result.content)
    assert paths["node_modules_dir"].exists()


def test_the_assistant_watches_from_before_it_selects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, _, paths, scan_id = _assistant(tmp_path)
    real = service.select_candidates_for_selector
    clicked = threading.Event()

    def select(*args: object, **kwargs: object) -> object:
        chosen = real(*args, **kwargs)
        if clicked.is_set():  # the selection that is about to be deleted
            service.add_exclusion(state, str(paths["node_modules_dir"].parent))
        return chosen

    monkeypatch.setattr(service, "select_candidates_for_selector", select)

    _delete_through_the_tool(state, scan_id, clicked.set)

    assert paths["node_modules_dir"].exists()
    assert state.config.safety.deny[-1] == paths["node_modules_dir"].parent.as_posix()
    assert _RULE  # the selection above is the one of the approval tests


# --- what is stopped, dropped and refused -----------------------------------------------------


def test_a_running_warm_up_is_cancelled_and_waited_for(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    state.candidates_warm_status = state.candidates_warm_status.__class__(status="computing")

    def stops_when_asked(_seconds: float) -> None:
        assert state.candidates_warm_cancel_event.is_set()
        state.candidates_warm_status = state.candidates_warm_status.__class__(status="cancelled")

    # only this module's: the wait for the lock of config.toml sleeps too, before the cancel
    own_time = SimpleNamespace(**{**vars(exclusions.time), "sleep": stops_when_asked})
    monkeypatch.setattr(exclusions, "time", own_time)

    assert _add(client, disk / "secret-proj")["notes"] == []
    assert state.candidates_warm_status.status == "cancelled"


def test_cached_candidates_of_the_old_list_are_dropped(
    tmp_path: Path,
    disk: Path,
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    _scan(client, disk)
    assert client.post("/api/candidates/warm").status_code == 202
    assert state.candidates_cache is not None

    _add(client, disk / "secret-proj")

    assert (state.candidates_cache, state.candidates_clusters_cache) == (None, None)
    assert (state.candidates_cache_generation, state.candidates_cache_key) == (None, None)


def test_other_requests_wait_until_the_new_list_is_in_use(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    current: list[bool] = []
    real = exclusions._drop_computed

    def drop(s: object) -> bool:
        current.append(exclusions.is_current(state))
        return real(s)

    monkeypatch.setattr(exclusions, "_drop_computed", drop)

    _add(client, disk / "secret-proj")

    assert current == [False]
    assert exclusions.is_current(state)


@pytest.mark.parametrize("route", sorted(exclusions._INDEX_ROUTES))
def test_no_view_of_the_index_is_shown_while_rows_are_left_to_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    client, _ = _app(tmp_path)
    client.app.state.reclaim.collapse_pending = True
    monkeypatch.setattr(exclusions, "_collapse", lambda _s: False)

    response = client.get(route)

    assert (response.status_code, response.json()["detail"]) == (409, exclusions.TIDYING)


def test_the_list_of_views_is_the_one_that_was_looked_at() -> None:
    assert {
        "/api/summary",
        "/api/treemap",
        "/api/candidates",
        "/api/duplicate-clusters/review",
        "/api/clean/one-click-summary",
    } == exclusions._INDEX_ROUTES


def test_an_analysis_that_ends_after_the_change_keeps_no_result(
    tmp_path: Path,
    disk: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = _app(tmp_path)
    state = client.app.state.reclaim
    _scan(client, disk)

    def finishes_anyway(**_kwargs: object) -> object:
        state.ai_cancel_event.set()  # the change lands after the last file was read
        return SimpleNamespace(
            clusters=["old"], tracks_run=[], tracks_skipped=[], files_considered={}
        )

    monkeypatch.setattr(ai_orchestration, "run_ai_analysis", finishes_anyway)

    service.run_ai_analysis(state, state.scan_generation, time.time())

    assert (state.ai_status.status, state.ai_clusters) == ("failed", [])


def test_the_readers_stop_when_asked() -> None:
    event = threading.Event()
    event.set()

    analysis_cancel.stop_if_asked()
    with analysis_cancel.cancelled_by(event), pytest.raises(analysis_cancel.AnalysisCancelled):
        analysis_cancel.stop_if_asked()


def test_the_warm_up_at_start_reads_the_file_again(tmp_path: Path) -> None:
    client, config_path = _app(tmp_path)
    state = client.app.state.reclaim
    _write_config(config_path, KEPT.replace('"D:/kept"', '"D:/kept", "D:/new"'))

    service._startup_warm_tick(state)

    assert _excluded(client, Path("D:/new"))


# --- the tool cache cleaner -------------------------------------------------------------------


def test_no_tool_command_is_started_after_the_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[object] = []
    stop: list[str] = []
    env = _env(
        tmp_path,
        lambda _p: False,
        which=lambda name: f"{name}.exe",
        run_command=lambda *a: commands.append(a),
        exclusions_stop=lambda: stop[0] if stop else None,
    )
    spec = next(s for s in regenerable.NATIVE_TOOLS if s.key == "uv")
    regenerable._tool_cache_root(env, spec).mkdir(parents=True)
    real = regenerable.dir_size_bytes

    def measure(*args: object) -> int:  # the change lands after the cache was measured
        size = real(*args)
        stop.append("added")
        return size

    monkeypatch.setattr(regenerable, "dir_size_bytes", measure)

    report = regenerable.run_regenerable_clean(
        env, apply=True, audit_log_path=None, only_keys=frozenset({"uv"})
    )

    assert commands == []
    assert [i.status for i in report.items] == ["stopped_exclusions_changed"]


def test_no_folder_is_removed_after_the_change(tmp_path: Path) -> None:
    folder = tmp_path / "temp" / "old"
    files = _old_files(folder, 2)
    env = _env(
        tmp_path,
        lambda _p: False,
        exclusions_stop=lambda: None if any(f.exists() for f in files) else "added",
    )

    regenerable.run_regenerable_clean(env, apply=True, audit_log_path=None)

    assert folder.is_dir()


# --- the write itself -------------------------------------------------------------------------


def test_a_write_that_changed_more_than_asked_is_not_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path)
    real = config_module.append_string
    monkeypatch.setattr(
        config_module, "append_string", lambda *a: real(*a) + "[autoclean]\nenabled = true\n"
    )

    with pytest.raises(ConfigEditError, match="could not be updated safely"):
        add_excluded_folder(config_path, str(_folder(tmp_path)))

    assert config_path.read_bytes() == BASE.encode()


def test_a_folder_that_leads_to_the_network_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path)
    monkeypatch.setattr(config_module, "real_locations", lambda _f: ["//server/share/x"])

    with pytest.raises(ExclusionChangeError, match="leads to a network folder"):
        add_excluded_folder(config_path, str(_folder(tmp_path)))

    assert config_path.read_bytes() == BASE.encode()
    assert URL
