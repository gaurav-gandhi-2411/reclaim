from __future__ import annotations

# Per-run deletion manifest for the regenerable tier (ADR-0034): one JSON line for every path an
# apply run actually removed (`path`, `size`, `mtime` UTC ISO, `rule`, `kind`), plus one line per
# native-tool run (the tool deletes, Reclaim cannot enumerate its files), plus (ADR-0047) one
# `"kind": "failed"` line (with `entry_kind` and `reason`) for every entry the run tried to remove
# that is still on disk -- never a `file`/`dir` line -- and `entries_failed` in the footer. The
# manifest is an AUDIT AID, not a gate: this module only ever RECORDS what the deleters in
# `reclaim.regenerable`
# already did, and recording must be incapable of affecting a deletion. So every method here that a
# deleter or the run loop calls catches `Exception` (not just OSError: an odd mtime or a
# filename that cannot be encoded is a ValueError/OverflowError, not an I/O error), logs once,
# and marks the manifest incomplete; the run's audit row then says `manifest_incomplete`. The
# only thing here that deletes is `rotate`, and it touches nothing but regular files directly
# inside a plain (non-link) manifest folder whose names are exactly `<12 hex>.jsonl`.
# (`RealProfileAccessError`, the pytest refusal, is a BaseException on purpose and still raises.)
import contextlib
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Literal

import structlog

from reclaim.safety_env import assert_not_real_profile_under_pytest

logger = structlog.get_logger(__name__)

MANIFEST_DIR_NAME = "deletion_manifests"
# `uuid.uuid4().hex[:12]`, the run id format of `regenerable.run_regenerable_clean`.
RUN_FILE_RE = re.compile(r"[0-9a-f]{12}\.jsonl")

# Per-run bounds. 100,000 listed entries is ~30 MB at ~300 B a line: far above a normal weekly
# run (the 5 Nov run removed 2,358 temp files) but enough to bound a pathological one (a cache
# of millions of tiny files). The byte cap is the backstop for very long paths. Past either, only
# counts and bytes keep summing and the footer says `truncated`. The byte cap counts every line
# already written PLUS the buffered ones, so a run overshoots it by at most one line (plus the
# footer, which is always written).
MAX_ENTRIES_PER_RUN = 100_000
MAX_BYTES_PER_RUN = 64 * 1024 * 1024
# Retention across runs: newest 100 run files AND 256 MiB in total (oldest removed first).
MAX_RUN_FILES = 100
MAX_TOTAL_BYTES = 256 * 1024 * 1024
# Lines are buffered and written together so a 2,000-file clean is a handful of writes.
FLUSH_EVERY = 500

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

EntryKind = Literal["file", "dir"]


def _mtime_fields(timestamp: float) -> dict[str, object]:
    """`mtime` as UTC ISO text. Total: epoch + timedelta works for pre-1970 and 1601-era values
    that `datetime.fromtimestamp` rejects on Windows; anything still unrepresentable (NaN, beyond
    year 9999) is recorded as `mtime: null` plus the raw number in `mtime_raw`."""
    try:
        return {"mtime": (_EPOCH + timedelta(seconds=timestamp)).isoformat()}
    except (OverflowError, ValueError, OSError):
        return {"mtime": None, "mtime_raw": repr(timestamp)}


def _is_reparse(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _dir_identity(directory: Path) -> tuple[int, int] | None:
    """(st_dev, st_ino) of a plain, non-link directory, else None. Compared before every
    mutating step so a folder swapped for a junction after the first check is noticed."""
    try:
        st = directory.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode) or _is_reparse(st):
        return None
    return (st.st_dev, st.st_ino)


@dataclass(frozen=True, slots=True)
class ManifestSummary:
    name: str | None
    incomplete: bool
    truncated: bool


