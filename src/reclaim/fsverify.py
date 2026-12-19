from __future__ import annotations

# Extended-length (`\\?\`) path handling and the "is it really gone" postcondition shared by every
# destructive choke point (executor apply / vault moves, the regenerable tier, vault purge).
#
# Why this exists (P1, 17 Dec 2026): Win32 path normalisation strips a trailing dot or space from
# the last component and refuses paths over MAX_PATH unless the `\\?\` prefix is used (this machine
# has LongPathsEnabled=0). A delete or an existence check made on the plain path therefore hits a
# different, non-existent name (`foo.` -> `foo`) or fails outright, and the caller read "not found"
# as "already gone" -- the item was reported cleaned while the file stayed on disk. Two rules fix
# the class: (1) delete AND verify through `to_extended` paths, (2) an entry still present after a
# delete is a FAILURE with a reason (`STILL_PRESENT_REASON`), never a success, and an entry whose
# presence cannot be determined counts as present (fail closed).
#
# `os.path.abspath` is deliberately NOT used to build the extended path: it calls
# GetFullPathNameW, which strips the trailing dot/space this module exists to keep.
import ctypes
import hashlib
import ntpath
import os
import stat
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from reclaim.scanner import long_path

EXTENDED_PREFIX = "\\\\?\\"
_UNC_EXTENDED_PREFIX = "\\\\?\\UNC\\"

# The reason string every postcondition failure carries (result `error`, manifest `reason`).
STILL_PRESENT_REASON = "still_present_after_delete"

EntryState = Literal["present", "absent", "unknown"]


class StillPresentAfterDeleteError(OSError):
    """A delete reported no error, but the entry is still on disk (or its absence could not be
    proven). Subclasses OSError so every existing per-item `except OSError` records it as a
    failed item instead of letting it escape."""


def to_extended(path: str | os.PathLike[str]) -> str:
    r"""Absolute `\\?\`-prefixed string for `path` (idempotent; UNC uses `\\?\UNC\`). Keeps a
    trailing dot or space on the last component. Pure string work: never touches the disk."""
    text = os.fspath(path)
    if text.startswith(EXTENDED_PREFIX):
        return text
    return long_path(Path(_collapse_dots(str(Path(text).absolute()))))


class PathEscapesRootError(OSError):
    """A `..` segment would climb above the drive/share root (fail closed, never guessed)."""


def _collapse_dots(text: str) -> str:
    r"""Lexically resolve `.` and `..` segments of an absolute, not-yet-prefixed path.

    `\\?\` takes `..` literally, so they must go before the prefix is added. `os.path.abspath`
    (GetFullPathNameW) would do it but also strips a trailing dot/space; `ntpath.normpath` keeps
    those (measured) but silently drops a `..` that climbs past the root, so the collapse is done
    per segment here and refuses that case."""
    drive, rest = ntpath.splitdrive(text)
    segments: list[str] = []
    for part in rest.replace("/", "\\").split("\\"):
        if part in ("", "."):
            continue
        if part == "..":
            if not segments:
                raise PathEscapesRootError(f"{text}: '..' climbs above the root; refusing")
            segments.pop()
            continue
        segments.append(part)
    return drive + "\\" + "\\".join(segments)


def to_display(path: str) -> str:
    r"""Inverse of `to_extended` for logs, results and manifests: `\\?\C:\x` -> `C:\x`,
    `\\?\UNC\h\s` -> `\\h\s`. A path without the prefix is returned unchanged."""
    if path[: len(_UNC_EXTENDED_PREFIX)].upper() == _UNC_EXTENDED_PREFIX.upper():
        return "\\\\" + path[len(_UNC_EXTENDED_PREFIX) :]
    if path.startswith(EXTENDED_PREFIX):
        return path[len(EXTENDED_PREFIX) :]
    return path


def entry_state(path: str | os.PathLike[str]) -> EntryState:
    """`lstat` of the extended path (a link is judged by its own entry, never followed).
    "absent" only on a definitive not-found; any other error (access denied, invalid name) is
    "unknown" because it cannot prove the entry is gone."""
    try:
        os.lstat(to_extended(path))
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "unknown"
    return "present"


def still_present(path: str | os.PathLike[str]) -> bool:
    """True unless the entry is provably absent (fail closed: "unknown" counts as present)."""
    return entry_state(path) != "absent"


