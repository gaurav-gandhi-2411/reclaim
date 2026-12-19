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
