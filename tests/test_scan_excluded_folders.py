from __future__ import annotations

# ADR-0058: a scan records each excluded folder as ONE row and never looks inside it.
import _winapi
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from reclaim import agent_artifacts, executor, safety, scanner
from reclaim.api import service
from reclaim.api.app import create_app
from reclaim.cli import main
from reclaim.config import Config
from reclaim.dedup import generate_duplicate_candidates
from reclaim.detectors import _restat_newest_mtime, generate_candidates
from reclaim.excluded_rows import collapse_excluded_rows, rows_inside_excluded
from reclaim.growth import EXCLUDED_KEY, Environment, collect_snapshot
from reclaim.index import InaccessibleEntry, ScanIndex
from reclaim.models import FileRecord, is_below_opaque_dir
from reclaim.reconciliation import compute_disk_reconciliation
from reclaim.safety import (
    SafetyValidator,
    directory_is_excluded,
    first_matching_pattern,
    is_share_of_this_pc,
    only_name_patterns,
    subtree_exclusion_match,
)
from reclaim.scanner import ExcludedScanRootError, aggregate_tree, count_entries_fast, scan_tree

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

PATTERNS = ("*secret-proj*", "*sib-*")
# Matches nothing on purpose: the way an older build saw the same tree.
NONE_MATCH = ("*no-such-folder-name*",)
EXCLUDED_DIRS = ("work/secret-proj", "work/sib-wt-eval", "secret-proj-backup")


def _run(*command: str) -> None:
    subprocess.run(command, check=True, capture_output=True)  # noqa: S603 -- fixed commands


