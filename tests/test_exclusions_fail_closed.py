from __future__ import annotations

# ADR-0054: nothing may walk, list or stat the disk while the exclusion list is empty or was never
# loaded. These tests ENUMERATE the entry points instead of naming them, so a new command, script
# or folder-listing function that forgets the guard fails here without anyone editing this file.
import argparse
import ast
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from reclaim import cli, dirlist, exclusion_guard, growth, tray, tray_sources
from reclaim.agent_artifacts import AgentEnv
from reclaim.api import service
from reclaim.config import Config, exclusion_patterns, load_config
from reclaim.exclusion_guard import (
    HERMETIC_ENV_VAR,
    ExclusionsNotLoadedError,
    require_exclusions,
    require_loaded,
)
from reclaim.executor import rmtree_reparse_point_safe
from reclaim.index import ScanIndex
from reclaim.index_prune import prune_dead_rows
from reclaim.regenerable import RegenerableEnv, _scan_tree, dir_size_bytes, run_regenerable_clean
from reclaim.safety import SafetyValidator
from reclaim.scanner import GitRepoCache, aggregate_tree, count_entries_fast, scan_tree

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
REFUSAL = "Nothing was read or changed"


@pytest.fixture
def armed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The product as a user (or a stray script) runs it: no hermetic flag, nothing loaded yet."""
    monkeypatch.delenv(HERMETIC_ENV_VAR)
    monkeypatch.setattr(exclusion_guard, "_loaded", False)


@pytest.fixture
def listings(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> list[str]:
    """Every folder listing attempted, by any of the primitives the product uses."""
    seen: list[str] = []
    scratch = str(tmp_path_factory.getbasetemp()).casefold().replace("\\", "/")

    def spy(name: str, real: Callable[..., object]) -> Callable[..., object]:
        def inner(path: object = ".", *args: object, **kwargs: object) -> object:
            seen.append(f"{name}({path})")
            # A guard that stops working must fail the test, not list the machine it runs on.
            shown = str(path).casefold().replace("\\", "/")
            assert scratch in shown or not Path(str(path)).is_absolute(), f"would list {path}"
            return real(path, *args, **kwargs)

        return inner

    monkeypatch.setattr(os, "scandir", spy("scandir", os.scandir))
    monkeypatch.setattr(os, "listdir", spy("listdir", os.listdir))
    monkeypatch.setattr(os, "walk", spy("walk", os.walk))
    return seen


# --- the rule itself ---------------------------------------------------------------------------


@pytest.mark.parametrize("patterns", [[], [""], ["  "], ["*"], ["**"], ["", "*"]])
def test_an_empty_or_meaningless_list_is_refused(armed: None, patterns: list[str]) -> None:
    with pytest.raises(ExclusionsNotLoadedError):
        require_exclusions(patterns, "test")
    with pytest.raises(ExclusionsNotLoadedError):
        require_loaded("test")  # a refused list never counts as loaded


def test_one_real_name_is_enough_and_unlocks_the_low_level_helpers(armed: None) -> None:
    require_exclusions(["*zzexclproj*"], "test")
    require_loaded("test")


def test_the_hermetic_flag_is_ignored_outside_pytest(
    armed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HERMETIC_ENV_VAR, "1")
    require_exclusions([], "test")
    monkeypatch.setattr(exclusion_guard, "running_under_pytest", lambda: False)
    with pytest.raises(ExclusionsNotLoadedError):
        require_exclusions([], "test")
    monkeypatch.setenv(HERMETIC_ENV_VAR, "yes")
    with pytest.raises(ExclusionsNotLoadedError):
        require_exclusions([], "test")


# --- library entry points ----------------------------------------------------------------------


def _empty_env(root: Path) -> RegenerableEnv:
    return RegenerableEnv(
        home=root, local_appdata=root, temp_roots=(root,), crash_dump_roots=(root,)
    )


def _agent_env(root: Path) -> AgentEnv:
    return AgentEnv(
        procs=None,  # type: ignore[arg-type] -- refused before it is looked at
        now=0.0,
        exclusion_match=lambda _p, _d: None,
        pattern_match=lambda _p: None,
        builtin_block=lambda _p: None,
        vault_dir=root,
        claude_projects_dir=root,
        temp_claude_dir=root,
    )


LIBRARY: dict[str, Callable[[Path, ScanIndex], object]] = {
    "SafetyValidator": lambda _r, _i: SafetyValidator(Config()),
    "scan_tree": lambda r, i: scan_tree(r, i),
    "count_entries_fast": lambda r, _i: count_entries_fast(r),
    "aggregate_tree": lambda r, _i: aggregate_tree(r),
    "GitRepoCache": lambda _r, _i: GitRepoCache(),
    "list_directory": lambda r, _i: dirlist.list_directory("\\\\?\\" + str(r)),
    "prune_dead_rows": lambda _r, i: prune_dead_rows(i),
    "from_os_environment": lambda _r, _i: RegenerableEnv.from_os_environment(()),
    "regenerable_clean_env": lambda _r, _i: service.regenerable_clean_env(()),
    "run_regenerable_clean": lambda r, _i: run_regenerable_clean(_empty_env(r), apply=False),
    # what the timing script of 26 Dec called directly
    "_scan_tree": lambda r, _i: _scan_tree(str(r)),
    "dir_size_bytes": lambda r, _i: dir_size_bytes(r),
    "growth.Walker": lambda _r, _i: growth.Walker(
        growth.make_default_lister(), growth.Budget(1.0, 10, time.monotonic), []
    ),
    "AgentEnv": lambda r, _i: _agent_env(r),
    "rmtree": lambda r, _i: rmtree_reparse_point_safe(str(r)),
}


@pytest.mark.parametrize("name", sorted(LIBRARY))
def test_library_entry_points_refuse_before_listing_anything(
    armed: None, listings: list[str], tmp_path: Path, name: str
) -> None:
    (tmp_path / "zzexclproj").mkdir()
    with ScanIndex(tmp_path / "i.sqlite3") as index:
        listings.clear()
        with pytest.raises(ExclusionsNotLoadedError):
            LIBRARY[name](tmp_path, index)
    assert listings == []


_LISTING_ATTRS = {"scandir", "walk", "rglob", "iterdir", "listdir", "glob"}
# Functions that list a folder without calling the guard themselves, each with the reason.
_REVIEWED = {
    "deletion_manifest.py::rotate": "lists only the product's own manifest folder",
    "relocate.py::journals": "lists only the product's own move-journal folder",
    "growth.py::make_default_lister": "only used by growth.Walker, whose constructor refuses",
    "safety.py::subtree_exclusion_match": "IS the exclusion check; no patterns, no listing",
    "scanner.py::_list_directory_or_none": "one call to dirlist.list_directory, which refuses",
}


def _functions(tree: ast.Module) -> Iterator[tuple[str, ast.FunctionDef]]:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, ast.FunctionDef):
                    yield f"{node.name}.{member.name}", member


def _called(node: ast.AST) -> set[str]:
    out = set()
    for call in (n for n in ast.walk(node) if isinstance(n, ast.Call)):
        if isinstance(call.func, ast.Name):
            out.add(call.func.id)
        elif isinstance(call.func, ast.Attribute):
            out.add("." + call.func.attr)
    return out


def test_every_product_function_that_lists_a_folder_calls_the_guard() -> None:
    src = REPO / "src" / "reclaim"
    bare = set()
    found = 0
    for path in sorted(src.rglob("*.py")):
        for name, node in _functions(ast.parse(path.read_text(encoding="utf-8"))):
            calls = _called(node)
            if not calls & ({f".{a}" for a in _LISTING_ATTRS} | {"scandir", "list_directory"}):
                continue
            found += 1
            if not calls & {"require_exclusions", "require_loaded"}:
                bare.add(f"{path.relative_to(src).as_posix()}::{name}")
    assert found >= 35  # the enumeration itself still finds them
    assert bare == set(_REVIEWED)


# --- commands ----------------------------------------------------------------------------------


def _leaf_commands(
    parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], argparse.ArgumentParser]]:
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        yield prefix, parser
        return
    for action in subs:
        for name, sub in action.choices.items():
            yield from _leaf_commands(sub, (*prefix, name))


def _required_values(parser: argparse.ArgumentParser, folder: Path) -> list[str]:
    out: list[str] = []
    for action in parser._actions:
        needed = action.required if action.option_strings else action.nargs not in ("?", "*")
        if not needed or isinstance(action, argparse._HelpAction):
            continue
        value = str(next(iter(action.choices))) if action.choices else str(folder)
        out += [*action.option_strings[:1], value]
    return out


COMMANDS = {" ".join(words): words for words, _ in _leaf_commands(cli._build_parser()) if words}
# The installer's hook: reads config.toml and Task Scheduler, never a folder (its two siblings are
# flags: `auto-clean --reconcile-task`, `check-disk-space --reconcile-task`).
RECONCILE = "growth reconcile-task"
GATED = {
    k: w
    for k, w in COMMANDS.items()
    if w[0] not in cli.COMMANDS_WITHOUT_EXCLUSIONS and k != RECONCILE
}


def test_the_only_ungated_command_is_mode() -> None:
    assert {"mode"} == cli.COMMANDS_WITHOUT_EXCLUSIONS
    assert {"scan", "apply", "auto-clean", "purge", "recover", "undo", "serve"} <= set(GATED)
    assert len(GATED) >= 20


@pytest.mark.parametrize("config_text", [None, "", "[exclusions]\nproject_names = []\n"])
@pytest.mark.parametrize("command", sorted(GATED))
def test_every_command_refuses_without_an_exclusion_list(
    armed: None,
    listings: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    command: str,
    config_text: str | None,
) -> None:
    config = tmp_path / "config.toml"
    if config_text is not None:
        config.write_text(config_text, encoding="utf-8")
    # `_build_parser` bound the default path at import: point both readers at this test's file.
    monkeypatch.setattr(cli, "_DEFAULT_CONFIG_PATH", config)
    monkeypatch.setattr(cli, "default_config_path", lambda: config)
    monkeypatch.setattr("reclaim.relocate_cli.default_config_path", lambda: config)
    monkeypatch.chdir(tmp_path)
    # If the gate ever fails, no command body may run: it would do its work on this machine.
    for name in [n for n in vars(cli) if n.startswith("_run_")]:
        monkeypatch.setattr(
            cli, name, lambda *_a, **_k: pytest.fail("the command body was reached")
        )
    parser = dict(_leaf_commands(cli._build_parser()))[GATED[command]]
    listings.clear()

    code = cli.main([*GATED[command], *_required_values(parser, tmp_path)])

    captured = capsys.readouterr()
    assert code == 1, captured
    assert REFUSAL in captured.err
    assert "project_names" in captured.err  # says how to fix it
    assert listings == []


@pytest.mark.parametrize(
    "argv",
    [
        ["growth", "reconcile-task"],
        ["auto-clean", "--reconcile-task"],
        ["check-disk-space", "--reconcile-task"],
    ],
    ids=lambda a: a[0],
)
def test_the_task_hooks_run_without_a_list_and_look_at_no_folder(
    armed: None,
    listings: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    argv: list[str],
) -> None:
    monkeypatch.setattr(cli, "assert_not_elevated", lambda: None)
    monkeypatch.setattr(
        "reclaim.growth_schedule.default_diagnostic_log_path", lambda: tmp_path / "d.log"
    )
    config = tmp_path / "config.toml"
    config.write_text("", encoding="utf-8")
    listings.clear()

    assert cli.main([argv[0], "--config", str(config), *argv[1:]]) == 0

    captured = capsys.readouterr()
    assert REFUSAL not in captured.err
    # A source run has no exe to schedule: the hook itself was reached and said so.
    assert "nothing to do" in captured.out + captured.err
    assert listings == []


def test_a_command_with_no_config_option_refuses_a_broken_config(
    armed: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("this is not toml", encoding="utf-8")
    monkeypatch.setattr(cli, "default_config_path", lambda: config)
    assert cli.main(["recover", "--manifest", str(tmp_path / "m.jsonl")]) == 1
    assert "config.toml is invalid" in capsys.readouterr().err


def test_a_command_runs_once_the_list_has_a_name(
    armed: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "tree").mkdir()
    config = tmp_path / "config.toml"
    config.write_text('[exclusions]\nproject_names = ["zzexclproj"]\n', encoding="utf-8")
    argv = ["scan", str(tmp_path / "tree"), "--db", str(tmp_path / "i.db"), "--config", str(config)]
    assert cli.main(argv) == 0, capsys.readouterr()


@pytest.mark.parametrize("config_text", [None, "", "[exclusions]\nproject_names = []\n", "x = ["])
def test_the_tray_refuses_without_an_exclusion_list(
    armed: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    config_text: str | None,
) -> None:
    if config_text is not None:
        (tmp_path / tray_sources.CONFIG_NAME).write_text(config_text, encoding="utf-8")
    monkeypatch.setattr(tray, "data_root", lambda: tmp_path)
    monkeypatch.setitem(sys.modules, "reclaim.tray_win32", None)  # reaching the UI is a failure
    assert tray.main([]) == 1
    assert REFUSAL in capsys.readouterr().err


@pytest.mark.parametrize("rel", ["packaging/config.default.toml", "config.example.toml"])
def test_the_shipped_config_starts_with_a_list(rel: str) -> None:
    patterns = exclusion_patterns(load_config(REPO / rel))
    assert patterns == ["*.ssh*", "*.gnupg*"]
    assert exclusion_guard.names_in_config(REPO / rel) == [".ssh", ".gnupg"]


# --- index pruning now leaves excluded folders alone ----------------------------------------------


def test_index_prune_never_probes_an_excluded_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from reclaim import index_prune

    tree = tmp_path / "tree"
    for folder in ("zzexclproj/sub", "plain"):
        (tree / folder).mkdir(parents=True)
        (tree / folder / "f.txt").write_text("x", encoding="utf-8")
    with ScanIndex(tmp_path / "i.sqlite3") as index:
        scan_tree(tree, index)
        shutil.rmtree(tree / "plain")
        shutil.rmtree(tree / "zzexclproj" / "sub")
        probed: list[str] = []
        real = index_prune._probe_dir
        monkeypatch.setattr(
            index_prune, "_entry_confirmed_missing", lambda p: probed.append(p) or True
        )
        report = prune_dead_rows(
            index,
            apply=True,
            deep=True,
            probe_dir=lambda p: (probed.append(p), real(p))[1],
            excluded_patterns=["*zzexclproj*"],
        )
        left = {Path(row[0]).name for row in index.page_rows_after("", limit=100, prefix=None)}
    assert report.dead_rows == 2  # plain/ and plain/f.txt
    assert report.excluded_rows_kept == 3  # zzexclproj, sub, f.txt
    assert not [p for p in probed if "zzexclproj" in p]
    assert {"zzexclproj", "sub"} <= left


# --- operator tools ----------------------------------------------------------------------------

_FS_CALLS = _LISTING_ATTRS | {
    "stat", "lstat", "getsize", "getmtime", "disk_usage", "rmtree", "copytree",
}  # fmt: skip


def _tracked(*patterns: str) -> list[str]:
    done = subprocess.run(  # noqa: S603 -- fixed argv
        [  # noqa: S607 -- git from PATH
            "git",
            "-C",
            str(REPO),
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            *patterns,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return [f for f in done.stdout.splitlines() if not f.startswith("tests/")]


def _main_block(tree: ast.Module) -> ast.If | None:
    for node in tree.body:
        if isinstance(node, ast.If) and "'__name__'" in ast.dump(node.test):
            return node
    return None


def _operator_tools() -> dict[str, ast.If]:
    """Every runnable .py outside tests/ and the product that touches files or uses the product."""
    out = {}
    for rel in _tracked("*.py"):
        if rel.startswith("src/"):
            continue
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        block = _main_block(tree)
        if block is None:
            continue
        uses_product = any(
            isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "reclaim"
            for n in ast.walk(tree)
        )
        if uses_product or _called(tree) & {f".{a}" for a in _FS_CALLS}:
            out[rel] = block
    return out


TOOLS = _operator_tools()
# entry_point.py only hands over to cli.main / tray.main, which are gated and tested above.
# detached_job.py is deployed as a single file and carries its own copy (tested below).
_OWN_GATE = {"packaging/entry_point.py", "packaging/detached_job.py"}


def test_the_enumeration_finds_the_tools() -> None:
    assert len(TOOLS) >= 23
    assert set(TOOLS) >= _OWN_GATE


@pytest.mark.parametrize("rel", sorted(set(TOOLS) - _OWN_GATE))
def test_every_operator_tool_calls_the_guard_before_anything_else(rel: str) -> None:
    calls = [
        ast.unparse(n)
        for n in TOOLS[rel].body
        if not isinstance(n, ast.Import | ast.ImportFrom)
        and not ast.unparse(n).startswith("sys.path.insert(")
    ]
    assert calls[0] == "require_ready(*sys.argv[1:])"


def test_every_operator_tool_refuses_to_run_with_an_empty_list(tmp_path: Path) -> None:
    """Starts each tool from a copy of the tree whose list was emptied. The copy's work is cut
    off right after the guard, so a guard that stops working cannot touch this machine."""
    for rel in _tracked("scripts/*.py", "evals/*.py", "packaging/*.py"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        source = (REPO / rel).read_text(encoding="utf-8")
        call = "    require_ready(*sys.argv[1:])\n"
        if rel in TOOLS and rel not in _OWN_GATE:
            assert source.count(call) == 1, rel
            source = source.replace(
                call, f"{call}    raise SystemExit('the guard let it through')\n"
            )
        target.write_text(source, encoding="utf-8")
    guard = tmp_path / "scripts" / "hard_exclusion.py"
    text = guard.read_text(encoding="utf-8")
    text, n = re.subn(
        r"^(EXCLUDED_(?:PREFIXES|NAMES): tuple\[str, \.\.\.\] = )\(.*\)$", r"\1()", text, flags=re.M
    )
    assert n == 2
    guard.write_text(text, encoding="utf-8")
    # As on a machine without the optional extras: the guard has to answer there as well.
    (tmp_path / "PIL").mkdir()
    (tmp_path / "PIL" / "__init__.py").write_text("raise ModuleNotFoundError('PIL')\n")
    path = os.pathsep.join(str(p) for p in (REPO / "src", tmp_path / "evals", tmp_path))
    running = {
        rel: subprocess.Popen(  # noqa: S603 -- this repo's own tools
            [sys.executable, str(tmp_path / rel), "--help"],
            cwd=tmp_path,
            env={**os.environ, "PYTHONPATH": path},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for rel in sorted(set(TOOLS) - _OWN_GATE)
    }
    bad = {}
    for rel, proc in running.items():
        output, _ = proc.communicate(timeout=120)
        if proc.returncode == 0 or "hard-exclusion list is empty" not in output:
            bad[rel] = output[-400:]
    assert bad == {}


@pytest.fixture
def hard_exclusion(monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import hard_exclusion

    return hard_exclusion


@pytest.mark.parametrize(
    "argument",
    [
        r"C:\x\intent-router\data",
        "--root=D:/y/fr-en-wt-eval",
        r"C:\backup-fr-en-transformer-2026",
        r"C:\x\INTENT~1\y",
        r"C:\x\IN3F2A~1",
        "C:=20,D:/shipdoc-extract",
    ],
)
def test_a_tool_refuses_an_argument_inside_an_excluded_project(
    hard_exclusion: object, argument: str
) -> None:
    with pytest.raises(hard_exclusion.ExcludedPathError):  # type: ignore[attr-defined]
        hard_exclusion.require_ready("ok", argument)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "argument", [r"C:\Users\RUNNER~1\AppData\Local\Temp", r"D:\reclaim-build", "--seconds=5", ""]
)
def test_a_tool_accepts_ordinary_arguments(hard_exclusion: object, argument: str) -> None:
    hard_exclusion.require_ready(argument)  # type: ignore[attr-defined]


def test_the_three_copies_of_the_hard_exclusion_list_are_equal(hard_exclusion: object) -> None:
    job = (REPO / "packaging" / "detached_job.py").read_text(encoding="utf-8")
    ps1 = (SCRIPTS / "exclusion_guard.ps1").read_text(encoding="utf-8")
    for python_name, ps_name in (
        ("EXCLUDED_PREFIXES", "ExcludedPrefixes"),
        ("EXCLUDED_NAMES", "ExcludedNames"),
    ):
        expected = getattr(hard_exclusion, python_name)
        found = re.search(rf"^{python_name} = (\(.*\))$", job, re.M)
        assert found is not None
        assert ast.literal_eval(found[1]) == expected
        listed = re.search(rf"^\${ps_name} = @\((.*)\)", ps1, re.M)
        assert listed is not None
        assert tuple(re.findall(r"'([^']+)'", listed[1])) == expected


def test_the_job_runner_refuses_excluded_paths_and_an_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(REPO / "packaging"))
    import detached_job

    assert detached_job.excluded_problems([r"C:\py.exe", r"D:\reclaim-build\out"]) == []
    for hit in (r"D:\x\fr-en-wt-1\y", "--in=C:/intent-router", "backup-shipdoc-extract-9"):
        assert detached_job.excluded_problems([hit]), hit
    spec = {
        "command": ["x"], "cwd": r"C:\a\intent-router", "cleanup": [], "disk_floors": {},
        "start_ram_gb": 8.0, "abort_ram_gb": 2.0, "wait_max_min": 5, "gate_seconds": 1,
        "sample_seconds": 1, "limit_hours": 1,
    }  # fmt: skip
    errors = detached_job.validate_spec(spec, Path("D:/j"), Path("D:/c"))
    assert any("protected project" in e for e in errors)
    monkeypatch.setattr(detached_job, "EXCLUDED_PREFIXES", ())
    errors = detached_job.validate_spec({**spec, "cwd": "C:\\a"}, Path("D:/j"), Path("D:/c"))
    assert any("list is empty" in e for e in errors)


# One table for the three guards: they are separate programs, so equal lists are not enough.
_GUARD_TABLE = {
    r"C:\zz\fr-en-wt-1": True, r"C:\zz\FR_EN_x\y": True, r"C:\zz\fr en x": True,
    r"C:\zz\fr-en": True, r"C:\zz\my-fr_en\x": True, r"C:\zz\Intent Router v2": True,
    r"C:\zz\intent_router.pdf": True, r"C:\zz\backup-shipdoc-extract-9": True,
    r"C:\zz\INTENT~1": True, r"C:\zz\SHIPDO~1\x": True, r"C:\zz\IN3F2A~1": True,
    r"C:\zz\FR_EN~1": True, r"C:\zz\french-notes": False, r"C:\zz\RUNNER~1\x": False,
    r"C:\zz\intent": False, r"C:\Program Files\Tool x": False, r"C:\zz\fr-english": False,
}  # fmt: skip


def test_the_three_guards_give_the_same_answers(
    hard_exclusion: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(REPO / "packaging"))
    import detached_job

    def refused(path: str) -> bool:
        try:
            hard_exclusion.require_ready(path)  # type: ignore[attr-defined]
        except hard_exclusion.ExcludedPathError:  # type: ignore[attr-defined]
            return True
        return False

    assert {p: refused(p) for p in _GUARD_TABLE} == _GUARD_TABLE
    assert {p: bool(detached_job.excluded_problems([p])) for p in _GUARD_TABLE} == _GUARD_TABLE
    if sys.platform != "win32":
        return
    quoted = ",".join(f"'{p}'" for p in _GUARD_TABLE)
    script = (
        f". '{SCRIPTS / 'exclusion_guard.ps1'}'; foreach ($p in @({quoted})) "
        "{ try { Assert-NotExcluded $p; 'False' } catch { 'True' } }"
    )
    out = subprocess.run(  # noqa: S603 -- fixed command
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],  # noqa: S607
        capture_output=True, text=True, check=True, cwd=REPO,
    )  # fmt: skip
    assert dict(zip(_GUARD_TABLE, out.stdout.split(), strict=True)) == {
        p: str(r) for p, r in _GUARD_TABLE.items()
    }


_LOOKS = re.compile(
    r"\b(?:Test-Path|(?:Get|New|Set|Copy|Move|Remove|Rename)-Item\w*|Get-Content|Set-Content"
    r"|Get-Acl|Get-FileHash|Set-Location|Push-Location|ls|dir|gci|gi)\b"
    r"|\[(?:System\.)?IO\.",
    re.IGNORECASE,
)


def test_the_smoke_suite_asks_the_guard_about_both_its_folders() -> None:
    text = (REPO / "packaging/smoke/run_frozen_smoke_suite.ps1").read_text(encoding="utf-8")
    assert "\nAssert-NotExcluded $InstallPath, $OutDir\n" in text


def test_every_powershell_tool_that_lists_files_calls_the_guard_first() -> None:
    checked = []
    for rel in _tracked("*.ps1"):
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        code = re.sub(r"<#.*?#>", "", text, flags=re.S)
        code = "\n".join(ln for ln in code.splitlines() if not ln.lstrip().startswith("#"))
        first = re.search(r"\b(?:Get-ChildItem|Resolve-Path)\b", code)
        if first is None or rel == "scripts/exclusion_guard.ps1":
            continue
        guard = code.find("\nAssert-NotExcluded ")
        assert 0 <= guard < first.start(), rel
        # Asking whether a path is there looks at it too. A script may read its own repository.
        looks = [
            ln.strip()
            for ln in code[:guard].splitlines()
            if _LOOKS.search(ln) and "$PSScriptRoot" not in ln
        ]
        assert looks == [], rel
        checked.append(rel)
    # By name: with a mere count, one could drop out without anybody noticing.
    assert sorted(checked) == [
        "packaging/build_installer.ps1",
        "packaging/smoke/ac3_login_diagnostic.ps1",
        "packaging/smoke/run_frozen_smoke_suite.ps1",
        "packaging/test_packaged_safe_mode.ps1",
        "packaging/test_packaged_serve.ps1",
        "scripts/relocate_dir.ps1",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
@pytest.mark.parametrize(
    ("source", "refused"),
    [(r"C:\zz\intent-router\x", True), (r"C:\zz\INTENT~1", True), (r"C:\zz-none\x", False)],
)
def test_relocate_dir_refuses_an_excluded_source(source: str, refused: bool) -> None:
    done = subprocess.run(  # noqa: S603 -- fixed argv
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",  # noqa: S607
         str(SCRIPTS / "relocate_dir.ps1"), "-Source", source, "-Target", r"D:\zz-none"],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode != 0  # the harmless case fails too: that folder does not exist
    assert ("protected project" in done.stderr.replace("\n", "")) is refused