class DeletionManifest:
    """Writer for one run's manifest. No method below raises `Exception` (see module comment)."""

    def __init__(
        self,
        directory: Path,
        run_id: str,
        *,
        started_at: float,
        trigger: str,
        max_entries: int | None = None,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_total_bytes: int | None = None,
    ) -> None:
        # None = the module constant, read at call time (so a test can patch a small cap).
        self.directory = directory
        self.run_id = run_id
        self.max_entries = MAX_ENTRIES_PER_RUN if max_entries is None else max_entries
        self.max_bytes = MAX_BYTES_PER_RUN if max_bytes is None else max_bytes
        self.max_files = MAX_RUN_FILES if max_files is None else max_files
        self.max_total_bytes = MAX_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
        candidate = f"{run_id}.jsonl"
        self.name: str | None = candidate if RUN_FILE_RE.fullmatch(candidate) else None
        self.incomplete = False
        self.files = self.links = self.dirs = self.tool_runs = self.listed = self.unlisted = 0
        self.failed = 0
        self.bytes_removed = 0
        self._written_bytes = 0
        self._pending_bytes = 0
        self._buffer: list[str] = []
        self._fh: IO[str] | None = None
        self._open(started_at, trigger)

    @property
    def truncated(self) -> bool:
        return self.unlisted > 0

    def _fail(self, what: str, exc: BaseException | None = None) -> None:
        if not self.incomplete:  # logged once per run
            logger.warning(
                "regenerable.manifest_write_failed", run_id=self.run_id, what=what, exc_info=exc
            )
        self.incomplete = True
        self._buffer.clear()
        self._pending_bytes = 0
        fh, self._fh = self._fh, None
        if fh is not None:
            with contextlib.suppress(Exception):
                fh.close()

    def mark_incomplete(self, what: str) -> None:
        """Something was removed that this manifest could not list."""
        if not self.incomplete:
            logger.warning("regenerable.manifest_incomplete", run_id=self.run_id, what=what)
        self.incomplete = True

    def _open(self, started_at: float, trigger: str) -> None:
        # Refuse (under pytest) a real-profile directory BEFORE anything is created: a test
        # mistake must be loud, not an "incomplete manifest".
        assert_not_real_profile_under_pytest(
            self.directory, operation="write the deletion manifest"
        )
        if self.name is None:
            self._fail(f"run id {self.run_id!r} is not a 12-hex id")
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            identity = _dir_identity(self.directory)
            if identity is None:
                # A junction/symlink here would send the writer (and rotation) elsewhere.
                self._fail(f"{self.directory} is not a plain directory (link or not a folder)")
                return
            if _dir_identity(self.directory) != identity:  # swapped just before the create
                self._fail(f"{self.directory} changed while the manifest was being opened")
                return
            # Mode "x": an existing manifest is never truncated or overwritten. newline="\n":
            # bytes counted == bytes written on Windows.
            self._fh = (self.directory / self.name).open("x", encoding="utf-8", newline="\n")
            self._emit(
                {
                    "header": True,
                    "run_id": self.run_id,
                    "started_utc": (_EPOCH + timedelta(seconds=started_at)).isoformat(),
                    "apply": True,
                    "trigger": trigger,
                }
            )
            self._flush()
        except Exception as exc:
            self._fail("open", exc)

    def _emit(self, obj: dict[str, object]) -> None:
        if self._fh is None:
            return
        # ensure_ascii=True: a filename that is not valid Unicode (an unpaired surrogate is legal
        # on NTFS) is written as a \udXXX escape instead of failing the UTF-8 encode later.
        line = json.dumps(obj)
        self._buffer.append(line)
        self._pending_bytes += len(line) + 1

    def _flush(self) -> None:
        if self._fh is None or not self._buffer:
            return
        text = "\n".join(self._buffer) + "\n"
        try:
            self._fh.write(text)
            self._fh.flush()
        except Exception as exc:
            self._fail("write", exc)
            return
        # Cleared only AFTER a successful write, so a failed flush never silently drops lines.
        self._written_bytes += len(text)  # ASCII, so characters == bytes
        self._buffer.clear()
        self._pending_bytes = 0

    def _room(self) -> bool:
        used = self._written_bytes + self._pending_bytes
        return self.listed < self.max_entries and used < self.max_bytes

    def _add(self, obj: dict[str, object]) -> None:
        if self._fh is None:
            return  # writing already failed: `incomplete` says so; nothing more to list
        if not self._room():
            self.unlisted += 1
            return
        self.listed += 1
        self._emit(obj)
        if len(self._buffer) >= FLUSH_EVERY:
            self._flush()

    def record_deleted(
        self,
        path: str,
        st: os.stat_result,
        rule: str,
        kind: EntryKind,
        *,
        link: bool = False,
    ) -> None:
        """Call ONLY after the removal of `path` succeeded; `st` is its lstat from before.
        Never raises. A removed link is counted in `links`, with 0 bytes (like the run report)."""
        try:
            if link:
                self.links += 1
            elif kind == "dir":
                self.dirs += 1
            else:
                self.files += 1
                self.bytes_removed += st.st_size
            entry: dict[str, object] = {
                "path": path,
                "size": st.st_size if kind == "file" else 0,
                **_mtime_fields(st.st_mtime),
                "rule": rule,
                "kind": kind,
            }
            if link:
                entry["link"] = True
            self._add(entry)
        except Exception:  # the manifest must never break a clean; later entries still list
            logger.warning("regenerable.manifest_entry_failed", run_id=self.run_id, exc_info=True)
            self.incomplete = True

    def record_failed(
        self,
        path: str,
        st: os.stat_result | None,
        rule: str,
        kind: EntryKind,
        reason: str,
    ) -> None:
        """An entry the run tried to remove and that is STILL on disk (or could not be listed).
        Written as its own line kind `"failed"` -- never as `file`/`dir`, so a reader summing the
        deleted entries cannot count it -- and counted in the footer's `entries_failed`, never in
        `files_deleted`/`dirs_deleted`/`bytes_deleted`. `entry_kind` says whether it was a file
        or a directory; `st` (its lstat from before, when known) only supplies size and mtime.
        Never raises."""
        try:
            self.failed += 1
            entry: dict[str, object] = {
                "path": path,
                "rule": rule,
                "kind": "failed",
                "entry_kind": kind,
                "reason": reason,
            }
            if st is not None:
                entry["size"] = st.st_size if kind == "file" else 0
                entry.update(_mtime_fields(st.st_mtime))
            self._add(entry)
        except Exception:
            logger.warning("regenerable.manifest_entry_failed", run_id=self.run_id, exc_info=True)
            self.incomplete = True

    def record_tool(
        self,
        rule: str,
        command: str,
        root: str,
        bytes_before: int,
        bytes_after: int,
        status: str,
    ) -> None:
        """Never raises."""
        try:
            self.tool_runs += 1
            self._add(
                {
                    "rule": rule,
                    "kind": "tool",
                    "command": command,
                    "root": root,
                    "bytes_before": bytes_before,
                    "bytes_after": bytes_after,
                    "status": status,
                    "note": "files removed by the tool itself, not enumerated",
                }
            )
        except Exception:
            logger.warning("regenerable.manifest_entry_failed", run_id=self.run_id, exc_info=True)
            self.incomplete = True

    def close(self, finished_at: float, items: Mapping[str, str] | None = None) -> ManifestSummary:
        """Writes the footer, closes the file and rotates old manifests. Never raises. `items`
        (item key -> status) says which steps of the run finished; one that reached the time
        limit is `stopped_time_limit`, one that stopped because the exclusions changed
        `stopped_exclusions_changed`."""
        try:
            self._emit(
                {
                    "footer": True,
                    "run_id": self.run_id,
                    "finished_utc": (_EPOCH + timedelta(seconds=finished_at)).isoformat(),
                    "files_deleted": self.files,
                    "links_deleted": self.links,
                    "dirs_deleted": self.dirs,
                    "bytes_deleted": self.bytes_removed,
                    "tool_runs": self.tool_runs,
                    "entries_failed": self.failed,
                    "listed": self.listed,
                    "truncated": self.truncated,
                    "unlisted": self.unlisted,
                    "incomplete": self.incomplete,
                    "items": dict(items or {}),
                    "stopped_at_time_limit": "stopped_time_limit" in (items or {}).values(),
                    **(
                        {"stopped_exclusions_changed": True}
                        if "stopped_exclusions_changed" in (items or {}).values()
                        else {}
                    ),
                }
            )
            self._flush()
            fh, self._fh = self._fh, None
            if fh is not None:
                fh.close()
        except Exception as exc:
            self._fail("close", exc)
        if self.name is not None:
            try:
                rotate(
                    self.directory,
                    keep=self.name,
                    max_files=self.max_files,
                    max_total_bytes=self.max_total_bytes,
                )
            except Exception:
                logger.warning("regenerable.manifest_rotation_failed", exc_info=True)
        return ManifestSummary(self.name, self.incomplete, self.truncated)


