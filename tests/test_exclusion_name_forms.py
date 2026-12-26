from __future__ import annotations

# The forms an excluded name can take on disk and still has to be recognised in (review of
# 2026-12-26): the folder itself for a `*/name/*` glob, a composed or decomposed accent, and
# Claude Code's slug of the project's path.
from pathlib import Path

import pytest

from reclaim.regenerable import _aged_children
from reclaim.safety import first_matching_pattern, slug_excluded, subtree_exclusion_match

COMPOSED, DECOMPOSED = "caf\u00e9", "cafe\u0301"


def test_a_glob_for_a_folders_content_also_matches_the_folder_itself() -> None:
    # `deny = ["*/Old Backups/*"]` is the example in the shipped config. `Path("x/")` drops the
    # slash, so the folder itself was never matched and could be listed, or removed when empty.
    assert first_matching_pattern("C:/w/Old Backups", ["*/Old Backups/*"], is_dir=True)
    assert first_matching_pattern("C:/w/Old Backups/a", ["*/Old Backups/*"])
    assert first_matching_pattern("C:/w/Old Backups", ["*/Old Backups/*"]) is None  # a file
    assert first_matching_pattern("C:/w/Older Backups", ["*/Old Backups/*"], is_dir=True) is None


@pytest.mark.parametrize("on_disk", [COMPOSED, DECOMPOSED])
@pytest.mark.parametrize("written", [COMPOSED, DECOMPOSED])
def test_an_accent_matches_in_both_forms(on_disk: str, written: str) -> None:
    for pattern in (f"*{written}*", f"*/{written}/*", f"re:{written}"):
        assert first_matching_pattern(f"C:/w/{on_disk}/x", [pattern]) == pattern
        assert first_matching_pattern("C:/w/cafe/x", [pattern]) is None


@pytest.mark.parametrize(
    ("slug", "pattern", "expected"),
    [
        ("C--work-secret-proj", "*secret_proj*", True),
        ("C--work-secret-proj", "re:secret_proj", True),
        ("C--work-proj", r"re:(^|[\\/])work[\\/]proj([\\/]|$)", True),
        ("C--work-proj", r"re:(?i)\\work\\proj", True),
        ("C--work-other", r"re:work[\\/]proj", False),
        ("a-b", r"re:a\.b", True),
        ("x12", r"re:x\d{2}", True),
        ("x1y", r"re:x\d{2}", False),
        ("abc", "re:(?P<q>a)b(?=c)", True),
        ("C--w-foob", "*/w/foo[!a]", True),
        ("C--w-fooa", "*/w/foo[!a]", False),
        ("C--w-hey-x", "*hey!x*", True),
        ("C--w-cafe-", f"*/w/{COMPOSED}", True),  # the slug of a decomposed folder name
        ("C--w-caf-", f"*/w/{DECOMPOSED}", True),
    ],
)
def test_slug_forms(slug: str, pattern: str, expected: bool) -> None:
    assert slug_excluded(slug, [pattern]) is expected


def test_the_clean_never_removes_an_excluded_folder_named_by_a_content_glob(
    tmp_path: Path,
) -> None:
    """The consequence of the first test: an old, EMPTY excluded folder has nothing beneath it
    that could match, so only the folder's own name protects it."""
    import os

    from reclaim.regenerable import CommandResult, RegenerableEnv

    temp = tmp_path / "Temp"
    kept, removed = temp / "Old Backups", temp / "plain"
    for folder in (kept, removed):
        folder.mkdir(parents=True)
        os.utime(folder, (1.0, 1.0))
    env = RegenerableEnv(
        home=tmp_path,
        local_appdata=tmp_path,
        temp_roots=(temp,),
        crash_dump_roots=(),
        now=lambda: 2_000_000_000.0,
        running_process_names=lambda: frozenset(),
        which=lambda _n: None,
        run_command=lambda *_a: CommandResult(0, "", ""),
        has_open_handle=lambda _p: False,
        excluded_patterns=("*/Old Backups/*",),
    )
    result = _aged_children(temp, env, "aged_temp", "temp0", "Old temp files", apply=True)
    assert not removed.exists()
    assert kept.exists() and len(result.excluded) == 1


def test_an_empty_excluded_folder_deep_in_a_tree_protects_the_tree(tmp_path: Path) -> None:
    (tmp_path / "old" / "a" / "proj").mkdir(parents=True)
    (tmp_path / "old" / "b").mkdir()
    assert subtree_exclusion_match(tmp_path / "old", ["*/proj/*"]) == "*/proj/*"
    assert subtree_exclusion_match(tmp_path / "old" / "b", ["*/proj/*"]) is None


def test_a_file_named_like_an_excluded_folder_is_not_a_folder(tmp_path: Path) -> None:
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "proj").write_bytes(b"x")
    assert subtree_exclusion_match(tmp_path / "old", ["*/proj/*"]) is None
