from __future__ import annotations

import errno
import functools
import os
import shutil
import sqlite3
import stat
import subprocess
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

import structlog

from reclaim.agent_artifacts import _gitdir_excluded, _nested_git_excluded, _resolve_gitdir
from reclaim.dirlist import (
    ListedEntry,
    ListingUnsupported,
    filetime_to_unix_seconds,
    list_directory,
)
from reclaim.drives import is_network_drive
from reclaim.excluded_rows import collapse_excluded_rows
from reclaim.exclusion_guard import require_exclusions, require_loaded
from reclaim.index import InaccessibleEntry, ScanIndex, StoredStat, file_row, is_unchanged
from reclaim.models import (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_REPARSE_POINT,
    OPAQUE_DIR_NAMES,
    FileRecord,
    recorded_attributes,
)
from reclaim.safety import (
    RootedPatterns,
    directory_is_excluded,
    first_matching_pattern,
    is_share_of_this_pc,
    only_name_patterns,
    subtree_exclusion_match,
)

logger = structlog.get_logger(__name__)

# Directory-mtime-based subtree skipping was considered and deliberately not implemented:
# NTFS only updates a directory's own mtime on direct-listing changes (add/remove/rename of
# an immediate child), not when a file *inside* an unchanged-looking subdirectory has its
# content modified in place. Trusting an unchanged directory mtime to mean "nothing changed
# below here" would silently miss content edits in a tool whose downstream stages delete
# files — that risk isn't worth the perf win, so every directory is always re-listed via
# os.scandir, and the per-file (size, mtime) compare (index.is_unchanged) is the only skip
# mechanism. Confidence: high that this is the safe choice; low that it's the fastest possible
# one — acceptable per the brief ("if in doubt, walk it").

_ONEDRIVE_ENV_VARS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
_CLOUD_ROOT_FOLDER_PREFIXES = ("onedrive", "dropbox", "google drive")

# --- D12: long-path-safe scan walk ------------------------------------------------------------
#
# ADR-0004 gave the vault/move path in `executor.py` `\\?\`-prefixed, MAX_PATH-safe filesystem
# calls, but the SCAN path itself never got the same treatment: `build_record`/`_walk_subtree`
# stat'd real filesystem entries via bare `Path`/`os.scandir` calls. On a real >260-char directory
# (confirmed via a live audit fixture: a 9-directory-deep, 604-char tree), the stat call fails with
# `WinError 3`, `build_record` returns `None` for that entry — and because a directory's `None`
# return means it's never pushed onto the walk stack, its ENTIRE subtree silently never gets
# visited. The scan still reports success (exit 0, plausible-looking counts): disk usage is
# silently under-reported for any real deeply-nested user tree, with nothing anywhere surfacing
# that it happened. `long_path` (moved here from `executor.py`, which re-exports it for backward
# compatibility — see that module) is the same primitive ADR-0004 already trusts, applied
# unconditionally to every scandir/stat call in this module's walk, matching executor.py's own
# "always prefix, it's idempotent and cheap" convention rather than only prefixing paths already
# suspected to be long. Genuinely unreadable paths (permission denied, a real I/O error) are no
# longer silently dropped either: `build_record`/`_walk_subtree`/`scan_tree` now accumulate every
# skip as a `SkippedPath` that flows into `ScanStats.skipped_unreadable_count`/
# `skipped_unreadable_paths` — visible in both the CLI's printed output and the dashboard's
# `/api/summary` view, not just logged and forgotten.
_LONG_PATH_PREFIX = "\\\\?\\"


class LookingEvent(threading.Event):
    """A cancel event that also has something to look at. The walk asks `is_set` for every entry,
    so a look, which touches the disk, is a call of its own that it makes once per folder."""

    def look(self) -> None:
        """Sets the event when what is looked at says stop."""


def _asked_to_stop(cancel_event: threading.Event | None) -> bool:
    """Asked at each new folder (ADR-0059: config.toml is looked at here)."""
    if isinstance(cancel_event, LookingEvent):
        cancel_event.look()
    return cancel_event is not None and cancel_event.is_set()


def long_path(path: Path) -> str:
    r"""Returns an absolute, `\\?\`-prefixed path string so the Win32 APIs behind `os`/`shutil`
    bypass the legacy 260-character MAX_PATH limit (this tool targets Windows/NTFS exclusively —
    see `pytestmark` in the test suite).

    `\\?\` disables the normal path parser's `.`/`..` and forward-slash handling entirely, so the
    string must already be a fully-normalized, all-backslash absolute path before the prefix is
    added — `str(Path(...))` (not raw string concatenation) guarantees that on Windows. Idempotent:
    a path already carrying the prefix is returned unchanged. UNC paths get the `\\?\UNC\` form;
    drive-letter paths get a plain `\\?\` prefix.
    """
    # Not `Path(path)` for one that is a Path already: that parses the text again, and a scan asks
    # this for every folder.
    raw = str((path if isinstance(path, Path) else Path(path)).absolute())
    if raw.startswith(_LONG_PATH_PREFIX):
        return raw
    if raw.startswith("\\\\"):  # UNC: \\server\share\... -> \\?\UNC\server\share\...
        return _LONG_PATH_PREFIX + "UNC\\" + raw[2:]
    return _LONG_PATH_PREFIX + raw


@dataclass(frozen=True, slots=True)
class SkippedPath:
    r"""One filesystem entry `scan_tree` could not stat or list, and why.

    Surfaced (not just logged) via `ScanStats.skipped_unreadable_count`/
    `skipped_unreadable_paths` — before D12, a permission error or a genuine I/O fault on one
    directory silently dropped that directory's entire subtree from the scan with no visible
    trace anywhere in the scan's output. Every scandir/stat call in this module is now
    `\\?\`-prefixed (see `long_path`), so a `SkippedPath` means a real permission/IO problem, not
    merely "the path was long".

    P0-5: D12 stopped the SILENT part (every skip is now counted and sampled), but the bytes
    under an unlistable directory still vanished from every total the app displays — nothing
    ever estimated them. `size_estimate_bytes`/`size_estimate_is_lower_bound` (populated by
    `_probe_inaccessible_dir_size` at this module's two directory-listing failure sites, and
    best-effort at the single-entry failure site in `build_record`) close that gap honestly:
    `None` means no size information exists at all (the common case — the directory's very
    first `os.scandir()` call was denied before yielding even one entry, so there is nothing to
    sum), never a fabricated `0`. A non-`None` value paired with `size_estimate_is_lower_bound
    =True` means the listing partially succeeded before failing — the sum of whatever children
    were actually enumerated, a genuine lower bound on the true subtree size, never a claim of
    completeness.
    """

    path: str
    error: str
    size_estimate_bytes: int | None = None
    size_estimate_is_lower_bound: bool = False


# Cap on how many actual `SkippedPath.path` strings `ScanStats.skipped_unreadable_paths` carries —
# the full count is always exact, but a scan hitting a genuinely inaccessible root (e.g. an entire
# protected directory tree) could otherwise accumulate an unbounded sample list for no added value
# past the first handful.
_SKIPPED_PATHS_SAMPLE_LIMIT = 20


def _probe_inaccessible_dir_size(path: Path) -> tuple[int | None, bool]:
    r"""Best-effort size probe (P0-5) for a directory `scan_tree` could not fully list — the
    real technique behind `SkippedPath.size_estimate_bytes`.

    NTFS directories carry no cumulative-size metadata of their own — a bare `os.stat()` on the
    directory entry itself always reports `st_size == 0` regardless of what's inside, so that
    alone gives nothing useful. The only real signal available without elevation is whatever a
    fresh `os.scandir()` call on `path` yields before it fails:

    - `(None, False)` — the very first `os.scandir()` call raised (the common ACL-denial case;
      e.g. `C:\\Windows\\Temp` on this exact machine, per the audit this responds to). Zero
      entries were ever obtained, so there is nothing to sum — returning `0` here would
      fabricate a number this code never actually measured.
    - `(N, True)` — `os.scandir()` opened successfully and yielded at least one entry before
      failing partway through iteration (e.g. a network hiccup mid-listing, a corrupted
      directory entry further down). `N` is the sum of `st_size` for every entry actually
      obtained — a genuine LOWER BOUND on the true subtree size, since whatever came after the
      failure point is excluded.

    Deliberately shallow and a second, separate `os.scandir()` attempt rather than reusing the
    caller's own failed listing: keeps this function trivially unit-testable in isolation and
    keeps the two call sites (`_walk_subtree`'s `scan.dir_unreadable`, `scan_tree`'s
    `scan.root_unreadable`) from having to thread partial iterator state back out of their own
    `except` blocks. The extra listing attempt only ever runs on an already-rare failure path,
    never on the hot, common-case walk. Never recurses into a successfully-listed child
    directory — each such child is walked (or itself becomes its own `SkippedPath`) by the real
    `scan_tree`/`_walk_subtree` walk, not by this probe.
    """
    require_loaded("probe a folder")
    total = 0
    got_any = False
    try:
        scan_iterator = os.scandir(long_path(path))
    except OSError:
        return None, False
    try:
        for entry in scan_iterator:
            got_any = True
            try:
                total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
    except OSError:
        pass
    finally:
        scan_iterator.close()
    return (total, True) if got_any else (None, False)


# --- Progress feedback (full-drive-scan-eta) ----------------------------------------------------
#
# SIMPLE mode's "scan my whole computer" action must never be a silent, unbounded-looking
# operation — this section gives both `count_entries_fast`'s fast pre-pass and `scan_tree` itself
# an interval-gated progress hook `api.service.run_scan` uses to compute and republish a live ETA
# while a scan (single-path or full-drive) is running.

_HEARTBEAT_INTERVAL_SECONDS = 5.0


def _due(*, last: float, now: float, interval: float) -> bool:
    """Pure predicate behind the progress-heartbeat gate — mirrors `executor._due`/`dedup._due`'s
    exact convention (this codebase's established interval-gated-logging/-callback pattern).
    Duplicated here rather than imported: `executor.py` imports FROM `scanner.py`
    (`GitRepoCache`, `build_record_for_path`), so importing `_due` back from `executor.py` would
    be circular, and `dedup.py` doesn't export its copy either — a 2-line pure predicate isn't
    worth introducing a new inter-module dependency for."""
    return (now - last) >= interval


CountProgressCallback = Callable[[int, float], None]
"""`(entries_counted_so_far, elapsed_seconds) -> None`. Optional, interval-gated (same
`_HEARTBEAT_INTERVAL_SECONDS`/`_due` cadence as everything else in this section) progress hook
for `count_entries_fast`'s own walk — a full-drive "estimating" pre-pass over a genuinely huge
drive can itself take several seconds, and this is what keeps THAT phase from looking stuck
too, not just the real scan that follows it."""


_ATTRIBUTE_DIRECTORY = 0x10


class ExcludedScanRootError(ValueError):
    """The folder to scan is itself excluded, or leads into an excluded folder (ADR-0058)."""


_EXCLUDED_ROOT_TEXT = "this folder is on your exclusion list, so it is never scanned"


def _is_excluded_dir(posix_path: str, patterns: Sequence[str]) -> bool:
    """The user's exclusions against a directory's path TEXT: decided before anything about the
    directory is read (no stat, no listing, no search for a `.git` in it)."""
    return directory_is_excluded(posix_path, patterns)


def absolute_root(root: Path) -> Path:
    """`root` with its drive and full path. `.`, `C:` and `C:work` name a folder too, but no
    exclusion written as a path can be compared with them."""
    return root if root.is_absolute() else Path(os.path.abspath(root))  # noqa: PTH100