def rotate(
    directory: Path,
    *,
    keep: str,
    max_files: int = MAX_RUN_FILES,
    max_total_bytes: int = MAX_TOTAL_BYTES,
) -> int:
    """Removes the OLDEST run files until at most `max_files` remain and they total at most
    `max_total_bytes`. Never removes `keep` (the run just written). Deletes only: a regular file
    (not a link/reparse point) directly inside `directory` whose name is exactly `<12 hex>.jsonl`,
    re-checked by `lstat` immediately before the unlink. Does nothing if `directory` is itself a
    link or not a folder. Returns how many were removed; never raises for an I/O problem."""
    assert_not_real_profile_under_pytest(directory, operation="rotate deletion manifests")
    identity = _dir_identity(directory)
    if identity is None:
        logger.warning("regenerable.manifest_rotation_skipped", directory=str(directory))
        return 0
    candidates: list[tuple[float, str, int]] = []
    try:
        with os.scandir(directory) as it:
            for entry in it:
                if RUN_FILE_RE.fullmatch(entry.name) is None:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or _is_reparse(st):
                    continue
                candidates.append((st.st_mtime, entry.name, st.st_size))
    except Exception:
        logger.warning("regenerable.manifest_rotation_failed", exc_info=True)
        return 0
    candidates.sort()  # oldest first; the name only breaks equal-mtime ties deterministically
    count = len(candidates)
    total = sum(size for _, _, size in candidates)
    removed = 0
    for _mtime, name, size in candidates:
        if count <= max_files and total <= max_total_bytes:
            break
        if name == keep:
            continue
        target = directory / name
        if _dir_identity(directory) != identity:
            # Swapped for a link (or another folder) since the listing: never unlink through it.
            logger.warning("regenerable.manifest_rotation_aborted", directory=str(directory))
            break
        try:
            live = target.lstat()  # re-check the type right before the unlink
            if not stat.S_ISREG(live.st_mode) or _is_reparse(live):
                continue
            target.unlink()
        except FileNotFoundError:
            # Vanished since the listing: it no longer counts, or one extra would be removed.
            count -= 1
            total -= size
            continue
        except Exception:
            logger.warning("regenerable.manifest_rotation_failed", name=name, exc_info=True)
            continue
        count -= 1
        total -= size
        removed += 1
    return removed
