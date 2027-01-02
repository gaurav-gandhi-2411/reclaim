from __future__ import annotations

import bisect
import contextlib
import dataclasses
import hashlib
import math
import os
import re
import shutil
import sqlite3
import stat
import statistics
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import structlog

from reclaim.config import Config, exclusion_patterns
from reclaim.dirlist import ListingUnsupported, list_directory
from reclaim.exclusion_guard import require_exclusions
from reclaim.index import ScanIndex
from reclaim.models import FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, FILE_ATTRIBUTE_REPARSE_POINT
from reclaim.safety import (
    RealFolders,
    RootedPatterns,
    first_matching_pattern,
    real_path_text,
    slug_excluded,
)
from reclaim.safety_env import assert_not_real_profile_under_pytest
from reclaim.scanner import long_path

# Disk growth attribution (docs/specs/disk-growth-attribution.md, ADR-0046): a READ-ONLY,
# budgeted sampler of folder sizes plus the pure analysis (window growth, anomaly detection) over
# the stored series. Nothing here deletes, moves or opens a file; the only write is Reclaim's own
# growth.sqlite3.

logger = structlog.get_logger(__name__)

GIB = 1024**3
RETENTION_DAYS = 400  # spec §1.6
_DIR_ATTRIBUTE = 0x10
_SYSTEM_FILES = ("pagefile.sys", "hiberfil.sys", "swapfile.sys")
# One aggregate line for everything the user excluded (spec §1.3): never walked, never named.
EXCLUDED_KEY = "<excluded projects>"


def excluded_key(patterns: Sequence[str]) -> str:
    """The aggregate's key for one exclusion list. Adding or removing an exclusion moves folders in
    or out of the aggregate, which is not growth, so each list has a series of its own and no
    figure is ever taken across a change of the list."""
    text = "\n".join(sorted(set(patterns)))
    return f"{EXCLUDED_KEY}#{hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()[:12]}"


_TOTAL_SUFFIX = "|total"
TOTAL_SUFFIX = _TOTAL_SUFFIX  # the volume-total key is path + this suffix
_OPAQUE_KEYS_MAX = 40  # biggest index opaque roots kept per snapshot: bounds the store's row count
# The dependency-folder query gets this long. Folder walk (120 s) + this stays far below the
# task's 15-minute limit; on 27 Dec 2026 the query had no limit and took the whole snapshot
# with it.
INDEX_BUDGET_S = 240.0
_SAVE_EVERY_S = 20.0  # looked at after each folder; one huge folder is saved when it is done
STOPPED_WALK = "folder sizes"
STOPPED_INDEX = "dependency folders"
INDEX_UNREADABLE = "scan index unreadable"
STOPPED_EXCLUSIONS = "the excluded folders or the settings changed"
_DRILL_SHARE = 0.6  # a descendant explaining >= 60% of an ancestor's growth is the better name

Entry = tuple[str, int, int]  # (name, attributes, size) of one listed directory entry
ListFn = Callable[[str], list[Entry]]
Point = tuple[float, int]  # (unix seconds, bytes)
# Spec 1.5 window freshness (see AnomalyConfig): 6 h is 1.5x the 4-hourly snapshot cadence.
DEFAULT_START_SLACK_S = 6 * 3600.0
DEFAULT_END_AGE_S = 3600.0
# ADR-0060, what `GrowthStore.cut_offs` says about a folder whose newest measurement was cut off:
# its turn may just have come late, so it goes first next time; or one snapshot is not enough.
GO_FIRST, SPLIT = 1, 2
# How often in a row a folder that was never finished has to be cut off, wherever its turn came.
# Needed for stores from before the tries with a whole budget were marked.
_NEVER_FINISHED = 5
# A cut-off row has no observation time. Its `observed_at` says how the try went instead: nothing =
# its turn came late, a number = the seconds it had from the start of a snapshot, 0 = not a try at
# all (a new key, or a folder that could not be read). Older versions ignore it on such rows, and a
# column of its own would stop them from writing to the store.
_NO_TRY = 0.0
MAX_WALK_S = 480.0  # of the scheduled snapshot, whatever the config says
# A folder with more subfolders than this is not split into them: that many keys in every snapshot
# would cost more than they explain.
_PARTS_MAX = 200
# Key of what is left of a split folder. It lies inside the folder, so every exclusion that covers
# the folder covers the key, and "*" cannot be a real file name.
_REST = "*"
# One that cannot be split either would only use up a whole snapshot: it is tried this often.
_HOPELESS_EVERY_S = 7 * 86400.0
_MOVING_SHARE = 1 / 3  # of a snapshot's budget, for the folders that changed most
_MOVING_MIN = 100 * 1024**2
# The view's longer periods: newest measurement at most this old, period at most this much longer
# than the window, and at most this much shorter (snapshots are 4-hourly).
OLDER_END_AGE_S = 48 * 3600.0
OLDER_EXTRA_S = 48 * 3600.0
OLDER_SHORTER_S = 4 * 3600.0
OLDER_MAX_ROWS = 10


def norm(path: str | Path) -> str:
    """Identity of a path for de-duplication and containment checks (case/slash-insensitive)."""
    return os.path.normcase(os.path.normpath(str(path)))


def is_within(child: str, parent: str) -> bool:
    """True when normalised `child` is `parent` or lies below it."""
    return child == parent or child.startswith(parent.rstrip("\\/") + os.sep)


def fmt_gib(value: int) -> str:
    return f"{value / GIB:.1f} GiB"


# ---------------------------------------------------------------- data classes


@dataclass(frozen=True)
class Root:
    """One thing to size: a folder (walked) or a prepared aggregate (opaque/excluded)."""

    path: str
    kind: str  # cache | scratch | toplevel | sysfile | opaque | excluded | volume
    label: str
    project: str = ""
    session: str = ""


@dataclass(frozen=True)
class Measurement:
    root: Root
    bytes: int
    partial: bool = False  # lower bound: never used as a growth endpoint
    observed_at: float | None = None  # index-sourced rows carry the index scan time


@dataclass
class Snapshot:
    taken_at: float
    budget_s: float
    complete: bool
    sizes: list[Measurement] = field(default_factory=list)
    # Why part of it is missing, in words ("" = nothing was cut off). While the snapshot is
    # being taken it names the step in progress, so a run that is killed has already said where.
    stopped: str = ""


@dataclass(frozen=True)
class Environment:
    """Everything a snapshot needs to know about the machine; tests inject tmp_path roots."""

    profile: Path
    temp: Path
    volumes: list[Path]
    project_roots: list[Path]
    cache_paths: list[str]
    exclusions: list[str]


# Path tail (lower-case, forward slashes) -> the name a person knows the cache by. The tails are
# the default package/model cache locations of `config` (so a custom path with the same tail gets
# the same name) plus Docker's data dir; checked in order, first match wins.
_CACHE_LABELS: tuple[tuple[str, str], ...] = (
    ("/pip/cache", "pip cache"),
    ("/npm-cache", "npm cache"),
    ("/uv/cache", "uv cache"),
    ("/yarn/cache", "Yarn cache"),
    ("/.conda/pkgs", "conda packages"),
    ("/.m2/repository", "Maven repository"),
    ("/.gradle/caches", "Gradle caches"),
    ("/.cache/huggingface/hub", "Hugging Face cache"),
    ("/.cache/huggingface/datasets", "Hugging Face datasets cache"),
    ("/.cache/huggingface/xet", "Hugging Face xet cache"),
    ("/.cache/torch/hub", "PyTorch hub cache"),
    ("/.ollama/models", "Ollama models"),
    ("/windows/temp", "Windows Temp"),
    ("/docker", "Docker"),
)


def cache_label(path: str, temp: str | Path | None = None) -> str:
    """Display name of a cache root: "pip cache" rather than the folder name "Cache"."""
    if temp is not None and norm(path) == norm(temp):
        return "Temp"
    key = os.path.normpath(path).replace("\\", "/").lower()
    for tail, label in _CACHE_LABELS:
        if key.endswith(tail):
            return label
    return Path(path).name or path


def environment_from_config(config: Config, volumes: Sequence[Path] | None = None) -> Environment:
    """Builds the real-machine Environment. Cache paths are the ones the package/model-cache
    detectors already use (so custom `[categories.*] paths` are honoured) plus Docker's data dir."""
    from reclaim.drives import list_fixed_drives

    profile = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA") or profile / "AppData" / "Local")
    temp = Path(tempfile.gettempdir())
    caches = [
        *config.categories.package_caches.paths,
        *config.categories.model_caches.paths,
        str(local / "Docker"),  # Docker Desktop + its WSL2 vhdx live here
        str(temp),
    ]
    return Environment(
        profile=profile,
        temp=temp,
        volumes=list(volumes) if volumes is not None else list_fixed_drives(),
        project_roots=[Path(p).expanduser() for p in config.growth.project_roots],
        cache_paths=caches,
        exclusions=exclusion_patterns(config),
    )