def _patterns_for_root(root: Path, patterns: Sequence[str]) -> Sequence[str]:
    """Refuses a `root` that is, or lies inside, an excluded folder, however it is written, before
    anything lists it; returns the patterns the walk below it must use (they also know the root's
    real path)."""

    def inside_excluded(path: Path) -> bool:
        return any(_is_excluded_dir(p.as_posix(), patterns) for p in (path, *path.parents))

    if inside_excluded(root):  # its text first, before following links
        raise ExcludedScanRootError(_EXCLUDED_ROOT_TEXT)
    rooted = RootedPatterns.for_root(patterns, root)
    # The real path too: a drive letter can lead to such a share.
    spellings = [root.as_posix(), *([rooted.real] if isinstance(rooted, RootedPatterns) else [])]
    if any(map(is_share_of_this_pc, spellings)) and not only_name_patterns(patterns):
        # `//localhost/C$/x` stays that way when resolved, so `C:/x/*` could not be recognised.
        raise ExcludedScanRootError(
            "this is a folder of this PC under a network name, and your exclusion list holds "
            "folder paths that cannot be checked there. Scan it by its drive letter instead."
        )
    if isinstance(rooted, RootedPatterns) and inside_excluded(Path(rooted.real)):
        raise ExcludedScanRootError(_EXCLUDED_ROOT_TEXT)
    return rooted


def _excluded_record(
    path: Path,
    known: Mapping[str, FileRecord],
    *,
    attributes: int = _ATTRIBUTE_DIRECTORY,
    mtime: float = 0.0,
    ctime: float = 0.0,
) -> FileRecord:
    """The one row an excluded folder gets (ADR-0058). Its sizes are the last known ones
    (`known`, from the index), never a new measurement: measuring would mean listing it."""
    last = known.get(path.as_posix().lower())
    return FileRecord(
        path=path,
        is_dir=True,
        size_bytes=0,
        attributes=recorded_attributes(attributes),
        ext="",
        git_repo_root=None,
        git_repo_clean=False,
        mtime=mtime,
        ctime=ctime,
        opaque=True,
        agg_files=last.agg_files if last is not None else 0,
        agg_bytes=last.agg_bytes if last is not None else 0,
        agg_physical_bytes=last.agg_physical_bytes if last is not None else 0,
        excluded_measured_at=(
            last.excluded_measured_at
            if last is not None and last.excluded_measured_at is not None
            else 0.0
        ),
    )


def count_entries_fast(
    root: Path,
    *,
    excluded_patterns: Sequence[str] = (),
    on_progress: CountProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> int:
    r"""Fast, stat-free entry count under `root` — the "quick sample" `api.service.run_scan`'s
    live ETA is derived from (full-drive-scan-eta). The real `scan_tree` does one real
    `os.stat()` per entry (hardlink identity via `st_ino`/`st_dev`), git-repo detection, and
    SQLite writes; this function does none of that — pure `os.scandir` recursion, counting every
    entry (files AND directories, matching `ScanStats.entries_total`'s own definition), which
    must be dramatically cheaper per-entry than a real scan for the two-phase estimate to be
    worth doing at all.

    Mirrors `scan_tree`'s own skip rules exactly, so the total this produces matches what a real
    `scan_tree(root, ...)` call will actually visit:
    - every `os.scandir` call is `\\?\`-prefixed via `long_path()` (D12) — a real >MAX_PATH
      subtree is counted, never silently dropped;
    - a reparse point (junction/symlink) is counted itself but never recursed into, detected via
      `entry.is_dir(follow_symlinks=False)` plus `entry.stat(follow_symlinks=False)
      .st_file_attributes`'s `FILE_ATTRIBUTE_REPARSE_POINT` bit — the same check `build_record`
      uses, just without `build_record`'s extra real `os.stat()` call for `st_ino`/`st_dev`
      (which this function never needs): on Windows, `DirEntry.stat(follow_symlinks=False)` is
      populated straight from the `FindNextFile` data `scandir` already collected, so this reads
      as a free, already-cached attribute check, not a second per-entry syscall;
    - a directory that can't be listed (permission error, genuine I/O fault) is skipped, not
      fatal — same tolerance `scan_tree`'s own walk has, just without `SkippedPath` accounting
      (this is a best-effort ESTIMATE, not the real inventory `ScanStats` reports).

    Iterative (explicit stack), not recursive, matching `_walk_subtree`'s own convention — avoids
    Python's recursion limit on a real deep tree.

    `cancel_event` (scan cancellation): checked at the top of every directory popped off the
    stack AND on every individual entry — a single huge flat directory must not be able to delay
    a cancellation until it's fully enumerated. `None` (the default) never checks anything, zero
    behavior change for every existing caller. On cancellation this simply stops early and
    returns whatever partial count was reached — this function's result only ever feeds an ETA
    estimate, so a partial count is never treated as authoritative the way `scan_tree`'s own
    `ScanStats.cancelled` is.
    """
    require_exclusions(excluded_patterns, "count files")
    root = absolute_root(root)
    excluded_patterns = _patterns_for_root(root, excluded_patterns)
    start_time = time.monotonic()
    count = 0
    last_heartbeat = start_time
    stack = [root]
    while stack:
        if _asked_to_stop(cancel_event):
            break
        current_dir = stack.pop()
        try:
            dir_entries = list(os.scandir(long_path(current_dir)))
        except OSError as exc:
            logger.warning("scan.count_dir_unreadable", path=str(current_dir), error=str(exc))
            continue

        for entry in dir_entries:
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                is_dir_entry = entry.is_dir(follow_symlinks=False)
                is_reparse_point = bool(
                    entry.stat(follow_symlinks=False).st_file_attributes
                    & FILE_ATTRIBUTE_REPARSE_POINT
                )
            except OSError as exc:
                logger.warning(
                    "scan.count_entry_unreadable",
                    path=str(current_dir / entry.name),
                    error=str(exc),
                )
                continue

            count += 1
            if is_dir_entry and _is_excluded_dir(
                (current_dir / entry.name).as_posix(), excluded_patterns
            ):
                continue  # one row in the scan, never listed (ADR-0058)
            if is_dir_entry and not is_reparse_point:
                stack.append(current_dir / entry.name)

            if on_progress is not None:
                now = time.monotonic()
                if _due(last=last_heartbeat, now=now, interval=_HEARTBEAT_INTERVAL_SECONDS):
                    on_progress(count, now - start_time)
                    last_heartbeat = now
    return count


ScanProgressCallback = Callable[[int, int | None, float], None]
"""`(entries_processed_so_far, entries_estimated_total_or_None, elapsed_seconds) -> None`.
Optional hook threaded through `scan_tree`'s walk, interval-gated at the SAME
`_HEARTBEAT_INTERVAL_SECONDS` cadence as `count_entries_fast`'s own callback and
`executor.ProgressCallback`'s established convention (never per-entry — would be needlessly
expensive on a fast walk and would spam a caller). `entries_estimated_total` is whatever the
caller passed in via `scan_tree`'s own `entries_estimated_total` parameter (typically
`count_entries_fast`'s result from the preceding "estimating" phase) — `scan_tree` itself never
computes an ETA; that's `api.service.run_scan`'s job, kept out of this module so the scanner
stays a pure filesystem-walk primitive with no orchestration/business logic of its own."""


class _ProgressTracker:
    """Thread-safe accumulator behind `scan_tree`'s optional `on_progress` callback — shared
    across the `ThreadPoolExecutor` workers `scan_tree` fans out to (one per top-level
    directory), so `entries_processed_so_far` is a real, race-free total across every worker,
    not just one thread's own local count.

    A plain `threading.Lock` guarding a plain `int` counter (rather than a lock-free primitive)
    is simplest and sufficient here: the lock is only ever held for a cheap counter
    increment/due-check, never across the actual `on_progress(...)` call itself (which runs
    outside the lock, after it's released) — real callback invocations only happen once per
    `_HEARTBEAT_INTERVAL_SECONDS`, not per entry, so contention stays negligible even with many
    worker threads all calling `add()` constantly.
    """

    def __init__(
        self,
        on_progress: ScanProgressCallback | None,
        *,
        entries_estimated_total: int | None,
        start_time: float,
    ) -> None:
        self._on_progress = on_progress
        self._entries_estimated_total = entries_estimated_total
        self._start_time = start_time
        self._lock = threading.Lock()
        self._processed = 0
        self._last_heartbeat = start_time

    def add(self, n: int) -> None:
        if self._on_progress is None or n <= 0:
            return
        now = time.monotonic()
        with self._lock:
            self._processed += n
            if not _due(last=self._last_heartbeat, now=now, interval=_HEARTBEAT_INTERVAL_SECONDS):
                return
            self._last_heartbeat = now
            processed = self._processed
        self._on_progress(processed, self._entries_estimated_total, now - self._start_time)


class ScanDiskFullError(RuntimeError):
    """Raised by `scan_tree` when the index write at the end of a scan (`upsert_records`/
    `prune_missing`) fails because the disk holding the SQLite index is full (A5).

    The scan walk itself (`os.scandir`/`os.stat`) is read-only and never triggers ENOSPC — the
    only place this scan touches disk for a write is the two index-write calls at the end of
    `scan_tree`, so that's where this is caught, not scattered through the read-only walk.
    Distinct from a generic `OSError` so the CLI can print "disk is full, free up space and try
    again" instead of an uncaught traceback, matching `ElevatedProcessError`'s pattern.
    """


def _is_disk_full(exc: Exception) -> bool:
    """True if `exc` is the OS or SQLite manifestation of "no space left on the volume holding
    the index db". SQLite intercepts the underlying OS write failure itself and reports it as
    `sqlite3.OperationalError` (message text, no errno) rather than letting a raw `OSError`
    propagate through the C extension in the common case — checked by message here since that's
    the only signal `sqlite3` gives; a raw `OSError(errno.ENOSPC, ...)` is checked too in case a
    future/alternate DB-API path ever does let one through directly.
    """
    if isinstance(exc, OSError):
        return exc.errno == errno.ENOSPC
    if isinstance(exc, sqlite3.OperationalError):
        return "disk" in str(exc).lower() and "full" in str(exc).lower()
    return False


def is_cloud_sync_root(path: Path) -> bool:
    """Best-effort heuristic: is `path` a cloud-sync provider's root folder (OneDrive/Dropbox/
    Google Drive)? This is a soft signal, not an authoritative one — matched by env var or by
    folder-name convention, either of which a user could rename or a provider could change.
    Never treat this as equivalent to the `is_cloud_placeholder` attribute check, which is a
    real filesystem fact; label anything derived from this "heuristic" per spec principle 2.
    """
    for env_var in _ONEDRIVE_ENV_VARS:
        value = os.environ.get(env_var)
        if value and Path(value).resolve() == path.resolve():
            return True
    name_lower = path.name.lower()
    if any(name_lower.startswith(prefix) for prefix in _CLOUD_ROOT_FOLDER_PREFIXES):
        return True
    return os.path.exists(long_path(path / ".dropbox"))  # noqa: PTH110 -- \\?\ str


@dataclass(frozen=True, slots=True)
class ScanStats:
    """Summary of one `scan_tree` run."""

    root: Path
    dirs_visited: int
    entries_total: int
    files_written: int
    files_unchanged: int
    files_pruned: int
    elapsed_seconds: float
    # D12: real count of every entry `scan_tree` could not stat/list (permission error, genuine
    # I/O fault) — see the `SkippedPath` docstring. `skipped_unreadable_paths` is a sample (first
    # `_SKIPPED_PATHS_SAMPLE_LIMIT`) of the actual paths, never the full list.
    skipped_unreadable_count: int
    skipped_unreadable_paths: tuple[str, ...]
    # P0-5: aggregate best-effort accounting over every `SkippedPath` this run produced (not
    # just the capped sample above) — `inaccessible_known_bytes` sums every
    # `size_estimate_bytes` that isn't `None`; `inaccessible_unknown_count` counts how many
    # skips have no size estimate at all. Together with `skipped_unreadable_count` these answer
    # "how much of what's missing do we actually know the size of" without a caller needing to
    # re-derive it from the (capped) path sample. The full, uncapped list is persisted into the
    # index itself (see `ScanIndex.replace_inaccessible_under_root`), not carried here.
    inaccessible_known_bytes: int
    inaccessible_unknown_count: int
    # 2026-07-30 telemetry addendum (see `_RiskCounter`): how many entries this run's real
    # `os.stat()` calls actually took the timeout-guarded path (reparse points, cloud
    # placeholders, or a network-mapped/UNC root) vs the fast unguarded path. Turns "why did
    # wall time only partly recover after risk-targeting the guard" into a measurement on every
    # real scan, not a one-off diagnostic A/B.
    guarded_stat_count: int
    fast_stat_count: int
    # Scan cancellation: `True` only when a caller-supplied `cancel_event` was actually observed
    # SET during this walk (never inferred from anything else, e.g. "returned early for some
    # other reason") — `False` for a normal, uncancelled completion, matching every other bool
    # field in this codebase's "explicit, never implied" convention. Every already-flushed batch
    # is durable regardless (see `_BatchIndexWriter`'s docstring); this field is what tells a
    # caller "the walk stopped before covering the whole tree, don't treat the aggregate counts
    # above as a complete inventory" — `files_pruned` is always `0` on a cancelled run, since
    # `prune_unseen_under_root` must never run against a partial `scan_seen` set (it would wrongly
    # delete every real, still-existing entry this run simply never got to).
    cancelled: bool


class GitRepoCache:
    """Memoizes directory -> git repo root, and repo root -> clean status, for one scan
    worker. Scoped to a single top-level-directory worker rather than shared across threads:
    every directory under a given top-level directory is, by construction, only ever walked
    by that directory's own worker, so a thread-local cache carries zero correctness risk
    here (no repo can span two top-level directories of the same scan) while avoiding any
    lock contention between workers.
    """

    _UNSET = object()

    def __init__(self, excluded_patterns: Sequence[str] = ()) -> None:
        # The user's exclusion patterns (`SafetyValidator.exclusion_patterns`): no git process is
        # ever started in a repo that is, is inside, or contains an excluded project. Empty is
        # refused (ADR-0054).
        require_exclusions(excluded_patterns, "look for git repositories")
        self._excluded_patterns = tuple(excluded_patterns)
        self._repo_root_cache: dict[Path, Path | None] = {}
        self._clean_cache: dict[Path, bool] = {}

    def repo_root_for(self, search_start: Path) -> Path | None:
        """Walks upward from `search_start` looking for a `.git` directory, memoizing every
        directory visited along the way so sibling files/dirs resolve in O(1).

        Uses `long_path()`-prefixed `os.path.isdir` rather than `Path.is_dir()` (D12 follow-up):
        `Path.is_dir()` silently returns `False` for a path past Windows' 260-char MAX_PATH —
        it doesn't raise, it just never touches the filesystem — so a repo whose root itself
        sits past that limit would never be found walking up from a deeply-nested file, giving
        that file `git_repo_root=None` and silently bypassing `safety.py`'s in-repo deletion
        protection (`_builtin_deny` only blocks a candidate when `record.git_repo_root is not
        None`). Same failure shape `build_record`'s own MAX_PATH bug had before this branch's
        main fix — a silent `False`/`None`, never a loud error — just reached via `Path.is_dir()`
        instead of a raw stat call.
        """
        visited: list[Path] = []
        current = search_start
        while True:
            cached = self._repo_root_cache.get(current, self._UNSET)
            if cached is not self._UNSET:
                result: Path | None = cached  # type: ignore[assignment]
                break
            visited.append(current)
            if os.path.isdir(long_path(current / ".git")):  # noqa: PTH112 -- \\?\ str, not Path
                result = current
                break
            parent = current.parent
            if parent == current:
                result = None
                break
            current = parent
        for directory in visited:
            self._repo_root_cache[directory] = result
        return result

    def is_clean(self, repo_root: Path) -> bool:
        if repo_root in self._clean_cache:
            return self._clean_cache[repo_root]
        clean = _query_git_clean(repo_root, excluded_patterns=self._excluded_patterns)
        self._clean_cache[repo_root] = clean
        return clean

    def clean_for(self, repo_root: Path | None, path_text: str) -> bool:
        """`git_repo_clean` for the record at `path_text` (either separator style): runs the git
        check only where a safety verdict can read it (`needs_git_clean_status`), else `False`,
        the same not-clean value every git failure already yields."""
        if repo_root is None or not needs_git_clean_status(path_text):
            return False
        return self.is_clean(repo_root)


# Scan speed (2026-10-31, build-12 scan slowdown): `git_repo_clean` is read by exactly one rule,
# `SafetyValidator`'s dev-artifacts exemption, and only for a record with a `node_modules` path
# segment (`safety._has_path_segment`, case-insensitive). Every other in-repo record is blocked
# as in-repo whatever the value. Running three git commands per repo for those records cost most
# of a profile scan on this machine: 1,963 of the 2,050 repo roots in a fresh scan were throwaway
# test fixtures under %TEMP%, and 11 repos had a `node_modules` row at all. A case-insensitive
# substring test is a strict superset of the segment test (a part equal to `node_modules` is a
# substring of the whole lowered path), so every record the exemption can consider still gets
# the real git answer; the rest get `False`, the conservative value every git failure already
# produces. If another rule ever reads `git_repo_clean`, widen this predicate in the same change
# (tests/test_scanner.py pins the equivalence against the validator).
_GIT_CLEAN_READ_MARKER = "node_modules"


def needs_git_clean_status(path_text: str) -> bool:
    """True iff a safety verdict for a record at `path_text` can depend on `git_repo_clean`."""
    return _GIT_CLEAN_READ_MARKER in path_text.lower()


# Wave 1 finding #5 (2026-07-30 real-disk diagnosis): on a real developer machine, a large
# fraction of directories `GitRepoCache` finds a `.git` marker under are legitimately owned but
# still trip Git's "detected dubious ownership" safe.directory protection (CVE-2022-24765) when
# `git status` runs with a different effective identity/context than whoever created the repo —
# confirmed on the diagnostic run (dozens of `exit status 128` hits under real, ordinary repo
# roots the user actually owns). This already fails SAFE (`_query_git_clean` returns `False`,
# same conservative default as every other failure here) — the fix is purely about noise: at
# real-disk scale this was thousands of `warning`-level lines competing for the rotating log's
# fixed 30MB budget (`logging_config.py`) with genuinely actionable warnings.
_GIT_DUBIOUS_OWNERSHIP_MARKER = "detected dubious ownership"

# Environment variables that override which repository / index git reads instead of the cwd.
_GIT_REPO_ENV = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"}
)


