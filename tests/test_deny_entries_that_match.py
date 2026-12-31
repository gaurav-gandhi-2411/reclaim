"""A `[safety] deny` entry protects what it seems to say, or is refused with a clear message."""

from __future__ import annotations

import _winapi
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from reclaim.config import Config, SafetyConfig, load_config, written_exclusion_patterns
from reclaim.safety import SafetyValidator, first_matching_pattern


def _hit(entry: str, path: str) -> bool:
    patterns = written_exclusion_patterns(Config(safety=SafetyConfig(deny=[entry])))
    return first_matching_pattern(path, patterns) is not None


@pytest.mark.parametrize(
    ("entry", "path"),
    [
        ("D:/w/[old] mine", "D:/w/[old] mine"),
        ("D:/w/[old] mine", "D:/w/[old] mine/a.txt"),
        ("D:/w/[old] mine/*", "D:/w/[old] mine/a/b.txt"),
        ("D:/w/[old] mine/", "D:/w/[old] mine/a.txt"),
        ("*/[old] mine/*", "D:/x/[old] mine/a.txt"),
        ("D:/w/proj[1]", "D:/w/proj[1]/LICENSE"),
        ("D:\\w\\proj[1]\\*.*", "D:/w/proj[1]/LICENSE"),
        ("D:/x/mine/*.*", "D:/x/mine/LICENSE"),
        ("D:/x/mine/*.*", "D:/x/mine/deep/LICENSE"),
        ("*/mine/*.*", "D:/x/mine/LICENSE"),
        ("  D:/x/mine ", "D:/x/mine/a.txt"),
        ('"D:/x/mine"', "D:/x/mine/a.txt"),
        ("D:/x/mine.", "D:/x/mine/a.txt"),
        ("D:/x/mine. /*", "D:/x/mine/a.txt"),
        ("RE:/mine/", "D:/x/mine/a.txt"),
        (" re:/mine/", "D:/x/mine/a.txt"),
        ("D:", "D:/a.txt"),
        ("//server/share/mine", "//server/share/mine/a.txt"),
        ("\\\\?\\UNC\\server\\share\\mine", "//server/share/mine/a.txt"),
        ("\\\\?\\D:\\x\\[a] b", "D:/x/[a] b/c"),
        ("[CD]:/mine/*", "D:/mine/a.txt"),
        ("D:/w/[ab]x/*", "D:/w/ax/f"),  # the reading as a pattern stays
    ],
)
def test_the_entry_protects_what_it_says(entry: str, path: str) -> None:
    assert _hit(entry, path)


@pytest.mark.parametrize(
    ("entry", "path"),
    [
        ("D:/w/proj[1]", "D:/w/proj2/a"),
        ("D:/x/mine/*.*", "D:/x/mine2/LICENSE"),
        ("D:/x/mine.", "D:/x/mine2"),
        ("*/*.*", "D:/x/LICENSE"),  # not "everything everywhere"
    ],
)
def test_nothing_else_becomes_protected(entry: str, path: str) -> None:
    assert not _hit(entry, path)


@pytest.mark.parametrize(
    "entry",
    [
        "", "  ", "mine", "mine/", "mine/*", "work/mine", "./mine", "/mine", "\\mine\\*", "D:mine",
        "~/mine", "%USERPROFILE%/mine", "file:///D:/mine", "\\\\.\\D:\\mine", "\\??\\D:\\mine",
        "\\\\?\\mine", "//", "re:", "re:(", "''",
    ],
)  # fmt: skip
def test_an_entry_that_can_never_match_is_refused(entry: str) -> None:
    with pytest.raises(ValidationError, match=r"\[safety\] deny entry"):
        SafetyConfig(deny=["D:/fine", entry])


def test_the_message_names_the_entry_and_says_what_to_write(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[safety]\ndeny = ["Photos"]\n', encoding="utf-8")
    with pytest.raises(ValidationError) as caught:
        load_config(config)
    assert "'Photos' would protect nothing" in str(caught.value)
    assert "'*/Photos/*'" in str(caught.value)


def test_the_examples_in_the_shipped_config_are_accepted() -> None:
    SafetyConfig(deny=["D:/Photos", "*/Old Backups/*", r"re:.*\.bak$"])


@pytest.mark.parametrize("name", ["[old] mine", "nodots"])
def test_every_check_protects_such_a_folder(tmp_path: Path, name: str) -> None:
    temp = tmp_path / "Temp"
    keep = temp / name / "deep" / "LICENSE"
    keep.parent.mkdir(parents=True)
    keep.write_text("mine", encoding="utf-8")
    gone = temp / "other" / "junk"
    gone.parent.mkdir()
    gone.write_text("junk", encoding="utf-8")
    for f in (keep, gone):
        for p in (f, *f.parents):
            if p == temp:
                break
            os.utime(p, (1_000_000_000, 1_000_000_000))
    entry = f"{temp.as_posix()}/{name}" + ("/*.*" if name == "nodots" else "")
    safety = SafetyValidator(Config(safety=SafetyConfig(deny=[entry])))
    assert safety.exclusion_match(temp / name, is_dir=True) is not None
    assert safety.exclusion_match(keep) is not None
    assert safety.exclusion_match(gone) is None


@pytest.mark.parametrize("deep", [False, True], ids=["short path", "path over 240 characters"])
def test_a_link_to_a_folder_below_an_excluded_one_is_excluded(tmp_path: Path, deep: bool) -> None:
    """`re:/mine$` names the folder alone, so only the folders above the real path match it."""
    base = tmp_path / ("d" * 120) if deep else tmp_path
    below = Path("e" * 120) if deep else Path("e")
    inside = base / "mine" / "sub" / below
    os.makedirs("\\\\?\\" + str(inside))  # noqa: PTH103 -- over 260 characters
    link = tmp_path / "link"
    _winapi.CreateJunction(str(base / "mine" / "sub"), str(link))
    seen = link / below
    assert seen.is_dir(), "the link leads nowhere"
    assert (len(str(seen)) < 240) and (len(str(inside)) >= 240) == deep
    safety = SafetyValidator(Config(safety=SafetyConfig(deny=["re:/mine$"])))
    for path, is_dir in ((link, True), (seen, True), (seen / "a.txt", False)):
        assert safety.path_exclusion(path, is_dir=is_dir) is not None, path
        assert safety.exclusion_match(path, is_dir=is_dir) is not None, path
