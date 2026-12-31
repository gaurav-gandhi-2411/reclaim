"""A `[safety] deny` entry protects what it says as a pattern, and what a person means by it."""

from __future__ import annotations

import _winapi
import os
import random
from pathlib import Path

import pytest

from reclaim.config import (
    Config,
    ExclusionsConfig,
    SafetyConfig,
    load_config,
    written_exclusion_patterns,
)
from reclaim.safety import SafetyValidator, first_matching_pattern, slug_excluded


def _hit(entry: str, path: str) -> bool:
    patterns = written_exclusion_patterns(Config(safety=SafetyConfig(deny=[entry])))
    return first_matching_pattern(path, patterns) is not None


@pytest.mark.parametrize(
    ("entry", "path"),
    [
        ("D:/w/[old] mine", "D:/w/[old] mine"),
        ("D:/w/[old] mine", "D:/w/[old] mine/a.txt"),
        ("D:/w/[old] mine/*", "D:/w/[old] mine/a/b.txt"),
        ("D:/w/[old] mine/", "D:/w/[old] mine"),
        ("*/[old] mine/*", "D:/x/[old] mine/a.txt"),
        ("[old] mine", "D:/x/[old] mine/a.txt"),
        ("D:/w/[[]a] [b]", "D:/w/[a] [b]/f"),
        ("D:/w/proj[1]", "D:/w/proj[1]/LICENSE"),
        ("D:\\w\\proj[1]\\*.*", "D:/w/proj[1]/LICENSE"),
        ("D:/x/mine/*.*", "D:/x/mine/LICENSE"),
        ("D:/x/mine/*.*", "D:/x/mine/deep/LICENSE"),
        ("D:/x/mine./*.*", "D:/x/mine/LICENSE"),
        ("*/mine/*.*", "D:/x/mine/LICENSE"),
        ("  D:/x/mine ", "D:/x/mine/a.txt"),
        ('"D:/x/mine"', "D:/x/mine/a.txt"),
        ("D:/x/mine.", "D:/x/mine/a.txt"),
        ("D:/x/mine. /*", "D:/x/mine/a.txt"),
        ("*/mine.", "D:/x/mine/a.txt"),
        ("D:/x/**/raw", "D:/x/raw/a"),
        ("D:\\\\x\\\\mine", "D:/x/mine/a"),
        ("D:/x/./mine", "D:/x/mine/a"),
        ("D:/x/y/../mine", "D:/x/mine/a"),
        ("D:/x/a/*; D:/x/b", "D:/x/a/f"),
        ("D:/x/a/*; D:/x/b", "D:/x/b/f"),
        ('D:/x/a, "D:/x/b"', "D:/x/b/f"),
        ("'D:/x/a', 'D:/x/b'", "D:/x/a/f"),
        ("'D:/x/a', 'D:/x/b'", "D:/x/b/f"),
        ('"D:\\x\\a"; "D:\\x\\b"', "D:/x/a/f"),
        ('"D:\\x\\a"; "D:\\x\\b"', "D:/x/b/f"),
        ('"D:/x/a; D:/x/b"', "D:/x/a/f"),
        ('"D:/x/a; D:/x/b"', "D:/x/b/f"),
        ("'D:/x/a, D:/x/b'", "D:/x/a/f"),
        ("'D:/x/a, D:/x/b'", "D:/x/b/f"),
        (" re:/z/", "D:/z/a"),
        ("D:/x/a; //srv/s/b", "//srv/s/b/f"),
        ("D:/x/a, \\\\srv\\s\\b", "//srv/s/b/f"),
        ("mine; other", "D:/x/mine/f"),
        ("mine; other", "D:/x/other/f"),
        ("D:/x/a;", "D:/x/a/f"),
        ("D:/x/a, ", "D:/x/a/f"),
        ('"D:/x/a; b"', "D:/x/a; b/f"),
        ("D:/x/Doe, Jane", "D:/x/Doe, Jane/f"),
        ("'D:/x/mine'", "D:/x/mine/f"),
        ('" D:/x/mine "', "D:/x/mine/f"),
        ("D:\temp", "D:/temp/f"),
        ("D:\backup", "D:/backup/f"),
        ("D:\files\new\raw", "D:/files/new/raw/f"),
        ("Photos*", "D:/x/Photos 2020/a"),
        ("proj?/raw", "D:/x/proj1/raw/a"),
        ("  C--Users-me-secret*", "C--Users-me-secret-x"),
        ("D:/x/../../mine.", "D:/mine/f"),
        ("mine", "D:/x/mine/a.txt"),
        ("mine/*", "D:/x/mine/a.txt"),
        ("./work/mine", "D:/x/work/mine/a.txt"),
        ("/x/mine", "D:/x/mine/a.txt"),
        ("D:mine", "D:/mine/a.txt"),
        ("file:///D:/x/mine", "D:/x/mine/a.txt"),
        ("D:", "D:/a.txt"),
        ("//server/share/mine.", "//server/share/mine/a.txt"),
        ("\\\\?\\UNC\\server\\share\\mine", "//server/share/mine/a.txt"),
        ("\\\\?\\D:\\x\\[a] b", "D:/x/[a] b/c"),
        ("RE:/mine/", "D:/x/mine/a.txt"),
        (" re:/mine/", "D:/x/mine/a.txt"),
        (r"re:D:\\x\\mine", "D:/x/mine/a.txt"),
    ],
)
def test_the_entry_protects_what_a_person_means(entry: str, path: str) -> None:
    assert _hit(entry, path)