# Nested submodules deeper than this read not-clean rather than being walked further.
_GIT_CLEAN_MAX_DEPTH = 8


@dataclass(frozen=True, slots=True)
class _PatternsOnly:
    """The string-only exclusion match `agent_artifacts.PatternView` asks for."""

    pattern_match: Callable[[Path], str | None]


# Submodule git dirs examined under one repo before the answer is "excluded" (fail closed): a repo
# has a handful; a crafted tree could have thousands of nested name directories.
_MODULES_ENTRY_BUDGET = 2000
_MODULES_MAX_DEPTH = 8


def _modules_excluded(view: _PatternsOnly, repo_root: Path) -> bool:
    """True iff any git dir under the repo's `<gitdir>/modules/` (submodule git dirs, which nest:
    `modules/a/modules/b`) leads into an excluded project, by the same proof as the repo's own
    (`_gitdir_excluded`: core.worktree, includes, alternates, commondir, `config.worktree`).

    The outer `git status` / `ls-files --recurse-submodules` read those git dirs and the work
    trees their config names BEFORE the per-gitlink check could run, so this runs first. A name
    that holds a slash (`modules/dir/sub`) makes plain container directories, which are walked
    through. Fails closed: past the budget or depth, or on any read error, it answers True."""
    require_loaded("read a repository")
    dot_git = repo_root / ".git"
    try:
        if dot_git.is_dir():
            gitdir = dot_git
        else:
            admin = _resolve_gitdir(
                dot_git.read_text(encoding="utf-8", errors="replace").strip(), repo_root
            )
            if admin is None:
                return True
            gitdir = admin
        budget = [_MODULES_ENTRY_BUDGET]

        def walk(container: Path, depth: int) -> bool:
            if depth > _MODULES_MAX_DEPTH:
                return True
            try:
                children = [e for e in container.iterdir() if e.is_dir()]
            except FileNotFoundError:
                return False
            for child in children:
                budget[0] -= 1
                if budget[0] < 0:
                    return True
                if (child / "HEAD").exists() or (child / "config").exists():
                    if _gitdir_excluded(view, child):
                        return True
                    if walk(child / "modules", depth + 1):
                        return True
                elif walk(child, depth + 1):
                    return True
            return False

        return walk(gitdir / "modules", 0)
    except (OSError, RuntimeError, ValueError):
        return True


def _git_target_excluded(repo_root: Path, patterns: Sequence[str]) -> bool:
    """True iff `repo_root` is, is inside, or CONTAINS something the user excluded. Fails closed:
    anything unreadable or unresolvable counts as excluded.

    "Contains" is needed because `git status` at an outer root lists untracked files and
    `ls-files --recurse-submodules` enters submodules, so it reads inside a nested excluded
    project even when the outer path itself matches nothing. Uses the same matching as the delete
    path (`first_matching_pattern`/`subtree_exclusion_match`), on the path as given and on its
    resolved form (a junction into an excluded project), and through any junction met on the walk.

    Also true when the repo's `.git` leads into an excluded project: a `.git` pointer file naming
    an excluded admin dir (a linked worktree), a `commondir`, or `objects/info/alternates` naming
    an excluded repository. That is the agent-artifacts proof (`_nested_git_excluded`), shared so
    both decide the same way; a `.git` that is missing or cannot be read counts as excluded."""
    if not patterns:
        return False
    try:
        # The repo can sit above the scan root, so its own two spellings are worked out here.
        patterns = RootedPatterns.for_root(patterns, repo_root)
        view = _PatternsOnly(lambda path: first_matching_pattern(path, patterns))
        if first_matching_pattern(repo_root, patterns, is_dir=True) is not None:
            return True
        if _nested_git_excluded(view, repo_root / ".git") or _modules_excluded(view, repo_root):
            return True
        return subtree_exclusion_match(repo_root, patterns, match_junction_targets=True) is not None
    except (OSError, RuntimeError, ValueError):
        return True


