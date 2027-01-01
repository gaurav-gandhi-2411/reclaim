from __future__ import annotations

# ADR-0059: other writers of config.toml, and names that could be read as another folder.
import msvcrt
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_exclusion_settings_config import BASE, _config, _excluded, _folder, _junction

from reclaim import config as config_module
from reclaim.config import (
    ConfigEditError,
    ExclusionChangeError,
    add_excluded_folder,
    listed_exclusions,
    load_config,
    remove_excluded_folder,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def test_a_write_made_while_the_file_was_held_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path, '[safety]\ndeny = ["D:/kept"]\n')
    mine, theirs = _folder(tmp_path, "mine"), _folder(tmp_path, "theirs")
    real = config_module._replace_waiting_out_a_hold
    editor = config_path.open("r+b")  # a program with the file open: it cannot be replaced

    def save() -> None:
        editor.write(f'[safety]\ndeny = ["D:/kept", "{theirs.as_posix()}"]\n'.encode())
        editor.close()

    def replace(*args: object) -> bool:
        if not editor.closed:
            threading.Timer(0.1, save).start()
        return real(*args)

    monkeypatch.setattr(config_module, "_replace_waiting_out_a_hold", replace)

    add_excluded_folder(config_path, str(mine))

    assert load_config(config_path).safety.deny == ["D:/kept", theirs.as_posix(), mine.as_posix()]


def test_two_processes_that_add_at_once_lose_nothing(tmp_path: Path) -> None:
    config_path = _config(tmp_path, '[safety]\ndeny = ["D:/kept"]\n')
    script = tmp_path / "writer.py"
    script.write_text(
        "import pathlib, sys\n"
        "from reclaim.config import add_excluded_folder\n"
        "config = pathlib.Path(sys.argv[1])\n"
        "for n in range(25):\n"
        "    folder = config.parent / f'{sys.argv[2]}{n}x'\n"
        "    folder.mkdir()\n"
        "    add_excluded_folder(config, str(folder))\n",
        encoding="utf-8",
    )
    source = Path(config_module.__file__).parents[1]
    env = {**os.environ, "PYTHONPATH": str(source)}
    writers = [
        subprocess.Popen([sys.executable, "-B", str(script), str(config_path), name], env=env)  # noqa: S603
        for name in ("p", "q")
    ]

    assert [writer.wait(timeout=100) for writer in writers] == [0, 0]
    assert len(load_config(config_path).safety.deny) == 51


def test_a_write_waits_for_another_process_only_so_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path, '[safety]\ndeny = ["D:/kept"]\n')
    folder = _folder(tmp_path)
    before = config_path.read_bytes()
    monkeypatch.setattr(config_module, "_CONFIG_LOCK_WAIT_S", 0.1)

    with (tmp_path / "config.toml.lock").open("ab") as other:
        msvcrt.locking(other.fileno(), msvcrt.LK_NBLCK, 1)
        with pytest.raises(ConfigEditError, match="another program"):
            add_excluded_folder(config_path, str(folder))
        other.seek(0)
        msvcrt.locking(other.fileno(), msvcrt.LK_UNLCK, 1)

    assert config_path.read_bytes() == before
    # a lock file left behind means nothing, and the next write takes it away: the uninstaller
    # must find no file of ours that it does not know
    assert (tmp_path / "config.toml.lock").exists()
    assert add_excluded_folder(config_path, str(folder)).changed
    assert not (tmp_path / "config.toml.lock").exists()


@pytest.mark.parametrize(
    "name",
    ["a;b", "a; b", "a;", "x;%TEMP%", "x, ~b", "[;]", "nb\u00a0", "ide\u3000", "a;b\u00a0"],
)
def test_a_name_excludes_that_folder_and_no_other(tmp_path: Path, name: str) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path, name)
    posix = folder.as_posix()
    temp = os.environ["TEMP"].replace("\\", "/")

    added = add_excluded_folder(config_path, str(folder))

    assert _excluded(config_path, posix) and _excluded(config_path, posix + "/sub/a.txt")
    base = tmp_path.as_posix()
    others = [f"{base}/{n}" for n in ("a", "b", "x", "nb", "ide", "~b")]
    for other in [*others, "D:/elsewhere/b", "D:/elsewhere/a", temp, "C:/Users/someone/b"]:
        assert not _excluded(config_path, other + "/f"), other
    (listed,) = [e for e in listed_exclusions(load_config(config_path)) if not e.is_name]
    assert (listed.entry, listed.shown, listed.removable) == (added.entry, str(folder), True)
    assert not add_excluded_folder(config_path, str(folder)).changed

    remove_excluded_folder(config_path, listed.entry)

    assert not _excluded(config_path, posix + "/sub")


def test_a_junction_with_a_semicolon_protects_where_it_leads(tmp_path: Path) -> None:
    config_path = _config(tmp_path)
    target = _folder(tmp_path, "real")
    link = tmp_path / "j;x"
    _junction(link, target)

    add_excluded_folder(config_path, str(link))

    assert _excluded(config_path, target.as_posix() + "/sub/a.txt")


@pytest.mark.parametrize(
    "tail",
    ["foo.", "foo ", '"{base}\\foo " ', "...", "foo\\.. ", "foo\\sub\\... ", "foo.\\sub", ". "],
)
def test_a_name_windows_would_change_is_refused_and_no_sibling_excluded(
    tmp_path: Path, tail: str
) -> None:
    config_path = _config(tmp_path)
    _folder(tmp_path, "foo")
    Path("\\\\?\\" + str(tmp_path / "x")[:-1] + "foo.\\sub").mkdir(parents=True)
    text = tail.replace("{base}", str(tmp_path)) if "{base}" in tail else f"{tmp_path}\\{tail}"

    with pytest.raises(ExclusionChangeError, match="ends in a dot or a space"):
        add_excluded_folder(config_path, text)

    assert config_path.read_bytes() == BASE.encode()
    assert not _excluded(config_path, (tmp_path / "foo").as_posix())


def test_spaces_and_quotes_around_the_whole_path_are_still_taken_off(tmp_path: Path) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path)

    assert add_excluded_folder(config_path, f'  "{folder}"  \r\n').folder == folder.as_posix()


def test_the_places_of_a_pattern_are_worked_out_once() -> None:
    """They are asked for at every path: without the cache each look reads the text again."""
    from reclaim.exclusion_locations import _places

    _places("C:/made-up/only-in-this-test")
    hits = _places.cache_info().hits
    _places("C:/made-up/only-in-this-test")
    assert _places.cache_info().hits == hits + 1
