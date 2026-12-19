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
import re
import stat
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

EXCLUDED_PREFIXES: tuple[str, ...] = ("fr-en-", "intent-router", "shipdoc-extract")

_DEFAULT_SKIP_NAMES = frozenset({".git", "node_modules", "__pycache__"})
_VENV_MARKER = "pyvenv.cfg"
_SHORT_NAME = re.compile(r"~\d+(?:\.[^.]*)?$")  # `X~1` and `X~1.EXT`; `X.~1` ends in `~1` too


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


def has_short_name_component(path: str | os.PathLike[str]) -> bool:
    """True if any component looks like an 8.3 short name (`INTENT~1`, `PROJ~2.D`, `X.~1`).

    Pure string logic. A short name hides the long name the exclusion prefixes are matched on, and
    expanding it (GetLongPathName) would touch the target, so such paths are refused outright.
    """
    text = os.fspath(path).replace("/", "\\")
    return any(_SHORT_NAME.search(part) for part in text.split("\\"))


def require_not_excluded(path: str | os.PathLike[str]) -> None:
    """Raise ExcludedPathError if `path` is excluded; call before any filesystem access.

    Pure string work: the path is made absolute (`os.path.abspath`, so `.`, `..\\..`, `C:name`
    and `C:` resolve against the current directory, which may be inside a project) and both
    forms are checked. Any `~N` (8.3 short name) component is refused: pass the long name.
    """
    raw = os.fspath(path)
    absolute = os.path.abspath(raw)  # noqa: PTH100 -- Path.resolve() touches the filesystem
    for form in (raw, absolute):
        if is_excluded(form):
            raise ExcludedPathError(f"refusing hard-excluded path: {raw} (resolves to {absolute})")
        if has_short_name_component(form):
            raise ExcludedPathError(
                f"refusing path with an 8.3 short-name component (~N): {raw}; "
                "pass the long name, it cannot be expanded without touching the target"
            )


def _ancestor_chain(absolute: str) -> list[str]:
    """Every ancestor of `absolute` from the drive root down, ending with `absolute` itself."""
    drive, rest = os.path.splitdrive(absolute)
    parts = [p for p in rest.replace("/", "\\").split("\\") if p]
    chain = [drive + "\\"]
    for part in parts:
        chain.append(chain[-1].rstrip("\\") + "\\" + part)
    return chain


def require_safe_root(path: str | os.PathLike[str]) -> str:
    """Validate a root / output path before use; return its absolute form.

    1. `require_not_excluded` (pure string: abspath, exclusion, `~N`).
    2. `lstat` each ancestor from the drive down (non-excluded strings by step 1, so statting them
       is allowed) and the path itself; refuse if any is a reparse point (junction/symlink), since
       an innocent name can point into a project. A component that does not exist ends the walk
       (an output dir that is still to be created). Any other lstat error refuses (fail closed).
    """
    require_not_excluded(path)
    absolute = os.path.abspath(os.fspath(path))  # noqa: PTH100 -- pure string work
    for p in _ancestor_chain(absolute):
        try:
            st = os.lstat(p)
        except (FileNotFoundError, NotADirectoryError):
            break
        except OSError as exc:
            raise ExcludedPathError(f"cannot verify {p} is not a link ({exc}); refusing") from exc
        if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ExcludedPathError(
                f"refusing {absolute}: {p} is a junction/symlink (its target is not checked)"
            )
    return absolute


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

    Raises ExcludedPathError if `directory` is excluded or is/sits under a reparse point (see
    `require_safe_root`), before scandir. Reparse-point entries are reported in counters and not
    returned (never followed).
    """
    return _listdir(require_safe_root(directory), counters)


def _listdir(directory: str, counters: Counters | None = None) -> list[Entry]:
    """guarded_listdir for a directory already validated (walk roots; children by string)."""
    if is_excluded(directory):
        raise ExcludedPathError(f"refusing hard-excluded path: {directory}")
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
    excluded `root`, or one that is/sits under a junction or symlink, outright (ExcludedPathError).
    """
    stack = [require_safe_root(root)]
    while stack:
        for entry in _listdir(stack.pop(), counters):
            if entry.is_dir:
                stack.append(entry.path)
                if include_dirs:
                    yield entry
            elif entry.is_file:
                yield entry


def _norm(path: str) -> str:
    return path.lower().replace("/", "\\").rstrip("\\")


def _under(path: str, prefix: str) -> bool:
    """Component-aware: path equals prefix or starts with prefix plus a separator."""
    return path == prefix or path.startswith(prefix + "\\")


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
    subtree is not searched for nested venvs. A prefix matches whole path components only (the dir
    itself or a descendant, never a sibling sharing the leading characters). Refuses an excluded
    or link-reached `home` (see `require_safe_root`).
    """
    skip_low = tuple(_norm(s) for s in skip)
    found: list[str] = []
    stack = [(require_safe_root(home), 0)]
    while stack:
        d, depth = stack.pop()
        if is_excluded(d) or any(_under(_norm(d), s) for s in skip_low):
            continue
        entries = _listdir(d, counters)
        if any(e.name == _VENV_MARKER for e in entries):
            found.append(d)
            continue
        if depth >= max_depth:
            continue
        stack.extend((e.path, depth + 1) for e in entries if e.is_dir and e.name not in skip_names)
    return sorted(found)
