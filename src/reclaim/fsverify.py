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
from pathlib import Path
from typing import Literal

from reclaim.exclusion_guard import require_loaded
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
    require_loaded("compare two folders")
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


def copy_is_redundant(
    source: str | os.PathLike[str], copy: str | os.PathLike[str], *, exact: bool = True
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
    (fail closed toward keeping the copy)."""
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
        source_hash = _sha256_of(source_file)
        if source_hash is None or source_hash != _sha256_of(copy_file):
            return False
    return True
