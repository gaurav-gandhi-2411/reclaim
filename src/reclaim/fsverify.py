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
import ntpath
import os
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
