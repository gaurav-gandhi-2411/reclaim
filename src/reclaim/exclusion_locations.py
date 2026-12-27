from __future__ import annotations

# ADR-0058 addendum: an exclusion written as a folder path covers the folder it leads to, not only
# the spelling in the list. `C:/work/*` where `C:/work` is a junction to `D:/projects` also has to
# cover `D:/projects`, because that is the path a scan of D: meets.
#
# Every entry that names a place gets its real location appended as one more pattern. Finding it
# opens the named folder to ask Windows where it is; nothing is listed and nothing in it is read.
# Entries that are only a name (`*proj*`) or a `re:` pattern name no place and are left alone.
import ctypes
import os
import sys
import time
from collections.abc import Iterable, Sequence

_WILDCARDS = "*?["
_DRIVE_REMOTE = 4
# The locations are looked up again whenever this much time per unit of lookup cost has passed, so
# that they never take more than about 5% of a run, and at the latest after `_MAX_AGE_S`.
_AGE_PER_COST = 20.0
_MAX_AGE_S = 1.0


def _is_remote_drive(drive: str) -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == _DRIVE_REMOTE)


def _real_location(folder: str) -> str | None:
    """Where `folder` (`C:/a/b`, or `S:` for a whole drive) really is, or None when that is the
    same place or cannot be told."""
    asked = folder + "/" if folder.endswith(":") else folder
    try:
        real = os.path.realpath(asked)
    except (OSError, ValueError):
        return None
    if real.startswith("\\\\?\\UNC\\"):
        real = "\\\\" + real[8:]
    elif real.startswith("\\\\?\\"):
        real = real[4:]
    real = real.replace("\\", "/").rstrip("/")
    return None if real.lower() == folder.lower() else real


def _places(pattern: str) -> list[tuple[str, str]]:
    """`(folder, rest)` splits of a pattern that starts at a place on a local drive: the folder
    before its first wildcard, and for `C:/work*` also `C:/work` itself."""
    if pattern.startswith("re:"):
        return []
    text = pattern.replace("\\", "/")
    if text.startswith("//?/") and text[5:6] == ":":
        text = text[4:]
    if len(text) < 2 or text[1] != ":" or not text[0].isalpha():
        return []  # a name, a share, or a relative pattern
    first = next((i for i, c in enumerate(text) if c in _WILDCARDS), len(text))
    cuts = {first} if first == len(text) or text[first] == "*" else set()
    cuts.add(text.rfind("/", 0, first))
    out: list[tuple[str, str]] = []
    for cut in sorted(cuts):
        folder = text[: max(cut, 0)].rstrip("/")
        if len(folder) >= 2:
            out.append((folder, text[len(folder) :]))
    return out


def with_real_locations(patterns: Iterable[str]) -> list[str]:
    """`patterns`, followed by the real location of every entry that is reached another way
    (through a junction, a symlink, a `subst` drive or a short name). Only ever adds."""
    out = list(patterns)
    seen = {p.lower() for p in out}
    remote: dict[str, bool] = {}
    for pattern in tuple(out):
        for folder, rest in _places(pattern):
            drive = folder[:2].upper()
            if drive not in remote:
                remote[drive] = _is_remote_drive(drive)
            if remote[drive]:
                continue  # asking a server that is gone can take a minute
            real = _real_location(folder)
            if real is None:
                continue
            # `[` is legal in a folder name and special in a pattern
            added = real.replace("[", "[[]") + rest
            if added.lower() not in seen:
                seen.add(added.lower())
                out.append(added)
    return out


class CurrentPatterns:
    """The list with its real locations as they are now, for a check that runs once per file: a
    junction made after the list was loaded counts too."""

    def __init__(self, patterns: Sequence[str]) -> None:
        self._written = tuple(patterns)
        self._until = 0.0
        self._current: tuple[str, ...] = self._written
        self._has_places = any(_places(p) for p in self._written)

    def fresh(self) -> tuple[str, ...]:
        if self._has_places:
            start = time.monotonic()
            current = tuple(with_real_locations(self._written))
            end = time.monotonic()
            self._current = current
            self._until = end + min(_MAX_AGE_S, _AGE_PER_COST * (end - start))
        return self._current

    def recent(self) -> tuple[str, ...]:
        if self._has_places and time.monotonic() >= self._until:
            return self.fresh()
        return self._current