def _write(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "disk"
    _write(root / "loose.txt", 10)
    _write(root / "work/ordinary/a.txt", 100)
    _write(root / "work/ordinary/node_modules/pkg/index.js", 200)
    for name in EXCLUDED_DIRS:
        _write(root / name / "private.txt", 1000)
        _write(root / name / "deep/er/model.bin", 5000)
        _write(root / name / "node_modules/pkg/i.js", 300)
        (root / name / ".git").mkdir()
    return root


@pytest.fixture
def index(tmp_path: Path) -> Iterator[ScanIndex]:
    with ScanIndex(tmp_path / "db" / "index.sqlite3") as opened:
        yield opened


@pytest.fixture(autouse=True)
def _db_dir(tmp_path: Path) -> None:
    (tmp_path / "db").mkdir()


_watch: list[str] | None = None


def _audit(event: str, args: tuple[object, ...]) -> None:
    if _watch is not None and event in ("open", "os.scandir", "os.listdir") and args:
        _watch.append(f"{event}|{args[0]}")


sys.addaudithook(_audit)  # cannot be removed; does nothing unless a test sets `_watch`


@pytest.fixture
def tripwire(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every open, listing and stat during the test, as `call|path`. The interpreter's own audit
    events catch opens and listings however they are reached; stat has no audit event, and the
    native directory listing goes through ctypes, so those are wrapped."""
    global _watch
    seen: list[str] = []

    def wrap(owner: object, name: str) -> None:
        real = getattr(owner, name)

        def spy(path: object, *args: object, **kwargs: object) -> object:
            seen.append(f"{name}|{path}")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(owner, name, spy)

    for name in ("stat", "lstat"):
        wrap(os, name)
    for name in ("isdir", "isfile", "exists", "islink"):
        wrap(os.path, name)
    wrap(scanner, "list_directory")
    _watch = seen
    yield seen
    _watch = None


def _touched_inside(seen: list[str]) -> list[str]:
    """Calls that opened/listed an excluded folder, or touched anything below one in any way."""
    hits = []
    for call in seen:
        kind, _, raw = call.partition("|")
        path = raw.replace("\\", "/").lower()
        for name in ("secret-proj", "sib-wt-eval"):
            at = path.find(name)
            if at < 0:
                continue
            below = "/" in path[at:].rstrip("/")
            if below or kind in ("open", "os.scandir", "os.listdir", "list_directory"):
                hits.append(call)
                break
    return hits


@pytest.mark.parametrize("native_listing", [True, False])
@pytest.mark.parametrize("incremental", [True, False])
def test_tripwire_nothing_inside_an_excluded_folder_is_opened_listed_or_statted(
    tree: Path,
    index: ScanIndex,
    tripwire: list[str],
    monkeypatch: pytest.MonkeyPatch,
    native_listing: bool,
    incremental: bool,
) -> None:
    monkeypatch.setattr(scanner, "_USE_DIRECTORY_LISTING", native_listing)
    count_entries_fast(tree, excluded_patterns=PATTERNS)
    scan_tree(tree, index, excluded_patterns=PATTERNS, incremental=incremental)
    assert any("ordinary" in call for call in tripwire)  # the wire is live
    assert _touched_inside(tripwire) == []


def test_the_tripwire_itself_fires_when_the_folder_is_not_excluded(
    tree: Path, index: ScanIndex, tripwire: list[str]
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    assert len(_touched_inside(tripwire)) > 5


def test_an_unlistable_excluded_folder_is_not_even_noticed(tree: Path, index: ScanIndex) -> None:
    """Windows itself as the witness: the folder denies listing, and the scan reports nothing."""
    target = str(tree / "work" / "secret-proj")
    user = os.environ["USERNAME"]
    _run("icacls", target, "/deny", f"{user}:(RD)")
    try:
        with pytest.raises(PermissionError):
            list(Path(target).iterdir())
        stats = scan_tree(tree, index, excluded_patterns=PATTERNS)
    finally:
        _run("icacls", target, "/remove:d", user)
    assert stats.skipped_unreadable_count == 0


def _rows(index: ScanIndex) -> dict[str, bool]:
    return dict(index.iter_paths())


def test_each_excluded_folder_gets_exactly_one_row(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    base = tree.as_posix()
    hits = sorted(p for p in _rows(index) if "secret-proj" in p or "sib-" in p)
    assert hits == sorted(f"{base}/{name}" for name in EXCLUDED_DIRS)
    assert rows_inside_excluded(index, PATTERNS) == {}
    record = index.get_record(tree / "work" / "secret-proj")
    assert record is not None
    assert record.opaque and record.is_dir
    assert record.excluded_measured_at == 0.0  # never measured: unknown, and said so
    assert record.agg_bytes == 0
    assert index.excluded_summary() == (3, 3, None)


def test_old_rows_collapse_to_one_row_with_the_same_totals(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    logical = index.subtree_size_bytes(tree)
    physical = index.physical_size_bytes_total(tree)
    one = index.subtree_size_bytes(tree / "work" / "secret-proj")
    assert one == 6300
    inside = rows_inside_excluded(index, PATTERNS)
    assert set(inside) == {f"{tree.as_posix()}/{n}" for n in EXCLUDED_DIRS}
    before = len(_rows(index))

    folders, removed = collapse_excluded_rows(index, PATTERNS)

    assert (folders, removed) == (3, sum(inside.values()))
    assert len(_rows(index)) == before - removed
    assert rows_inside_excluded(index, PATTERNS) == {}
    assert index.subtree_size_bytes(tree) == logical
    assert index.physical_size_bytes_total(tree) == physical
    record = index.get_record(tree / "work" / "secret-proj")
    assert record is not None
    assert (record.agg_bytes, record.agg_files) == (6300, 3)
    assert record.excluded_measured_at
    assert collapse_excluded_rows(index, PATTERNS) == (0, 0)  # idempotent


def test_the_last_known_size_survives_scans_and_is_never_refreshed(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    first = index.get_record(tree / "work" / "secret-proj")
    assert first is not None and first.agg_bytes == 6300
    _write(tree / "work/secret-proj/new.bin", 9999)
    scan_tree(tree, index, excluded_patterns=PATTERNS, incremental=False)
    again = index.get_record(tree / "work" / "secret-proj")
    assert again is not None
    assert (again.agg_bytes, again.excluded_measured_at) == (6300, first.excluded_measured_at)


def test_rows_of_a_root_scanned_directly_have_no_row_of_their_own_and_still_collapse(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree / "work" / "secret-proj", index, excluded_patterns=NONE_MATCH)
    assert index.get_record(tree / "work" / "secret-proj") is None
    collapse_excluded_rows(index, PATTERNS)
    assert list(_rows(index)) == [f"{tree.as_posix()}/work/secret-proj"]
    assert index.subtree_size_bytes(tree) == 6300
    assert index.completed_scan_roots() == [tree / "work" / "secret-proj"]


def test_unreadable_paths_inside_an_excluded_folder_are_forgotten_too(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    inner = f"{tree.as_posix()}/work/secret-proj/locked"
    con = sqlite3.connect(index.db_path)
    con.execute("INSERT INTO inaccessible_paths VALUES (?, 'x', NULL, 0, 1.0)", (inner,))
    con.commit()
    con.close()
    collapse_excluded_rows(index, PATTERNS)
    assert index.inaccessible_summary().path_count == 0


@pytest.mark.parametrize("via", ["itself", "inside", "junction"])
def test_scanning_an_excluded_folder_is_refused(
    tree: Path, index: ScanIndex, tripwire: list[str], via: str
) -> None:
    root = tree / "work" / "secret-proj"
    if via == "inside":
        root = root / "deep"
    elif via == "junction":
        link = tree / "innocent"
        _run("cmd", "/c", "mklink", "/J", str(link), str(root))
        root = link
    tripwire.clear()
    with pytest.raises(ExcludedScanRootError):
        scan_tree(root, index, excluded_patterns=PATTERNS)
    with pytest.raises(ExcludedScanRootError):  # the dashboard counts before it scans
        count_entries_fast(root, excluded_patterns=PATTERNS)
    listed = ("scandir", "os.scandir", "os.listdir", "open", "list_directory")
    assert [c for c in tripwire if c.startswith(listed) and str(root) in c] == []
    assert [c for c in _touched_inside(tripwire) if not c.startswith(("stat", "lstat"))] == []
    assert _rows(index) == {}


def test_an_excluded_folder_inside_a_dependency_tree_is_not_measured_with_it(
    tree: Path, index: ScanIndex, tripwire: list[str]
) -> None:
    _write(tree / "work/ordinary/node_modules/secret-proj/private.js", 70)
    tripwire.clear()
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    assert _touched_inside(tripwire) == []
    assert aggregate_tree(tree / "work/ordinary", excluded_patterns=PATTERNS) is None
    # Walked the ordinary way instead: its other files still count.
    assert index.subtree_size_bytes(tree / "work/ordinary") == 300


def test_removing_the_exclusion_brings_the_folder_back(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    record = index.get_record(tree / "work" / "secret-proj")
    assert record is not None
    assert not record.opaque and record.excluded_measured_at is None
    assert index.subtree_size_bytes(tree / "work" / "secret-proj") == 6300


@pytest.mark.parametrize(
    "pattern", ["*proj*", "*/a/proj/*", "re:/pro[jk]$", "C:/a/*", "*caf\u00e9*"]
)
@pytest.mark.parametrize(
    "path", ["C:/a/proj", "C:/a/PROJ/x", "C:/a", "C:/b/pro", "D:/cafe\u0301", "D:/x y/proj.d"]
)
def test_the_text_only_match_agrees_with_the_general_one(path: str, pattern: str) -> None:
    general = first_matching_pattern(path, (pattern,), is_dir=True) is not None
    assert directory_is_excluded(path, (pattern,)) is general


def test_a_deleted_excluded_folder_leaves_the_index(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    shutil.rmtree(tree / "work" / "secret-proj")
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    assert index.get_record(tree / "work" / "secret-proj") is None


def test_an_index_from_an_older_build_gains_the_column(tmp_path: Path, tree: Path) -> None:
    path = tmp_path / "db" / "old.sqlite3"
    with ScanIndex(path) as index:
        scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    con = sqlite3.connect(path)
    con.execute("DROP INDEX idx_files_excluded")
    con.execute("ALTER TABLE files DROP COLUMN excluded_measured_at")
    con.commit()
    con.close()
    with ScanIndex(path, read_only=True) as old:  # the snapshot task can meet it first
        assert old.excluded_measured_at([str(tree / "work" / "secret-proj")]) is None
    with ScanIndex(path) as index:
        assert collapse_excluded_rows(index, PATTERNS)[0] == 3


def test_a_temp_folder_holding_an_excluded_one_is_never_old_enough(
    tree: Path, index: ScanIndex, tripwire: list[str]
) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    child = index.get_record(tree / "work")
    assert child is not None
    tripwire.clear()
    assert _restat_newest_mtime(index, child, 1.0, now=4e9, excluded_patterns=PATTERNS) == 4e9
    assert _touched_inside(tripwire) == []


def test_growth_keeps_one_aggregate_line(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    env = Environment(
        profile=tree,
        temp=tree / "none",
        cache_paths=[],
        project_roots=[tree / "work"],
        volumes=[],
        exclusions=list(PATTERNS),
    )
    snap = collect_snapshot(env, index=index)
    lines = [m for m in snap.sizes if m.root.kind == "excluded"]
    assert len(lines) == 1 and lines[0].root.path.startswith(EXCLUDED_KEY)
    assert lines[0].bytes == 3 * 6300
    record = index.get_record(tree / "work" / "secret-proj")
    assert record is not None and lines[0].observed_at == record.excluded_measured_at
    assert not any("secret" in m.root.path or "sib-" in m.root.path for m in snap.sizes)


def test_disk_totals_still_reconcile(
    tree: Path, index: ScanIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("reclaim.reconciliation.is_volume_root", lambda _p: True)
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    before = compute_disk_reconciliation(index, tree).indexed_bytes
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    assert compute_disk_reconciliation(index, tree).indexed_bytes == before


_ROOTS = ["extended", "junction", "relative", "dot", "drive_letter", "subst", "above_a_junction"]


@pytest.fixture
def spelled(tree: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], Path]]:
    """`work/` written in another way."""
    drives: list[str] = []

    def spell(root_as: str) -> Path:
        work = tree / "work"
        if root_as == "extended":
            return Path("\\\\?\\" + str(work))
        if root_as == "junction":
            _run("cmd", "/c", "mklink", "/J", str(tree / "innocent"), str(work))
            return tree / "innocent"
        if root_as == "above_a_junction":
            _run("cmd", "/c", "mklink", "/J", str(tree / "innocent"), str(tree))
            return tree / "innocent" / "work"
        if root_as == "subst":
            for letter in "QRTUVWYBMNOP":
                try:  # `subst` itself decides: another test process may take a letter meanwhile
                    _run("subst", f"{letter}:", str(work))
                except subprocess.CalledProcessError:
                    continue
                drives.append(letter)
                return Path(f"{letter}:/")
            pytest.skip("no free drive letter")
        monkeypatch.chdir(tree if root_as == "relative" else work)
        return Path({"relative": "work", "dot": ".", "drive_letter": work.drive}[root_as])

    yield spell
    for drive in drives:
        _run("subst", f"{drive}:", "/D")


@pytest.mark.parametrize("root_as", _ROOTS)
@pytest.mark.parametrize("below", ["", "a/b/"])
def test_an_exclusion_written_as_a_full_path_holds_however_the_root_is_written(
    tree: Path,
    index: ScanIndex,
    tripwire: list[str],
    spelled: Callable[[str], Path],
    root_as: str,
    below: str,
) -> None:
    """Directly under the root and further down, where the walk workers take over."""
    _write(tree / "work" / below / "secret-proj/deep/x.bin", 40)
    pattern = (f"{tree.as_posix()}/work/{below}secret-proj/*",)
    root = spelled(root_as)
    tripwire.clear()
    count_entries_fast(root, excluded_patterns=pattern)
    scan_tree(root, index, excluded_patterns=pattern)
    assert [c for c in _touched_inside(tripwire) if f"{below}secret-proj" in c] == []
    assert index.excluded_summary()[0] == 1
    assert not any(f"{below}secret-proj/" in p for p in _rows(index))


@pytest.mark.parametrize("root_as", _ROOTS)
def test_the_git_check_does_not_list_it_either_however_the_root_is_written(
    tree: Path, index: ScanIndex, tripwire: list[str], spelled: Callable[[str], Path], root_as: str
) -> None:
    """A repository holding an excluded folder: the check that keeps git out of it walks the repo,
    and used to walk it under the root's own spelling only."""
    _run("git", "init", "-q", str(tree / "work"))
    root = spelled(root_as)
    tripwire.clear()
    scan_tree(root, index, excluded_patterns=(f"{tree.as_posix()}/work/secret-proj/*",))
    assert [c for c in _touched_inside(tripwire) if "secret-proj" in c] == []


def test_the_git_check_holds_for_a_repository_above_the_scanned_folder(
    tree: Path, index: ScanIndex, tripwire: list[str], spelled: Callable[[str], Path]
) -> None:
    _run("git", "init", "-q", str(tree / "work"))
    root = spelled("junction") / "ordinary"
    tripwire.clear()
    scan_tree(root, index, excluded_patterns=(f"{tree.as_posix()}/work/secret-proj/*",))
    assert any("innocent" in c and ".git" in c for c in tripwire)  # the repository was found
    assert [c for c in _touched_inside(tripwire) if "secret-proj" in c] == []


@pytest.mark.parametrize("pattern", ["{t}/work/secret-proj", "*/secret-proj", "re:/secret-proj$"])
@pytest.mark.parametrize("through_junction", [False, True])
def test_a_scan_started_inside_an_excluded_folder_is_refused_and_its_size_kept(
    tree: Path, index: ScanIndex, tripwire: list[str], pattern: str, through_junction: bool
) -> None:
    """These patterns name the folder only, so nothing below it matches by itself."""
    patterns = (pattern.format(t=tree.as_posix()),)
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    scan_tree(tree, index, excluded_patterns=patterns)
    project = tree / "work" / "secret-proj"
    before = index.subtree_size_bytes(project)
    root = project / "deep"
    if through_junction:
        _run("cmd", "/c", "mklink", "/J", str(tree / "innocent"), str(root))
        root = tree / "innocent"
    tripwire.clear()
    for scan in (
        lambda: scan_tree(root, index, excluded_patterns=patterns),
        lambda: count_entries_fast(root, excluded_patterns=patterns),
    ):
        with pytest.raises(ExcludedScanRootError):
            scan()
    assert not any(c.startswith(("os.scandir", "scandir", "listdir")) for c in tripwire)
    assert index.subtree_size_bytes(project) == before == 6300


def test_a_folder_of_this_pc_under_a_network_name_needs_name_only_exclusions(
    tree: Path, index: ScanIndex
) -> None:
    share = f"C$/{tree.as_posix()[3:]}"
    for host in (
        "//localhost/",
        "//127.0.0.1/",
        "//0--1.ipv6-literal.net/",
        "//?/UNC/LOCALHOST/",
        f"//{socket.gethostname()}/",
    ):
        with pytest.raises(ExcludedScanRootError, match="drive letter"):
            count_entries_fast(Path(host + share), excluded_patterns=("C:/x/secret-proj/*",))
        assert is_share_of_this_pc(host + share)
    assert not is_share_of_this_pc("//some-nas/films")
    assert only_name_patterns(PATTERNS)
    with pytest.raises(ExcludedScanRootError, match="exclusion list"):
        scan_tree(Path("//localhost/C$/x/secret-proj/a"), index, excluded_patterns=PATTERNS)


def test_a_scan_below_a_folder_that_is_no_longer_excluded_does_not_count_it_twice(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    project = tree / "work" / "secret-proj"
    scan_tree(project / "deep", index, excluded_patterns=NONE_MATCH)
    assert index.subtree_size_bytes(project) == 5000


def test_a_wider_exclusion_keeps_the_oldest_date_of_what_it_swallows(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)  # both under work/ never measured
    collapse_excluded_rows(index, (*PATTERNS, "*/work/*"))
    record = index.get_record(tree / "work")
    assert record is not None and record.excluded_measured_at == 0.0
    assert index.excluded_summary() == (2, 2, None)


def test_a_root_in_another_letter_case_updates_the_same_row(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    scan_tree(Path(str(tree).swapcase()), index, excluded_patterns=PATTERNS)
    folders, unmeasured, _ = index.excluded_summary()
    assert (folders, unmeasured) == (3, 0)


def test_growth_says_partial_when_a_folder_was_never_measured(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    env = Environment(
        profile=tree,
        temp=tree / "none",
        cache_paths=[],
        project_roots=[tree / "work"],
        volumes=[],
        exclusions=list(PATTERNS),
    )
    line = next(m for m in collect_snapshot(env, index=index).sizes if m.root.kind == "excluded")
    assert line.partial


@pytest.mark.parametrize("use_listing", [True, False])
def test_neither_listing_path_measures_a_tree_that_holds_an_excluded_folder(
    tree: Path, tripwire: list[str], use_listing: bool
) -> None:
    tripwire.clear()
    assert aggregate_tree(tree, use_listing=use_listing, excluded_patterns=PATTERNS) is None
    assert _touched_inside(tripwire) == []


@pytest.mark.parametrize("pattern", ["*secret-proj*", "*/work/secret-proj/*"])
def test_the_check_before_a_deletion_does_not_follow_a_junction_into_an_excluded_folder(
    tree: Path, tripwire: list[str], pattern: str
) -> None:
    candidate = tree / "candidate"
    candidate.mkdir()
    _run("cmd", "/c", "mklink", "/J", str(candidate / "j"), str(tree / "work" / "secret-proj"))
    tripwire.clear()
    assert subtree_exclusion_match(candidate, (pattern,)) == pattern
    behind = str(candidate / "j")
    assert [c for c in tripwire if behind in c] == []
    assert _touched_inside(tripwire) == []


def test_a_direct_delete_is_refused_before_anything_is_listed(
    tree: Path, index: ScanIndex, tripwire: list[str]
) -> None:
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    candidate = SimpleNamespace(path=tree / "work")
    tripwire.clear()
    detail = executor._direct_delete_directory_mismatch(candidate, index)  # type: ignore[arg-type]
    assert detail == "contains a folder on your exclusion list"
    assert [c for c in tripwire if str(tree) in c] == []


def test_completed_scans_inside_an_excluded_folder_are_forgotten(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree / "work" / "secret-proj" / "deep", index, excluded_patterns=NONE_MATCH)
    collapse_excluded_rows(index, PATTERNS)
    assert index.completed_scan_roots() == []


def test_index_prune_excluded_from_the_command_line(
    tree: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = tmp_path / "db" / "cli.sqlite3"
    config = tmp_path / "config.toml"
    config.write_text('[exclusions]\nproject_names = ["secret-proj", "sib-"]\n', encoding="utf-8")
    monkeypatch.setattr("reclaim.cli.default_config_path", lambda: config)
    with ScanIndex(db) as opened:
        scan_tree(tree, opened, excluded_patterns=NONE_MATCH)
    command = ["index-prune", "--excluded", "--db", str(db)]
    assert main(command) == 0
    assert "would remove (dry run, use --apply)" in capsys.readouterr().out
    with ScanIndex(db) as opened:
        assert len(rows_inside_excluded(opened, PATTERNS)) == 3
    assert main([*command, "--apply"]) == 0
    assert "inside 3 excluded folders" in capsys.readouterr().out
    with ScanIndex(db) as opened:
        assert rows_inside_excluded(opened, PATTERNS) == {}
        assert opened.excluded_summary()[:2] == (3, 0)


# --- a dependency tree that holds an excluded folder: nothing in it is offered on its own ------


def _all_offers(index: ScanIndex, tmp_path: Path) -> set[str]:
    """Every offer with every category on, in Power mode, relative to the disk."""
    config = Config.model_validate(
        {
            "mode": "power",
            "exclusions": {"project_names": ["secret-proj"]},
            "categories": {
                "duplicates": {"enabled": True, "min_reclaim_bytes": 1},
                "large_logs": {"enabled": True, "min_size_bytes": 1, "stale_days": 0},
                "archive_pairs": {"enabled": True},
                "dev_artifacts": {"enabled": True},
            },
        }
    )
    safety = SafetyValidator(config)
    later = time.time() + 400 * 86400
    offers = generate_candidates(index, config, safety, now=later)
    offers += generate_duplicate_candidates(index, config, safety)
    return {c.path.relative_to(tmp_path / "disk").as_posix() for c in offers}


@pytest.mark.parametrize(
    ("files", "excluded"),
    [
        (["npm/node_modules/leftpad/package.json", "npm/node_modules/leftpad/dist/i.js"], None),
        (["app/package.json", "app/node_modules/a/lib.js", "app/node_modules/b/lib.js"], None),
        (
            [
                "p/.venv/Lib/site-packages/a/tz.dat",
                "p/.venv/Lib/site-packages/b/tz.dat",
                "p/.venv/Lib/site-packages/a/__pycache__/m.pyc",
                "p/.venv/Lib/site-packages/big/app.log",
                "p/.venv/Lib/site-packages/big/data/x.txt",
                "p/.venv/Lib/site-packages/big/data.zip",
            ],
            "p/.venv/Lib/site-packages/secret-proj-1.0.dist-info",
        ),
        (["app/node_modules/a/big.bin", "docs/keepme/big.bin"], "app/node_modules/secret-proj"),
        (["repo/.git/objects/p.pack", "bundles/p.pack"], "repo/.git/worktrees/secret-proj-wt"),
    ],
    ids=["global_npm", "app", "venv", "copy_outside", "git"],
)
def test_nothing_inside_a_dependency_tree_with_an_excluded_folder_is_offered(
    tmp_path: Path, index: ScanIndex, files: list[str], excluded: str | None
) -> None:
    root = tmp_path / "disk"
    for name in files:
        _write(root / name, 70_000)
    tree_dir = files[-1].rpartition("/node_modules/")[0]
    _write(root / (excluded or f"{tree_dir}/node_modules/secret-proj-client") / "index.js", 9)
    scan_tree(root, index, excluded_patterns=PATTERNS)
    # The tree really was opened up, so the rows exist and only the rule keeps them back.
    assert index.record_exists(root / files[-2])
    assert _all_offers(index, tmp_path) == set()


def test_a_dependency_tree_that_cannot_be_measured_is_not_offered_in_pieces_either(
    tmp_path: Path, index: ScanIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older way into the same hole: a read error instead of an excluded folder."""
    root = tmp_path / "disk"
    _write(root / "npm/node_modules/leftpad/package.json", 10)
    _write(root / "npm/node_modules/leftpad/dist/i.js", 500)
    monkeypatch.setattr(scanner, "aggregate_tree", lambda *a, **k: None)
    scan_tree(root, index, excluded_patterns=NONE_MATCH)
    assert index.record_exists(root / "npm/node_modules/leftpad/dist")
    assert _all_offers(index, tmp_path) == set()


def test_the_same_files_outside_a_dependency_tree_are_offered(
    tmp_path: Path, index: ScanIndex
) -> None:
    """Control for the two tests above: the offers they rule out do exist elsewhere."""
    root = tmp_path / "disk"
    _write(root / "lib/leftpad/package.json", 10)
    _write(root / "lib/leftpad/dist/i.js", 500)
    _write(root / "a/lib.js", 70_000)
    _write(root / "b/lib.js", 70_000)
    scan_tree(root, index, excluded_patterns=PATTERNS)
    offers = _all_offers(index, tmp_path)
    assert "lib/leftpad/dist" in offers
    assert len(offers & {"a/lib.js", "b/lib.js"}) == 1


def test_a_folder_taken_off_the_list_is_not_offered_before_it_is_scanned_again(
    tmp_path: Path, index: ScanIndex
) -> None:
    root = tmp_path / "disk"
    _write(root / "app/package.json", 10)
    _write(root / "app/dist/i.js", 500)
    scan_tree(root, index, excluded_patterns=("*/app/dist",))
    assert index.excluded_aggregates()
    assert _all_offers(index, tmp_path) == set()
    scan_tree(root, index, excluded_patterns=NONE_MATCH)
    assert _all_offers(index, tmp_path) == {"app/dist"}


def test_only_what_lies_below_a_dependency_tree_counts_and_letter_case_does_not_matter() -> None:
    assert is_below_opaque_dir(Path("C:/app/Node_Modules/a/dist"))
    assert is_below_opaque_dir(Path("C:/repo/.GIT/objects"))
    assert not is_below_opaque_dir(Path("C:/app/__pycache__"))  # the tree itself can be offered
    assert not is_below_opaque_dir(Path("C:/app/node_modules_old/a"))


def test_the_ai_analysis_is_not_given_files_inside_a_dependency_tree(
    tmp_path: Path, index: ScanIndex, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "disk"
    for name in ("app/node_modules/a/logo.png", "app/node_modules/secret-proj/x.png", "me.png"):
        _write(root / name, 50)
    scan_tree(root, index, excluded_patterns=PATTERNS)
    app = create_app(
        db_path=index.db_path,
        config=Config(),
        vault_dir=tmp_path / "vault",
        manifest_path=tmp_path / "manifest.jsonl",
        mode_log_path=tmp_path / "mode_log.jsonl",
        first_run_state_path=tmp_path / "first_run_state.json",
        log_path=tmp_path / "reclaim.log",
    )
    state = app.state.reclaim
    state.scan_status.root = root
    given: list[str] = []

    def spy(*, records: list[FileRecord], safety: object) -> object:
        given.extend(r.path.name for r in records if not r.is_dir)
        return SimpleNamespace(
            clusters=[], tracks_run=[], tracks_skipped=[], files_considered={}, files_capped={}
        )

    monkeypatch.setattr(service.ai_orchestration, "run_ai_analysis", spy)
    service.run_ai_analysis(state, state.scan_generation, time.time())
    assert state.ai_status.status == "completed", state.ai_status.error
    assert given == ["me.png"]


# --- the date of the last known size, and one folder under two spellings --------------------------


def _one(index: ScanIndex, path: Path) -> FileRecord:
    record = index.get_record(path)
    assert record is not None
    return record


def test_the_measured_date_is_the_last_full_scan_not_the_last_change(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    index._conn.execute("UPDATE files SET last_scanned = 1000.0")
    index.record_completed_scan_root(tree, completed_at=5000.0)
    index.record_completed_scan_root(tree / "work" / "ordinary", completed_at=9000.0)
    collapse_excluded_rows(index, PATTERNS)
    assert _one(index, tree / "work/secret-proj").excluded_measured_at == 5000.0


def test_a_folder_that_could_not_be_read_is_not_dated_by_that_scan(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    index._conn.execute("UPDATE files SET last_scanned = 1000.0")
    index.record_completed_scan_root(tree, completed_at=5000.0)
    unread = [
        InaccessibleEntry(f"{tree.as_posix()}/{name}", "denied", None, False)
        for name in ("work/secret-proj/deep", "work/sib-wt-eval")
    ]
    index.replace_inaccessible_under_root(tree, unread, scanned_at=5000.0)
    index.delete_descendants([f"{tree.as_posix()}/work/sib-wt-eval"])
    collapse_excluded_rows(index, PATTERNS)
    assert _one(index, tree / "work/secret-proj").excluded_measured_at == 1000.0
    never = _one(index, tree / "work/sib-wt-eval")  # a bare row: never read, not empty
    assert (never.agg_bytes, never.excluded_measured_at) == (0, 0.0)


@pytest.mark.parametrize("measured_first", [True, False])
def test_two_spellings_of_one_folder_become_the_measured_one(
    tree: Path, index: ScanIndex, measured_first: bool
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    collapse_excluded_rows(index, PATTERNS)
    project = tree / "work" / "secret-proj"
    good = _one(index, project)
    other = replace(good, path=_other_case(tree, project), agg_bytes=0, excluded_measured_at=0.0)
    if not measured_first:
        index.delete_paths([project.as_posix()])
    index.upsert_records([other], scanned_at=1.0)
    if not measured_first:
        index.upsert_records([good], scanned_at=1.0)
    outside = replace(good, path=Path("Z:/elsewhere/secret-proj"))
    index.upsert_records([outside], scanned_at=1.0)
    index.respell_excluded(tree, lambda _path: True)
    rows = {p for p in index.excluded_aggregates() if "secret-proj" in p}
    assert index.excluded_summary() == (4, 0, index.excluded_summary()[2])
    assert _one(index, project).agg_bytes == 6300
    assert _one(index, outside.path).agg_bytes == 6300  # not below the root: left alone
    assert len(rows) == 3  # work/secret-proj, secret-proj-backup, elsewhere


def test_names_that_only_look_alike_in_lower_case_stay_two_folders(index: ScanIndex) -> None:
    def row(path: str, size: int) -> FileRecord:
        return FileRecord(
            path=Path(path),
            is_dir=True,
            size_bytes=0,
            attributes=16,
            ext="",
            git_repo_root=None,
            git_repo_clean=False,
            opaque=True,
            agg_bytes=size,
            excluded_measured_at=float(size),
        )

    paths = {"C:/K/secret": 1, "C:/\u212a/secret": 6300, "C:/i\u0307/secret": 7}
    index.upsert_records([row(p, n) for p, n in paths.items()], scanned_at=1.0)
    for root in ("C:/K", "C:/\u0130"):
        index.respell_excluded(Path(root), lambda _path: True)
    assert {p: _one(index, Path(p)).agg_bytes for p in paths} == paths


def test_the_oldest_date_is_given_for_several_folders(tree: Path, index: ScanIndex) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    collapse_excluded_rows(index, PATTERNS)
    paths = [f"{tree.as_posix()}/{name}" for name in EXCLUDED_DIRS]
    for stamp, path in zip((300.0, 100.0, 200.0), paths, strict=True):
        record = replace(_one(index, Path(path)), excluded_measured_at=stamp)
        index.upsert_records([record], scanned_at=1.0)
    assert index.excluded_measured_at(paths) == 100.0


# --- third review: an ordinary row where the excluded one belongs, and the rest ------------------


def _other_case(tree: Path, path: Path) -> Path:
    return Path(str(tree).swapcase()) / path.relative_to(tree)


def _both_spellings(tree: Path, index: ScanIndex) -> Path:
    """An index with ordinary rows under one spelling and the excluded row under another."""
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    scan_tree(Path(str(tree).swapcase()), index, excluded_patterns=PATTERNS)
    project = tree / "work" / "secret-proj"
    assert _one(index, project / "private.txt").size_bytes == 1000
    assert _one(index, _other_case(tree, project)).excluded_measured_at is not None
    return project


@pytest.mark.parametrize("incremental", [True, False])
def test_a_scan_after_a_change_of_letter_case_and_a_new_exclusion_does_not_fail(
    tree: Path, index: ScanIndex, incremental: bool
) -> None:
    project = _both_spellings(tree, index)
    for _ in range(2):
        scan_tree(tree, index, excluded_patterns=PATTERNS, incremental=incremental)
        assert rows_inside_excluded(index, PATTERNS, under=tree) == {}
        assert index.excluded_summary()[:2] == (3, 0)
        assert _one(index, project).agg_bytes == 6300
        assert index.get_record(_other_case(tree, project)) is None


def test_the_same_when_the_folder_was_taken_off_the_list_again(
    tree: Path, index: ScanIndex
) -> None:
    project = _both_spellings(tree, index)
    scan_tree(tree, index, excluded_patterns=NONE_MATCH, incremental=True)
    assert index.excluded_summary()[0] == 0
    assert _one(index, project / "private.txt").size_bytes == 1000
    assert index.get_record(_other_case(tree, project)) is None
    assert index.subtree_size_bytes(project) == 6300


def test_a_folder_below_an_unreadable_one_is_not_dated_by_that_scan(
    tree: Path, index: ScanIndex
) -> None:
    scan_tree(tree, index, excluded_patterns=NONE_MATCH)
    index._conn.execute("UPDATE files SET last_scanned = 1000.0")
    index.record_completed_scan_root(tree, completed_at=5000.0)
    unread = [InaccessibleEntry(f"{tree.as_posix()}/work", "denied", None, False)]
    index.replace_inaccessible_under_root(tree, unread, scanned_at=5000.0)
    collapse_excluded_rows(index, PATTERNS)
    assert _one(index, tree / "work/secret-proj").excluded_measured_at == 1000.0


def test_a_drive_letter_that_leads_to_a_share_of_this_pc_is_refused_too(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = "\\\\localhost\\C$\\" + str(tree)[3:]
    monkeypatch.setattr(safety, "_real_path_text", lambda _path: share)
    with pytest.raises(ExcludedScanRootError, match="drive letter"):
        count_entries_fast(tree, excluded_patterns=("C:/x/secret-proj/*",))


def test_the_git_check_reads_a_junction_to_a_whole_drive(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pattern = ("Q:/work/secret-proj/*",)
    monkeypatch.setattr(safety, "_real_path_text", lambda _path: "Q:\\")
    rooted = safety.RootedPatterns.for_root(pattern, tree)
    assert safety.subtree_exclusion_match(tree, rooted) == pattern[0]


def test_a_clone_inside_a_dependency_tree_is_not_an_agent_artifact(
    tree: Path, index: ScanIndex
) -> None:
    for repo in ("work/.venv/src/pkg-verify1", "work/pkg-verify1"):
        (tree / repo / ".git").mkdir(parents=True)
    _write(tree / "work/.venv/Lib/site-packages/secret-proj/x.py", 5)
    scan_tree(tree, index, excluded_patterns=PATTERNS)
    env = SimpleNamespace(clone_name_patterns=("*-verify*",), temp_claude_dir=tree / "none")
    found = agent_artifacts.discover(index, env)  # type: ignore[arg-type]
    assert [path for _kind, path in found] == [tree / "work/pkg-verify1"]


@pytest.mark.parametrize(
    "form", ["{}/*", "{}", "{}/", "*/secret-proj", "re:.*/secret-proj$", "name"]
)
@pytest.mark.parametrize("through_link", [False, True])
@pytest.mark.parametrize(
    "where",
    [
        "sess/node_modules/secret-proj",
        "sess/secret-proj",
        "sess/secret-proj/node_modules",
        "secret-proj",
    ],
)
def test_a_folder_excluded_since_the_scan_is_not_looked_into_again(
    tmp_path: Path, index: ScanIndex, tripwire: list[str], where: str, through_link: bool, form: str
) -> None:
    """Old temp folders are measured once more before they are offered. One that holds an excluded
    folder by now is not offered, and nothing in that folder is listed."""
    temp = real = tmp_path / "Temp"
    _write(real / "sess" / "node_modules" / "plain" / "a.js", 40)
    _write(real / "sess" / "a.txt", 40)
    _write(real / where / "deep" / "private.txt", 40)
    old = time.time() - 30 * 86400
    for path in sorted(temp.rglob("*"), reverse=True):
        os.utime(path, (old, old))
    if through_link:
        temp = tmp_path / "link"
        _winapi.CreateJunction(str(real), str(temp))
    scan_tree(temp, index, excluded_patterns=NONE_MATCH)

    def offered(deny: list[str], names: list[str]) -> list[Path]:
        base = Config()
        config = base.model_copy(
            update={
                "safety": base.safety.model_copy(update={"deny": deny}),
                "exclusions": base.exclusions.model_copy(update={"project_names": names}),
                "categories": base.categories.model_copy(
                    update={
                        "temp_and_browser_caches": (
                            base.categories.temp_and_browser_caches.model_copy(
                                update={"temp_roots": [str(temp)], "cache_paths": []}
                            )
                        )
                    }
                ),
            }
        )
        found = generate_candidates(index, config, SafetyValidator(config))
        return [c.path for c in found if c.category_group == "temp_and_browser_caches"]

    top = temp / where.split("/")[0]
    assert top in offered([], [])
    tripwire.clear()
    if form == "name":
        assert top not in offered([], ["secret-proj"])
    else:
        excluded = where.partition("secret-proj")[0] + "secret-proj"
        assert top not in offered([form.format((real / excluded).as_posix())], [])
    inside = str(Path(where) / "deep").lower()
    assert [seen for seen in tripwire if inside in seen.lower().replace("/", "\\")] == []