# ---------------------------------------------------------------- bounded walker


def make_default_lister() -> ListFn:
    """Fast NTFS listing (sizes come with it); `os.scandir` for non-NTFS or on any listing error
    that is not an access failure. The volume serial is cached per drive after the first call."""
    serials: dict[str, int] = {}

    def lister(path: str) -> list[Entry]:
        drive = os.path.splitdrive(path)[0].lower()
        try:
            serial, listed = list_directory(long_path(Path(path)), serials.get(drive))
            serials[drive] = serial
            return [(e[0], e[1], e[2]) for e in listed]
        except ListingUnsupported:
            pass
        out: list[Entry] = []
        with os.scandir(path) as it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                out.append((entry.name, getattr(st, "st_file_attributes", 0), st.st_size))
        return out

    return lister


class Budget:
    """One shared wall-clock and listed-entry budget for a whole snapshot."""

    def __init__(
        self,
        wall_s: float,
        max_entries: int,
        clock: Callable[[], float],
        must_stop: Callable[[], bool] | None = None,
    ) -> None:
        self._clock = clock
        self._must_stop = must_stop
        self._wall_s = wall_s
        self._deadline = clock() + wall_s
        self._max_entries = max_entries
        self.entries = 0
        self.also_until: Callable[[], bool] | None = None  # a share, while one is being used

    def spend(self, entries: int) -> None:
        self.entries += entries

    @property
    def exhausted(self) -> bool:
        """No further folder may be listed in the walk that is going on."""
        return self.spent or (self.also_until is not None and self.also_until())

    @property
    def spent(self) -> bool:
        """The whole snapshot is over, not only a share of it."""
        if self._must_stop is not None and self._must_stop():
            return True
        return self.entries >= self._max_entries or self._clock() >= self._deadline

    def share(self, part: float) -> Callable[[], bool]:
        """A check that says when `part` of the whole budget has been used from now on."""
        until = self._clock() + self._wall_s * part
        entries = self.entries + self._max_entries * part
        return lambda: self.entries >= entries or self._clock() >= until


@dataclass
class _Frame:
    path: str
    total: int = 0
    subdirs: list[str] = field(default_factory=list)
    complete: bool = True


class SkippedRoot(OSError):
    """A root the walker refuses to enter. Subclasses OSError so it is handled exactly like an
    absent or unreadable root: no row is stored for it (not a 0-byte "complete" size, which would
    read as a measurement; not a partial lower bound either, since nothing was measured)."""


def is_reparse_point(path: str) -> bool:
    """True when `path` itself is a junction or symlink (metadata only, never follows it); a
    path that cannot be examined is treated as not a reparse point (the listing will then fail
    the same way and the root is skipped as unreadable)."""
    try:
        st = os.lstat(long_path(Path(path)))
    except OSError:
        return False
    return bool(
        getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
    ) or stat.S_ISLNK(st.st_mode)


class Walker:
    """Sums file sizes below a root. Never follows a reparse point, never lists an excluded
    directory (matched by name before any IO), and stops at the shared budget. `memo` holds the
    totals of directories that are themselves roots, so nested roots are not listed twice."""

    def __init__(
        self,
        list_fn: ListFn,
        budget: Budget,
        exclusions: Sequence[str],
        reparse_fn: Callable[[str], bool] | None = None,
        resolve_fn: Callable[[str], str] | None = None,
    ) -> None:
        require_exclusions(exclusions, "measure folder sizes")
        self._list = list_fn
        self.budget = budget
        self._exclusions = tuple(exclusions)
        # the same list, also knowing the real path of the root being measured
        self._rooted: Sequence[str] = self._exclusions
        # Folders whose children are named after a project's path (Claude Code slugs): lower-case
        # with a trailing separator. An excluded project's child there does not carry its path.
        self.slug_parents: tuple[str, ...] = ()
        self._is_reparse = reparse_fn or is_reparse_point
        self._resolve = resolve_fn or real_path_text
        self.marked: set[str] = set()  # norm paths of roots: their totals are memoised
        self.split: set[str] = set()  # norm paths of folders measured in parts
        self.memo: dict[str, int] = {}
        self._inside: dict[str, set[str] | None] = {}  # what `gone` has listed already
        self.excluded: dict[str, str] = {}  # norm path -> real path, internal only (never stored)

    def is_excluded(self, path: str) -> bool:
        if not self._exclusions:
            return False
        if first_matching_pattern(path, self._rooted, is_dir=True) is not None:
            return True
        lowered = path.lower()
        return any(
            lowered.startswith(parent)
            and slug_excluded(
                re.split(r"[\\/]", path[len(parent) :], maxsplit=1)[0], self._exclusions
            )
            for parent in self.slug_parents
        )

    def note_if_excluded(self, path: str) -> bool:
        """True (and remembered for the "Excluded projects" aggregate, never stored by name) when
        `path` is excluded: the one check every kind of root goes through before any IO."""
        if self.is_excluded(path):
            self.excluded[norm(path)] = path
            return True
        return False

    def is_link(self, path: str) -> bool:
        return self._is_reparse(path)

    def begin(self, root: str) -> bool:
        """Before the first listing at or below `root`: False when it is excluded as written or
        where it really is. From here on what is found below it is matched both ways."""
        if self.note_if_excluded(root):
            return False
        real = self._resolve(root)
        if self.note_if_excluded(real):
            return False
        self._rooted = RootedPatterns.for_root(self._exclusions, Path(root))
        return True

    def children(self, path: str) -> tuple[list[tuple[str, str]], list[Entry]]:
        """`(dirs as (name, full path), files)` of `path`; raises OSError if unreadable."""
        entries = self._list(path)
        self.budget.spend(len(entries) + 1)
        dirs: list[tuple[str, str]] = []
        files: list[Entry] = []
        for name, attrs, size in entries:
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                continue  # a junction/symlink is never followed (and is not counted)
            if attrs & _DIR_ATTRIBUTE:
                full = os.path.join(path, name)  # noqa: PTH118 -- str paths
                if self.is_excluded(full):
                    self.excluded[norm(full)] = full
                else:
                    dirs.append((name, full))
            elif not attrs & FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS:  # cloud stubs use no disk
                files.append((name, attrs, size))
        return dirs, files

    def gone(self, path: str) -> bool:
        """True when this part of a split folder is not there any more, seen in the listing of the
        folder above it: a drive that is away is not an empty one."""
        if _is_rest(path):
            path = os.path.dirname(path)  # noqa: PTH120 -- str paths
        while norm(up := os.path.dirname(path)) in self.split:  # noqa: PTH120 -- str paths
            if up not in self._inside:
                if self.budget.exhausted:
                    return False
                try:
                    self._inside[up] = {norm(full) for _, full in self.children(up)[0]}
                except FileNotFoundError:
                    self._inside[up] = None
                except OSError:
                    return False
            inside = self._inside[up]
            if inside is not None:
                return norm(path) not in inside
            path = up
        return False

    def _enter(self, path: str, *, root: bool) -> _Frame:
        try:
            dirs, files = self.children(path)
        except OSError:
            if root:
                raise
            return _Frame(path)  # unreadable subtree: contributes 0 (shows as "not attributed")
        return _Frame(path, sum(f[2] for f in files), [d[1] for d in reversed(dirs)])

    def total(self, root: str) -> tuple[int, bool]:
        """`(bytes, complete)`; a root not finished within the budget is a lower bound. Raises
        `SkippedRoot` (an OSError, so the caller treats it like an absent root) when the root is
        itself a junction/symlink or lies below one that leads into an excluded path: the walk
        only skips reparse points it meets inside a tree, so the root is checked here, with
        metadata calls only and before anything is listed. For the key of what is left of a split
        folder (`_REST`) the folder is walked without the parts that are roots of their own."""
        rest = _is_rest(root)
        if rest:
            root = os.path.dirname(root)  # noqa: PTH120 -- str paths
        if (cached := self.memo.get(norm(root))) is not None:
            return cached, True
        if self._is_reparse(root):
            raise SkippedRoot(f"root is a reparse point: {root}")
        if self.is_excluded(self._resolve(root)):
            raise SkippedRoot("root resolves into an excluded path")
        self._rooted = RootedPatterns.for_root(self._exclusions, Path(root))
        stack = [self._enter(root, root=True)]
        while True:
            frame = stack[-1]
            if frame.subdirs and not self.budget.exhausted:
                child = frame.subdirs.pop()
                if rest and (norm(child) in self.marked or norm(child) in self.split):
                    continue
                if (cached := self.memo.get(norm(child))) is not None:
                    frame.total += cached
                else:
                    stack.append(self._enter(child, root=False))
                continue
            stack.pop()
            if frame.subdirs:
                frame.complete = False  # budget ran out with directories still unlisted
            key = norm(frame.path)
            if frame.complete and key in self.marked:
                self.memo[key] = frame.total
            if not stack:
                return frame.total, frame.complete
            stack[-1].total += frame.total
            stack[-1].complete = stack[-1].complete and frame.complete