def _query_git_clean(
    repo_root: Path, _depth: int = 0, excluded_patterns: Sequence[str] = ()
) -> bool:
    """Runs `git status --porcelain`, `git ls-files -v` and `git ls-files -s -z` for a repo root,
    then the same check in every checked-out gitlink (submodule or embedded repo) below it. Any
    failure (git missing, not a repo, timeout) is treated as not-clean — conservative, matching
    SafetyValidator's deny-by-default posture — and never crashes the scan.

    "Clean" must not be decided by settings that hide work from `git status`: the user's
    `status.showUntrackedFiles=no`, `diff.ignoreSubmodules` or submodule `ignore=all` (global,
    repo or env config) are overridden on the command line, and an entry marked
    assume-unchanged or skip-worktree (git no longer compares it, so an edit to it is
    invisible) makes the repo not-clean. A sparse checkout and a `core.ignoreStat=true` repo
    (git marks new entries assume-unchanged) therefore never read clean: the conservative
    direction. Settings INSIDE a nested repo (an inactive submodule, a gitlink with no
    `.gitmodules` entry, `submodule.<name>.ignore=all` in a submodule's own config) are not
    reachable from the outer command line, so each checked-out gitlink is checked as a repo of
    its own, under the same rules.

    A repo (or gitlink) that is, is inside, or contains an `excluded_patterns` match is never
    touched: no git process, not-clean. The same check runs for every nested gitlink.
    """
    if _depth > _GIT_CLEAN_MAX_DEPTH:
        return False
    if _git_target_excluded(repo_root, excluded_patterns):
        # No path, name or pattern in the event: an excluded project is not named in logs.
        logger.debug("scan.git_skipped_excluded", nested=_depth > 0)
        return False
    git_exe = shutil.which("git")
    if git_exe is None:
        return False
    # Fixed argv; repo_root was discovered by walking the scan tree itself, not supplied by
    # external/untrusted input. `git status` otherwise refreshes and rewrites the repo's
    # `.git/index` (and takes `index.lock`) whenever stat data is stale: a scan must not write
    # into a user's repo, nor race a git command a live session is running there.
    # `--no-optional-locks` plus GIT_OPTIONAL_LOCKS=0 stop every index write and lock (the one
    # remaining effect: with core.splitIndex git bumps the shared index's mtime on read,
    # contents unchanged, plain git does the same); core.fsmonitor=false stops it starting a
    # repo-configured fsmonitor hook or daemon. Inherited GIT_DIR / GIT_WORK_TREE /
    # GIT_INDEX_FILE would aim the check at another repo: dropped.
    env = {
        **{k: v for k, v in os.environ.items() if k.upper() not in _GIT_REPO_ENV},
        "GIT_OPTIONAL_LOCKS": "0",
    }
    # core.quotePath=true keeps file names in the output ASCII (octal escapes), and the output is
    # decoded as UTF-8 with replacement either way: under the default cp1252 locale a UTF-8 name
    # containing an undefined byte (0x81, 0x8D, ...; e.g. `Á`, `Ё`, much of CJK) failed to decode,
    # left stdout None and crashed the whole scan instead of failing closed.
    base = [
        git_exe,
        "--no-optional-locks",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.quotePath=true",
        "-c",
        "status.showUntrackedFiles=normal",
        "-c",
        "diff.ignoreSubmodules=none",
    ]

    def run(*args: str, errors: str = "replace") -> str:
        done = subprocess.run(  # noqa: S603
            [*base, *args],
            cwd=repo_root,
            check=True,
            capture_output=True,
            encoding="utf-8",
            errors=errors,
            env=env,
            timeout=30,
        )
        return done.stdout or ""

    try:
        if run(
            "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none"
        ).strip():
            return False
        # `-v` tags assume-unchanged entries with a lowercase letter and skip-worktree ones
        # with `S` (`s` for both).
        listing = run("ls-files", "-v", "--recurse-submodules")
        if any(line[:1].islower() or line[:1] == "S" for line in listing.splitlines()):
            return False
        # Gitlinks (mode 160000), NUL-separated and unquoted. Decoded strictly: a name mangled
        # by replacement would look like an uninitialised submodule and skip its check.
        staged = run("ls-files", "-s", "-z", errors="strict")
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or ""
        if _GIT_DUBIOUS_OWNERSHIP_MARKER in stderr.lower():
            logger.debug("scan.git_dubious_ownership", repo_root=str(repo_root))
        else:
            logger.warning("scan.git_status_failed", repo_root=str(repo_root), error=str(exc))
        return False
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        logger.warning("scan.git_status_failed", repo_root=str(repo_root), error=str(exc))
        return False
    root_real: Path | None = None
    for record in staged.split("\0"):
        meta, _, rel = record.partition("\t")
        if not meta.startswith("160000 "):
            continue
        # git refuses such names when it writes an index, but not when it reads one (a crafted
        # or foreign index): `repo / "C:"` is another drive's cwd. Never run git outside the
        # repo: an odd gitlink name, or one whose real path leaves the repo (a junction), reads
        # not-clean instead.
        pure = PureWindowsPath(rel)
        if not rel or pure.drive or pure.root or ".." in pure.parts:
            return False
        nested = repo_root / rel
        try:
            # Not checked out (no `.git` dir or file): the gitlink is only a commit id, no work.
            # \\?\-prefixed: a plain Path.exists() answers False past MAX_PATH, which would
            # skip a checked-out submodule's check (#189 verifier pass 4). os.stat, not
            # os.path.exists: only "does not exist" means not checked out; access denied and
            # every other error must reach the except below (not-clean).
            try:
                os.stat(long_path(nested / ".git"))  # noqa: PTH116 -- \\?\ str
            except (FileNotFoundError, NotADirectoryError):
                continue
            root_real = root_real or repo_root.resolve()
            if not nested.resolve().is_relative_to(root_real):
                return False
        except (OSError, RuntimeError):
            # e.g. an access-denied `.git` (Path.exists raises PermissionError): unknown state
            return False
        if not _query_git_clean(nested, _depth + 1, excluded_patterns):
            return False
    return True


# Wave 1 finding #3 (2026-07-30 real-disk diagnosis): `build_record`'s `os.stat()` call was the
# only per-entry syscall anywhere in the scan walk with no timeout guard at all — `dedup.py`'s
# hash reads have had one since real-disk validation showed a locked/pathological file must
# never wedge the whole pipeline (`_hash_with_guard`). A stalled `os.stat()` on one top-level
# directory couldn't previously be distinguished from a genuinely long scan; combined with the
# old `executor.map()`-based consumption (submission-order-blocking — see `scan_tree`'s
# `as_completed` rewrite below), it could silently stall the entire scan's visible output with
# no error ever raised. Same "submit to a small shared pool, abandon a timed-out thread rather
# than block the caller forever" pattern as `dedup._hash_with_guard` — Python has no
# cross-platform way to preempt a blocked syscall, so a timed-out thread leaks rather than dies,
# same trade-off `dedup.py` already accepts.
#
# First version of this guard routed EVERY entry through the timeout-guarded pool unconditionally
# — correct, but measured (real A/B, same machine) at 10,696 files/sec unguarded vs 6,323
# files/sec guarded, a ~41% throughput cost paid on every single local file for a guard that has
# never actually fired on either real-disk run. Risk-targeted instead: only entries that are
# actually plausible stat-hang candidates (a reparse point — the target could be anything, a
# broken/circular junction, a slow network path; a cloud placeholder — hydration risk; or any
# entry under a network-mapped/UNC root — an unresponsive server) route through the guard.
# Everything else calls `os.stat()` directly on the worker thread, at full unguarded speed.
_STAT_TIMEOUT_SECONDS = 30.0
_STAT_TIMEOUT_WORKERS = 8
_RISK_ATTRIBUTES = FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS


def _entry_is_risky(entry: os.DirEntry[str], *, force_guard: bool) -> bool:
    """True if `entry` is a plausible stat-hang candidate and should route through the
    timeout-guarded pool. `force_guard` (set once per scan by `scan_tree` via
    `is_network_drive(root)`, never recomputed per-entry) short-circuits every entry under a
    network-mapped/UNC root as risky without needing a per-entry check. Otherwise, checks the
    reparse-point/cloud-placeholder attribute bits via `entry.stat(follow_symlinks=False)` — on
    Windows this reads straight from the `FindNextFile` data `os.scandir` already collected (see
    `count_entries_fast`'s docstring: "a free, already-cached attribute check, not a second
    per-entry syscall"), so this check itself costs nothing extra. A `stat()` failure here (rare
    — the entry was just listed by scandir) fails toward `True`: if the cheap check itself can't
    tell, guard the real stat rather than assume it's safe."""
    if force_guard:
        return True
    try:
        attributes = entry.stat(follow_symlinks=False).st_file_attributes
    except OSError:
        return True
    return bool(attributes & _RISK_ATTRIBUTES)


def _guarded_stat(stat_executor: ThreadPoolExecutor | None, path: str) -> os.stat_result:
    """`os.stat(path, follow_symlinks=False)`, optionally timeout-guarded via `stat_executor`.
    `stat_executor=None` (the default — used by `build_record_for_path`'s one-off single-path
    lookups, never a per-entry scan hot loop) falls back to a plain synchronous call, zero
    behavior change for that call site. `scan_tree` passes a real shared executor so every
    `build_record` call across its whole walk shares one bounded `_STAT_TIMEOUT_WORKERS`-sized
    pool, not one pool per top-level-directory worker."""
    if stat_executor is None:
        return os.stat(path, follow_symlinks=False)  # noqa: PTH116 -- \\?\ str, not Path
    future = stat_executor.submit(os.stat, path, follow_symlinks=False)
    return future.result(timeout=_STAT_TIMEOUT_SECONDS)