@pytest.mark.parametrize(
    "entry",
    [
        "~/mine",
        "%USERPROFILE%/mine",
        "%USERPROFILE%\\mine",
        '"~/mine"',
        "D:/x/a, ~/mine",
        "D:/x/a, %USERPROFILE%/mine",
        "'~/a; ~/mine'",
    ],
)
def test_a_folder_in_the_home_folder_can_be_written_short(entry: str) -> None:
    assert _hit(entry, f"{Path.home().as_posix()}/mine/a.txt")
    assert not _hit(entry, "D:/somebody/else/a.txt")


@pytest.mark.parametrize("entry", ["~", "~/", "%USERPROFILE%", "D:/x/a; ~", "~/x; ~"])
def test_the_home_folder_itself_can_be_written_short(entry: str) -> None:
    assert _hit(entry, f"{Path.home().as_posix()}/a.txt")
    assert not _hit(entry, "D:/somebody/else/a.txt")


@pytest.mark.parametrize(
    ("entry", "path"),
    [
        ("C*Photos*", "C:/Users/me/Photos/a"),
        ("D*/mine/*", "D:/x/mine/a"),
        ("D?/mine/*", "D:/mine/a"),
        ("D[:]/mine/*", "D:/mine/a"),
        ("[CD]:/mine/*", "D:/mine/a.txt"),
        ("?:/mine/*", "D:/mine/a"),
        ("D:*", "D:/a"),
        ("//?erver/share/mine/*", "//server/share/mine/a"),
        ("/*/mine/*", "//server/share/mine/a"),
        ("D:/w/[ab]x/*", "D:/w/ax/f"),
        ("D:/x/mine ", "D:/x/mine "),  # such a name can exist
        ("D:/x/mine ", "D:/x/mine /a"),
        ("C--Users-me-secret*", "C--Users-me-secret-x"),
        ("re:mine\\ ", "D:/mine /a"),
    ],
)
def test_the_pattern_as_written_stays_in_force(entry: str, path: str) -> None:
    assert _hit(entry, path)


@pytest.mark.parametrize(
    ("entry", "path"),
    [
        ("D:/w/proj[1]", "D:/w/proj2/a"),
        ("D:/x/mine/*.*", "D:/x/mine2/LICENSE"),
        ("D:/x/mine.", "D:/x/mine2"),
        ("D:/x/*.", "D:/x/a.txt"),  # files without an extension, not everything
        ("D:/x/a*.", "D:/x/a1.jpg"),
        ("*/*.*", "D:/x/LICENSE"),  # not "everything everywhere"
        ("?:/*.*", "D:/x/LICENSE"),
        ("D:/x/...", "D:/x/a"),
        ("D:/x*/../mine.", "D:/mine/a"),  # nobody can say what `..` is above here
        ("D:/x/Doe, Jane", "D:/y/Jane/a"),
        ("D:/x/Doe, Jane", "D:/x/Doe/a"),
        ("C*", "D:/x/Cars/a"),
        ("[abc]x*", "D:/y/ax/f"),
        ("D:/x/../../mine.", "Q:/other/mine/f"),
        ("/[a-z]*", "D:/x"),
        ("./[!q]*", "//srv/x"),
        ("mine", "D:/x/mine2/a"),
        ("mine", "D:/x/undermine/a"),
        ("mine", "D:/x/mine.txt"),
        ("/x/mine", "D:/y/x/mine/a"),
        ("re:my ", "D:/myth"),
        ("re:foo| ", "D:/x"),
        (" re:foo|", "D:/x"),
    ],
)
def test_nothing_else_becomes_protected(entry: str, path: str) -> None:
    assert not _hit(entry, path)