# ---------------------------------------------------------------- snapshot collection


def _plan_roots(env: Environment, walker: Walker) -> tuple[list[Root], list[Measurement]]:
    """Roots to walk (the most specific kind wins a duplicate path) and the volume-root system
    files, whose sizes come straight from the root listing without opening them."""
    roots: dict[str, Root] = {}
    sysfiles: list[Measurement] = []

    def add(root: Root) -> None:
        roots.setdefault(norm(root.path), root)

    for cache in env.cache_paths:
        if walker.note_if_excluded(cache):
            continue  # a cache root inside an excluded path is never walked or named (spec 1.3)
        add(Root(os.path.normpath(cache), "cache", cache_label(cache, env.temp)))
    claude = os.path.join(env.temp, "claude")  # noqa: PTH118 -- str paths
    try:
        if not walker.begin(claude):
            raise FileNotFoundError(claude)  # same as an absent scratch dir: nothing to list
        projects, _ = walker.children(claude)
        for project, project_dir in projects:
            if walker.budget.exhausted:
                break
            try:
                sessions, _ = walker.children(project_dir)
            except OSError:
                continue
            for session, session_dir in sessions:
                add(Root(session_dir, "scratch", f"{project}\\{session}", project, session))
    except OSError:
        pass
    parents = [env.profile, *env.volumes, *env.project_roots]
    for parent in parents:
        if not walker.begin(str(parent)):
            continue  # e.g. a project root that is itself an excluded project
        if walker.budget.exhausted:
            break
        try:
            dirs, files = walker.children(str(parent))
        except OSError:
            continue
        for name, full in dirs:
            add(Root(full, "toplevel", name))
        if parent in env.volumes:
            for fname, _attrs, size in files:
                if fname.lower() in _SYSTEM_FILES:
                    root = Root(os.path.join(parent, fname), "sysfile", fname)  # noqa: PTH118 -- str paths
                    sysfiles.append(Measurement(root, size))
    return list(roots.values()), sysfiles


def _split_cut_off(
    roots: list[Root], walker: Walker, cut_off: Mapping[str, int], known: Mapping[str, Root]
) -> tuple[list[Root], list[Root], bool]:
    """`(roots, new keys, all planned)`: `roots` with every folder that needs it replaced by its
    subfolders plus one key for the rest. A subfolder that holds other roots is split at once: as
    a whole it would count them twice.

    What the parts are is decided once, in the snapshot that stores the new keys, and read from
    the store (`known`) ever after: a later new subfolder counts as rest. So no byte changes keys,
    which would read as growth, and a split folder is not listed again to plan a snapshot."""
    out = {norm(r.path): r for r in roots}
    new: list[Root] = []
    stored: dict[str, dict[str, Root]] = {}  # split folder -> its parts by path; (rest: its own)
    for r in known.values():
        if r.kind == "part":
            folder = norm(_folder_of(r))
            if not _is_rest(r.path):
                stored.setdefault(os.path.dirname(folder), {}).setdefault(folder, r)  # noqa: PTH120
            elif os.path.dirname(folder) != folder:  # noqa: PTH120 -- str paths
                stored.setdefault(os.path.dirname(folder), {})[folder] = r  # noqa: PTH120

    def rest_of(path: str) -> Root | None:
        return known.get(norm(os.path.join(path, _REST)))  # noqa: PTH118 -- str paths

    def enter(path: str) -> bool:
        return not walker.is_link(path) and walker.begin(path)

    def as_stored(path: str, rest: Root) -> None:
        if norm(path) in walker.split or not enter(path):
            return
        out.pop(norm(path), None)
        walker.split.add(norm(path))
        out[norm(rest.path)] = rest
        parts = stored.get(norm(path), {}).values()
        # all checked before going deeper: `enter` makes the next folder the one matched against
        for part in [p for p in parts if not walker.note_if_excluded(_folder_of(p))]:
            if _is_rest(part.path):
                as_stored(_folder_of(part), part)
            else:
                out.setdefault(norm(part.path), part)

    def decide(root: Root, holders: set[str], *, nested: bool) -> None:
        if not enter(root.path):
            return
        try:
            dirs, _files = walker.children(root.path)
        except OSError:
            if not nested:
                return  # stays as it is, and is tried again
            dirs = []  # its parent is being divided now: what is its own must not wait
        out.pop(norm(root.path), None)
        walker.split.add(norm(root.path))
        rest = Root(os.path.join(root.path, _REST), "part", f"{root.label} (other files)")  # noqa: PTH118
        mine = [rest]
        for name, full in dirs:
            key, part = norm(full), Root(full, "part", f"{root.label}\\{name}")
            if key in out or key in walker.split:
                continue
            if (rest_there := rest_of(full)) is not None:
                as_stored(full, rest_there)
            elif key in holders:
                decide(part, holders, nested=True)
            elif len(dirs) <= _PARTS_MAX:
                mine.append(part)
        for part in mine:
            out[norm(part.path)] = part
            new.append(part)

    tried: set[str] = set()
    while True:
        due = [
            r
            for key, r in out.items()
            if key not in tried
            and not _is_rest(r.path)
            and (rest_of(r.path) is not None or cut_off.get(key, 0) >= SPLIT)
        ]
        if not due:
            return list(out.values()), new, True
        for root in due:
            tried.add(norm(root.path))
            if (rest := rest_of(root.path)) is not None:
                as_stored(root.path, rest)
            elif norm(root.path) in out:
                if walker.budget.spent:
                    return list(out.values()), new, False
                decide(root, _ancestors(out), nested=False)


def _is_rest(path: str) -> bool:
    return os.path.basename(path) == _REST  # noqa: PTH119 -- str paths


def _folder_of(root: Root) -> str:
    """The folder a key stands for; for the rest of a split folder that folder itself."""
    return os.path.dirname(root.path) if _is_rest(root.path) else root.path  # noqa: PTH120


