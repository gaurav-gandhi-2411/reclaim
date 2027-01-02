from __future__ import annotations

# ADR-0058 addendum: an exclusion written as a folder path covers the folder it leads to, not only
# the spelling in the list. `C:/work/*` where `C:/work` is a junction to `D:/projects` also has to
# cover `D:/projects`, because that is the path a scan of D: meets.
#
# Every entry that names a place gets its real location appended as one more pattern. Finding it
# opens the named folder to ask Windows where it is; nothing is listed and nothing in it is read.
# Entries that are only a name (`*proj*`) or a `re:` pattern name no place and are left alone.
import ctypes
import functools
import os
import sys
import time
import unicodedata
from collections.abc import Iterable, Sequence

_WILDCARDS = "*?["
_DRIVE_REMOTE = 4
# The locations are looked up again after 20 times what the last lookup cost, but after
# `_MAX_AGE_S` at the latest while one lookup costs less than that. So their share of a run is
# under 5% when a lookup costs under 0.05 s (6 ms for 16 entries on D:, 2 Jan 2027), and up to
# cost / (cost + 1 s) between 0.05 s and 1 s: 17% at 0.2 s, 44% at 0.8 s (rev-ex10 M3). That is
# chosen: a junction on the list pointed elsewhere during a clean is protected within a second.
# A slow lookup makes a clean slower, and the time limit then stops it and the next run goes on.
# Above 1 s a lookup waits for something gone (a dead server): then 20 times the cost, about 5%.
_AGE_PER_COST = 20.0
_MAX_AGE_S = 1.0
_MAX_STEPS = 32  # of a link that leads to a link; Windows itself stops at 63


def is_remote_drive(drive: str) -> bool:
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == _DRIVE_REMOTE)


def _real_locations(folder: str) -> list[str]:
    """Where `folder` (`C:/a/b`, or `S:` for a whole drive) really is; empty when that is the same
    place or cannot be told. A name with an accent is tried in both ways Windows can store it."""
    out: list[str] = []
    for form in dict.fromkeys(
        (folder, unicodedata.normalize("NFC", folder), unicodedata.normalize("NFD", folder))
    ):
        # The extended form, or a junction at a path over 260 characters is not followed.
        asked = "\\\\?\\" + os.path.normpath(form + "/" if form.endswith(":") else form)
        try:
            real = os.path.realpath(asked)
        except (OSError, ValueError):
            continue
        if real.startswith("\\\\?\\UNC\\"):
            real = "\\\\" + real[8:]
        elif real.startswith("\\\\?\\"):
            real = real[4:]
        real = real.replace("\\", "/").rstrip("/")
        if real.lower() != form.lower():
            out.append(real)
            out += _steps(form)
    return out


def real_locations(folder: str) -> list[str]:
    """`_real_locations` for a folder the user is about to exclude (ADR-0059)."""
    return _real_locations(folder)


def leads_to_network(folder: str) -> bool:
    """Whether a link on the way to `folder` leads to a share or a network drive, found by reading
    the links only: a server that is gone is not asked."""
    return any(p.startswith("//") or is_remote_drive(p[:2]) for p in _steps(folder))


def _steps(folder: str) -> list[str]:
    """The places between `folder` and its real location, when a link leads to a link. Removing one
    of them would end the exclusion as surely as removing the first."""
    out: list[str] = []
    current = folder
    for _ in range(_MAX_STEPS):
        parts = current.split("/")
        for n in range(2, len(parts) + 1):
            link = "\\\\?\\" + "\\".join(parts[:n])
            try:
                if not (os.path.isjunction(link) or os.path.islink(link)):  # noqa: PTH114
                    continue
                target = os.path.join(os.path.dirname(link), os.readlink(link))  # noqa: PTH115, PTH118, PTH120
            except (OSError, ValueError):
                return out
            target = os.path.normpath(target).removeprefix("\\\\?\\").replace("\\", "/")
            if target.lower().startswith(("volume{", "globalroot/")):
                return out  # a disk of this PC mounted in a folder (rev-ex10 L2): not a share
            if target[1:2] != ":":  # a share
                return [*out, "//" + target.removeprefix("UNC/").lstrip("/")]
            current = "/".join([target.rstrip("/"), *parts[n:]])
            out.append(current)
            if is_remote_drive(target[:2]):
                return out  # not asked again: a server that is gone can take a minute
            break
        else:
            return out
    return out