@pytest.mark.parametrize(
    "entry",
    [
        "",
        "  ",
        ".",
        "/",
        "//",
        "''",
        "..",
        "./",
        "*/",
        "?/",
        "*/.",
        " */ ",
        "/*/",
        "*/../",
        "/*",
        "/*.*",
        "./*",
        " * ",
        "'*'",
        "*/x/../*",
        "*/tmp/..",
        r"re:\\",
        " re:.",
        "./re:.*",
        "./re:(old",
        "file:///re:(old",
        ";",
        ",",
        "; ;",
    ],
)
def test_an_entry_that_says_nothing_protects_nothing_and_stops_nothing(entry: str) -> None:
    assert not _hit(entry, "D:/x/a.txt")


@pytest.mark.parametrize(
    ("entry", "slug", "excluded"),
    [
        ("D:/w/[old] mine", "D--w--old--mine", True),
        ("D:/w/proj[1]", "D--w-proj-1-", True),
        ("D:/w/proj[1]", "D--w-proj1", True),  # as the pattern it is, as before
        ("D:/w/pro!j", "D--w-pro-j", True),
        ("D:/w/proj[!1]", "D--w-proj1", False),
        ("D:/w/[old] mine", "D--w--old--other", False),
        ("D:/w/[.]hidden", "D--w--hidden", True),
        ("*/my[_]proj/*", "D--w-my-proj", True),
        ("*/my[_a]proj/*", "D--w-my-proj", True),
        ("*[/]mine[/]*", "D--w-mine", True),
        ("D:/w/[]a]x", "D--w-ax", True),
        ("D:/w/[!]a]x", "D--w-bx", True),
        ("D:/w/[!]a]x", "D--w-ax", False),
    ],
)
def test_the_name_claude_gives_such_a_project_is_recognised(
    entry: str, slug: str, excluded: bool
) -> None:
    patterns = written_exclusion_patterns(Config(safety=SafetyConfig(deny=[entry])))
    assert slug_excluded(slug, patterns) is excluded


def test_what_is_written_comes_before_what_it_can_mean() -> None:
    config = Config(safety=SafetyConfig(deny=["D:/a[1]", "D:/b"]))
    assert written_exclusion_patterns(config) == [
        "D:/a[1]", "D:/b", "D:/a[1]/*", "D:/b/*", "D:/a[[]1]", "D:/a[[]1]/*",
    ]  # fmt: skip


def test_every_entry_of_a_list_is_read_and_the_project_names_stay() -> None:
    config = Config(
        safety=SafetyConfig(deny=["D:/a", "~/mine", '"D:/b"']),
        exclusions=ExclusionsConfig(project_names=["Secret"]),
    )
    patterns = written_exclusion_patterns(config)
    for path in ("D:/a/f", f"{Path.home().as_posix()}/mine/f", "D:/b/f", "D:/x/my-secret/f"):
        assert first_matching_pattern(path, patterns) is not None, path


def test_ordinary_entries_get_no_second_reading() -> None:
    entries = ["D:/Photos/*", "*/Old Backups/*", r"re:.*\.bak$"]
    assert written_exclusion_patterns(Config(safety=SafetyConfig(deny=entries))) == entries


def test_no_entry_protects_less_than_its_plain_pattern() -> None:
    rng = random.Random(42)  # noqa: S311 -- a repeatable choice of test data
    pieces = [
        "D:", "/", "\\", "*", "?", "[", "]", "[ab]", "mine", "a", ".", "..", " ", "~", "%X%",
        "re:", ";", ",", "'", '"', "**", "*.*", "//", "x.y",
    ]  # fmt: skip
    names = ["mine", "a", "b", "[ab]", "x.y", "mine ", "a.", "..", "~"]
    hits = 0
    for _ in range(3_000):
        entry = "".join(rng.choices(pieces, k=rng.randint(1, 6)))
        path = "D:/" + "/".join(rng.choices(names, k=rng.randint(1, 3)))
        try:
            plain = first_matching_pattern(path, [entry]) is not None
        except Exception:  # noqa: S112 -- a broken pattern raises, as it did before
            continue
        hits += plain
        assert _hit(entry, path) or not plain, (entry, path)
        if _hit(entry, "Q:/zz/0"):  # nothing anybody wrote here means that one
            assert first_matching_pattern("Q:/zz/0", [entry]) is not None, entry
    assert hits > 50


def test_the_shipped_configs_say_the_same_about_the_list() -> None:
    root = Path(__file__).parents[1]
    texts = [
        (root / name).read_text(encoding="utf-8").split("[safety]")[1].split("allow = []")[0]
        for name in ("config.example.toml", "packaging/config.default.toml")
    ]
    assert texts[0] == texts[1]
    assert load_config(root / "packaging" / "config.default.toml").safety.deny == []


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