def _ancestors(keys: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for key in keys:
        up = os.path.dirname(key)  # noqa: PTH120 -- str paths
        while up not in out and up != key:
            out.add(up)
            key, up = up, os.path.dirname(up)  # noqa: PTH120 -- str paths
    return out


def _index_aggregates(index: ScanIndex, env: Environment, walker: Walker) -> list[Measurement]:
    """Opaque roots (node_modules, .venv...) under the profile/project roots, from the index:
    no filesystem IO, stamped with the index's own scan time. One under an excluded path is never
    a key of its own: it is remembered for the "Excluded projects" aggregate (spec 1.3)."""
    out: list[Measurement] = []
    seen: set[str] = set()
    folders = RealFolders(env.exclusions)  # a stored path can lead through a junction
    for base in [env.profile, *env.project_roots]:
        for path, agg, scanned in index.opaque_aggregates(base, limit=_OPAQUE_KEYS_MAX):
            if walker.note_if_excluded(path):
                continue
            if env.exclusions and folders.excluded(Path(path).as_posix()):
                walker.excluded[norm(path)] = path
                continue
            if norm(path) not in seen:
                seen.add(norm(path))
                out.append(Measurement(Root(path, "opaque", Path(path).name), agg, False, scanned))
    out.sort(key=lambda m: -m.bytes)
    return out[:_OPAQUE_KEYS_MAX]


def collect_snapshot(
    env: Environment,
    *,
    last_seen: Mapping[str, float] | None = None,
    cut_off: Mapping[str, int] | None = None,
    changes: Mapping[str, int] | None = None,
    known: Mapping[str, Root] | None = None,
    index: ScanIndex | None = None,
    budget_s: float = 120.0,
    budget_entries: int = 3_000_000,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], float] = time.time,
    list_fn: ListFn | None = None,
    disk_usage: Callable[[str], tuple[int, int, int]] = shutil.disk_usage,
    index_budget_s: float = INDEX_BUDGET_S,
    save: Callable[[Snapshot], None] | None = None,
    must_stop: Callable[[], bool] | None = None,
) -> Snapshot:
    """One bounded snapshot. Roots are sized stalest-first (never-seen first) under a single
    shared budget; a root cut off by the budget is stored `partial`, roots not reached are
    simply absent (they are first in line next time) and the snapshot is marked incomplete.
    `cut_off` (see `GrowthStore.cut_offs`), `changes` (a root's last change in bytes) and `known`
    (every key) come from the store: a root cut off once goes first, so that it gets the whole
    budget; one that is not finished then either is measured in parts; and at most a third of the
    budget goes to the roots that changed most, each in every second snapshot at most, so that no
    slow folder can hold up all the others.

    `save` is called with what has been measured so far, the drives' own figures first: a run
    that is killed on a busy machine then leaves an incomplete snapshot instead of none. The
    drive figures are exact in every one of them, and they are all the forecast reads.

    Once `must_stop` says so (ADR-0059: the excluded folders changed) no further folder is
    listed, and only the drives' figures are kept: what was measured may name a folder that
    is excluded now."""
    last_seen = last_seen or {}
    budget = Budget(budget_s, budget_entries, clock, must_stop)
    snap = Snapshot(taken_at=now(), budget_s=budget_s, complete=True)
    for volume in env.volumes:
        total, used, _free = disk_usage(str(volume))
        snap.sizes.append(Measurement(Root(str(volume), "volume", str(volume)), used))
        snap.sizes.append(
            Measurement(Root(str(volume) + _TOTAL_SUFFIX, "volume_total", str(volume)), total)
        )

    def drives_only() -> Snapshot:
        return dataclasses.replace(
            snap,
            sizes=[m for m in snap.sizes if m.root.kind in ("volume", "volume_total")],
            complete=False,
            stopped=STOPPED_EXCLUSIONS,
        )

    def save_so_far(step: str) -> None:
        if must_stop is not None and must_stop():
            if save is not None:
                save(drives_only())
        elif save is not None:
            cut_off = [] if snap.complete or step == STOPPED_WALK else [STOPPED_WALK]
            save(dataclasses.replace(snap, complete=False, stopped=", ".join([*cut_off, step])))

    save_so_far(STOPPED_WALK)
    saved_at = clock()
    walker = Walker(list_fn or make_default_lister(), budget, env.exclusions)
    walker.slug_parents = tuple(
        os.path.normpath(p).lower() + os.sep
        for p in (
            os.path.join(env.temp, "claude"),  # noqa: PTH118 -- str paths
            os.path.join(env.profile, ".claude", "projects"),  # noqa: PTH118 -- str paths
        )
    )
    walked, sysfiles = _plan_roots(env, walker)
    cut_off = cut_off or {}
    walked, new_parts, planned = _split_cut_off(walked, walker, cut_off, known or {})
    # Stored before they are measured: these keys are what the folder is divided into from now on.
    snap.sizes.extend(Measurement(r, 0, True, _NO_TRY) for r in new_parts)
    # else some roots may not even have been found
    snap.complete = planned and not budget.spent
    walker.marked.update(norm(r.path) for r in walked)
    snap.sizes.extend(sysfiles)
    kind_rank = {"cache": 0, "scratch": 0, "toplevel": 1}
    walked.sort(key=lambda r: (last_seen.get(norm(r.path), 0.0), kind_rank.get(r.kind, 2), r.path))
    hopeless = {
        r.path
        for r in walked
        if cut_off.get(norm(r.path), 0) >= SPLIT
        and snap.taken_at - last_seen.get(norm(r.path), 0.0) < _HOPELESS_EVERY_S
    }
    if hopeless:
        walked = [r for r in walked if r.path not in hopeless]
        snap.complete = False
    newest = max(last_seen.values(), default=0.0)
    moving = [
        r
        for r in walked
        if (changes or {}).get(norm(r.path), 0) >= _MOVING_MIN
        and last_seen.get(norm(r.path), 0.0) < newest
    ]
    moving.sort(key=lambda r: -(changes or {})[norm(r.path)])
    went_first = not new_parts  # dividing a folder has used some of the time
    for root in _in_turn(walked, moving, cut_off, budget):
        if budget.spent:
            snap.complete = False
            break
        try:
            size, complete = walker.total(root.path)
        except OSError as exc:
            missing = root.kind == "part" and isinstance(exc, FileNotFoundError)
            if missing and walker.gone(root.path):
                snap.sizes.append(Measurement(root, 0))  # else its bytes would stay counted
            continue  # absent/unreadable root (e.g. a cache this machine does not have)
        had_it_all, went_first = went_first, False
        if complete:
            snap.sizes.append(Measurement(root, size))
        elif budget.also_until is None:
            snap.sizes.append(Measurement(root, size, True, budget_s if had_it_all else None))
            snap.complete = False
        else:
            continue  # an extra turn, ended by its share: it still has its ordinary one
        if clock() - saved_at >= _SAVE_EVERY_S:
            save_so_far(STOPPED_WALK)
            saved_at = clock()
    stopped = [] if snap.complete else [STOPPED_WALK]
    index_ok = index is not None
    if index is not None:
        save_so_far(STOPPED_INDEX)
        index.stop_queries_after(index_budget_s)
        try:
            # before the aggregate: it also learns which opaque roots are excluded
            snap.sizes.extend(_index_aggregates(index, env, walker))
        except sqlite3.Error as exc:
            # a locked, busy or foreign index only costs the opaque keys (the folder sizes do not
            # need it); the excluded aggregate is then a lower bound
            logger.warning("growth.index_unreadable", exc_info=True)
            index_ok = False
            stopped.append(_what_the_index_cost(exc))
    if env.exclusions:
        key = excluded_key(env.exclusions)
        try:
            row = _excluded_measurement(walker, index if index_ok else None, key)
        except sqlite3.Error as exc:
            logger.warning("growth.index_unreadable", exc_info=True)
            stopped.append(_what_the_index_cost(exc))
            row = _excluded_measurement(walker, None, key)
        snap.sizes.append(row)
    snap.sizes = list({m.root.path: m for m in snap.sizes}.values())  # measured beats announced
    snap.stopped = ", ".join(stopped)
    return drives_only() if must_stop is not None and must_stop() else snap


def _in_turn(
    stalest_first: Sequence[Root],
    moving: Sequence[Root],
    cut_off: Mapping[str, int],
    budget: Budget,
) -> Iterator[Root]:
    """The order of the walk. Lazy on purpose: how many moving folders fit depends on the clock.
    While one of them is walked its share is a limit for the walk as well."""
    done: set[str] = set()
    enough = budget.share(_MOVING_SHARE)  # what goes first uses up of it as well
    first = [r for r in stalest_first if cut_off.get(norm(r.path), 0) >= GO_FIRST]
    for root in first:
        done.add(root.path)
        yield root
    for root in moving:
        if enough():
            break
        if root.path in done:
            continue
        budget.also_until = enough
        yield root
        budget.also_until = None
        if not enough():  # else it may be unfinished; a finished one costs nothing a second time
            done.add(root.path)
    for root in stalest_first:
        if root.path not in done:
            yield root


def _what_the_index_cost(exc: sqlite3.Error) -> str:
    interrupted = str(exc) == "interrupted"  # by `stop_queries_after`
    return STOPPED_INDEX if interrupted else INDEX_UNREADABLE


def _excluded_measurement(walker: Walker, index: ScanIndex | None, key: str) -> Measurement:
    root = Root(key, "excluded", "Excluded projects")
    if index is None:
        return Measurement(root, 0, partial=True)  # unknown, not zero
    # An excluded path nested in another (an opaque root inside an excluded project) is part of
    # the outer one's subtree size already: count each byte once.
    outer: list[str] = []
    for key in sorted(walker.excluded, key=len):
        if not any(is_within(key, o) for o in outer):
            outer.append(key)
    total = sum(index.subtree_size_bytes(Path(walker.excluded[k])) for k in outer)
    scanned = index.last_completed_scan_at()  # the sizes are as old as the index, say so
    # ADR-0058: once a scan stops looking inside, they are as old as the last measurement.
    measured = index.excluded_measured_at([walker.excluded[k] for k in outer])
    if measured == 0.0:  # one was never measured: the total is a lower bound, not a fact
        return Measurement(root, total, partial=True)
    scanned = measured if measured is not None else scanned
    return Measurement(root, total, partial=False, observed_at=scanned)