def _is_one_letter(text: str) -> bool:
    """Whether `[text]` stands for that one letter of a name: a wildcard taken literally, or a
    `;`, `,`, `%` or unusual space as it is written for a folder added in Settings."""
    odd_space = text != " " and text.isspace()
    return len(text) == 1 and (text in _WILDCARDS or text in ";,%" or odd_space)


@functools.lru_cache(maxsize=16_384)
def _places(pattern: str) -> list[tuple[str, str]]:
    """`(folder, rest)` splits of a pattern that starts at a place on a local drive: the folder
    before its first wildcard, and for `C:/work*` also `C:/work` itself. `[[]` in a pattern is
    the letter `[`."""
    if pattern.startswith("re:"):
        return []
    text = pattern.replace("\\", "/")
    if text.startswith("//?/") and text[5:6] == ":":
        text = text[4:]
    if len(text) < 2 or text[1] != ":" or not text[0].isalpha():
        return []  # a name, a share, or a relative pattern
    literal = ""
    at = slash = slash_literal = 0
    while at < len(text):
        if text[at] in _WILDCARDS:
            if text[at] != "[" or text[at + 2 : at + 3] != "]" or not _is_one_letter(text[at + 1]):
                break
            literal += text[at + 1]
            at += 3
            continue
        if text[at] == "/":
            slash, slash_literal = at, len(literal)
        literal += text[at]
        at += 1
    out: list[tuple[str, str]] = []
    if slash:
        out.append((literal[:slash_literal].rstrip("/"), text[slash:]))
    if at == len(text):
        out.append((literal.rstrip("/"), "/" if literal.endswith("/") else ""))
    elif text[at] == "*" and not literal.endswith("/"):
        # the `*` of `C:/work*` is empty for the folder itself, or starts below it
        out += [(literal, text[at + 1 :]), (literal, "/" + text[at:])]
    return [(folder, rest) for folder, rest in out if len(folder) >= 2]


def with_real_locations(patterns: Iterable[str]) -> list[str]:
    """`patterns`, followed by the real location of every entry that is reached another way
    (through a junction, a symlink, a `subst` drive or a short name). Only ever adds."""
    out = list(patterns)
    seen = {p.lower() for p in out}
    remote: dict[str, bool] = {}
    known: dict[str, list[str]] = {}
    for pattern in tuple(out):
        for folder, rest in _places(pattern):
            drive = folder[:2].upper()
            if drive not in remote:
                remote[drive] = is_remote_drive(drive)
            if remote[drive]:
                continue  # asking a server that is gone can take a minute
            if folder not in known:
                known[folder] = _real_locations(folder)
            for real in known[folder]:
                # `[` is legal in a folder name and special in a pattern
                added = real.replace("[", "[[]") + (rest or ("/" if real.endswith(":") else ""))
                if added.lower() not in seen:
                    seen.add(added.lower())
                    out.append(added)
    return out


def place_below(folder: str, patterns: Iterable[str]) -> str | None:
    """The first pattern that names a place inside `folder` (POSIX text), found without looking at
    the disk: for a folder that a tool empties as a whole."""
    prefix = folder.rstrip("/").lower() + "/"
    for pattern in patterns:
        if any((place + "/").lower().startswith(prefix) for place, _ in _places(pattern)):
            return pattern
    return None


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
            wait = _AGE_PER_COST * (end - start)
            # A lookup that takes over a second waits for something that is gone (a link to a
            # dead server): asking again every second would stop the program.
            self._until = end + (wait if end - start > _MAX_AGE_S else min(_MAX_AGE_S, wait))
        return self._current

    def recent(self) -> tuple[str, ...]:
        if self._has_places and time.monotonic() >= self._until:
            return self.fresh()
        return self._current
