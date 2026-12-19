from __future__ import annotations

# Structural guard for the owner's HARD EXCLUSION (permanent, set 2026-10-02): operator tools must
# never open, list or stat anything inside fr-en-transformer, shipdoc-extract or intent-router.
#
# Three slips happened because exclusion was checked AFTER touching the filesystem, or by a
# substring that missed the projects' worktrees. The rule here: exclusion is decided from the path
# STRING alone, before any call that can touch the filesystem (scandir on the dir, stat/is_dir/
# is_file/is_symlink/inode on an entry), and a walk refuses an excluded root outright.
#
# Prefixes, not names: the projects' worktrees and siblings do not carry the full project name.
# Real top-level dirs under ml-projects include `fr-en-transformer-staging`,
# `fr-en-transformer-wt-v022`, 25 `fr-en-wt-*` worktrees (e.g. `fr-en-wt-eval`) and
# `intent-router-prep`. A bare "fr-en-transformer" substring match missed all `fr-en-wt-*` dirs
# (the 18 Dec 2026 uv-cache measurement stat'ed files in 15 of their venvs).
#
# Over-exclusion is accepted and deliberate: ANY path component, at any depth, that starts with a
# prefix (case-insensitive) is treated as excluded, including a non-project dir that merely happens
# to be named e.g. `fr-en-notes`. A false positive only means a tool skips a directory; a false
# negative is a hard-rule breach.
import os
import stat
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

EXCLUDED_PREFIXES: tuple[str, ...] = ("fr-en-", "intent-router", "shipdoc-extract")

_DEFAULT_SKIP_NAMES = frozenset({".git", "node_modules", "__pycache__"})
_VENV_MARKER = "pyvenv.cfg"


class ExcludedPathError(ValueError):
    """A tool was asked to touch a path inside a hard-excluded project."""


def is_excluded(path: str | os.PathLike[str]) -> bool:
    """True if any component of `path` starts (case-insensitively) with an excluded prefix.

    Pure string logic: no filesystem call of any kind. Handles `\\\\?\\` / `\\\\.\\` prefixes,
    forward and back slashes, trailing separators and mixed case.
    """
    text = os.fspath(path).replace("/", "\\")
    prefixes = tuple(p.lower() for p in EXCLUDED_PREFIXES)
    for part in text.split("\\"):
        low = part.lower()
        if low and low.startswith(prefixes):
            return True
    return False


def require_not_excluded(path: str | os.PathLike[str]) -> None:
    """Raise ExcludedPathError if `path` is excluded; call before any filesystem access."""
    if is_excluded(path):
        raise ExcludedPathError(f"refusing hard-excluded path: {os.fspath(path)}")


@dataclass(frozen=True, slots=True)
class Entry:
    """A non-excluded, non-reparse directory entry (one lstat taken, after the exclusion check)."""

    name: str
    path: str
    is_dir: bool
    is_file: bool
    size: int


Counters = defaultdict[str, int]


def guarded_listdir(directory: str, counters: Counters | None = None) -> list[Entry]:
    """List `directory`; excluded entries are dropped by path BEFORE any method is called on them.

    Raises ExcludedPathError if `directory` itself is excluded (before scandir). Reparse points are
    reported in counters and not returned (never followed).
    """
    require_not_excluded(directory)
    cnt: Counters = counters if counters is not None else defaultdict(int)
    try:
        it = os.scandir(directory)
    except OSError:
        cnt["unreadable_dirs"] += 1
        return []
    out: list[Entry] = []
    with it:
        for e in it:
            if is_excluded(e.path):  # path string only: nothing below runs for excluded entries
                cnt["excluded_entries_skipped"] += 1
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                cnt["unstatable"] += 1
                continue
            if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                cnt["reparse_points_skipped"] += 1
                continue
            out.append(
                Entry(
                    name=e.name,
                    path=e.path,
                    is_dir=stat.S_ISDIR(st.st_mode),
                    is_file=stat.S_ISREG(st.st_mode),
                    size=st.st_size,
                )
            )
    return out


def guarded_walk(
    root: str, *, include_dirs: bool = False, counters: Counters | None = None
) -> Iterator[Entry]:
    """Yield regular files (and directories when `include_dirs`) under `root`.

    Never follows reparse points, never enters or stats an excluded entry, and refuses an
    excluded `root` outright (ExcludedPathError).
    """
    require_not_excluded(root)
    stack = [root]
    while stack:
        for entry in guarded_listdir(stack.pop(), counters):
            if entry.is_dir:
                stack.append(entry.path)
                if include_dirs:
                    yield entry
            elif entry.is_file:
                yield entry


def find_venvs(
    home: str,
    skip: Sequence[str] = (),
    *,
    max_depth: int = 6,
    skip_names: frozenset[str] = _DEFAULT_SKIP_NAMES,
    counters: Counters | None = None,
) -> list[str]:
    """Dirs holding pyvenv.cfg under `home` (depth <= max_depth), never entering excluded paths.

    `skip` is a list of path prefixes (e.g. the cache dir) that are not searched. A venv's own
    subtree is not searched for nested venvs. Refuses an excluded `home`.
    """
    require_not_excluded(home)
    skip_low = tuple(s.lower() for s in skip)
    found: list[str] = []
    stack = [(home, 0)]
    while stack:
        d, depth = stack.pop()
        if is_excluded(d) or (skip_low and d.lower().startswith(skip_low)):
            continue
        entries = guarded_listdir(d, counters)
        if any(e.name == _VENV_MARKER for e in entries):
            found.append(d)
            continue
        if depth >= max_depth:
            continue
        stack.extend((e.path, depth + 1) for e in entries if e.is_dir and e.name not in skip_names)
    return sorted(found)