_CLAUDE_SLUG = re.compile(r"^[A-Za-z]--")


def names_excluded(root: Root, patterns: Sequence[str]) -> bool:
    """True when a key's display text (label, project, session) or a folder on its path that is
    itself a project slug matches an exclusion, as written or as a Claude project slug (`_` and
    `/` become `-`: an excluded `secret_proj` or `*/work/proj/*` appears as `secret-proj` /
    `C--work-proj`). Fails closed: a text that cannot be checked counts as excluded, so the key is
    not named."""
    try:
        for text in (root.label, root.project, root.session):
            if not text:
                continue
            if first_matching_pattern(text, patterns, is_dir=True) is not None:
                return True
            # a label is "<project>\<session>": each part is a slug of its own
            parts = text.replace("/", "\\").split("\\")
            if any(slug_excluded(part, patterns) for part in parts if part):
                return True
        folders = root.path.replace("/", "\\").split("\\")
        return any(slug_excluded(f, patterns) for f in folders if _CLAUDE_SLUG.match(f))
    except Exception:
        logger.warning("growth.name_check_failed", exc_info=True)
        return True


def hide_excluded(series: Mapping[str, KeySeries], patterns: Sequence[str]) -> dict[str, KeySeries]:
    """`series` without any key whose path or name is excluded: the read-side twin of the snapshot
    rule, applied by every consumer (API, CLI report, anomalies, toasts) so a key stored before an
    exclusion existed is never named. Volume and aggregate keys are kept (they are not paths of
    a project). The key is DROPPED, not folded into the "Excluded projects" series: that series
    comes from the index at each snapshot, and adding a key's history to it would invent a step
    in the aggregate at the moment the exclusion was added. The aggregate catches up at the next
    snapshot, which measures the now-excluded folder through the index. An aggregate recorded
    under another exclusion list is dropped too: comparing the two is not growth."""
    if not patterns:
        return dict(series)
    aggregate = excluded_key(patterns)
    folders = RealFolders(patterns)  # stored through a junction, before its target was excluded

    def visible(path: str, root: Root) -> bool:
        if root.kind == "excluded":
            return path == aggregate
        if root.kind in ("volume", "volume_total"):
            return True
        if first_matching_pattern(path, patterns, is_dir=True) is not None:
            return False
        return not names_excluded(root, patterns) and not folders.excluded(Path(path).as_posix())

    return {path: ks for path, ks in series.items() if visible(path, ks.root)}


def with_new_folders(
    series: Mapping[str, KeySeries], trusted_times: Sequence[float]
) -> dict[str, KeySeries]:
    """`series` where a folder that did not exist at an earlier COMPLETE snapshot starts from
    zero, so that a folder created inside the window counts as growth instead of being silently
    left out (no start sample, no figure). `trusted_times` are the complete snapshots taken with
    the current exclusion list (`GrowthStore.complete_snapshot_times`). Only folders whose parent
    was already being listed then: a newly configured project root is not new data."""
    times = sorted(trusted_times)
    parents: dict[tuple[str, str], float] = {}  # (kind, parent) -> when it was first listed
    for ks in series.values():
        if ks.points and ks.root.kind in ("toplevel", "scratch"):
            key = _listing_of(ks.root)
            parents[key] = min(parents.get(key, math.inf), ks.points[0][0])
    out: dict[str, KeySeries] = {}
    for path, ks in series.items():
        out[path] = ks
        if not ks.points or ks.root.kind not in ("toplevel", "scratch"):
            continue
        listed = parents[_listing_of(ks.root)]
        absent = [(t, 0) for t in times if listed <= t < ks.points[0][0]]
        if not absent:
            continue
        root = ks.root
        if root.kind == "toplevel":  # a scratch session is always new: saying so adds nothing
            root = dataclasses.replace(root, label=f"{root.label} (new folder)")
        out[path] = KeySeries(root, [*absent, *ks.points])
    return out


def _listing_of(root: Root) -> tuple[str, str]:
    """What listed this key: all scratch sessions come from one folder, a top-level folder from
    its parent."""
    return (root.kind, "" if root.kind == "scratch" else norm(os.path.dirname(root.path)))  # noqa: PTH120


# ---------------------------------------------------------------- store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE COLLATE NOCASE, kind TEXT NOT NULL,
    label TEXT NOT NULL, project TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY, taken_at REAL NOT NULL, budget_s REAL NOT NULL, complete INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sizes (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    key_id INTEGER NOT NULL REFERENCES keys(id), bytes INTEGER NOT NULL, partial INTEGER NOT NULL,
    observed_at REAL, PRIMARY KEY (snapshot_id, key_id)) WITHOUT ROWID;