class _RiskCounter:
    """Thread-safe tally of guarded-vs-fast-path stat routing (2026-07-30 telemetry addendum):
    turns "why did wall time only partly recover after risk-targeting" from a guess into a
    measurement on every real scan from here on, reported via `ScanStats.guarded_stat_count`/
    `fast_stat_count` — legitimate guarded-path volume (real reparse points/cloud placeholders/
    network roots on the scanned machine) is a different story than an unexplained residual
    cost, and this is what tells the two apart without re-running a diagnostic A/B each time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.guarded = 0
        self.fast = 0

    def record(self, *, guarded: bool, count: int = 1) -> None:
        with self._lock:
            if guarded:
                self.guarded += count
            else:
                self.fast += count


def build_record(
    entry: os.DirEntry[str],
    current_dir: Path,
    git_cache: GitRepoCache,
    skipped: list[SkippedPath],
    stat_executor: ThreadPoolExecutor | None = None,
    *,
    force_guard: bool = False,
    risk_counter: _RiskCounter | None = None,
) -> tuple[FileRecord, bool] | None:
    """Builds a FileRecord for one os.scandir entry.

    Returns `(record, should_recurse)`, or `None` if the entry couldn't be stat'd (permission
    error, deleted mid-scan, a stat that timed out, etc.) — the caller skips those rather than
    crashing the scan, and this function itself appends a `SkippedPath` to `skipped` so the miss
    is visible in `ScanStats`, not just logged (D12). `should_recurse` is gated solely on the
    reparse-point attribute bit, never on `entry.is_dir()` — Windows junctions carry
    `FILE_ATTRIBUTE_DIRECTORY` alongside the reparse bit and some Python/Windows combinations
    still report them as traversable via `is_dir()`.

    `force_guard` (Wave 1 finding #3, risk-targeted revision — see the guard's own module
    comment): `True` for every entry under a network-mapped/UNC scan root; otherwise the
    per-entry reparse-point/cloud-placeholder check (`_entry_is_risky`) decides. Only entries
    classified risky pay the `stat_executor` thread-hop cost. `risk_counter`, if given, records
    which path each entry took — see `_RiskCounter`.
    """
    entry_path = current_dir / entry.name
    try:
        # os.stat() on `entry.path` (a raw string, not wrapped in `Path`), not entry.stat() and
        # not `entry_path.stat()`: DirEntry.stat() on Windows is populated straight from the
        # FindNextFile data scandir already collected, which does NOT include the file ID
        # (st_ino) or volume serial number (st_dev) — those only come from a real
        # GetFileInformationByHandle call, which os.stat() makes and entry.stat() does not.
        # Measured cost of the extra per-entry syscall this implies: ~30K files/sec on a
        # synthetic local tree, still ~18x the spec's ~1667 files/sec (100K/min) floor, so
        # trading scandir's free-stat optimization for correct hardlink dedup is worth it.
        # `entry.path` already carries whatever `\\?\` prefix the os.scandir() call that produced
        # this DirEntry was given (see `long_path`/D12) — os.stat() on that raw string is what
        # lets a real >MAX_PATH path still be statted; `Path.stat()` doesn't reliably round-trip
        # a `\\?\`-prefixed string (it mishandles the literal `?` segment), same reasoning
        # `executor.py`'s `_atomic_move`/`_tree_stats` already document. follow_symlinks=False so
        # a reparse point is stat'd as itself, not as whatever it points to — required to read
        # the reparse-point attribute bit correctly.
        risky = _entry_is_risky(entry, force_guard=force_guard)
        if risk_counter is not None:
            risk_counter.record(guarded=risky)
        executor_for_call = stat_executor if risky else None
        st = _guarded_stat(executor_for_call, entry.path)
        is_dir_entry = entry.is_dir(follow_symlinks=False)
    except (OSError, FutureTimeoutError) as exc:
        logger.warning("scan.entry_unreadable", path=str(entry_path), error=str(exc))
        # P0-5: the failed stat above means we don't know whether this entry was a file or a
        # directory from `st`/`is_dir_entry` (neither exists at this point) — but `entry`'s own
        # cached scandir attributes are usually still readable independently of whatever made
        # the real stat fail (a stalled GetFileInformationByHandle call, a timeout). If it says
        # this was a directory, the same best-effort probe the two whole-directory-listing
        # failure sites use applies here too: an entry stat failure on a directory loses that
        # directory's entire subtree from the walk exactly like a listing failure does (it's
        # never pushed onto the recursion stack), so it deserves the same size estimate rather
        # than a silent `None` by default. A directory whose cached attributes are ALSO
        # unreadable (rare — the entry was just listed by scandir) is left with `size_estimate
        # =None`, the honest answer when even that fallback isn't available.
        size_estimate: int | None = None
        is_lower_bound = False
        try:
            entry_is_dir = entry.is_dir(follow_symlinks=False)
        except OSError:
            entry_is_dir = False
        if entry_is_dir:
            size_estimate, is_lower_bound = _probe_inaccessible_dir_size(entry_path)
        skipped.append(
            SkippedPath(
                path=str(entry_path),
                error=str(exc),
                size_estimate_bytes=size_estimate,
                size_estimate_is_lower_bound=is_lower_bound,
            )
        )
        return None

    attributes = recorded_attributes(st.st_file_attributes)
    is_reparse_point = bool(attributes & FILE_ATTRIBUTE_REPARSE_POINT)

    repo_search_start = entry_path if is_dir_entry else current_dir
    repo_root = git_cache.repo_root_for(repo_search_start)
    git_clean = git_cache.clean_for(repo_root, str(entry_path))

    record = FileRecord(
        path=entry_path,
        is_dir=is_dir_entry,
        size_bytes=st.st_size,
        attributes=attributes,
        ext=Path(entry.name).suffix.lower() if not is_dir_entry else "",
        git_repo_root=repo_root,
        git_repo_clean=git_clean,
        mtime=st.st_mtime,
        ctime=st.st_ctime,
        dev=st.st_dev,
        ino=st.st_ino,
    )
    return record, (is_dir_entry and not is_reparse_point)


# --- Listing-sourced records (scan speed, "Lever 2") ---------------------------------------------
#
# `build_record` pays one `os.stat()` (CreateFile + GetFileInformationByHandle + CloseHandle) per
# entry purely to learn the file ID / volume serial `os.scandir` doesn't carry. `dirlist` returns
# those, plus size/attributes/times, from the directory enumeration itself, so a plain file's
# `FileRecord` needs no per-file syscall at all. What still goes through `os.stat()` exactly as
# before (never from the listing):
#   - risky entries (reparse point / cloud placeholder): same timeout-guarded stat as always;
#   - directories: a directory's `os.stat().st_size` (its index-allocation size, e.g. 4096) is
#     NOT what the directory listing reports for it (0) -- measured, tests/test_dirlist.py -- and
#     the index stores `size` for directory rows, so a directory row built from the listing
#     would differ from one built by `build_record`;
#   - an entry whose 128-bit file ID doesn't fit in 64 bits (never on NTFS; defensive).
# Anything the listing can't serve at all (non-NTFS volume, network root, access denied) falls
# back to the original scandir + `build_record` path for that directory.
_USE_DIRECTORY_LISTING = True  # flipped off by tests that simulate failures via os.scandir/os.stat
# Entries the walk must still `os.stat()` (see the section comment above): directories + risky.
_LISTING_NEEDS_STAT_ATTRIBUTES = _ATTRIBUTE_DIRECTORY | _RISK_ATTRIBUTES


def _suffix_lower(name: str) -> str:
    """`Path(name).suffix.lower()` without constructing a `Path` per file. Same rule as pathlib
    on the supported Python (3.12): a dot at index 0 (dotfile) or as the last character is not a
    suffix. tests/test_dirlist.py pins this against `Path(...).suffix` for edge-case names."""
    dot = name.rfind(".")
    return name[dot:].lower() if 0 < dot < len(name) - 1 else ""


def _list_directory_or_none(
    long_dir: str, volume_serial: int | None = None
) -> tuple[int, list[ListedEntry]] | None:
    """The ID-bearing listing of `long_dir`, or `None` when the caller must use the legacy
    `os.scandir` path instead (unsupported volume, or any OSError -- the legacy path then
    re-attempts the listing and reports the failure exactly as it always has)."""
    try:
        return list_directory(long_dir, volume_serial)
    except ListingUnsupported:
        return None
    except OSError:
        return None


def build_record_from_listing(
    item: ListedEntry,
    *,
    volume_serial: int,
    current_dir: Path,
    dir_prefix: str,
    git_cache: GitRepoCache,
    skipped: list[SkippedPath],
    stat_executor: ThreadPoolExecutor | None = None,
    risk_counter: _RiskCounter | None = None,
) -> tuple[FileRecord, bool] | None:
    r"""`build_record` for an entry obtained from `dirlist.list_directory` instead of
    `os.scandir`: returns the same `(record, should_recurse)` / `None` contract with the same
    `FileRecord` content (tests/test_scanner_listing.py compares the two builders field for
    field), but plain files cost no per-file syscall. `dir_prefix` is the `\\?\`-prefixed
    directory string with a trailing backslash, used to form the raw path for the stat that
    risky entries and directories still need (see the section comment above)."""
    name, attributes, size, last_write, creation, id_low, id_high = item
    entry_path = current_dir / name
    risky = bool(attributes & _RISK_ATTRIBUTES)
    if risk_counter is not None:
        risk_counter.record(guarded=risky)

    is_dir_entry = False
    if risky or attributes & _ATTRIBUTE_DIRECTORY or id_high:
        try:
            st = _guarded_stat(stat_executor if risky else None, dir_prefix + name)
        except (OSError, FutureTimeoutError) as exc:
            logger.warning("scan.entry_unreadable", path=str(entry_path), error=str(exc))
            # Same P0-5 best-effort size probe `build_record` runs for a directory whose stat
            # failed (the listing itself says whether it was one).
            size_estimate: int | None = None
            is_lower_bound = False
            if attributes & _ATTRIBUTE_DIRECTORY:
                size_estimate, is_lower_bound = _probe_inaccessible_dir_size(entry_path)
            skipped.append(
                SkippedPath(
                    path=str(entry_path),
                    error=str(exc),
                    size_estimate_bytes=size_estimate,
                    size_estimate_is_lower_bound=is_lower_bound,
                )
            )
            return None
        # `S_ISDIR(st_mode)` is what `DirEntry.is_dir(follow_symlinks=False)` reports (both go
        # through CPython's one attribute->mode conversion): False for a symlink even when it
        # carries FILE_ATTRIBUTE_DIRECTORY, True for a junction -- recursion is still gated on
        # the reparse bit alone below.
        is_dir_entry = stat.S_ISDIR(st.st_mode)
        attributes = recorded_attributes(st.st_file_attributes)
        size_bytes, mtime, ctime = st.st_size, st.st_mtime, st.st_ctime
        dev, ino = st.st_dev, st.st_ino
    else:
        size_bytes = size
        mtime = filetime_to_unix_seconds(last_write)
        ctime = filetime_to_unix_seconds(creation)
        dev, ino = volume_serial, id_low

    repo_search_start = entry_path if is_dir_entry else current_dir
    repo_root = git_cache.repo_root_for(repo_search_start)
    git_clean = git_cache.clean_for(repo_root, str(entry_path))

    record = FileRecord(
        path=entry_path,
        is_dir=is_dir_entry,
        size_bytes=size_bytes,
        attributes=attributes,
        ext=_suffix_lower(name) if not is_dir_entry else "",
        git_repo_root=repo_root,
        git_repo_clean=git_clean,
        mtime=mtime,
        ctime=ctime,
        dev=dev,
        ino=ino,
    )
    return record, (is_dir_entry and not bool(attributes & FILE_ATTRIBUTE_REPARSE_POINT))


def build_record_for_path(path: Path, git_cache: GitRepoCache) -> FileRecord | None:
    r"""Reconstructs a fresh `FileRecord` for one already-known path outside of an in-progress
    `scan_tree` walk (`build_record` needs a live `os.DirEntry`, which callers here don't have)
    by re-`scandir`-ing the parent directory and delegating to `build_record` — reuses the
    exact same stat/reparse-point/git-repo logic the scanner itself uses rather than
    duplicating it. Used by `executor.py`'s pre-delete safety re-check (ADR-0001), which only
    ever has a `Path` from a `Candidate`, never a live scan in progress. Returns `None` if
    `path` no longer exists or its parent can't be listed.

    `path.parent` is `\\?\`-prefixed (D12) before the `scandir` call the same way `scan_tree`'s
    own walk is — a direct-delete candidate can itself be a deeply-nested path (dev-artifact
    caches routinely are), so this single-path lookup needs the identical MAX_PATH safety.
    `skipped` here is a throwaway, single-call list: this function reports only `FileRecord |
    None` to its caller, which already treats `None` as "path missing, not a fatal error" — the
    `SkippedPath` accounting is specific to `scan_tree`'s own aggregate report.
    """
    require_loaded("look at a file")
    skipped: list[SkippedPath] = []
    # D11: NTFS stores filenames as UTF-16 without normalizing composed (NFC) vs decomposed
    # (NFD) Unicode forms -- a filename produced by one path (e.g. a macOS-authored file) can
    # round-trip back from `os.scandir` in a different normalization form than `path.name`'s
    # own in-memory string even though both denote the exact same filesystem entry, which would
    # make a real match miss here and this function wrongly return None. Comparing under NFC is
    # scoped to this equality check alone -- `entry_path`/`FileRecord.path` inside
    # `build_record` are still built from `entry.name` verbatim, never the normalized form, so
    # identity/round-trip behavior elsewhere (the index, `Candidate.path`, etc.) is unaffected.
    target_name = unicodedata.normalize("NFC", path.name)
    try:
        with os.scandir(long_path(path.parent)) as entries:
            for entry in entries:
                if unicodedata.normalize("NFC", entry.name) == target_name:
                    built = build_record(entry, path.parent, git_cache, skipped)
                    return built[0] if built is not None else None
    except OSError:
        return None
    return None


# --- Opaque dependency trees (ADR-0042) ----------------------------------------------------------
#
# A directory named in `models.OPAQUE_DIR_NAMES` (node_modules, .venv, ...) is recorded as ONE row
# whose `agg_*` columns summarise everything below it; its contents are walked here only to compute
# those aggregates and are never recorded. Same walk rules as the scan: never cross a reparse
# point (counted as an entry, not descended), `\\?\`-prefixed paths, the ID-bearing directory
# listing where the volume supports it and `os.scandir` + `os.stat` otherwise.


@dataclass(frozen=True, slots=True)
class OpaqueAggregate:
    """What `aggregate_tree` measured below one directory.

    `files` counts non-directory entries plus reparse entries (junctions/symlinks, never
    descended, contributing no bytes); `bytes` is the logical sum of file sizes; `newest_mtime`
    the newest mtime of any non-directory entry below (reparse entries included), `None` if there
    is none; `newest_dir_mtime` the newest mtime of any directory in the tree, the root included
    (it moves when an entry is added, removed or renamed in that directory); `physical_bytes`
    the same sum counting each file id once; `entries` every entry
    visited including directories (progress accounting only, not persisted)."""

    files: int
    bytes: int
    newest_mtime: float | None
    physical_bytes: int
    entries: int
    newest_dir_mtime: float | None = None


def aggregate_tree(
    root: Path,
    *,
    use_listing: bool = True,
    cancel_event: threading.Event | None = None,
    max_entries: int | None = None,
    on_entries: Callable[[int], None] | None = None,
    volume_serial: int | None = None,
    excluded_patterns: Sequence[str] = (),
) -> OpaqueAggregate | None:
    """Iterative aggregate walk of `root` (see `OpaqueAggregate`), or `None` when the result
    would not be a COMPLETE measurement: any directory could not be listed, any entry could not
    be stat'd, the walk was cancelled, or more than `max_entries` entries were seen.

    `None` is the fail-closed answer, never a partial number: the scanner then walks the
    directory the ordinary way (every unreadable path is recorded in the existing skipped /
    inaccessible machinery, and no aggregate row is written that could look complete); the
    apply-time and recheck callers treat it as "changed since scan". Used by the scan, by
    `executor._direct_delete_directory_mismatch` (live recount) and by the ADR-0035 recheck
    (`detectors._restat_newest_mtime`), so scan-time and live values come from one code path.

    `on_entries` receives the number of entries seen in each directory as it is processed
    (progress / ETA accounting). `volume_serial`: the walk's already-known volume serial, so the
    listing is not asked to re-read and re-validate it for every opaque root (see
    `dirlist.list_directory`); `None` learns it from the first directory.

    `excluded_patterns` (ADR-0058): a tree that is, or contains, an excluded folder is not
    measured (`None`), so the excluded folder is never listed."""
    require_loaded("measure a folder")
    if excluded_patterns and _is_excluded_dir(root.as_posix(), excluded_patterns):
        return None
    try:
        # Never measure THROUGH a junction/symlink root: os.stat below would follow it.
        if os.lstat(long_path(root)).st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT:
            return None
    except OSError:
        return None
    files = 0
    total_bytes = 0
    physical = 0
    entries = 0
    newest: float | None = None
    newest_dir: float | None = None
    seen_ids: set[int] = set()
    # Each folder as plain text in two spellings, for Windows and for the exclusions. With a Path
    # per folder and the parsing above, a scan took about a fifth longer.
    # `Path(".") / "x"` is `x`, not `./x`: an exclusion must not miss it.
    stack = [(long_path(root), root.as_posix() if root.parts else "")]
    while stack:
        if _asked_to_stop(cancel_event):
            return None
        long_dir, posix_dir = stack.pop()
        long_prefix = long_dir if long_dir.endswith("\\") else long_dir + "\\"
        posix_prefix = posix_dir if posix_dir.endswith("/") or not posix_dir else posix_dir + "/"
        before = entries
        try:
            # A directory's own mtime is read from the directory itself (not from the entry its
            # parent's listing carries, which can lag -- ADR-0035), at scan time and live alike.
            dir_mtime = os.stat(long_dir).st_mtime  # noqa: PTH116 -- \\?\ str, not Path
        except OSError:
            return None
        if newest_dir is None or dir_mtime > newest_dir:
            newest_dir = dir_mtime
        listing = _list_directory_or_none(long_dir, volume_serial) if use_listing else None
        if listing is not None:
            volume_serial, listed = listing
            for name, attributes, size, last_write, _creation, id_low, id_high in listed:
                entries += 1
                if (
                    attributes & FILE_ATTRIBUTE_REPARSE_POINT
                    or not attributes & _ATTRIBUTE_DIRECTORY
                ):
                    mtime = filetime_to_unix_seconds(last_write)
                    if newest is None or mtime > newest:
                        newest = mtime
                if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
                    files += 1
                elif attributes & _ATTRIBUTE_DIRECTORY:
                    below = posix_prefix + name
                    if excluded_patterns and _is_excluded_dir(below, excluded_patterns):
                        return None
                    stack.append((long_prefix + name, below))
                else:
                    files += 1
                    total_bytes += size
                    file_id = id_low | (id_high << 64)
                    if file_id == 0 or file_id not in seen_ids:
                        physical += size
                        seen_ids.add(file_id)
        else:
            try:
                with os.scandir(long_dir) as scan_iterator:
                    dir_entries = list(scan_iterator)
            except OSError:
                return None
            for entry in dir_entries:
                entries += 1
                file_id = 0
                try:
                    st = entry.stat(follow_symlinks=False)
                    attributes = st.st_file_attributes
                    if not attributes & (FILE_ATTRIBUTE_REPARSE_POINT | _ATTRIBUTE_DIRECTORY):
                        # A plain file gets a real handle-based stat: the identity `DirEntry.stat()`
                        # lacks, and a size/mtime that reflects a write still in flight rather than
                        # the (possibly lagging) directory entry -- the ADR-0035 hazard, which is
                        # why the live recounts (M1, the temp recheck) use this walk.
                        st = os.stat(entry.path, follow_symlinks=False)  # noqa: PTH116 -- \\?\ str, not Path
                        file_id = st.st_ino
                except OSError:
                    return None
                is_dir_walked = (
                    attributes & _ATTRIBUTE_DIRECTORY
                    and not attributes & FILE_ATTRIBUTE_REPARSE_POINT
                )
                if not is_dir_walked and (newest is None or st.st_mtime > newest):
                    newest = st.st_mtime
                if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
                    files += 1
                elif attributes & _ATTRIBUTE_DIRECTORY:
                    below = posix_prefix + entry.name
                    if excluded_patterns and _is_excluded_dir(below, excluded_patterns):
                        return None
                    stack.append((long_prefix + entry.name, below))
                else:
                    files += 1
                    total_bytes += st.st_size
                    if file_id == 0 or file_id not in seen_ids:
                        physical += st.st_size
                        seen_ids.add(file_id)
        if on_entries is not None and entries > before:
            on_entries(entries - before)
        if max_entries is not None and entries > max_entries:
            return None
    return OpaqueAggregate(
        files=files,
        bytes=total_bytes,
        newest_mtime=newest,
        physical_bytes=physical,
        entries=entries,
        newest_dir_mtime=newest_dir,
    )


def _collapse_if_opaque(
    record: FileRecord,
    should_recurse: bool,
    *,
    use_listing: bool,
    cancel_event: threading.Event | None,
    tracker: _ProgressTracker | None,
    volume_serial: int | None = None,
    excluded_patterns: Sequence[str] = (),
) -> FileRecord | None:
    """The opaque form of `record` (`opaque=True`, aggregates filled in) when it is a walkable
    directory named in `OPAQUE_DIR_NAMES` and its aggregate walk completed; otherwise `None` and
    the caller treats it as an ordinary directory.

    Incompletely measured trees (unreadable subdirectory, cancellation) are deliberately NOT
    collapsed: they fall back to the ordinary recursion, which records every unreadable path in
    the skipped / inaccessible accounting and keeps the per-file rows, so an opaque row can never
    claim a completeness it did not measure."""
    if not should_recurse or record.path.name.lower() not in OPAQUE_DIR_NAMES:
        return None
    aggregate = aggregate_tree(
        record.path,
        use_listing=use_listing,
        cancel_event=cancel_event,
        on_entries=tracker.add if tracker is not None else None,
        volume_serial=volume_serial,
        excluded_patterns=excluded_patterns,
    )
    if aggregate is None:
        logger.info("scan.opaque_walk_incomplete", path=str(record.path))
        return None
    return replace(
        record,
        opaque=True,
        agg_files=aggregate.files,
        agg_bytes=aggregate.bytes,
        agg_newest_mtime=aggregate.newest_mtime,
        agg_physical_bytes=aggregate.physical_bytes,
        agg_newest_dir_mtime=aggregate.newest_dir_mtime,
    )


# Wave 1 finding #1 (2026-07-30 real-disk diagnosis): batched-transaction size — mirrors
# dedup.py's `_WRITE_BATCH_SIZE` cadence (that one flushes hash writes; this one flushes scan
# writes) and the spec's own "batched transactions (e.g. 5-10k inserts)" ask.
_WRITE_BATCH_SIZE = 5000


@dataclass(frozen=True, slots=True)
class _SubtreeResult:
    dirs_visited: int
    skipped: list[SkippedPath]


class _BatchIndexWriter:
    """Thread-safe, size-batched wrapper around `ScanIndex` writes, shared across every worker
    `_walk_subtree` fans out to (Wave 1 finding #1). Replaces the prior design, where every
    `FileRecord` for an entire walk was accumulated in one Python list and written once, in a
    single giant transaction, at the very end of `scan_tree` — measured on a real 2.67M-file
    scan of a live home directory at 5,085MB peak RSS (PLAN.md's 2026-07-30 checkpoint), which
    extrapolates well past typical consumer RAM on a genuine full-drive scan.

    Each worker keeps its own small, thread-local pending buffer (cheap; no cross-thread
    contention on the buffer itself) and only takes `_lock` for the actual SQLite call at flush
    time — so peak memory is bounded by `worker_count * _WRITE_BATCH_SIZE`, a fixed ceiling
    independent of total file count, not by the number of files under `root`. A crash mid-walk
    now loses at most the last unflushed batch per worker, not the entire walk's progress —
    everything flushed so far is already durable in the index.
    """

    def __init__(self, index: ScanIndex, *, scanned_at: float) -> None:
        self._index = index
        self._scanned_at = scanned_at
        self._lock = threading.Lock()
        self.written = 0
        self.touched = 0

    @property
    def scanned_at(self) -> float:
        """The `last_scanned` stamp rows built by the walk (`index.file_row`) must carry."""
        return self._scanned_at

    def flush(
        self,
        upserts: list[FileRecord],
        unchanged_paths: list[str],
        upsert_rows: list[tuple[object, ...]] | None = None,
    ) -> None:
        """Writes one batch: `upserts` (changed/new records, or every record when
        `incremental=False`) via `upsert_records`, and every visited path this batch covers
        (both `upserts` and `unchanged_paths`) into the scan's seen-tracking table, so
        `prune_unseen_under_root` can later tell a still-present-but-unchanged file apart from
        one that's genuinely gone — without `scan_tree` ever holding either set fully in Python
        memory (see `index.py`'s `begin_scan_tracking`/`record_seen`/`prune_unseen_under_root`).
        `upsert_rows` are changed/new files the listing-sourced walk already turned into `files`
        rows (`index.file_row`) without ever building a `Path`/`FileRecord`; they are written in
        the same transaction-per-flush as `upserts`. A no-op if all three are empty (the caller's
        final flush after an already-flushed, exactly-full last batch)."""
        if not upserts and not unchanged_paths and not upsert_rows:
            return
        rows = upsert_rows or []
        seen = [record.path.as_posix() for record in upserts]
        seen.extend(str(row[0]) for row in rows)
        seen.extend(unchanged_paths)
        with self._lock:
            if upserts:
                self.written += self._index.upsert_records(upserts, scanned_at=self._scanned_at)
                # ADR-0042: per-file rows an older scan left below a now-opaque root go in the
                # same flush, so a cancelled scan cannot leave them counted next to the aggregate.
                opaque_roots = [record.path.as_posix() for record in upserts if record.opaque]
                if opaque_roots:
                    self._index.delete_descendants(opaque_roots)
            if rows:
                self.written += self._index.upsert_rows(rows)
            self._index.record_seen(seen)
            self.touched += len(unchanged_paths)


def _classify_record(
    record: FileRecord,
    stat_cache: dict[str, StoredStat] | None,
    incremental: bool,
    pending_upserts: list[FileRecord],
    pending_unchanged: list[str],
) -> None:
    """Sorts one built record into the batch it belongs to — changed/new (needs a real row
    write) or unchanged (only needs to be marked seen, never rewritten — see
    `_BatchIndexWriter.flush`'s docstring). `stat_cache=None` (passed whenever `incremental` is
    False) always classifies as changed, matching the pre-batching behavior exactly."""
    posix_path = record.path.as_posix()
    stored = stat_cache.get(posix_path) if (incremental and stat_cache is not None) else None
    if is_unchanged(stored, current_size=record.size_bytes, current_mtime=record.mtime):
        pending_unchanged.append(posix_path)
    else:
        pending_upserts.append(record)


def _excluded_entry(
    entry: os.DirEntry[str],
    parent: Path,
    patterns: Sequence[str],
    known: Mapping[str, FileRecord],
) -> FileRecord | None:
    """`_excluded_record` for an `os.scandir` entry that is an excluded folder, else None. Uses
    only what the parent's own listing already returned."""
    path = parent / entry.name
    try:
        if not entry.is_dir(follow_symlinks=False) or not _is_excluded_dir(
            path.as_posix(), patterns
        ):
            return None
        st = entry.stat(follow_symlinks=False)  # cached from the parent's listing on Windows
    except OSError:
        return (
            _excluded_record(path, known) if _is_excluded_dir(path.as_posix(), patterns) else None
        )
    return _excluded_record(
        path, known, attributes=st.st_file_attributes, mtime=st.st_mtime, ctime=st.st_ctime
    )


def _walk_subtree(
    start: Path,
    *,
    stat_cache: dict[str, StoredStat] | None,
    incremental: bool,
    writer: _BatchIndexWriter,
    stat_executor: ThreadPoolExecutor | None,
    force_guard: bool,
    risk_counter: _RiskCounter,
    tracker: _ProgressTracker | None = None,
    cancel_event: threading.Event | None = None,
    excluded_patterns: Sequence[str] = (),
    excluded_known: Mapping[str, FileRecord] | None = None,
) -> _SubtreeResult:
    r"""Iterative (not recursive, to avoid Python's recursion limit on deep trees) walk of one
    top-level directory and everything reachable under it without crossing a reparse point.

    Every `os.scandir` call here is `\\?\`-prefixed (D12) — `current_dir` itself always stays an
    ordinary, unprefixed `Path` (used for the walk stack, `FileRecord.path`, and the git-repo
    cache keys), and only the string handed to `scandir` carries the prefix, matching
    `executor.py`'s own "prefix only the raw filesystem call, never the value the rest of the
    code reasons about" convention.

    `tracker` (full-drive-scan-eta): optional, shared across every concurrent invocation of this
    function `scan_tree` fans out (one call per top-level directory) — `None` (the default) when
    `scan_tree` itself was called with no `on_progress`, matching every other progress-hook
    default in this codebase. `writer`/`stat_cache`/`incremental`/`stat_executor` are likewise
    shared across every concurrent invocation (Wave 1 finding #1/#3) — records are written in
    `_WRITE_BATCH_SIZE`-sized batches as this walk progresses, never accumulated for the whole
    subtree and returned.

    `cancel_event` (scan cancellation): the SAME shared `threading.Event` every concurrent
    invocation of this function gets, checked at the top of every directory popped off the stack
    AND on every individual entry (same granularity as `count_entries_fast`) — a single huge flat
    directory must not delay a cancellation until it's fully enumerated. On cancellation the loop
    simply stops; the unconditional `writer.flush(...)` below still runs on the way out, so
    whatever this worker had pending is flushed as one clean, complete batch — never abandoned
    mid-transaction (see `_BatchIndexWriter`'s docstring).
    """
    require_loaded("scan a folder")
    excluded_known = excluded_known or {}
    git_cache = GitRepoCache(excluded_patterns)
    skipped: list[SkippedPath] = []
    dirs_visited = 0
    pending_upserts: list[FileRecord] = []
    pending_rows: list[tuple[object, ...]] = []
    pending_unchanged: list[str] = []
    # Volume serial (= `st_dev`) of the walk's volume, learned from the first directory the
    # listing serves and reused for the rest -- see `dirlist.list_directory`.
    volume_serial: int | None = None
    scanned_at = writer.scanned_at
    cached_stats = stat_cache if incremental else None
    stack = [start]
    while stack:
        if _asked_to_stop(cancel_event):
            break
        current_dir = stack.pop()
        dirs_visited += 1
        long_dir = long_path(current_dir)
        # A network-mapped/UNC root keeps the legacy path outright: every entry there is
        # guarded-stat'd anyway, and the listing's trust is only established for local NTFS.
        listing = (
            _list_directory_or_none(long_dir, volume_serial)
            if _USE_DIRECTORY_LISTING and not force_guard
            else None
        )
        if listing is not None:
            volume_serial, listed = listing
            dir_prefix = long_dir if long_dir.endswith("\\") else long_dir + "\\"
            posix_dir = current_dir.as_posix()
            posix_prefix = posix_dir if posix_dir.endswith("/") else posix_dir + "/"
            # Resolved at most once per directory, and only if a row actually needs building:
            # every plain file here shares `current_dir`'s repo root, which `build_record`
            # re-derived (from the same memo) once per file.
            plain_git: tuple[str | None, Path | None] | None = None
            plain_count = 0
            for item in listed:
                if cancel_event is not None and cancel_event.is_set():
                    break
                name, attributes, size, last_write, creation, id_low, id_high = item
                if attributes & _ATTRIBUTE_DIRECTORY and _is_excluded_dir(
                    posix_prefix + name, excluded_patterns
                ):
                    pending_upserts.append(
                        _excluded_record(
                            current_dir / name,
                            excluded_known,
                            attributes=attributes,
                            mtime=filetime_to_unix_seconds(last_write),
                            ctime=filetime_to_unix_seconds(creation),
                        )
                    )
                    if tracker is not None:
                        tracker.add(1)
                elif attributes & _LISTING_NEEDS_STAT_ATTRIBUTES or id_high:
                    built = build_record_from_listing(
                        item,
                        volume_serial=volume_serial,
                        current_dir=current_dir,
                        dir_prefix=dir_prefix,
                        git_cache=git_cache,
                        skipped=skipped,
                        stat_executor=stat_executor,
                        risk_counter=risk_counter,
                    )
                    if built is None:
                        continue
                    record, should_recurse = built
                    opaque_record = _collapse_if_opaque(
                        record,
                        should_recurse,
                        use_listing=True,
                        cancel_event=cancel_event,
                        tracker=tracker,
                        volume_serial=volume_serial,
                        excluded_patterns=excluded_patterns,
                    )
                    if opaque_record is not None:
                        # Always rewritten, never compared: a directory's own (size, mtime) does
                        # not move when a deep file changes (ADR-0042).
                        pending_upserts.append(opaque_record)
                    else:
                        _classify_record(
                            record, stat_cache, incremental, pending_upserts, pending_unchanged
                        )
                        if should_recurse:
                            stack.append(record.path)
                    if tracker is not None:
                        tracker.add(1)
                else:
                    # Plain file: no syscall, no Path, no FileRecord -- see the "Listing-sourced
                    # records" section comment for what this is exactly equal to.
                    plain_count += 1
                    posix_path = posix_prefix + name
                    mtime = filetime_to_unix_seconds(last_write)
                    stored = cached_stats.get(posix_path) if cached_stats is not None else None
                    if is_unchanged(stored, current_size=size, current_mtime=mtime):
                        pending_unchanged.append(posix_path)
                    else:
                        if plain_git is None:
                            repo_root = git_cache.repo_root_for(current_dir)
                            plain_git = (
                                repo_root.as_posix() if repo_root is not None else None,
                                repo_root,
                            )
                        pending_rows.append(
                            file_row(
                                posix_path=posix_path,
                                name=name,
                                size=size,
                                mtime=mtime,
                                ctime=filetime_to_unix_seconds(creation),
                                ext=_suffix_lower(name),
                                attributes=attributes,
                                dev=volume_serial,
                                ino=id_low,
                                is_dir=False,
                                git_repo_root_posix=plain_git[0],
                                git_repo_clean=git_cache.clean_for(plain_git[1], posix_path),
                                scanned_at=scanned_at,
                            )
                        )
                if (
                    len(pending_upserts) + len(pending_rows) >= _WRITE_BATCH_SIZE
                    or len(pending_unchanged) >= _WRITE_BATCH_SIZE
                ):
                    writer.flush(pending_upserts, pending_unchanged, pending_rows)
                    pending_upserts = []
                    pending_rows = []
                    pending_unchanged = []
                    # Progress/telemetry for plain files is reported per batch, not per file
                    # (a lock round-trip per file across 32 workers is real contention), but
                    # still inside a huge flat directory so progress doesn't stall there.
                    if plain_count:
                        risk_counter.record(guarded=False, count=plain_count)
                        if tracker is not None:
                            tracker.add(plain_count)
                        plain_count = 0
            if plain_count:
                risk_counter.record(guarded=False, count=plain_count)
                if tracker is not None:
                    tracker.add(plain_count)
            continue

        try:
            entries = list(os.scandir(long_dir))
        except OSError as exc:
            logger.warning("scan.dir_unreadable", path=str(current_dir), error=str(exc))
            size_estimate, is_lower_bound = _probe_inaccessible_dir_size(current_dir)
            skipped.append(
                SkippedPath(
                    path=str(current_dir),
                    error=str(exc),
                    size_estimate_bytes=size_estimate,
                    size_estimate_is_lower_bound=is_lower_bound,
                )
            )
            continue

        for entry in entries:
            if cancel_event is not None and cancel_event.is_set():
                break
            excluded_row = _excluded_entry(entry, current_dir, excluded_patterns, excluded_known)
            if excluded_row is not None:
                pending_upserts.append(excluded_row)
                if tracker is not None:
                    tracker.add(1)
                continue
            built = build_record(
                entry,
                current_dir,
                git_cache,
                skipped,
                stat_executor,
                force_guard=force_guard,
                risk_counter=risk_counter,
            )
            if built is None:
                continue
            record, should_recurse = built
            opaque_record = _collapse_if_opaque(
                record,
                should_recurse,
                use_listing=_USE_DIRECTORY_LISTING and not force_guard,
                cancel_event=cancel_event,
                tracker=tracker,
                excluded_patterns=excluded_patterns,
            )
            if opaque_record is not None:
                pending_upserts.append(opaque_record)  # always rewritten (ADR-0042)
            else:
                _classify_record(
                    record, stat_cache, incremental, pending_upserts, pending_unchanged
                )
                if should_recurse:
                    stack.append(record.path)
            if tracker is not None:
                tracker.add(1)
            if len(pending_upserts) >= _WRITE_BATCH_SIZE or len(pending_unchanged) >= (
                _WRITE_BATCH_SIZE
            ):
                writer.flush(pending_upserts, pending_unchanged, pending_rows)
                pending_upserts = []
                pending_rows = []
                pending_unchanged = []

    writer.flush(pending_upserts, pending_unchanged, pending_rows)
    return _SubtreeResult(dirs_visited=dirs_visited, skipped=skipped)


def scan_tree(
    root: Path,
    index: ScanIndex,
    *,
    incremental: bool = True,
    max_workers: int | None = None,
    on_progress: ScanProgressCallback | None = None,
    entries_estimated_total: int | None = None,
    cancel_event: threading.Event | None = None,
    excluded_patterns: Sequence[str] = (),
) -> ScanStats:
    """Walks `root`, populates `index` with a complete inventory, and prunes rows for entries
    that no longer exist. One `ThreadPoolExecutor` task per top-level directory under `root`
    (os.scandir's underlying syscalls release the GIL, so threading helps despite the
    CPU-bound-looking code); loose files directly under `root` are handled inline.

    `on_progress`/`entries_estimated_total` (full-drive-scan-eta): optional, interval-gated
    progress hook — see `ScanProgressCallback`'s docstring. Both default to `None` so every
    existing caller (this test suite's scanner tests included) is unaffected.
    `entries_estimated_total` is passed straight through to every `on_progress` call unchanged
    (`scan_tree` never computes an ETA itself; see `ScanProgressCallback`).

    Wave 1 (2026-07-30 real-disk diagnosis) rewrote this function's write path: records are
    streamed into the index in `_WRITE_BATCH_SIZE`-sized transactions via `_BatchIndexWriter` as
    the walk progresses (finding #1), never accumulated into one whole-walk list; pruning is
    computed inside SQLite via a seen-tracking temp table (finding #4) instead of two full
    Python collections; worker results are consumed via `as_completed` rather than
    submission-ordered `executor.map` (finding #3), so one slow top-level directory can't delay
    processing already-finished ones; and every `os.stat()` call on a plausible stat-hang
    candidate (a reparse point, a cloud placeholder, or anything under a network-mapped/UNC
    root) goes through a shared, timeout-guarded pool (finding #3, risk-targeted revision — see
    `_entry_is_risky`'s module comment) so a single stalled syscall can't wedge the walk
    silently, without paying a per-file thread-hop cost on the overwhelming majority of entries
    that are never actually at risk of stalling.

    `excluded_patterns` (the user's exclusions, `SafetyValidator.exclusion_patterns`): an
    excluded folder gets ONE row and is never listed, stat-ed or searched for a repo
    (ADR-0058); an excluded `root` raises `ExcludedScanRootError`. No git process is started in
    a repo that is, is inside or contains an excluded project (it reads not-clean).

    `cancel_event` (scan cancellation): optional, shared `threading.Event` — checked in the
    top-level loop below AND passed straight through to every `_walk_subtree` worker (same
    shared instance, so setting it once stops every in-flight worker, not just the top-level
    loop). `None` (the default) is a permanent no-op — zero behavior change for every existing
    caller. Every already-flushed `_WRITE_BATCH_SIZE` batch (top-level and per-worker) is already
    durable in `index` the moment cancellation is observed (see `_BatchIndexWriter`'s docstring);
    the unconditional `writer.flush(...)` calls (here and in `_walk_subtree`) additionally flush
    whatever partial batch was still pending, so a cancelled run never abandons a half-written
    transaction. `ScanStats.files_pruned` is forced to `0` and `index.prune_unseen_under_root`
    is skipped entirely on a cancelled run — pruning assumes `scan_seen` reflects the WHOLE tree,
    and running it against a partial walk would wrongly delete every real, still-existing entry
    this run simply never got to. `ScanStats.cancelled` reports whether this actually happened.
    """
    require_exclusions(excluded_patterns, "scan")
    root = absolute_root(root)
    excluded_patterns = _patterns_for_root(root, excluded_patterns)  # ADR-0058
    start_time = time.monotonic()
    scanned_at = time.time()
    tracker = _ProgressTracker(
        on_progress, entries_estimated_total=entries_estimated_total, start_time=start_time
    )
    writer = _BatchIndexWriter(index, scanned_at=scanned_at)

    # Only loaded when `incremental` — `prune_unseen_under_root` no longer needs the
    # previously-indexed path set (it queries `files` directly), so a `--full`/forced rescan of
    # an existing large index no longer pays for a stat_cache it would never consult anyway.
    stat_cache: dict[str, StoredStat] | None = index.load_stat_cache(root) if incremental else None

    # Checked once for the whole scan, not per-entry or per-directory — see
    # `_entry_is_risky`/`is_network_drive`'s docstrings.
    force_guard = is_network_drive(root)
    risk_counter = _RiskCounter()
    # ADR-0042: a scan rooted at or inside an opaque-named directory indexes that tree's
    # contents normally; an opaque row for it (or an enclosing one) from an earlier scan
    # would then be counted next to those rows, so it is dropped up front. The same goes for the
    # one row of a folder that was excluded and is not any more (ADR-0058).
    excluded_known = index.excluded_aggregates()
    enclosing_opaque = [
        candidate.as_posix()
        for candidate in (root, *root.parents)
        if candidate.name.lower() in OPAQUE_DIR_NAMES
        or candidate.as_posix().lower() in excluded_known
    ]
    if enclosing_opaque:
        index.drop_opaque_rows(enclosing_opaque)

    # ADR-0058: rows an older build (or an older, shorter exclusion list) left inside an
    # excluded folder become its one row first, so its last known size survives.
    index.respell_excluded(root, lambda path: _is_excluded_dir(path, excluded_patterns))
    collapse_excluded_rows(index, excluded_patterns, under=root)
    excluded_known = index.excluded_aggregates()

    all_skipped: list[SkippedPath] = []
    root_listed = True
    try:
        top_level_entries = list(os.scandir(long_path(root)))
    except OSError as exc:
        logger.warning("scan.root_unreadable", path=str(root), error=str(exc))
        root_listed = False
        top_level_entries = []
        size_estimate, is_lower_bound = _probe_inaccessible_dir_size(root)
        all_skipped.append(
            SkippedPath(
                path=str(root),
                error=str(exc),
                size_estimate_bytes=size_estimate,
                size_estimate_is_lower_bound=is_lower_bound,
            )
        )

    root_git_cache = GitRepoCache(excluded_patterns)
    pending_upserts: list[FileRecord] = []
    pending_unchanged: list[str] = []
    recurse_into: list[Path] = []
    stat_executor = ThreadPoolExecutor(max_workers=_STAT_TIMEOUT_WORKERS)
    scan_ok = False
    try:
        for entry in top_level_entries:
            if _asked_to_stop(cancel_event):
                break
            excluded_row = _excluded_entry(entry, root, excluded_patterns, excluded_known)
            if excluded_row is not None:
                pending_upserts.append(excluded_row)
                tracker.add(1)
                continue
            built = build_record(
                entry,
                root,
                root_git_cache,
                all_skipped,
                stat_executor,
                force_guard=force_guard,
                risk_counter=risk_counter,
            )
            if built is None:
                continue
            record, should_recurse = built
            opaque_record = _collapse_if_opaque(
                record,
                should_recurse,
                use_listing=_USE_DIRECTORY_LISTING and not force_guard,
                cancel_event=cancel_event,
                tracker=tracker,
                excluded_patterns=excluded_patterns,
            )
            if opaque_record is not None:
                pending_upserts.append(opaque_record)  # always rewritten (ADR-0042)
            else:
                _classify_record(
                    record, stat_cache, incremental, pending_upserts, pending_unchanged
                )
                if should_recurse:
                    recurse_into.append(record.path)
            tracker.add(1)

        index.begin_scan_tracking()
        try:
            writer.flush(pending_upserts, pending_unchanged)

            dirs_visited = 1  # root itself
            if recurse_into:
                worker_count = max_workers or min(32, (os.cpu_count() or 4) * 4)
                walk_subtree_with_progress = functools.partial(
                    _walk_subtree,
                    stat_cache=stat_cache,
                    incremental=incremental,
                    writer=writer,
                    stat_executor=stat_executor,
                    force_guard=force_guard,
                    risk_counter=risk_counter,
                    tracker=tracker,
                    cancel_event=cancel_event,
                    excluded_patterns=excluded_patterns,
                    excluded_known=excluded_known,
                )
                # as_completed, not executor.map: map()'s iterator yields in SUBMISSION order,
                # blocking on an earlier-submitted-but-still-pending directory even once every
                # later one has already finished (Wave 1 finding #3) — as_completed consumes
                # whichever result is ready next, so one slow top-level directory no longer
                # holds up processing (dirs_visited/skipped accounting, progress) for the rest.
                with ThreadPoolExecutor(max_workers=worker_count) as executor:
                    futures = [executor.submit(walk_subtree_with_progress, p) for p in recurse_into]
                    for future in as_completed(futures):
                        result = future.result()
                        dirs_visited += result.dirs_visited
                        all_skipped.extend(result.skipped)

            cancelled = cancel_event is not None and cancel_event.is_set()
            # See `cancel_event`'s docstring above: pruning against a partial `scan_seen` set
            # would wrongly delete every real entry this cancelled run never reached. The exact
            # same reasoning applies to `inaccessible_paths` (P0-5): a completed run's
            # `all_skipped` list is the authoritative "everything currently inaccessible under
            # root" set (every reachable directory was actually visited), so replacing the
            # persisted rows under `root` with it is correct — but a cancelled run never
            # finished visiting the tree, so its `all_skipped` list is only a PARTIAL sample and
            # replacing would wrongly erase inaccessible entries a prior, complete scan already
            # recorded (and this run simply never got to re-examine).
            # Fail closed (2026-10 index-staleness audit): everything this walk could NOT list
            # (an unreadable directory, an entry whose stat failed, an offline/unreadable root)
            # is absent from `scan_seen` because it was never examined, not because it is gone.
            # Mark those subtrees seen so their rows survive; before this, one directory that
            # turned unreadable between scans silently erased its whole indexed subtree.
            if not cancelled:
                index.protect_under(Path(skipped.path).as_posix() for skipped in all_skipped)
            files_pruned = 0 if cancelled else index.prune_unseen_under_root(root)
            if not cancelled:
                index.replace_inaccessible_under_root(
                    root,
                    [
                        InaccessibleEntry(
                            # `SkippedPath.path` is a backslash-style `str(Path)` (matching the
                            # existing D12 display convention -- CLI/API output, and the
                            # `skipped_unreadable_paths` field, both already expect that form).
                            # `ScanIndex`'s prefix-range scoping (`_prefix_range`), like the
                            # `files` table itself, works in POSIX form -- re-derived here via
                            # `Path(...).as_posix()` rather than changing `SkippedPath.path`
                            # itself, which would break that existing display contract.
                            path=Path(skipped_path.path).as_posix(),
                            error=skipped_path.error,
                            size_estimate_bytes=skipped_path.size_estimate_bytes,
                            size_estimate_is_lower_bound=skipped_path.size_estimate_is_lower_bound,
                        )
                        for skipped_path in all_skipped
                    ],
                    scanned_at=scanned_at,
                )
                # A root that could not be listed was not walked at all: it is not a completed
                # scan. A record from an earlier full walk stays, since its rows are protected.
                if root_listed:
                    index.record_completed_scan_root(root, completed_at=scanned_at)
        except (OSError, sqlite3.OperationalError) as exc:
            if _is_disk_full(exc):
                raise ScanDiskFullError("disk is full — free up space and try again") from exc
            raise
        finally:
            index.end_scan_tracking()
        scan_ok = True
    finally:
        stat_executor.shutdown(wait=False, cancel_futures=False)
        # Planner statistics (see `ScanIndex.refresh_planner_stats`): a completed or cancelled
        # scan refreshes them unconditionally; a scan that raised only fills them in if they
        # are absent, so a retry loop of failing scans never pays a full ANALYZE each time yet
        # an index can never stay statistics-less forever. Best effort -- never masks the real
        # scan outcome (a full disk, the usual failure here, fails ANALYZE too).
        try:
            stats_seconds = index.refresh_planner_stats(only_if_missing=not scan_ok)
            logger.info("scan.planner_stats_refreshed", seconds=round(stats_seconds, 2))
        except (OSError, sqlite3.Error) as stats_exc:
            logger.warning("scan.planner_stats_failed", error=str(stats_exc))

    return ScanStats(
        root=root,
        dirs_visited=dirs_visited,
        entries_total=writer.written + writer.touched,
        files_written=writer.written,
        files_unchanged=writer.touched,
        files_pruned=files_pruned,
        elapsed_seconds=time.monotonic() - start_time,
        skipped_unreadable_count=len(all_skipped),
        skipped_unreadable_paths=tuple(
            skipped_path.path for skipped_path in all_skipped[:_SKIPPED_PATHS_SAMPLE_LIMIT]
        ),
        inaccessible_known_bytes=sum(
            skipped_path.size_estimate_bytes
            for skipped_path in all_skipped
            if skipped_path.size_estimate_bytes is not None
        ),
        inaccessible_unknown_count=sum(
            1 for skipped_path in all_skipped if skipped_path.size_estimate_bytes is None
        ),
        guarded_stat_count=risk_counter.guarded,
        fast_stat_count=risk_counter.fast,
        cancelled=cancelled,
    )
