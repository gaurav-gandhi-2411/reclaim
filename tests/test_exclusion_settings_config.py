from __future__ import annotations

# ADR-0059: adding and removing an excluded folder in config.toml.
import _winapi
import ctypes
import sys
import tomllib
from pathlib import Path

import pytest

from reclaim import config as config_module
from reclaim.config import (
    ConfigEditError,
    ExclusionChangeError,
    add_excluded_folder,
    exclusion_patterns,
    listed_exclusions,
    load_config,
    plain_folder,
    remove_excluded_folder,
    set_autoclean_enabled,
)
from reclaim.safety import directory_is_excluded, first_matching_pattern
from reclaim.toml_edit import append_string, remove_string

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

BASE = '[exclusions]\nproject_names = ["keep-me"]\n'


def _config(tmp_path: Path, text: str = BASE) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(text.encode("utf-8"))
    return path


def _folder(tmp_path: Path, name: str = "Photos") -> Path:
    folder = tmp_path / name
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "a.txt").write_text("x", encoding="utf-8")
    return folder


def _excluded(config_path: Path, path: str) -> bool:
    return directory_is_excluded(path, exclusion_patterns(load_config(config_path)))


def _junction(link: Path, target: Path) -> None:
    _winapi.CreateJunction(str(target), str(link))


def _short_name(path: Path) -> str | None:
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024)
    return buffer.value if buffer.value.lower() != str(path).lower() else None


@pytest.mark.parametrize(
    "name",
    ["a [old] b", "x[", "it's", "two  words", "éàü ñ", "R&D", "100%", "C# code", "a;b", "a, b"],
)
def test_odd_names_are_excluded_and_can_be_removed_again(tmp_path: Path, name: str) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path, name)

    added = add_excluded_folder(config_path, str(folder))

    assert added.changed
    posix = folder.as_posix()
    for form in (posix, posix.upper(), posix + "/sub", posix + "/sub/a.txt"):
        assert _excluded(config_path, form), form
    listed = [e for e in listed_exclusions(load_config(config_path)) if not e.is_name]
    assert [(e.entry, e.shown, e.removable) for e in listed] == [(added.entry, str(folder), True)]

    remove_excluded_folder(config_path, added.entry)

    assert config_path.read_bytes() == BASE.encode() + b"\n[safety]\ndeny = []\n"
    assert not _excluded(config_path, posix + "/sub")


@pytest.mark.parametrize("spelled", ["{f}\\", "{f}/", '"{f}"', "  {f}  ", "{f}\\sub\\..", "{f}."])
def test_the_spelling_typed_is_stored_as_one_plain_path(tmp_path: Path, spelled: str) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path)

    added = add_excluded_folder(config_path, spelled.format(f=folder))

    assert added.entry.casefold() == folder.as_posix().casefold()


def test_the_entry_covers_a_junction_to_it_and_a_junctions_target(tmp_path: Path) -> None:
    config_path = _config(tmp_path)
    target = _folder(tmp_path, "real")
    link = tmp_path / "link"
    _junction(link, target)

    added = add_excluded_folder(config_path, str(link))

    assert added.real_place is not None and added.real_place.casefold().endswith("/real")
    patterns = exclusion_patterns(load_config(config_path))
    for path in (link, target):
        assert first_matching_pattern(path / "sub" / "a.txt", patterns) is not None, path
    # the other way round: the target is listed, so a way in through the junction adds nothing
    config_path = _config(tmp_path)
    add_excluded_folder(config_path, str(target))
    before = config_path.read_bytes()
    again = add_excluded_folder(config_path, str(link))
    assert not again.changed and again.covered_by == target.as_posix()
    assert config_path.read_bytes() == before


def test_the_entry_covers_the_short_name(tmp_path: Path) -> None:
    folder = _folder(tmp_path, "a rather long folder name")
    short = _short_name(folder)
    if short is None:
        pytest.skip("the volume has no short names")
    config_path = _config(tmp_path)

    add_excluded_folder(config_path, short)

    assert _excluded(config_path, folder.as_posix() + "/sub")