"""  # noqa: E501 -- schema text, kept compact on purpose


@dataclass
class KeySeries:
    root: Root
    points: list[Point] = field(default_factory=list)  # complete samples only, time-ordered


class GrowthStore:
    """`data/growth.sqlite3` (spec §1.6). `observed_at` is an addition to the spec's columns: the
    index-sourced rows are only as fresh as the last index scan, and the series must say so."""

    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        """`read_only` (the API and the toast text): the file is opened `mode=ro` and neither
        created nor given the schema, so an empty or foreign file stays byte-for-byte as it was;
        reading it then raises sqlite3.Error (no such table / not a database) for the caller to
        treat as "no data"."""
        assert_not_real_profile_under_pytest(path, operation="open the growth store at")
        self._path = path
        if read_only:
            self._conn = self._open_read_only()
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(snapshots)")}
        if "stopped" not in columns:  # added 27 Dec 2026; an older build ignores it
            try:
                self._conn.execute(
                    "ALTER TABLE snapshots ADD COLUMN stopped TEXT NOT NULL DEFAULT ''"
                )
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):  # another process was first
                    raise
            self._conn.commit()

    def _open_read_only(self) -> sqlite3.Connection:
        """A run killed in the middle of a save leaves a journal that only a writable connection
        may undo; until then every read fails. So it is undone here: that restores the file to
        the last finished save and changes nothing else."""
        assert_not_real_profile_under_pytest(self._path, operation="open the growth store at")
        uri = f"{self._path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=0)  # a lock is for the caller to wait for
        try:
            conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        except sqlite3.OperationalError as exc:
            if "readonly" not in str(exc):
                return conn  # the caller's first query says what is wrong
        except sqlite3.DatabaseError:
            return conn
        else:
            return conn
        finally:
            conn.execute("PRAGMA busy_timeout = 5000")
        conn.close()
        writable = sqlite3.connect(f"{self._path.resolve().as_uri()}?mode=rw", uri=True)
        with contextlib.closing(writable), contextlib.suppress(sqlite3.Error):
            writable.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        return sqlite3.connect(uri, uri=True)

    def wait_for_others(self, seconds: float) -> None:
        """How long a write waits while another program holds the file."""
        self._conn.execute(f"PRAGMA busy_timeout = {int(seconds * 1000)}")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> GrowthStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def write(self, snap: Snapshot, *, replaces: int | None = None) -> int:
        """Stores a snapshot and drops those older than RETENTION_DAYS (and orphaned keys).
        `replaces`: the id an earlier, shorter save of the same snapshot got."""
        assert_not_real_profile_under_pytest(self._path, operation="write the growth store at")
        with self._conn:
            if replaces is not None:
                self._conn.execute("DELETE FROM snapshots WHERE id = ?", (replaces,))
            cur = self._conn.execute(
                "INSERT INTO snapshots(id, taken_at, budget_s, complete, stopped) "
                "VALUES (?,?,?,?,?)",
                (replaces, snap.taken_at, snap.budget_s, int(snap.complete), snap.stopped),
            )
            snap_id = int(cur.lastrowid or 0)
            for m in snap.sizes:
                r = m.root
                self._conn.execute(
                    "INSERT INTO keys(path, kind, label, project, session) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(path) DO UPDATE SET kind=excluded.kind, label=excluded.label, "
                    "project=excluded.project, session=excluded.session",
                    (r.path, r.kind, r.label, r.project, r.session),
                )
                key_id = self._conn.execute(
                    "SELECT id FROM keys WHERE path = ?", (r.path,)
                ).fetchone()[0]
                self._conn.execute(
                    "INSERT OR REPLACE INTO sizes VALUES (?,?,?,?,?)",
                    (snap_id, key_id, m.bytes, int(m.partial), m.observed_at),
                )
            cutoff = snap.taken_at - RETENTION_DAYS * 86400
            dropped = self._conn.execute("DELETE FROM snapshots WHERE taken_at < ?", (cutoff,))
            if dropped.rowcount:  # the orphan scan is only worth its cost when something went
                self._conn.execute(
                    "DELETE FROM keys WHERE id NOT IN (SELECT DISTINCT key_id FROM sizes)"
                )
        return snap_id

    def last_seen(self) -> dict[str, float]:
        """norm path -> time of the latest measurement of any kind (drives stalest-first)."""
        rows = self._conn.execute(
            "SELECT k.path, MAX(s.taken_at) FROM sizes z JOIN keys k ON k.id = z.key_id "
            "JOIN snapshots s ON s.id = z.snapshot_id "
            "WHERE z.partial = 0 OR z.observed_at IS NULL OR z.observed_at != ? GROUP BY k.id",
            (_NO_TRY,),
        )
        return {norm(p): t for p, t in rows}

    def known_keys(self) -> dict[str, Root]:
        """norm path -> the key as stored, also one that was never measured."""
        rows = self._conn.execute("SELECT path, kind, label, project, session FROM keys")
        return {norm(row[0]): Root(*row) for row in rows if all(isinstance(x, str) for x in row)}

    def cut_offs(self, usual_budget_s: float) -> dict[str, int]:
        """norm path -> `GO_FIRST` or `SPLIT`, for every folder whose newest measurement was cut
        off. It is split when it had a whole snapshot of the usual length to itself and was not
        finished: once if it never was finished, twice if it was (the PC may have been busy)."""
        rows = self._conn.execute(
            "SELECT k.path, COUNT(*), SUM(COALESCE(z.observed_at, 0) >= ?), "
            "EXISTS(SELECT 1 FROM sizes f WHERE f.key_id = k.id AND f.partial = 0) "
            "FROM sizes z JOIN keys k ON k.id = z.key_id "
            "JOIN snapshots s ON s.id = z.snapshot_id WHERE z.partial = 1 "
            "AND (z.observed_at IS NULL OR z.observed_at != ?) AND s.taken_at > "
            "COALESCE((SELECT MAX(s2.taken_at) FROM sizes z2 JOIN snapshots s2 "
            "ON s2.id = z2.snapshot_id WHERE z2.key_id = z.key_id AND z2.partial = 0), -1e18) "
            "GROUP BY k.id",
            (max(usual_budget_s, 1.0), _NO_TRY),
        )
        return {
            norm(p): SPLIT
            if whole >= (2 if finished else 1) or (not finished and n >= _NEVER_FINISHED)
            else GO_FIRST
            for p, n, whole, finished in rows
        }

    def partial_latest_keys(self) -> set[str]:
        """Paths whose most recent stored measurement was cut off by the budget (a lower bound):
        their series ends earlier than their real size, so a growth figure may lag."""
        rows = self._conn.execute(
            "SELECT k.path FROM sizes z JOIN keys k ON k.id = z.key_id "
            "JOIN snapshots s ON s.id = z.snapshot_id WHERE z.partial = 1 AND s.taken_at = "
            "(SELECT MAX(s2.taken_at) FROM sizes z2 JOIN snapshots s2 ON s2.id = z2.snapshot_id "
            "WHERE z2.key_id = z.key_id)"
        )
        return {str(p) for (p,) in rows}

    def complete_snapshot_times(self, patterns: Sequence[str]) -> list[float]:
        """Times of the snapshots that finished within their budget and were taken with this
        exclusion list: a folder missing from one of them did not exist (or was unreadable)."""
        rows = self._conn.execute(
            "SELECT s.taken_at FROM snapshots s JOIN sizes z ON z.snapshot_id = s.id "
            "JOIN keys k ON k.id = z.key_id WHERE s.complete = 1 AND k.path = ? "
            "ORDER BY s.taken_at",
            (excluded_key(patterns),),
        )
        return [float(t) for (t,) in rows if isinstance(t, int | float) and math.isfinite(t)]

    def last_cut_off(self) -> str:
        """What the newest snapshot is missing, in words ("" = nothing)."""
        row = self._conn.execute(
            "SELECT stopped FROM snapshots ORDER BY taken_at DESC, id DESC LIMIT 1"
        ).fetchone()
        return "" if row is None else str(row[0])

    def last_snapshot_time(self) -> float | None:
        row = self._conn.execute("SELECT MAX(taken_at) FROM snapshots").fetchone()
        return None if row[0] is None else float(row[0])

    def load_series(self) -> dict[str, KeySeries]:
        """All keys' complete samples. A sample's time is its `observed_at` when it has one;
        repeats of the same observation (index rows between index scans) collapse to one. A row
        with a damaged cell is skipped: it must cost its own sample, not every reader's answer."""
        out: dict[str, KeySeries] = {}
        rows = self._conn.execute(
            "SELECT k.path, k.kind, k.label, k.project, k.session, s.taken_at, z.bytes, "
            "z.observed_at FROM sizes z JOIN keys k ON k.id = z.key_id "
            "JOIN snapshots s ON s.id = z.snapshot_id WHERE z.partial = 0 "
            "ORDER BY k.id, s.taken_at"
        )
        for path, kind, label, project, session, taken, size, observed in rows:
            t = observed if observed is not None else taken
            texts = (path, kind, label, project, session)
            if (
                not all(isinstance(x, str) for x in texts)
                or not isinstance(size, int)
                or not isinstance(t, int | float)
                or not math.isfinite(t)
            ):
                continue
            ks = out.setdefault(path, KeySeries(Root(path, kind, label, project, session)))
            t = float(t)
            if not ks.points or ks.points[-1][0] != t:
                ks.points.append((t, int(size)))
        return out


# A last snapshot dated further ahead than this (a clock that was fixed after the snapshot was
# stored) must not suppress snapshots until real time catches up: it counts as due.
_SNAPSHOT_FUTURE_SKEW_S = 600.0


def snapshot_due(store: GrowthStore, min_interval_hours: float, now: float) -> bool:
    """True when the last snapshot is older than `min_interval_hours` (or none exists, or it is
    dated in the future beyond a small skew)."""
    last = store.last_snapshot_time()
    return (
        last is None
        or last > now + _SNAPSHOT_FUTURE_SKEW_S
        or now - last >= min_interval_hours * 3600
    )


# ---------------------------------------------------------------- analysis (pure)


def last_changes(series: Mapping[str, KeySeries]) -> dict[str, int]:
    """norm path -> size of the change between its two newest full measurements."""
    return {
        norm(path): abs(ks.points[-1][1] - ks.points[-2][1])
        for path, ks in series.items()
        if len(ks.points) >= 2
    }


def value_at_or_before(points: Sequence[Point], t: float) -> Point | None:
    i = bisect.bisect_right([p[0] for p in points], t)
    return points[i - 1] if i else None


def window_growth(
    points: Sequence[Point],
    now: float,
    window_s: float,
    max_start_slack_s: float | None = None,
    max_end_age_s: float | None = None,
) -> tuple[int, Point] | None:
    """`(growth, start_point)`: latest complete value (<= now) minus the latest complete value
    at or before the window start; None when either endpoint does not exist. With the optional
    limits (spec 1.5: growth "within" the window, on a fresh snapshot) None is also returned
    when the start sample is older than `window_s + max_start_slack_s` or the newest sample is
    older than `max_end_age_s`: after missed snapshots the gap is not growth "in the window".
    Both limits are inclusive."""
    end = value_at_or_before(points, now)
    start = value_at_or_before(points, now - window_s)
    if end is None or start is None or end[0] <= start[0]:
        return None
    if max_start_slack_s is not None and now - start[0] > window_s + max_start_slack_s:
        return None
    if max_end_age_s is not None and now - end[0] > max_end_age_s:
        return None
    return end[1] - start[1], start


@dataclass(frozen=True)
class GrowthRow:
    path: str
    kind: str
    label: str
    project: str
    session: str
    growth: int
    current: int


@dataclass(frozen=True)
class VolumeDelta:
    volume: str
    delta: int
    attributed: int
    not_attributed: int
    status: str = "ok"  # "insufficient data": no fresh enough samples for this window
    # Unix time of the newest sample the figure rests on (None: the volume has no sample yet).
    # The view shows it, because with a long `view_max_end_age_h` it can be hours old.
    as_of: float | None = None


@dataclass(frozen=True)
class GrowthReport:
    window_s: float
    rows: list[GrowthRow]
    volumes: list[VolumeDelta]
    insufficient_history: int


# A part's loss counts as moved into its rest only when the rest grew by at least this much less
# than the loss over the same interval: 2% of it, and at least 64 MiB for what changes anyway.
_RENAME_SHARE = 0.02
_RENAME_FLOOR = 64 * 1024 * 1024


