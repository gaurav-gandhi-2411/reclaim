from __future__ import annotations

# A folder excluded by its plain path, without `/*`, after the last scan: nothing in it may be
# offered or taken. The pattern matches the folder itself only, never the things in it.
import os
import sys
import time
from pathlib import Path

import pytest

from reclaim.config import Config, exclusion_patterns, written_exclusion_patterns
from reclaim.detectors import generate_candidates
from reclaim.executor import SafetyInvariantError, apply_batch
from reclaim.index import ScanIndex
from reclaim.safety import SafetyValidator, root_exclusion, slug_excluded, subtree_exclusion_match
from reclaim.scanner import scan_tree

OLD = time.time() - 400 * 86400
FILES = ("Temp/sess/keep.txt", "app/package.json", "app/node_modules/x/index.js")


@pytest.fixture
def mine(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / "mine"
    for rel in FILES:
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(b"x" * 50)
    for path in sorted(folder.rglob("*"), reverse=True):
        os.utime(path, (OLD, OLD))
    return folder


def _config(mine: Path, deny: list[str]) -> Config:
    base = Config()
    temp = base.categories.temp_and_browser_caches.model_copy(
        update={"temp_roots": [str(mine / "Temp")], "cache_paths": []}
    )
    return base.model_copy(
        update={
            "safety": base.safety.model_copy(update={"deny": deny}),
            "exclusions": base.exclusions.model_copy(update={"project_names": ["no-such-name"]}),
            "categories": base.categories.model_copy(update={"temp_and_browser_caches": temp}),
        }
    )


FORMS = ["{0}", "{0}/", "{0}/*", "{1}", "*/mine", "re:/mine$", "//?/{0}", "//?/{0}/*"]


@pytest.mark.parametrize("form", FORMS)
def test_nothing_in_it_is_offered_or_taken(tmp_path: Path, mine: Path, form: str) -> None:
    open_config = _config(mine, [])
    config = _config(mine, [form.format(mine.as_posix(), mine.parent.as_posix())])
    with ScanIndex(tmp_path / "i.sqlite3") as index:
        scan_tree(tmp_path / "work", index, excluded_patterns=("*no-such-name*",))
        found = generate_candidates(index, open_config, SafetyValidator(open_config))
        assert {c.path.name for c in found} == {"sess", "node_modules"}
        safety = SafetyValidator(config)
        assert generate_candidates(index, config, safety) == []
        # Offered before the exclusion was written: refused when it is applied.
        with pytest.raises(SafetyInvariantError, match="USER_"):
            apply_batch(
                found,
                safety=safety,
                method="vault",
                apply=True,
                vault_dir=tmp_path / "vault",
                manifest_path=tmp_path / "m.jsonl",
                scan_index=index,
            )
    assert all((mine / rel).exists() for rel in FILES)


@pytest.mark.parametrize("form", FORMS)
def test_every_way_to_ask_says_so(mine: Path, form: str) -> None:
    pattern = form.format(mine.as_posix(), mine.parent.as_posix())
    safety = SafetyValidator(_config(mine, [pattern]))
    beside = mine.parent.parent / "other" / "mine2" / "f.txt"
    for _ in range(2):  # the second answer comes from memory
        for path, is_dir in ((mine / FILES[0], False), (mine / "Temp" / "sess", True)):
            assert safety.exclusion_match(path, is_dir=is_dir) is not None
            assert safety.exclusion_match(path, is_dir=is_dir, lexical=True) is not None
            assert safety.path_exclusion(path, is_dir=is_dir) is not None
            assert safety.text_exclusion(path) is not None
        assert safety.exclusion_match(beside) is None
        assert safety.path_exclusion(beside) is None
        assert safety.text_exclusion(beside) is None
    if not pattern.startswith("//?/"):  # that prefix goes when the list is built
        assert root_exclusion(mine / "Temp" / "sess", (pattern,))[0] == pattern
    assert root_exclusion(beside.parent, (pattern,))[0] is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows/NTFS only")
def test_reached_through_a_junction(tmp_path: Path, mine: Path) -> None:
    """The exclusion names the real folder, the path goes through a link to a folder in it."""
    import _winapi

    link = tmp_path / "link"
    _winapi.CreateJunction(str(mine / "Temp"), str(link))
    pattern = mine.as_posix()
    safety = SafetyValidator(_config(mine, [pattern]))
    assert safety.exclusion_match(link / "sess", is_dir=True) is not None
    assert safety.path_exclusion(link / "sess" / "keep.txt") is not None
    assert root_exclusion(link / "sess", (pattern,))[0] == pattern


@pytest.mark.parametrize("form", FORMS)
def test_something_in_it_is_not_looked_at(
    monkeypatch: pytest.MonkeyPatch, mine: Path, form: str
) -> None:
    """The text decides: asking for the real path would already touch the excluded folder."""
    pattern = form.format(mine.as_posix(), mine.parent.as_posix())
    safety = SafetyValidator(_config(mine, [pattern]))
    looked: list[Path] = []
    monkeypatch.setattr("reclaim.safety._canonical_path", lambda p: looked.append(p) or p)
    monkeypatch.setattr("reclaim.safety._also_resolved", lambda p: looked.append(p))
    for path in (mine / FILES[0], mine / "Temp" / "sess"):
        assert safety.path_exclusion(path) is not None
        assert safety.exclusion_match(path) is not None
    assert looked == []


def test_a_new_list_is_not_answered_from_the_old_one(
    monkeypatch: pytest.MonkeyPatch, mine: Path
) -> None:
    safety = SafetyValidator(_config(mine, []))
    path = mine / FILES[0]
    assert safety.path_exclusion(path) is None
    monkeypatch.setattr(safety._user_exclusions, "recent", lambda: (mine.as_posix(),))
    assert safety.path_exclusion(path) == mine.as_posix()


def test_the_list_holds_the_contents_of_a_plain_folder() -> None:
    config = _config(
        Path("D:/x"),
        [
            "D:/a",
            "D:\\b\\",
            "D:/c/*",
            "*.bak",
            "re:/d$",
            "",
            " ",
            "*/",
            "\\\\?\\D:\\e",
            "//?/unc/s/f",
        ],
    )
    assert written_exclusion_patterns(config) == [
        *("D:/a", "D:\\b\\", "D:/c/*", "*.bak", "re:/d$", "", " ", "*/", "D:/e", "//s/f"),
        "*no-such-name*",
        *("D:/a/*", "D:\\b/*", "*.bak/*", "D:/e/*", "//s/f/*"),
        *("D:/b", "D:/b/*"),
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows/NTFS only")
def test_checks_that_ask_the_list_directly_know_it_too(tmp_path: Path, mine: Path) -> None:
    """A link to a folder in it is not followed; a project below it has an excluded slug."""
    import _winapi

    patterns = exclusion_patterns(_config(mine, [mine.as_posix()]))
    outside = tmp_path / "outside"
    outside.mkdir()
    _winapi.CreateJunction(str(mine / "Temp"), str(outside / "link"))
    assert subtree_exclusion_match(outside, patterns, match_junction_targets=True) is not None
    slug = "".join(c if c.isalnum() else "-" for c in str(mine / "app"))
    assert slug_excluded(slug, patterns)