def definitely_exists(path: str | os.PathLike[str]) -> bool:
    """True only on a definitive positive `lstat`. The OPPOSITE polarity of `still_present`: use
    this when the question is "does the copy I must not lose exist" (a vault copy), where an
    unreadable or unknowable entry must NOT count as existing. Use `still_present` when the
    question is "is the thing I deleted really gone" (unknown counts as not gone)."""
    return entry_state(path) == "present"


def still_present_message(path: str | os.PathLike[str], what: str) -> str:
    """The one wording for a postcondition failure: starts with `STILL_PRESENT_REASON`."""
    return (
        f"{STILL_PRESENT_REASON}: {to_display(os.fspath(path))} is still on disk after {what}; "
        "it was NOT removed and is not counted as freed"
    )


def verify_removed(path: str | os.PathLike[str], what: str) -> None:
    """Raises `StillPresentAfterDeleteError` unless `path` is provably gone."""
    if still_present(path):
        raise StillPresentAfterDeleteError(still_present_message(path, what))


# --- Is a copy redundant? (vault no-orphan fix, ADR-0047 addendum) ---------------------------
#
# After a copy-based vault move fails, the vault copy may be an orphan (the source is still whole,
# so the copy only duplicates it) or the ONLY copy of files the failed removal already took from
# the source. `copy_is_redundant` answers that from two fresh listings, and it fails closed: any
# entry it cannot lstat, any reparse point on either side, any difference in kind/size means "not
# redundant", i.e. the copy is kept. "Redundant" is decided by CONTENT (SHA-256 per file), never by
# kind and size alone: an app that recreates a file at the same size must not make the only copy
# of the original bytes look like a duplicate.

_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# relative path ("." is the root itself) -> (kind, size); size is 0 for a directory.
TreeListing = dict[str, tuple[str, int]]