def _rest_of_part(ks: KeySeries, by_norm: Mapping[str, str]) -> str | None:
    """The rest a part of a split folder belongs to: its own folder's, and only when that folder
    has none (a part of a part whose own folder was never split), the nearest one above."""
    folder = _folder_of(ks.root)
    while (up := os.path.dirname(folder)) != folder:  # noqa: PTH120 -- str paths
        folder = up
        rest = by_norm.get(norm(os.path.join(folder, _REST)))  # noqa: PTH118 -- str paths
        if rest is not None:
            return rest
    return None


def _emptied_parts(series: Mapping[str, KeySeries]) -> dict[str, list[Point]]:
    """Key of the rest of a split folder -> when a part of it lost at least half its size into
    that rest, and how much. A part that was renamed (and perhaps made again under its name) comes
    back as rest: that is no growth. Only a loss that the rest gained in the same interval is
    taken: a part that was deleted while nothing grew beside it hides nothing (review rev-gr5)."""
    by_norm = {norm(p): p for p in series}
    out: dict[str, list[Point]] = {}
    for ks in series.values():
        if ks.root.kind != "part" or len(ks.points) < 2:
            continue
        rest = _rest_of_part(ks, by_norm)
        if rest is None:
            continue
        rest_points = series[rest].points
        for (t0, v0), (t1, v1) in pairwise(ks.points):
            loss = v0 - v1
            if loss <= 0 or 2 * v1 > v0:
                continue
            # From the rest as it was with the part whole to the rest once the loss is seen.
            before = value_at_or_before(rest_points, t0)
            after = next(((t, v) for t, v in rest_points if t >= t1), None)
            if before is None or after is None:
                continue
            slack = max(int(loss * _RENAME_SHARE), _RENAME_FLOOR)
            if after[1] - before[1] >= loss - slack:
                out.setdefault(rest, []).append((after[0], loss))
    return out


def _net(growth: int, emptied: Sequence[Point], start: float, end: float) -> int:
    """Growth of the rest of a split folder, less what its parts lost by going away meanwhile: a
    part that was renamed comes back as rest, and nothing has grown."""
    return growth - sum(size for t, size in emptied if start < t <= end)


@dataclass(frozen=True)
class OlderRow:
    """Growth of one folder over its own period, which is not the window's."""

    row: GrowthRow
    start: float
    end: float


def _attributable(ks: KeySeries) -> bool:
    return ks.root.kind not in ("volume", "volume_total", "excluded")


def non_nested(rows: Sequence[GrowthRow]) -> list[GrowthRow]:
    """Largest-first subset with no row containing or contained in another (no double counting
    of one byte through a folder and its subfolder)."""
    chosen: list[GrowthRow] = []
    for row in sorted(rows, key=lambda r: -r.growth):
        p = norm(row.path)
        if not any(is_within(p, norm(c.path)) or is_within(norm(c.path), p) for c in chosen):
            chosen.append(row)
    return chosen


def growth_report(
    series: Mapping[str, KeySeries],
    window_s: float,
    now: float,
    max_start_slack_s: float | None = DEFAULT_START_SLACK_S,
    max_end_age_s: float | None = DEFAULT_END_AGE_S,
) -> GrowthReport:
    """Ranks the keys by growth over the window. A key (or volume) whose start sample is older
    than `window_s + max_start_slack_s` or whose newest sample is older than `max_end_age_s`
    has no number for this window; a volume in that state is listed as "insufficient data"."""
    rows: list[GrowthRow] = []
    volumes: dict[str, tuple[int, float]] = {}  # volume -> (growth, as_of)
    stale_volumes: list[tuple[str, float | None]] = []
    insufficient = 0
    emptied = _emptied_parts(series)
    for ks in series.values():
        res = window_growth(ks.points, now, window_s, max_start_slack_s, max_end_age_s)
        if res is None:
            insufficient += 1
            if ks.root.kind == "volume":
                newest = value_at_or_before(ks.points, now)
                stale_volumes.append((ks.root.path, newest[0] if newest else None))
            continue
        if ks.root.kind == "volume":
            end = value_at_or_before(ks.points, now)
            volumes[ks.root.path] = (res[0], end[0] if end else now)
        elif _attributable(ks):
            r = ks.root
            last = value_at_or_before(ks.points, now) or res[1]
            grew = _net(res[0], emptied.get(r.path, ()), res[1][0], last[0])
            rows.append(
                GrowthRow(r.path, r.kind, r.label, r.project, r.session, grew, ks.points[-1][1])
            )
    rows.sort(key=lambda r: -r.growth)
    deltas: list[VolumeDelta] = []
    for vol, (delta, as_of) in sorted(volumes.items()):
        mine = [r for r in rows if is_within(norm(r.path), norm(vol))]
        attributed = sum(r.growth for r in non_nested(mine) if r.growth > 0)
        deltas.append(VolumeDelta(vol, delta, attributed, delta - attributed, "ok", as_of))
    deltas.extend(
        VolumeDelta(vol, 0, 0, 0, "insufficient data", seen) for vol, seen in sorted(stale_volumes)
    )
    return GrowthReport(window_s, rows, deltas, insufficient)


def drill_down(rows: Sequence[GrowthRow], start: GrowthRow) -> GrowthRow:
    """Names the most specific folder behind `start`: while a descendant explains >= 60% of the
    current folder's growth, descend into the largest such descendant."""
    cur = start
    while True:
        p = norm(cur.path)
        inner = [
            r
            for r in rows
            if norm(r.path) != p
            and is_within(norm(r.path), p)
            and r.growth >= _DRILL_SHARE * cur.growth
        ]
        if not inner:
            return cur
        cur = max(inner, key=lambda r: (r.growth, len(r.path)))


def contributors(rows: Sequence[GrowthRow], limit: int = 3) -> list[GrowthRow]:
    """Top contributors, each drilled down to its most specific folder, no overlaps."""
    pool = [r for r in rows if r.growth > 0]
    out: list[GrowthRow] = []
    for top in sorted(pool, key=lambda r: -r.growth):
        picked = drill_down(pool, top)
        pp = norm(picked.path)
        if any(is_within(pp, norm(c.path)) or is_within(norm(c.path), pp) for c in out):
            continue
        if any(is_within(norm(c.path), norm(top.path)) for c in out):
            continue
        out.append(picked)
        if len(out) == limit:
            break
    return out


def older_growth(
    series: Mapping[str, KeySeries],
    window_s: float,
    now: float,
    max_start_slack_s: float,
    max_end_age_s: float,
) -> list[OlderRow]:
    """ADR-0060: what grew among the folders `growth_report` has no figure for, each over its own
    two full measurements. For reading only: the periods differ, so these figures are never added
    up, never part of "attributed" and never raise an alert."""
    found: dict[str, OlderRow] = {}
    emptied = _emptied_parts(series)
    for ks in series.values():
        if not _attributable(ks) or ks.root.kind in ("opaque", "sysfile"):
            continue  # as old as the last scan, or measured in every snapshot anyway
        if window_growth(ks.points, now, window_s, max_start_slack_s, max_end_age_s) is not None:
            continue
        end = value_at_or_before(ks.points, now)
        if end is None or now - end[0] > OLDER_END_AGE_S:
            continue
        start = value_at_or_before(ks.points, end[0] - (window_s - OLDER_SHORTER_S))
        if start is None or end[0] - start[0] > window_s + OLDER_EXTRA_S:
            continue
        r = ks.root
        grew = _net(end[1] - start[1], emptied.get(r.path, ()), start[0], end[0])
        row = GrowthRow(r.path, r.kind, r.label, r.project, r.session, grew, end[1])
        found[r.path] = OlderRow(row, start[0], end[0])
    return [found[r.path] for r in contributors([o.row for o in found.values()], OLDER_MAX_ROWS)]


def with_unmeasured_keys(
    store: GrowthStore, series: Mapping[str, KeySeries], patterns: Sequence[str]
) -> dict[str, KeySeries]:
    """`series` plus, with no points, every stored key that has no full measurement (a folder
    only ever cut off, or announced), without the excluded ones: for `unseen_growth` only."""
    known = {r.path: KeySeries(r) for r in store.known_keys().values() if r.path not in series}
    return {**series, **hide_excluded(known, patterns)}


UNSEEN_MAX_NAMES = 5
# A folder not seen by any measurement for this long may be gone: it is not named.
UNSEEN_MAX_AGE_S = 7 * 86400.0