def test_adding_a_covered_folder_changes_nothing_and_names_the_entry(tmp_path: Path) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path)
    add_excluded_folder(config_path, str(folder))
    before = config_path.read_bytes()

    inside = add_excluded_folder(config_path, str(folder / "sub"))
    named = add_excluded_folder(config_path, str(_folder(tmp_path, "keep-me-too")))

    assert (inside.changed, inside.covered_by) == (False, folder.as_posix())
    assert (named.changed, named.covered_by) == (False, "keep-me")
    assert config_path.read_bytes() == before


def _forbidden(tmp_path: Path) -> dict[str, str]:
    home = Path.home()
    return {
        "Type the full path": "Photos",
        "no folder at": str(tmp_path / "missing"),
        "is a file": str(tmp_path / "file.txt"),
        "whole drive": tmp_path.drive + "\\",
        "Windows and Program Files": "C:\\Windows",
        "Program Files folders": "C:\\Program Files (x86)\\",
        "Your user folder": str(home),
        "folder above it": str(home.parent),
        "network folder": "\\\\server\\share\\x",
        "cannot contain": str(tmp_path) + "\\*",
        "control characters": str(tmp_path) + "\\a\x01b",
        "Type the full path of": str(tmp_path) + "\\a::$INDEX_ALLOCATION",
        "cannot contain *": str(tmp_path) + "\\a?",
    }


def test_every_refusal_says_why_and_writes_nothing(tmp_path: Path) -> None:
    config_path = _config(tmp_path)
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    for reason, text in _forbidden(tmp_path).items():
        with pytest.raises(ExclusionChangeError, match=reason.replace("*", "\\*")):
            add_excluded_folder(config_path, text)
        assert config_path.read_bytes() == BASE.encode(), text
    with pytest.raises(ExclusionChangeError, match="user folder"):
        _junction(tmp_path / "to-home", Path.home())
        add_excluded_folder(config_path, str(tmp_path / "to-home"))


LOCKED = [
    "D:/x/*",
    "*/Photos",
    "re:secret",
    "D:/[ab]",
    "D:/a; D:/b",
    "D:/",
    "Photos",
    "//server/share",
    "%USERPROFILE%/x",
]


@pytest.mark.parametrize("entry", LOCKED)
def test_patterns_are_locked_and_cannot_be_removed(tmp_path: Path, entry: str) -> None:
    config_path = _config(tmp_path, f"[safety]\ndeny = ['{entry}', 'D:/other']\n")
    before = config_path.read_bytes()

    assert plain_folder(entry) is None
    with pytest.raises(ExclusionChangeError, match=r"set in config\.toml"):
        remove_excluded_folder(config_path, entry)
    assert config_path.read_bytes() == before


def test_names_the_last_entry_and_unknown_entries_are_refused(tmp_path: Path) -> None:
    config_path = _config(tmp_path)
    with pytest.raises(ExclusionChangeError, match=r"set in config\.toml"):
        remove_excluded_folder(config_path, "keep-me")
    with pytest.raises(ExclusionChangeError, match="not on the list"):
        remove_excluded_folder(config_path, "D:/nothing")

    config_path = _config(tmp_path, '[safety]\ndeny = ["D:/only"]\n')
    with pytest.raises(ExclusionChangeError, match="last excluded folder"):
        remove_excluded_folder(config_path, "D:/only")
    assert config_path.read_bytes() == b'[safety]\ndeny = ["D:/only"]\n'


def test_removal_says_when_another_entry_still_covers_the_folder(tmp_path: Path) -> None:
    config_path = _config(tmp_path, '[safety]\ndeny = ["D:/a", "D:/a/b"]\n')

    removed = remove_excluded_folder(config_path, "D:/a/b")

    assert removed.covered_by == "D:/a"


def test_comments_and_windows_line_endings_stay_byte_for_byte(tmp_path: Path) -> None:
    text = (
        "# mine [safety] deny = []\r\n"
        "[safety]\r\n"
        "deny = [  # the list ]\r\n"
        '    "D:/one",  # first\r\n'
        "    'D:/two'   # second\r\n"
        "]\r\n"
        "note_allow = []\r\n"
    ).replace("note_allow", "allow")
    config_path = _config(tmp_path, text)
    folder = _folder(tmp_path)

    added = add_excluded_folder(config_path, str(folder))

    assert config_path.read_bytes().decode() == text.replace(
        "'D:/two'   # second\r\n", f"'D:/two',   # second\r\n    \"{added.entry}\"\r\n"
    )
    remove_excluded_folder(config_path, added.entry)
    assert config_path.read_bytes().decode() == text.replace("'D:/two'   #", "'D:/two',   #")