def tree_listing(path: str | os.PathLike[str]) -> TreeListing | None:
    """Every entry under `path` with its kind ("file"/"dir"/"reparse") and size, taken with
    `lstat` semantics: a reparse point (junction, symlink) is listed as itself and never entered.
    Returns None when anything could not be read (including a missing root): a listing that might
    be incomplete must never be compared as if it were whole."""
    root = to_extended(path)
    try:
        root_st = os.lstat(root)
    except OSError:
        return None
    if getattr(root_st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
        return {".": ("reparse", root_st.st_size)}
    if not stat.S_ISDIR(root_st.st_mode):
        return {".": ("file", root_st.st_size)}
    listing: TreeListing = {".": ("dir", 0)}
    stack: list[tuple[str, str]] = [(root, "")]
    try:
        while stack:
            directory, rel_dir = stack.pop()
            with os.scandir(directory) as entries:
                for entry in entries:
                    rel = rel_dir + "\\" + entry.name if rel_dir else entry.name
                    st = entry.stat(follow_symlinks=False)
                    if getattr(st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
                        listing[rel] = ("reparse", st.st_size)
                    elif stat.S_ISDIR(st.st_mode):
                        listing[rel] = ("dir", 0)
                        stack.append((entry.path, rel))
                    else:
                        listing[rel] = ("file", st.st_size)
    except OSError:
        return None
    return listing


_HASH_CHUNK = 1024 * 1024

# --- Alternate data streams (second review, ADR-0047 addendum) -----------------------------------
#
# `_sha256_of` reads the DEFAULT data stream only, but `shutil.copy2` (CopyFile2) copies alternate
# data streams, so a vault copy can hold stream bytes the source does not (an app recreated the
# file without them). An entry with ANY non-default stream on either side is therefore never
# "redundant". Enumerated with FindFirstStreamW/FindNextStreamW on `\\?\` paths (measured on this
# machine: a plain file lists only "::$DATA"; a plain directory fails with ERROR_HANDLE_EOF (38),
# meaning no streams; a stream on a directory lists as ":name:$DATA").

_FIND_STREAM_INFO_STANDARD = 0
_ERROR_HANDLE_EOF = 38
_DEFAULT_STREAM = "::$DATA"
_STREAM_NAME_CHARS = 260 + 36  # MAX_PATH + 36, WIN32_FIND_STREAM_DATA.cStreamName


class _FindStreamData(ctypes.Structure):
    """WIN32_FIND_STREAM_DATA."""

    _fields_ = (
        ("StreamSize", ctypes.c_longlong),
        ("cStreamName", ctypes.c_wchar * _STREAM_NAME_CHARS),
    )


def stream_names(path: str) -> list[str] | None:
    """Names of every data stream of `path` (an extended-form string) as the OS reports them
    ("::$DATA" for the default stream), `[]` when it has none (a directory with no alternate
    streams), or None when they could not be enumerated for ANY reason (fail closed)."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        find_first = kernel32.FindFirstStreamW
        find_first.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        find_first.restype = ctypes.c_void_p
        find_next = kernel32.FindNextStreamW
        find_next.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        find_next.restype = wintypes.BOOL
        find_close = kernel32.FindClose
        find_close.argtypes = [ctypes.c_void_p]

        data = _FindStreamData()
        ctypes.set_last_error(0)
        handle = find_first(to_extended(path), _FIND_STREAM_INFO_STANDARD, ctypes.byref(data), 0)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            return [] if ctypes.get_last_error() == _ERROR_HANDLE_EOF else None
        names = [data.cStreamName]
        try:
            while True:
                ctypes.set_last_error(0)
                if not find_next(handle, ctypes.byref(data)):
                    # Only a clean end of the list is "no more"; anything else is a failure.
                    return names if ctypes.get_last_error() == _ERROR_HANDLE_EOF else None
                names.append(data.cStreamName)
        finally:
            find_close(handle)
    except (OSError, AttributeError, ValueError, ImportError):
        return None


def has_only_the_default_stream(path: str) -> bool:
    """True only when the entry's data streams were enumerated and none is an alternate one.
    An enumeration error is False: an unreadable entry is never treated as stream-free."""
    names = stream_names(path)
    return names is not None and all(name == _DEFAULT_STREAM for name in names)


def _sha256_of(path: str) -> str | None:
    """SHA-256 of one file, streamed; None when it cannot be read in full (fail closed)."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:  # noqa: PTH123 -- `path` is already the extended str form
            while chunk := fh.read(_HASH_CHUNK):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


# --- Fingerprints: hash once at keep time, check size + mtime + file ID + USN at listing time ----
#
# `reclaim recover` and the dashboard banner list every kept vault copy on each call, and hashing
# every file each time cost about 4 s per GiB. A kept copy is therefore fingerprinted ONCE when it
# is kept: per regular file, (size, mtime_ns, file ID = volume serial + file index, USN, SHA-256),
# for the vault copy and for the original. A later listing reuses a stored hash only when the
# file's CURRENT lstat still matches size, mtime and file ID AND its current USN equals the stored
# one, every one of them available (file index and USN non-zero); anything else (a different
# value, a stat or USN error, a zero file index or USN, no fingerprint for that path, or an
# explicit `verify`) hashes the file again. A hash is never reported for a file it was not taken
# from.
#
# Why the USN (third review, F1): on NTFS a write through a memory-mapped view, a handle write
# after SetFileTime(-1), an in-place rewrite followed by `utime`, and a `copy2` over the file with
# a forged mtime change the content and NONE of size/mtime/file ID (measured by the reviewer). The
# file's USN (the journal record of its last change, read with FSCTL_READ_FILE_USN_DATA on an
# attributes-only handle: no content read) moved in all of those that were measured. No change
# journal (FAT/exFAT, a volume without one), an access error or a USN of 0 means "cannot tell":
# re-hash.

_FSCTL_READ_FILE_USN_DATA = 0x000900EB
_FILE_READ_ATTRIBUTES = 0x80
_FILE_SHARE_ALL = 0x7  # read | write | delete: the probe must neither block nor be blocked
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_USN_OFFSET_BY_MAJOR = {2: 24, 3: 40}  # offset of `Usn` in USN_RECORD_V2 / V3


def file_usn(path: str) -> int | None:
    """The USN of the file's last journal record, or None whenever it cannot be established (not
    NTFS, no change journal, access error, an unknown record version). A USN of 0 is also None:
    the volume tracks nothing for this file. One handle (FILE_READ_ATTRIBUTES, share-all) per
    call; never reads content and never changes anything."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        create.restype = ctypes.c_void_p
        ioctl = kernel32.DeviceIoControl
        ioctl.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        ]
        ioctl.restype = wintypes.BOOL
        close = kernel32.CloseHandle
        close.argtypes = [ctypes.c_void_p]
        handle = create(
            to_extended(path),
            _FILE_READ_ATTRIBUTES,
            _FILE_SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle is None or handle == ctypes.c_void_p(-1).value:
            return None
        try:
            out = ctypes.create_string_buffer(512)
            returned = wintypes.DWORD(0)
            ok = ioctl(
                handle, _FSCTL_READ_FILE_USN_DATA, None, 0, out, 512, ctypes.byref(returned), None
            )
            if not ok:
                return None
        finally:
            close(handle)
        major = int.from_bytes(out.raw[4:6], "little")
        offset = _USN_OFFSET_BY_MAJOR.get(major)
        if offset is None or returned.value < offset + 8:
            return None
        usn = int.from_bytes(out.raw[offset : offset + 8], "little")
    except (OSError, AttributeError, ValueError, ImportError, ctypes.ArgumentError):
        return None
    return usn if usn > 0 else None


@dataclass(frozen=True, slots=True)
class FileFingerprint:
    """What identified one regular file when its content hash was taken."""

    size: int
    mtime_ns: int
    dev: int  # volume serial number
    ino: int  # file index
    usn: int  # the file's USN when it was hashed (never 0: no USN, no fingerprint)
    sha256: str

    def matches(self, st: os.stat_result, usn: int | None) -> bool:
        """True only when `st` (an lstat) and `usn` (the current USN, None = unavailable) describe
        the same file in the same state: size, mtime, file ID and USN all equal, the file index
        real (0 means the OS gave no ID) and both USNs available and non-zero. Never trusted
        otherwise."""
        return (
            self.ino != 0
            and self.usn > 0
            and usn is not None
            and usn > 0
            and stat.S_ISREG(st.st_mode)
            and (st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino, usn)
            == (self.size, self.mtime_ns, self.dev, self.ino, self.usn)
        )

    def to_json(self) -> list[int | str]:
        return [self.size, self.mtime_ns, self.dev, self.ino, self.usn, self.sha256]

    @classmethod
    def from_json(cls, raw: object) -> FileFingerprint | None:
        """None for anything malformed: a damaged fingerprint is the same as no fingerprint."""
        if not (isinstance(raw, list) and len(raw) == 6):
            return None
        size, mtime_ns, dev, ino, usn, digest = raw
        if not all(type(n) is int for n in (size, mtime_ns, dev, ino, usn)) or usn <= 0:
            return None
        if not (isinstance(digest, str) and len(digest) == 64):
            return None
        return cls(size, mtime_ns, dev, ino, usn, digest)


# relative path -> fingerprint of that regular file ("." for a root that is itself a file).
TreeFingerprint = dict[str, FileFingerprint]


@dataclass(slots=True)
class KeptFingerprints:
    """Fingerprints of a kept vault copy and of its original, taken when the copy was kept.
    `streams_clean` records the keep-time alternate-data-stream check per side (None = unknown);
    it is informational: the listing runs the stream check live."""

    vault: TreeFingerprint = field(default_factory=dict)
    source: TreeFingerprint = field(default_factory=dict)
    streams_clean: dict[str, bool | None] = field(default_factory=dict)


def _content_hash(
    path: str,
    rel: str,
    known: TreeFingerprint | None,
    record: TreeFingerprint | None,
) -> str | None:
    """SHA-256 of the file at `path`, reusing `known[rel]` when the file's current lstat and USN
    still match it (no read at all); otherwise it reads the file and, when `record` is given and
    the file provably did not change while it was read, stores the new fingerprint there.
    None = unreadable.

    Recording: the USN is read BEFORE the hash and again AFTER it, and the lstat likewise; the
    fingerprint is stored only when both USN reads are available, non-zero and equal and the stat
    is unchanged. A file that changed mid-hash (or whose USN cannot be read) gets no fingerprint
    and is hashed again when listed."""
    try:
        before = os.lstat(path)
    except OSError:
        return None
    previous = known.get(rel) if known is not None else None
    # The USN is read only when the stat already matches: at most one handle per file, and none
    # for a file whose size/mtime/file ID already moved.
    if (
        previous is not None
        and previous.matches(before, previous.usn)  # the stat half of the test, no handle
        and previous.matches(before, file_usn(path))
    ):
        if record is not None:
            record[rel] = previous  # still valid for the file as it is now
        return previous.sha256
    usn_before = file_usn(path) if record is not None else None
    digest = _sha256_of(path)
    if digest is None:
        return None
    if (
        record is not None
        and usn_before is not None
        and before.st_ino != 0
        and stat.S_ISREG(before.st_mode)
    ):
        try:
            after = os.lstat(path)
        except OSError:
            return digest
        usn_after = file_usn(path)
        if usn_after == usn_before and (
            after.st_size,
            after.st_mtime_ns,
            after.st_dev,
            after.st_ino,
        ) == (before.st_size, before.st_mtime_ns, before.st_dev, before.st_ino):
            record[rel] = FileFingerprint(
                before.st_size,
                before.st_mtime_ns,
                before.st_dev,
                before.st_ino,
                usn_before,
                digest,
            )
    return digest


def fingerprint_tree(
    path: str | os.PathLike[str], known: TreeFingerprint | None = None
) -> TreeFingerprint:
    """Fingerprints of every regular file under `path` (empty for a missing/unreadable root, and a
    file that cannot be read is simply absent: it will be hashed, and fail closed, at listing)."""
    listing = tree_listing(path)
    out: TreeFingerprint = {}
    if listing is None:
        return out
    root = to_extended(path)
    for rel, (kind, _size) in listing.items():
        if kind == "file":
            _content_hash(root if rel == "." else root + "\\" + rel, rel, known, out)
    return out


def all_streams_default(path: str | os.PathLike[str]) -> bool | None:
    """True when no entry under `path` carries an alternate data stream, False when one does,
    None when that could not be established (missing root, listing or stream error)."""
    listing = tree_listing(path)
    if listing is None:
        return None
    root = to_extended(path)
    for rel in listing:
        names = stream_names(root if rel == "." else root + "\\" + rel)
        if names is None:
            return None
        if any(name != _DEFAULT_STREAM for name in names):
            return False
    return True


def copy_is_redundant(
    source: str | os.PathLike[str],
    copy: str | os.PathLike[str],
    *,
    exact: bool = True,
    known: KeptFingerprints | None = None,
    verify: bool = False,
    record: KeptFingerprints | None = None,
) -> bool:
    """True only when the vault `copy` provably holds NOTHING the `source` lacks, decided by
    CONTENT (ADR-0047 addendum): both listings are fresh and complete, neither holds a reparse
    point and no entry (file or directory, either side) carries an alternate data stream
    (`has_only_the_default_stream`; a stream holds bytes the hash below never reads), every entry
    of the copy exists in the source with the same kind, and every regular
    file of the copy is BYTE-IDENTICAL (SHA-256, streamed) to the source file at the same
    relative path. Sizes are only a fast reject before hashing: same size with different content
    is NOT redundant. `exact` (a copy verified whole before the failed removal) additionally
    requires the source to hold no entry the copy lacks; a partial copy (the copy itself failed
    midway) is checked as a subset only. Any read or stat error, mismatch or doubt returns False
    (fail closed toward keeping the copy).

    Hash cost: with `known` (the fingerprints taken when the copy was kept) a file whose current
    size, mtime, file ID and USN (all available) still equal its fingerprint is NOT read again; a
    mismatch, an unreadable USN, a missing fingerprint or a stat error reads it, and
    `verify=True` reads every file. `record`, when given, collects the fingerprints of the files
    this call had to read (the keep-time pass reuses them instead of reading the same bytes
    twice)."""
    source_listing = tree_listing(source)
    copy_listing = tree_listing(copy)
    if source_listing is None or copy_listing is None:
        return False
    if any(kind == "reparse" for kind, _ in (*source_listing.values(), *copy_listing.values())):
        return False
    if any(source_listing.get(rel) != value for rel, value in copy_listing.items()):
        return False
    if exact and source_listing.keys() != copy_listing.keys():
        return False
    source_root = to_extended(source)
    copy_root = to_extended(copy)
    for rel, (kind, _size) in copy_listing.items():
        source_file = source_root if rel == "." else source_root + "\\" + rel
        copy_file = copy_root if rel == "." else copy_root + "\\" + rel
        # Files AND directories (a directory can carry streams too): any non-default stream on
        # either side holds bytes the content hash below does not see, so it is never redundant.
        if not (
            has_only_the_default_stream(source_file) and has_only_the_default_stream(copy_file)
        ):
            return False
        if kind != "file":
            continue
        # The stored fingerprint of a file is used only when its current lstat still matches it
        # (`_content_hash`); `verify` ignores them all and reads every file.
        source_hash = _content_hash(
            source_file,
            rel,
            None if verify or known is None else known.source,
            None if record is None else record.source,
        )
        if source_hash is None:
            return False
        copy_hash = _content_hash(
            copy_file,
            rel,
            None if verify or known is None else known.vault,
            None if record is None else record.vault,
        )
        if copy_hash is None or copy_hash != source_hash:
            return False
    return True