@dataclass(frozen=True)
class Unseen:
    """ADR-0061: what no folder measured in the window accounts for, on one volume, with the
    biggest folders of that volume that have no figure for the window (never measured in full
    first). A row of its own, so the volume's figure and the list add up."""

    volume: str
    growth: int
    not_measured: tuple[str, ...]


def unseen_growth(
    report: GrowthReport,
    series: Mapping[str, KeySeries],
    older: Sequence[OlderRow],
    window_s: float,
    now: float,
    max_start_slack_s: float | None,
    max_end_age_s: float | None,
    *,
    seen: Mapping[str, float] | None = None,
) -> list[Unseen]:
    """Reads only what `growth_report` read. `series` must already be without excluded keys
    (`hide_excluded`): no name of an excluded folder is ever given here. It may hold keys with no
    full measurement (no points): those were only ever cut off, and are named first. `seen` is
    `GrowthStore.last_seen()` (any measurement, cut off too); without it a key's last point counts.

    The figure is the volume's change less the net change of the topmost folders measured in the
    window, so a folder that shrank counts too (review rev-gr5)."""
    told = {norm(o.row.path) for o in older}  # listed with a period of their own already
    by_path = {norm(r.path): r for r in report.rows}
    topmost = [
        r for p, r in by_path.items() if not any(q != p and is_within(p, q) for q in by_path)
    ]
    parts = [norm(ks.root.path) for ks in series.values() if ks.root.kind == "part"]
    out: list[Unseen] = []
    for v in report.volumes:
        if v.status != "ok":
            continue
        root = norm(v.volume.rstrip("\\/") + "\\")
        measured = sum(r.growth for r in topmost if is_within(norm(r.path), root))
        unseen = v.delta - measured
        if unseen <= 0:
            continue
        missing: list[tuple[int, int, str]] = []  # (never measured in full first, size, label)
        for ks in series.values():
            r = ks.root
            p = norm(r.path)
            if r.kind not in ("toplevel", "cache", "part") or p in told or p in by_path:
                continue
            if not is_within(p, root) or any(q != p and is_within(q, p) for q in parts):
                continue  # another volume's, or a folder that is split: its parts speak for it
            found = window_growth(ks.points, now, window_s, max_start_slack_s, max_end_age_s)
            if found is not None:
                continue
            last_time = seen.get(p) if seen is not None else None
            if last_time is None and ks.points:
                last_time = ks.points[-1][0]
            if last_time is not None and now - last_time > UNSEEN_MAX_AGE_S:
                continue  # not seen for a week: it may be gone
            last = ks.points[-1][1] if ks.points else -1
            missing.append((0 if ks.points else 1, last, r.label))
        missing.sort(reverse=True)
        names = tuple(label for _never, _size, label in missing[:UNSEEN_MAX_NAMES])
        out.append(Unseen(v.volume, unseen, names))
    return out


@dataclass(frozen=True)
class AnomalyConfig:
    abs_floor: int = 5 * GIB
    share_floor: float = 0.02
    z_min: float = 4.0
    eps_per_day: float = 0.1 * GIB  # a flat series must not alarm on noise
    history_s: float = 14 * 86400
    windows_h: tuple[int, ...] = (24, 72)
    thin_s: float = 1800.0  # sub-30-minute samples are thinned: rates are meant to be hourly
    min_ref_intervals: int = 6
    # A window's start sample may be at most window + this old, and the newest sample at most
    # max_end_age_h old (spec 1.5). 6 h is 1.5x the 4-hourly snapshot cadence: one missed
    # snapshot still counts, a longer gap is not growth "in 3 days". Same defaults as
    # GrowthConfig.
    max_start_slack_h: float = 6.0
    max_end_age_h: float = 1.0


@dataclass(frozen=True)
class Anomaly:
    scope: str  # "key" | "volume"
    path: str  # the key, or the volume
    growth: int
    window_h: int
    z: float | None
    attributed: str | None  # most specific folder behind the growth
    explanation: str


def _thin(points: Sequence[Point], gap_s: float) -> list[Point]:
    out: list[Point] = []
    for p in points:
        if not out or p[0] - out[-1][0] >= gap_s:
            out.append(p)
    return out


def robust_z(rate: float, reference: Sequence[float], eps: float) -> float:
    """(rate - median) / (1.4826 * MAD + eps) over the reference rates."""
    med = statistics.median(reference)
    mad = statistics.median(abs(r - med) for r in reference)
    return (rate - med) / (1.4826 * mad + eps)


def key_z(
    points: Sequence[Point], start_t: float, rate_h: float, cfg: AnomalyConfig
) -> float | None:
    """z of `rate_h` (bytes/hour) against the key's rates in the 14 days before `start_t`."""
    ref = _thin([p for p in points if start_t - cfg.history_s <= p[0] <= start_t], cfg.thin_s)
    rates = [(b[1] - a[1]) / ((b[0] - a[0]) / 3600) for a, b in pairwise(ref)]
    if len(rates) < cfg.min_ref_intervals:
        return None  # not enough history to call anything unusual
    return robust_z(rate_h, rates, cfg.eps_per_day / 24)


def volume_baseline_rate_h(
    points: Sequence[Point], start_t: float, cfg: AnomalyConfig
) -> float | None:
    """The volume's usual growth in bytes/hour: the median of its day-to-day rates over the
    `history_s` before `start_t`; None with fewer than `min_ref_intervals` such rates.

    Daily steps, not the 30-minute thinning of key_z: the scale of the reference must match the
    24/72 h window it is compared with (a window average against per-interval rates mixes two
    scales, and bursty but steady growth then looks anomalous). There is no division by
    dispersion either, so a noisy volume cannot hide a real surge: the caller compares the
    window's growth with baseline * window length against a fixed floor."""
    ref = _thin([p for p in points if start_t - cfg.history_s <= p[0] <= start_t], 86400.0)
    rates = [(b[1] - a[1]) / ((b[0] - a[0]) / 3600) for a, b in pairwise(ref)]
    if len(rates) < cfg.min_ref_intervals:
        return None
    return statistics.median(rates)


def detect_anomalies(
    keys: Mapping[str, KeySeries],
    volume: str,
    volume_used: Sequence[Point],
    volume_total: int,
    now: float,
    cfg: AnomalyConfig | None = None,
) -> list[Anomaly]:
    """Anomalies visible at time `now` (spec §1.5), using only complete samples <= now. Pure:
    the eval replays it over recorded series. `keys` holds attributable keys only."""
    cfg = cfg or AnomalyConfig()
    floor = max(cfg.abs_floor, cfg.share_floor * volume_total)
    slack_s, end_age_s = cfg.max_start_slack_h * 3600.0, cfg.max_end_age_h * 3600.0
    found: list[Anomaly] = []
    flagged: set[str] = set()
    vol_name = volume.rstrip("\\/") or volume
    for window_h in sorted(cfg.windows_h):
        window_s = window_h * 3600.0
        rows = growth_report(keys, window_s, now, slack_s, end_age_s).rows
        for row in rows:
            if row.growth < floor:
                break
            pts = keys[row.path].points
            res = window_growth(pts, now, window_s, slack_s, end_age_s)
            if res is None:
                continue
            z = key_z(pts, res[1][0], row.growth / window_h, cfg)
            if z is not None and z >= cfg.z_min and row.path not in flagged:
                flagged.add(row.path)
                where = drill_down(rows, row)
                text = f"{row.label} grew {fmt_gib(row.growth)} in {window_h} h"
                found.append(Anomaly("key", row.path, row.growth, window_h, z, where.path, text))
        vres = window_growth(volume_used, now, window_s, slack_s, end_age_s)
        if vres is not None and vres[0] >= cfg.abs_floor:
            # Steady growth is not an anomaly: only growth in excess of the volume's own usual
            # daily rate counts. Steady growth that fills a disk is still caught by the
            # 80%-full notification (notifications.py, R5).
            base_h = volume_baseline_rate_h(volume_used, vres[1][0], cfg)
            if base_h is not None and vres[0] - max(base_h, 0.0) * window_h < cfg.abs_floor:
                continue  # usual for this volume; a longer window may still be unusual
            top = contributors(rows, 2)
            days = window_h / 24
            parts = "; ".join(f"{fmt_gib(r.growth)} from {r.label}" for r in top)
            text = f"{vol_name} grew {fmt_gib(vres[0])} in {days:g} days"
            explanation = f"{text} — {parts}" if parts else f"{text} — not attributed"
            attributed = top[0].path if top else None
            found.append(
                Anomaly("volume", volume, vres[0], window_h, None, attributed, explanation)
            )
            break  # the shortest qualifying window is the one worth reporting
    return found
