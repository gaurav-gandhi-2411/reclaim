from __future__ import annotations

# ADR-0058: the scan index holds nothing about the inside of an excluded folder. This module turns
# rows an older build wrote there into the folder's one row. It works on path text and database
# rows. The disk is asked one thing only: where the topmost folders of the index really are. A scan
# follows no link inside its root, so only the root itself can have been reached through one.
from collections.abc import Callable, Container, Sequence
from pathlib import Path

from reclaim.exclusion_guard import require_exclusions
from reclaim.exclusion_locations import is_remote_drive
from reclaim.index import ScanIndex
from reclaim.safety import directory_is_excluded, root_exclusion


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
    folders: set[str] = set()
    above: set[str] = set()
    for path, is_dir in index.iter_paths(under):
        if is_dir:
            folders.add(path)
        parent = path.rpartition("/")[0]
        above.add(parent)
        root = find(parent) if parent else None
        if root is not None:
            inside[root] = inside.get(root, 0) + 1
        elif is_dir and find(path) is not None and path.lower() not in done:
            inside.setdefault(path, 0)
    # A scan root may have a row of its own or not: then the folders in it are asked about as well.
    tops = (above - folders) | {f for f in folders if f.rpartition("/")[0] not in folders}
    for top in sorted(tops, key=len):
        in_one = any(top == root or top.startswith(root + "/") for root in inside)
        if not in_one and find(top) is None:
            _add_by_real_place(index, patterns, top, done, inside)
    return inside


def _add_by_real_place(
    index: ScanIndex,
    patterns: Sequence[str],
    top: str,
    done: Container[str],
    inside: dict[str, int],
) -> None:
    """The same for the rows below `top`, by where it really is."""
    if top[1:2] != ":" or is_remote_drive(top[:2]):
        return  # a server that is gone can take a minute
    hit, rooted = root_exclusion(Path(top + "/"), patterns)
    if hit is None and rooted is patterns:
        return  # it is its own real place
    if hit is not None:
        rows = sum(path != top for path, _ in index.iter_paths(Path(top + "/")))
        if rows or top.lower() not in done:
            inside[top] = rows
        return
    find = excluded_root_finder(rooted)
    found: dict[str, int] = {}
    for path, is_dir in index.iter_paths(Path(top + "/")):
        root = find(path.rpartition("/")[0])
        if root is not None:
            found[root] = found.get(root, 0) + 1
        elif is_dir and find(path) is not None and path.lower() not in done:
            found.setdefault(path, 0)
    inside.update(found)


def collapse_excluded_rows(
    index: ScanIndex, patterns: Sequence[str], *, under: Path | None = None
) -> tuple[int, int]:
    """Replaces every row inside an excluded folder with the folder's one row, sizes kept.
    Returns `(folders, rows_removed)`."""
    todo = rows_inside_excluded(index, patterns, under=under)
    return len(todo), sum(index.collapse_to_excluded(root) for root in sorted(todo))
