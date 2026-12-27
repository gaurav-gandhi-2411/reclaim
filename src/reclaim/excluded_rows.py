from __future__ import annotations

# ADR-0058: the scan index holds nothing about the inside of an excluded folder. This module turns
# rows an older build wrote there into the folder's one row. It works on path text and database
# rows only: no filesystem call, so it is safe to run on any index for any exclusion list.
from collections.abc import Callable, Sequence
from pathlib import Path

from reclaim.exclusion_guard import require_exclusions
from reclaim.index import ScanIndex
from reclaim.safety import directory_is_excluded


def excluded_root_finder(patterns: Sequence[str]) -> Callable[[str], str | None]:
    """A function giving, for a directory's POSIX path, the outermost excluded folder it is in
    (itself included), or None. Memoised per directory: an index has far fewer than it has files."""
    memo: dict[str, str | None] = {}

    def find(directory: str) -> str | None:
        pending: list[str] = []
        current = directory
        while current not in memo:
            pending.append(current)
            parent = current.rpartition("/")[0]
            if not parent or parent == current:
                break
            current = parent
        for path in reversed(pending):
            parent = path.rpartition("/")[0]
            above = memo.get(parent) if parent else None
            if above is None and directory_is_excluded(path, patterns):
                above = path
            memo[path] = above
        return memo[directory]

    return find


def rows_inside_excluded(
    index: ScanIndex, patterns: Sequence[str], *, under: Path | None = None
) -> dict[str, int]:
    """Excluded folder -> number of rows strictly inside it. Only folders that need work appear: a
    folder that already has its one aggregate row and nothing below it does not."""
    require_exclusions(patterns, "look for rows of excluded folders")
    find = excluded_root_finder(patterns)
    done = index.excluded_aggregates(under)
    inside: dict[str, int] = {}
    for path, is_dir in index.iter_paths(under):
        parent = path.rpartition("/")[0]
        root = find(parent) if parent else None
        if root is not None:
            inside[root] = inside.get(root, 0) + 1
        elif is_dir and find(path) is not None and path.lower() not in done:
            inside.setdefault(path, 0)
    return inside


def collapse_excluded_rows(
    index: ScanIndex, patterns: Sequence[str], *, under: Path | None = None
) -> tuple[int, int]:
    """Replaces every row inside an excluded folder with the folder's one row, sizes kept.
    Returns `(folders, rows_removed)`."""
    todo = rows_inside_excluded(index, patterns, under=under)
    return len(todo), sum(index.collapse_to_excluded(root) for root in sorted(todo))