@pytest.mark.parametrize(
    "before",
    [
        "[safety]\ndeny = []\n",
        '[safety]\ndeny = ["a"]\n',
        '[safety]\ndeny = ["a", ]\n',
        '[safety]\ndeny = [\n  "a",\n  "b",\n]\n',
        '[safety]\ndeny = [\n  "a",\n  "b"]\n',
        '[safety]\nallow = ["""\n[safety]\ndeny = ["""]\n',
        "[safety]\n",
        "",
        'x = 1\n[other]\ndeny = ["z"]\n',
        'safety.deny = ["a"]\n',
        "[safety] # c\ndeny=[\"a#]\", 'b]']  # ]\n[other]\nk = { deny = [1] }\n",
    ],
)
def test_one_element_is_added_and_removed_in_any_layout(before: str) -> None:
    old = tomllib.loads(before).get("safety", {}).get("deny", [])
    after = append_string(before, "safety", "deny", "new")

    assert tomllib.loads(after)["safety"]["deny"] == [*old, "new"]
    assert tomllib.loads(remove_string(after, "safety", "deny", "new"))["safety"]["deny"] == old
    for item in old:
        left = tomllib.loads(remove_string(after, "safety", "deny", item))["safety"]["deny"]
        assert left == [e for e in [*old, "new"] if e != item]


@pytest.mark.parametrize("text", ['safety = { deny = ["a"] }\n', "not toml [", "", "  \n"])
def test_a_file_that_cannot_be_patched_is_left_alone(tmp_path: Path, text: str) -> None:
    config_path = _config(tmp_path, text)

    with pytest.raises(ConfigEditError):
        add_excluded_folder(config_path, str(_folder(tmp_path)))

    assert config_path.read_bytes() == text.encode()


def test_a_missing_file_is_not_replaced_by_a_list_of_one(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"

    with pytest.raises(ConfigEditError, match="not found"):
        add_excluded_folder(config_path, str(_folder(tmp_path)))

    assert not config_path.exists()


def test_a_short_hold_is_waited_out_and_a_long_one_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path)
    real_replace = Path.replace
    failures = [2]

    def held(self: Path, target: Path) -> Path:
        if failures[0]:
            failures[0] -= 1
            error = PermissionError("held")
            error.winerror = 32
            raise error
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", held)
    monkeypatch.setattr(config_module.time, "sleep", lambda _s: None)
    add_excluded_folder(config_path, str(folder))
    assert _excluded(config_path, folder.as_posix())

    before = config_path.read_bytes()
    failures[0] = 100
    with pytest.raises(ConfigEditError, match="could not be saved"):
        add_excluded_folder(config_path, str(_folder(tmp_path, "other")))
    assert config_path.read_bytes() == before
    assert list(tmp_path.glob(".config_*")) == []


def test_a_change_written_meanwhile_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path)
    folder = _folder(tmp_path)
    real_append = config_module.append_string
    calls: list[int] = []

    def other_writer_first(*args: str) -> str:
        if not calls:
            config_path.write_bytes(BASE.encode() + b"# written meanwhile\n")
        calls.append(1)
        return real_append(*args)

    monkeypatch.setattr(config_module, "append_string", other_writer_first)

    add_excluded_folder(config_path, str(folder))

    assert b"# written meanwhile" in config_path.read_bytes()
    assert _excluded(config_path, folder.as_posix())


def test_the_switches_are_written_through_the_same_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _config(tmp_path)

    def broken(self: Path, target: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", broken)
    with pytest.raises(OSError, match="disk full"):
        set_autoclean_enabled(config_path, enabled=True)

    assert config_path.read_bytes() == BASE.encode()
    assert list(tmp_path.glob(".config_*")) == []
