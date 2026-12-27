from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from reclaim import cli
from tests.test_autoclean_cli import (  # noqa: F401 -- fixtures
    Machine,
    ToastRecorder,
    _write,
    config_on,
    machine,
    toast,
)

# ruff: noqa: F811 -- imported pytest fixtures are re-named as test parameters

# One folder that cannot be listed is ONE failed entry (`cannot_list_directory`), not two. The
# post-delete rmdir pass used to record it again as "empty directory could not be removed" because
# `_dir_has_entries` reads an unlistable folder as empty -- while WinError 145 says it is not.
# Counting only: nothing about what is deleted or kept changes, and these tests pin that too.


def _unlistable(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    real = os.scandir

    def scandir(path):  # type: ignore[no-untyped-def]
        if any(os.fspath(path).endswith(n) for n in names):
            raise PermissionError("no list")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def _failed_paths(doc: dict) -> list[str]:  # type: ignore[type-arg]
    return [p for i in doc["items"] for p in i["failed_paths"]]


def _run(machine: Machine, config_on: Path, capsys: pytest.CaptureFixture[str]) -> dict:  # type: ignore[type-arg]
    machine.open_paths.clear()
    code = cli.main(["auto-clean", "--apply", "--scheduled", "--json", "--config", str(config_on)])
    assert code in (0, 1, 2)
    return json.loads(capsys.readouterr().out)  # type: ignore[no-any-return]


def test_one_unlistable_folder_counts_once(
    machine: Machine,
    config_on: Path,
    toast: ToastRecorder,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _unlistable(monkeypatch, "old_build")

    doc = _run(machine, config_on, capsys)

    paths = _failed_paths(doc)
    assert doc["entries_failed"] == 1, paths
    assert len(paths) == 1
    assert paths[0].split(" :: ", 1)[1].startswith("cannot_list_directory")
    assert "empty directory could not be removed" not in paths[0]
    # safety unchanged: the folder and its file are untouched, nothing reported as cleaned
    assert (machine.temp / "old_build" / "artifact.bin").exists()
    assert (machine.temp / "old_build").is_dir()
    temp_items = [i for i in doc["items"] if i["failed_paths"]]
    assert temp_items and all(i["status"] in ("partial", "failed") for i in temp_items)
    assert all(i["status"] != "cleaned" for i in temp_items)


def test_unlistable_folder_bytes_not_counted_as_removed(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:

    _unlistable(monkeypatch, "old_build")

    doc = _run(machine, config_on, capsys)

    removed = {i["key"]: i["bytes_removed"] for i in doc["items"] if i["bytes_removed"]}
    # freed: the two browser caches (3000 + 5000) and held_open.tmp (777), not old_build (4096)
    assert sum(removed.values()) == 8777, removed


def test_held_file_in_listable_folder_still_counts_once(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real = os.unlink

    def unlink(path, *a, **k):  # type: ignore[no-untyped-def]
        if os.fspath(path).endswith("artifact.bin"):
            raise PermissionError("denied")
        real(path, *a, **k)

    monkeypatch.setattr(os, "unlink", unlink)

    doc = _run(machine, config_on, capsys)

    paths = _failed_paths(doc)
    assert doc["entries_failed"] == 1, paths
    assert paths[0].split(" :: ", 1)[0].endswith("artifact.bin")


def test_nested_unlistable_folder_counts_once(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The unlistable folder is BELOW the item's top (review of #274: keying the set on the top
    instead of the folder itself survived the top-level tests)."""
    _write(machine.temp / "old_build" / "nest" / "deep.bin", 1024, age_days=30)
    _unlistable(monkeypatch, "nest")

    doc = _run(machine, config_on, capsys)

    paths = _failed_paths(doc)
    assert doc["entries_failed"] == 1, paths
    assert paths[0].split(" :: ", 1)[0].endswith("nest")
    assert paths[0].split(" :: ", 1)[1].startswith("cannot_list_directory")
    assert (machine.temp / "old_build" / "nest" / "deep.bin").exists()


def test_unlistable_set_does_not_leak_into_the_next_run(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A folder unlistable in one run must still be recorded when a LATER run fails on it for a
    different reason (review of #274: a module-level set would silently drop that failure)."""
    with monkeypatch.context() as m:
        _unlistable(m, "old_build")
        first = _run(machine, config_on, capsys)
    assert first["entries_failed"] == 1

    # Second run: the folder lists fine and empties, but the folder itself will not go.
    real_rmdir = os.rmdir

    def rmdir(path, *a, **k):  # type: ignore[no-untyped-def]
        if os.fspath(path).endswith("old_build"):
            raise PermissionError(32, "in use")
        real_rmdir(path, *a, **k)

    monkeypatch.setattr(os, "rmdir", rmdir)
    # A manual run: a second `--scheduled` run in the same week is skipped as nothing_to_do.
    cli.main(["auto-clean", "--apply", "--json", "--config", str(config_on)])
    second = json.loads(capsys.readouterr().out)

    paths = _failed_paths(second)
    assert second["entries_failed"] == 1, paths
    assert paths[0].split(" :: ", 1)[0].endswith("old_build")
    assert (machine.temp / "old_build").is_dir()


def _manifest_entries(tmp_path: Path) -> list[dict]:  # type: ignore[type-arg]
    files = sorted((tmp_path / "deletion_manifests").glob("*.jsonl"))
    assert files, "an apply run writes a deletion manifest beside the audit log"
    return [json.loads(x) for f in files for x in f.read_text("utf-8").splitlines() if x.strip()]


@pytest.mark.parametrize("fails", [1, 2, 3])
def test_folder_unlistable_only_once_keeps_its_contents(
    fails: int,
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Unlistable once, listable a moment later: its contents were not examined, so they must
    survive (review of #274: a mutant that rmtree'd the folder survived the other tests, because
    they keep the folder unlistable for every scandir, rmtree's included). Listing 1 is the first
    look for a repository, 2 the age scan, 3 the delete walk. Only the first may fail without
    consequence: the age scan reads the same folder again and looks for a repository too."""
    real = os.scandir
    listings: list[str] = []

    def scandir(path):  # type: ignore[no-untyped-def]
        p = os.fspath(path)
        if p.endswith("old_build"):
            listings.append(p)
            if len(listings) == fails:
                raise PermissionError("no list, once")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)

    doc = _run(machine, config_on, capsys)

    assert len(listings) >= fails
    if fails == 1:
        assert not (machine.temp / "old_build").exists()
        return
    assert (machine.temp / "old_build" / "artifact.bin").exists()
    assert doc["entries_failed"] == 1, _failed_paths(doc)


def test_a_tree_with_an_unlistable_folder_is_left_whole(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nobody can tell what is in the unlistable folder (a repository, something from yesterday),
    so nothing of the tree goes. With exclusions loaded this was already so; the age scan now
    says the same instead of ignoring the folder."""
    (machine.temp / "old_build" / "emptyu").mkdir()
    _unlistable(monkeypatch, "emptyu")

    doc = _run(machine, config_on, capsys)

    assert (machine.temp / "old_build" / "emptyu").is_dir()
    assert (machine.temp / "old_build" / "artifact.bin").exists()
    assert doc["entries_failed"] == 1, _failed_paths(doc)


def test_unlistable_folder_has_one_failed_manifest_line_and_no_deleted_line(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """The deletion manifest must never say an unlistable folder still on disk was deleted
    (review of #274: a mutant writing that line survived the other tests)."""
    _unlistable(monkeypatch, "old_build")

    _run(machine, config_on, capsys)

    mine = [e for e in _manifest_entries(tmp_path) if str(e.get("path", "")).endswith("old_build")]
    assert [e["kind"] for e in mine] == ["failed"], mine
    assert (machine.temp / "old_build").is_dir()


def test_two_unlistable_folders_count_two(
    machine: Machine,
    config_on: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(machine.temp / "old_build_two" / "other.bin", 2048, age_days=30)
    _unlistable(monkeypatch, "old_build", "old_build_two")

    doc = _run(machine, config_on, capsys)

    paths = _failed_paths(doc)
    assert doc["entries_failed"] == 2, paths
    assert all("cannot_list_directory" in p for p in paths)
    assert (machine.temp / "old_build_two" / "other.bin").exists()
