from __future__ import annotations

# Per-run deletion manifest for the regenerable tier (ADR-0034): one JSON line for every path an
# apply run actually removed (`path`, `size`, `mtime` UTC ISO, `rule`, `kind`), plus one line per
# native-tool run (the tool deletes, Reclaim cannot enumerate its files). The manifest is an
# AUDIT AID, not a gate: this module only ever RECORDS what the deleters in `reclaim.regenerable`
# already did. A write error is logged once and the clean carries on; the run's audit row then says
# `manifest_incomplete`. The only thing here that deletes is `rotate`, and it touches nothing but
# regular files directly inside the manifest folder whose names are exactly `<12 hex>.jsonl`.
import contextlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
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
# counts and bytes keep summing and the footer says `truncated`.
MAX_ENTRIES_PER_RUN = 100_000
MAX_BYTES_PER_RUN = 64 * 1024 * 1024
# Retention across runs: newest 100 run files AND 256 MiB in total (oldest removed first).
MAX_RUN_FILES = 100
MAX_TOTAL_BYTES = 256 * 1024 * 1024
# Lines are buffered and written together so a 2,000-file clean is a handful of writes.
FLUSH_EVERY = 500

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

EntryKind = Literal["file", "dir"]


def _utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()


def _is_reparse(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


@dataclass(frozen=True, slots=True)
class ManifestSummary:
    name: str | None
    incomplete: bool
    truncated: bool


class DeletionManifest:
    """Writer for one run's manifest. Never raises for an I/O problem (see module docstring)."""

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
        self.files = self.dirs = self.tool_runs = self.listed = self.unlisted = 0
        self.bytes_removed = 0
        self._written_bytes = 0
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
        if self._fh is not None:
            with contextlib.suppress(OSError):
                self._fh.close()
            self._fh = None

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
            self._fh = (self.directory / self.name).open("w", encoding="utf-8")
            self._emit(
                {
                    "header": True,
                    "run_id": self.run_id,
                    "started_utc": _utc_iso(started_at),
                    "apply": True,
                    "trigger": trigger,
                }
            )
            self._flush()
        except OSError as exc:
            self._fail("open", exc)

    def _emit(self, obj: dict[str, object]) -> None:
        if self._fh is None:
            return
        self._buffer.append(json.dumps(obj, ensure_ascii=False))

    def _flush(self) -> None:
        if self._fh is None or not self._buffer:
            return
        text = "\n".join(self._buffer) + "\n"
        self._buffer.clear()
        try:
            self._fh.write(text)
            self._fh.flush()
            self._written_bytes += len(text.encode("utf-8"))
        except OSError as exc:
            self._fail("write", exc)

    def _room(self) -> bool:
        return self.listed < self.max_entries and self._written_bytes < self.max_bytes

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
        """Call ONLY after the removal of `path` succeeded; `st` is its lstat from before."""
        if kind == "dir":
            self.dirs += 1
        else:
            self.files += 1
            self.bytes_removed += st.st_size
        entry: dict[str, object] = {
            "path": path,
            "size": st.st_size if kind == "file" else 0,
            "mtime": _utc_iso(st.st_mtime),
            "rule": rule,
            "kind": kind,
        }
        if link:
            entry["link"] = True
        try:
            self._add(entry)
        except Exception as exc:  # the manifest must never break a clean
            self._fail("record", exc)

    def record_tool(
        self,
        rule: str,
        command: str,
        root: str,
        bytes_before: int,
        bytes_after: int,
        status: str,
    ) -> None:
        self.tool_runs += 1
        try:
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
        except Exception as exc:
            self._fail("record", exc)

    def close(self, finished_at: float) -> ManifestSummary:
        """Writes the footer, closes the file and rotates old manifests. Never raises."""
        try:
            self._emit(
                {
                    "footer": True,
                    "run_id": self.run_id,
                    "finished_utc": _utc_iso(finished_at),
                    "files_deleted": self.files,
                    "dirs_deleted": self.dirs,
                    "bytes_deleted": self.bytes_removed,
                    "tool_runs": self.tool_runs,
                    "listed": self.listed,
                    "truncated": self.truncated,
                    "unlisted": self.unlisted,
                    "incomplete": self.incomplete,
                }
            )
            self._flush()
            if self._fh is not None:
                self._fh.close()
                self._fh = None
        except OSError as exc:
            self._fail("close", exc)
        if self.name is not None:
            rotate(
                self.directory,
                keep=self.name,
                max_files=self.max_files,
                max_total_bytes=self.max_total_bytes,
            )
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
    re-checked by `lstat` immediately before the unlink. Returns how many were removed; never
    raises for an I/O problem."""
    assert_not_real_profile_under_pytest(directory, operation="rotate deletion manifests")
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
    except OSError:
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
        try:
            live = target.lstat()  # re-check the type right before the unlink
            if not stat.S_ISREG(live.st_mode) or _is_reparse(live):
                continue
            target.unlink()
        except OSError:
            logger.warning("regenerable.manifest_rotation_failed", name=name, exc_info=True)
            continue
        count -= 1
        total -= size
        removed += 1
    return removed
