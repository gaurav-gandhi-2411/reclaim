from __future__ import annotations

import contextlib
import fnmatch
import functools
import os
import re
import socket
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from reclaim.config import AgentArtifactsConfig, Config, written_exclusion_patterns
from reclaim.exclusion_guard import require_exclusions
from reclaim.exclusion_locations import CurrentPatterns, is_remote_drive, place_below
from reclaim.models import FileRecord, SafetyResult, Verdict

REASON_PROTECTED_SYSTEM_ROOT = "PROTECTED_SYSTEM_ROOT"
REASON_IN_GIT_REPOSITORY = "IN_GIT_REPOSITORY"
REASON_GIT_NODE_MODULES_DIRTY = "GIT_REPO_NODE_MODULES_DIRTY"
REASON_DEV_ARTIFACTS_NODE_MODULES_EXEMPT = "DEV_ARTIFACTS_NODE_MODULES_EXEMPT"
REASON_PROTECTED_EXTENSION = "PROTECTED_EXTENSION"
REASON_SSH_DIRECTORY = "SSH_DIRECTORY"
REASON_DATABASE_FILE = "DATABASE_FILE"
REASON_VM_IMAGE = "VM_IMAGE"
REASON_DOCKER_WSL_ROOT = "DOCKER_WSL_DATA_ROOT"
REASON_CLOUD_PLACEHOLDER = "CLOUD_PLACEHOLDER"
REASON_USER_DENY_LIST = "USER_DENY_LIST"
REASON_USER_EXCLUSION = "USER_EXCLUSION"
REASON_FINANCE_LEGAL_DOCUMENT = "FINANCE_LEGAL_DOCUMENT"
REASON_USER_ALLOW_LIST_OVERRIDE = "USER_ALLOW_LIST_OVERRIDE"
REASON_USER_ALLOW_LIST = "USER_ALLOW_LIST"
REASON_DEFAULT_ELIGIBLE = "DEFAULT_ELIGIBLE"
REASON_UNC_NETWORK_PATH = "UNC_NETWORK_PATH"

# (reason_code, rationale) pair carried through when a built-in deny check is skipped by
# an exemption, so the eventual ELIGIBLE result still explains *why* rather than falling
# back to the generic default-eligible rationale.
_Exemption = tuple[str, str]


def _strip_local_extended_length_prefix(path: Path) -> Path:
    r"""Strips a leading `\\?\` extended-length-path prefix off a normal LOCAL drive-letter path
    (`\\?\C:\Windows\...` -> `C:\Windows\...`) so pattern matching sees the same string whether or
    not a caller's path happens to carry D12's MAX_PATH-bypass prefix. Never called for a UNC
    path (`_is_unc_network_path` is checked ahead of every pattern-based list, so a `\\?\UNC\...`
    path is denied before it would reach here) -- `path.drive` is used, not `str.removeprefix`,
    for the same "reparse the drive segment structurally, not by string luck" reasoning as
    `_is_unc_network_path`.
    """
    drive = path.drive
    if drive.lower().startswith("\\\\?\\") and not drive.lower().startswith("\\\\?\\unc\\"):
        return Path(str(path)[4:])
    return path


class _CompiledPattern(NamedTuple):
    """One user deny/exclusion pattern prepared once. A subtree walk matches millions of entries
    against a handful of patterns; re-deriving the pattern per entry was ~80% of the warm-up
    (measured: 7.3M `_pattern_matches` calls, ~358 s of a 574 s candidates warm-up)."""

    # `re:` pattern: searched case-insensitively in the case-kept path
    regex: re.Pattern[str] | None
    # `*lit*` glob whose `lit` has no wildcard: substring test on the folded path
    literal: str | None
    # any other glob: fnmatch's own translation, matched against the folded path
    glob: re.Pattern[str] | None


def _fold(text: str) -> str:
    # Exactly what the old `fnmatch.fnmatch(candidate.lower(), pattern.lower())` compared: fnmatch
    # applies `os.path.normcase` to both sides (on Windows: lowercase again and `/` -> `\`).
    return os.path.normcase(text.lower())


# Larger than any list: one entry over the size makes every match compile the whole list again.
@functools.lru_cache(maxsize=16_384)
def _compile_pattern(pattern: str) -> _CompiledPattern:
    if pattern.startswith("re:"):
        return _CompiledPattern(re.compile(pattern[3:], flags=re.IGNORECASE), None, None)
    folded = os.path.normcase(pattern.lower())
    inner = folded[1:-1]
    is_substring_glob = folded[:1] == "*" and folded[-1:] == "*" and len(folded) >= 2
    if is_substring_glob and not any(c in inner for c in "*?["):
        # `*lit*` == `(?s:.*lit.*)\Z`: it matches exactly when `lit` occurs anywhere in the text.
        return _CompiledPattern(None, inner, None)
    # `fnmatch.fnmatch` is `fnmatchcase(normcase(name), normcase(pat))`, i.e.
    # `re.compile(translate(pat)).match`.
    return _CompiledPattern(None, None, re.compile(fnmatch.translate(folded)))


def _strip_candidate(path: Path) -> str:
    return _strip_local_extended_length_prefix(path).as_posix()


def _first_hit(patterns: Sequence[str], text: str, other: str | None = None) -> str | None:
    """First of `patterns`, in order, that matches `text` (or, for the same pattern, `other`).
    Patterns are compiled lazily, one by one, so a malformed later pattern still only raises when
    it is actually reached -- as before."""
    if other == text:
        other = None  # identical text gives an identical (already false) answer
    folded: str | None = None
    other_folded: str | None = None
    for pattern in patterns:
        compiled = _compile_pattern(pattern)
        if compiled.regex is not None:
            if compiled.regex.search(text) is not None:
                return pattern
            if other is not None and compiled.regex.search(other) is not None:
                return pattern
            continue
        if folded is None:
            folded = _fold(text)
            other_folded = _fold(other) if other is not None else None
        if compiled.literal is not None:
            if compiled.literal in folded:
                return pattern
            if other_folded is not None and compiled.literal in other_folded:
                return pattern
        else:
            assert compiled.glob is not None  # noqa: S101 -- one of the three fields is always set
            if compiled.glob.match(folded) is not None:
                return pattern
            if other_folded is not None and compiled.glob.match(other_folded) is not None:
                return pattern
    return None


def _first_hit_any_form(patterns: Sequence[str], text: str, other: str | None = None) -> str | None:
    """`_first_hit`, and for text outside ASCII also with both sides in composed form: NTFS keeps
    a name exactly as it was created, so an excluded "caf\u00e9" can be stored as "cafe" plus a
    combining accent. Only ever adds a match."""
    hit = _first_hit(patterns, text, other)
    if hit is not None or text.isascii():
        return hit
    composed = unicodedata.normalize("NFC", text)
    composed_other = None if other is None else unicodedata.normalize("NFC", other)
    for pattern in patterns:
        form = _composed_pattern(pattern)
        if form is None or (form == pattern and composed == text):
            continue  # the same question as above
        if _first_hit((form,), composed, composed_other) is not None:
            return pattern
    return None


@functools.lru_cache(maxsize=16_384)
def _composed_pattern(pattern: str) -> str | None:
    """The pattern in composed form; None when that is no longer a valid pattern (composing can
    turn a character range around)."""
    form = unicodedata.normalize("NFC", pattern)
    if form == pattern:
        return form
    try:
        _compile_pattern(form)
    except re.error:
        return None
    return form


def _pattern_matches(path: Path, pattern: str) -> bool:
    return _first_hit_any_form((pattern,), _strip_candidate(path)) is not None


def _any_pattern_matches(path: Path, patterns: Sequence[str]) -> bool:
    return _first_hit_any_form(tuple(patterns), _strip_candidate(path)) is not None


def first_matching_pattern(
    path: Path | str, patterns: Sequence[str], *, is_dir: bool = False
) -> str | None:
    """The first of `patterns` (user deny/exclusion globs or `re:` regexes) that `path` matches,
    else None. For a directory the trailing-slash form is tried too, so a `*/proj/*` glob also
    matches the directory `proj` itself -- deleting a directory deletes everything under it.
    Pure string matching, no I/O: shared by the generic pipeline, the executor's last-line check
    and the regenerable tier (ADR-0039)."""
    base = Path(path)
    # Joined as text: `Path("x/")` drops the slash again, so `*/proj/*` never matched `proj`.
    text = _strip_candidate(base)
    hit = _first_hit_any_form(tuple(patterns), text, text + "/" if is_dir else None)
    if hit is None and isinstance(patterns, RootedPatterns):
        real = patterns.real_spelling(text)
        if real is not None:
            hit = _first_hit_any_form(tuple(patterns), real, real + "/" if is_dir else None)
    return hit


def _folder_above_exclusion(path: Path, patterns: Sequence[str]) -> str | None:
    """The pattern that a folder above `path` matches. A folder excluded by its plain path, without
    `/*`, matches itself only; the scan does not enter it, so whatever is in it is excluded."""
    for folder in path.parents:
        hit = first_matching_pattern(folder, patterns, is_dir=True)
        if hit is not None:
            return hit
    return None


class RootedPatterns(tuple[str, ...]):
    """Exclusion patterns for one walk, whose root may be written another way than the patterns
    name it: through a junction, a `subst` drive or a short path. Passed around like any other
    patterns; the functions of this module then also ask about the path's real spelling. (A copy
    made with `tuple()` loses that.) The root must be absolute."""

    typed: str
    real: str

    @classmethod
    def for_root(cls, patterns: Sequence[str], root: Path) -> Sequence[str]:
        """`patterns` unchanged when `root` is already its own real path."""
        typed = _plain_posix(root.as_posix()).rstrip("/")
        real = _real_path_text(_io_path(str(root))).replace("\\", "/").rstrip("/")
        if typed.lower() == real.lower():
            return patterns
        rooted = cls(patterns)
        rooted.typed = typed
        rooted.real = real
        return rooted

    def real_spelling(self, posix_path: str) -> str | None:
        if posix_path == self.typed or posix_path.startswith(self.typed + "/"):
            return self.real + posix_path[len(self.typed) :]
        return None


def root_exclusion(root: Path, patterns: Sequence[str]) -> tuple[str | None, Sequence[str]]:
    """For code about to list a folder it was given: `(hit, patterns)`, where `hit` is the pattern
    that excludes `root`, or a folder above it, as written or as it really is, and `patterns`
    also recognise the real
    path of everything below it. The text is matched before the real path is looked up."""
    hit = first_matching_pattern(root, patterns, is_dir=True)
    if hit is None:
        hit = _folder_above_exclusion(root, patterns)
    if hit is not None:
        return hit, patterns
    rooted = RootedPatterns.for_root(patterns, root)
    hit = first_matching_pattern(root, rooted, is_dir=True)
    if hit is None and isinstance(rooted, RootedPatterns):
        hit = _folder_above_exclusion(Path(rooted.real), patterns)
    return hit, rooted


class RealFolders:
    """Whether a folder known only by a stored path (an index row) is excluded where it really is.
    A scan of a junction stores paths through that junction, and an exclusion added later may name
    the target. Works down from the drive and stops at the first excluded folder, so nothing in an
    excluded folder is touched; one metadata call per distinct folder, remembered."""

    def __init__(self, patterns: Sequence[str]) -> None:
        self._patterns = tuple(patterns)
        self._real: dict[str, str | None] = {}  # None: excluded
        self._remote: dict[str, bool] = {}

    def excluded(self, posix_folder: str) -> bool:
        return self._locate(posix_folder) is None

    def excluded_file(self, posix_path: str) -> bool:
        """The same for a file: its folder, then its own name in the real folder."""
        folder, _, name = posix_path.rpartition("/")
        real = self._locate(folder)
        return real is None or (
            first_matching_pattern(f"{real}/{name}", self._patterns) is not None
        )

    def _locate(self, folder: str) -> str | None:
        folder = _plain_posix(folder)
        pending: list[str] = []
        current = folder
        while current not in self._real:
            pending.append(current)
            parent = current.rpartition("/")[0]
            if not parent.strip("/"):
                break
            current = parent
        for path in reversed(pending):
            self._real[path] = self._locate_one(path)
        return self._real[folder]

    def _locate_one(self, path: str) -> str | None:
        if directory_is_excluded(path, self._patterns):
            return None
        parent, _, name = path.rpartition("/")
        if path.startswith("//") or not name or path[1:2] != ":":
            return path  # a share: matched by its network path only (ADR-0058); or not a path
        drive = path[:2]
        if drive not in self._remote:
            self._remote[drive] = is_remote_drive(drive)
        if self._remote[drive]:  # a server that is gone: each question can take a minute
            return path if not parent or self._real[parent] is not None else None
        if not parent:  # `S:` may stand for a folder
            place = path + "/"
        else:
            above = self._real[parent]
            if above is None:
                return None
            place = f"{above}/{name}"
            if directory_is_excluded(place, self._patterns):
                return None
            io = _io_path(place)
            try:
                if not (os.path.isjunction(io) or os.path.islink(io)):  # noqa: PTH114
                    return place
            except (OSError, ValueError):
                return place
            if _junction_text_hit(io, self._patterns) is not None:
                return None  # said by the link itself: the target is not looked at
        try:
            real = _real_path_text(_io_path(place)).replace("\\", "/").rstrip("/")
        except (OSError, ValueError):
            return place.rstrip("/")
        return None if directory_is_excluded(real, self._patterns) else real


def _posix(path: str) -> str:
    return _plain_posix(path.replace("\\", "/"))


def _plain_posix(posix_path: str) -> str:
    if not posix_path.startswith("//?/"):
        return posix_path
    return "//" + posix_path[8:] if posix_path[4:8].upper() == "UNC/" else posix_path[4:]


_LOCAL_HOSTS = frozenset({"localhost", "::1", "0.0.0.0"})  # noqa: S104 -- compared, not bound


def is_share_of_this_pc(posix_path: str) -> bool:
    """`//localhost/C$/x` and the like: a folder of this PC under a network name. An IPv6 address
    written as a name counts as this PC whatever it is: too rare to be worth telling apart. A
    name the hosts file gives this PC is not recognised."""
    plain = _plain_posix(posix_path)
    if not plain.startswith("//"):
        return False
    host = plain[2:].partition("/")[0].partition("@")[0].lower()
    names = {os.environ.get("COMPUTERNAME", "").lower(), socket.gethostname().lower()}
    if host.endswith(".ipv6-literal.net"):
        return True
    if host in _LOCAL_HOSTS or host.startswith("127.") or host.partition(".")[0] in names - {""}:
        return True
    try:
        return host in socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return False


def only_name_patterns(patterns: Sequence[str]) -> bool:
    """True when every pattern is a plain `*name*`, which holds however a path is written."""
    return all(_one_component_only(p) for p in patterns)


def directory_is_excluded(posix_path: str, patterns: Sequence[str]) -> bool:
    """`first_matching_pattern(path, patterns, is_dir=True) is not None` for an absolute POSIX
    path that is already text: no `Path` is built, because a scan asks this for every directory."""
    plain = _plain_posix(posix_path)
    if _first_hit_any_form(patterns, plain, plain + "/") is not None:
        return True
    if isinstance(patterns, RootedPatterns):
        real = patterns.real_spelling(plain)
        return real is not None and _first_hit_any_form(patterns, real, real + "/") is not None
    return False


def project_slug(path: Path | str) -> str:
    """Claude Code's project slug for a path; every non-alphanumeric becomes `-` (how `_` and `.`
    are mapped is not documented, so BOTH sides are normalised this way before comparing)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path)).casefold()


def slug_excluded(name: str, patterns: Sequence[str]) -> bool:
    """The exclusion globs against a Claude project slug: an excluded `my_proj` appears as
    `my-proj`, an excluded `*/work/proj/*` as `C--work-proj`. The patterns get the same rewrite
    (`re:` patterns too, see `_slug_regex`), and the slug is also tried with a trailing `-` (the
    slug of a directory has no trailing separator, a `/proj/*` glob needs one). Shared by the
    agent-artifact scratch rule and the growth code."""
    slug = project_slug(name)
    rewritten = _slug_patterns(tuple(patterns))
    return (
        first_matching_pattern(slug, rewritten) is not None
        or first_matching_pattern(slug + "-", rewritten) is not None
    )


# Regex text that keeps its meaning in the slug rewrite: groups, counted repeats, escapes such as
# `\d` or `\b`, character classes, and the operators. Any other punctuation is a literal that the
# slug turned into `-`.
_REGEX_TOKEN = re.compile(
    r"\(\?(?:P<\w+>|P=\w+\)|<?[=!]|[A-Za-z-]*:|[A-Za-z-]+\)|>)"
    r"|\{\d*,?\d*\}"
    r"|\\[A-Za-z0-9]"
    r"|\[\^?\]?(?:\\.|[^\]\\])*\]"
    r"|\\."
    r"|.",
    re.DOTALL,
)


def _slug_regex(pattern: str) -> str:
    """A `re:` pattern rewritten to match slugs (`re:secret_proj` -> `secret-proj`)."""
    out: list[str] = []
    for part in _REGEX_TOKEN.findall(pattern):
        if len(part) > 1 and part[0] == "[":
            # a positive class that lists punctuation (`[\\/]`, `[ _.]`) must accept the `-` too
            lists_punctuation = re.search(r"\\[^A-Za-z0-9]|[^\w\\^-]|_", part[1:-1]) is not None
            out.append(part[:-1] + r"\-]" if lists_punctuation and part[1] != "^" else part)
        elif (len(part) == 2 and part[0] == "\\" and not part[1].isalnum()) or (
            len(part) == 1 and not part.isalnum() and part not in ".^$*+?|()"
        ):
            out.append("-")
        else:
            out.append(part)
    return "".join(out)


@functools.lru_cache(maxsize=64)
def _slug_patterns(patterns: tuple[str, ...]) -> tuple[str, ...]:
    out: list[str] = []
    for pattern in patterns:
        # A folder name can be stored composed or decomposed ("e" plus an accent): the two give
        # different slugs, so the pattern is tried as both, and as written (some letters exist
        # as one code point that neither form keeps).
        forms = (pattern, *(unicodedata.normalize(f, pattern) for f in ("NFC", "NFD")))
        for form in dict.fromkeys(forms):
            if form.startswith("re:"):
                try:
                    out.append("re:" + re.compile(_slug_regex(form[3:])).pattern)
                except re.error:
                    out.append(form)  # as written: still catches a name without punctuation
            else:
                # `[[]` is a bracket in the folder's name, like one that opens or closes no set.
                sets = re.split(r"(\[!?\]?[^\]]*\])", form.lower())
                sets[::2] = [re.sub(r"[^a-z0-9*?]", "-", part) for part in sets[::2]]
                sets[1::2] = [
                    # `!` only means "not" after `[`
                    "-" if part == "[[]" else re.sub(r"[^a-z0-9*?\[\]!]|(?<!\[)!", "-", part)
                    for part in sets[1::2]
                ]
                out.append("".join(sets))
    return tuple(out)


UNREADABLE_PREFIX = "<unreadable directory: "

# Directories the full walk (see subtree_exclusion_match) may list through at least one
# junction before it stops and fails closed. A real pnpm node_modules (~1,000 packages, 4
# dependents, 10 directories each) needs ~40k; crafted junction meshes grow without bound.
_JUNCTION_WALK_BUDGET = 100_000
# Most path texts one directory is matched under (match_junction_targets): its own path plus one
# real target per junction above it. Real trees have 1-3; past 8 the walk fails closed rather
# than multiply the per-entry matching work on a pathological junction chain.
_MAX_PATH_ALIASES = 8


def _io_path(path: str) -> str:
    r"""The extended-length (`\\?\`) form of `path`, for I/O only, so a tree deeper than
    MAX_PATH can be listed while long-path support is off. Never used as match text.

    An absolute path is only normalised as a string: `os.path.abspath` calls GetFullPathNameW,
    which strips a trailing space or dot from the last component, so a root named `sp ` became
    a path that does not exist and the walk answered "nothing excluded" for it (#190 verifier
    pass 3). With the `\\?\` prefix the exact name is used."""
    if os.name != "nt" or path.startswith(("\\\\?\\", "//?/", "\\\\.\\", "//./")):
        return path
    # relative / drive-relative input needs the (per-drive) cwd, so abspath only there
    full = (
        os.path.normpath(path)
        if os.path.isabs(path)  # noqa: PTH117 -- str in, str out
        else os.path.abspath(path)  # noqa: PTH100
    )
    if full.startswith(("\\\\", "//")):
        return "\\\\?\\UNC\\" + full.lstrip("\\/")
    return "\\\\?\\" + full


def subtree_exclusion_match(
    root: Path | str,
    patterns: Sequence[str],
    *,
    match_junction_targets: bool = False,
    tick: Callable[[], None] | None = None,
    known_as: Sequence[str] = (),
) -> str | None:
    """First pattern matched by `root` or by ANY entry (file or directory, by full path) beneath
    it, else None. Name-only `os.scandir` walk (no stat). Used before deleting a whole directory:
    a directory that merely CONTAINS an excluded tree (e.g. `%TEMP%/claude` holding
    `.../C--Users-...-<project>`) must not be deleted wholesale. No patterns -> no walk.

    FAILS CLOSED: a directory below `root` that cannot be listed completely (access denied,
    vanished mid-walk, an error while iterating, an entry whose type cannot be read) may hold an
    excluded tree, so the walk stops and returns `"<unreadable directory: <path>>"`, which every
    caller treats like a match (protected, not offered). Until 2026-10 such directories were
    skipped and the walk could answer "nothing excluded" for a tree it had not seen (found by
    the #187 data-safety verifier). Only a missing ROOT, or a root that is a file, still returns
    None: nothing beneath it. Listing goes through the extended-length form of each path, so
    trees deeper than MAX_PATH are seen (they were silently invisible); the match text is
    unchanged.

    Junctions, two modes (#190 verifier passes 3-6):
    - Every pattern of the form `*lit*` with no wildcard and no separator in `lit` (the
      `[exclusions] project_names` form): such a pattern can only match inside ONE path
      component, and every component name is listed at its real place, so each tree is walked
      once. A junction leading outside every covered tree is descended and its target becomes
      covered; one leading into a covered tree is not (its content is, or will be, listed at
      its real place; if that place cannot be listed the walk fails closed); a dangling one has
      nothing beneath it. Linear, every cycle ends.
    - Any other pattern (a glob wildcard or `?`/`[...]` can span separators, a separator, any
      regex) can name content only through a junction's own text, and content behind a
      junction INTO the candidate is deleted with it at its real place (pnpm). So every
      junction is descended as before; only a junction whose target is already on the current
      walk path is cut (a cycle: its repeat-lap text, which the old walk only reached by
      looping until MAX_PATH, is the one thing lost; a junction back to the root still gets
      its first lap). Directories listed through a junction
      count against `_JUNCTION_WALK_BUDGET`; past it the walk fails closed
      (`too many junctions`) instead of running for minutes.

    The match text of an entry is its directory's prefix (`_child_text_prefix`, from pathlib once
    per directory) + its name, instead of re-parsing every entry's path with `pathlib` (identical
    text; pinned against the previous implementation by `tests/test_safety_exclusion_matching.py`).
    The traversal order and the per-entry pattern order are unchanged, so the pattern reported
    for a tree with several matches is the same one as before. There is deliberately NO subtree
    pruning: an excluded name can sit anywhere below a directory whose own path says nothing
    (e.g. a package named like an excluded project inside `node_modules`), so skipping a subtree
    cannot be proven safe for the `*name*` patterns this is used with.

    A junction whose TARGET matches is a match in every mode, and is not descended (ADR-0058:
    nothing lists an excluded folder; deleting the junction would have been harmless, but the walk
    that checks it was not).

    `match_junction_targets` (default off): below a junction, also match the content under the
    target's real text, not only under the junction's own path text (a user pattern may name
    either). A tool that reads through junctions (git lists a junction's content as the
    repository's own) reads the target project even when no name under the junction path matches.
    Used by the scanner's "no git inside an excluded project" check. This mode matches a superset
    of the default mode.

    `tick` is called once per directory; it may raise to abandon the walk (the caller's time
    limit). An abandoned walk has no answer, so nothing may be deleted on the strength of it.

    `known_as`: match the tree under these paths and never under its own, for a folder that is kept
    somewhere else for a while (the vault). Links in it are matched by name only and never gone
    through: deleting the copy removes the link, and what it leads to is not in the copy."""
    if not patterns:
        return None
    ordered = tuple(patterns)
    if known_as:
        hits = (_first_hit_any_form(ordered, name, name + "/") for name in known_as)
        hit = next(filter(None, hits), None)
        if hit is None and _is_link(_io_path(str(root))):
            return None
    else:
        hit = first_matching_pattern(root, patterns, is_dir=True)
    if hit is not None:
        return hit
    root_text = str(root)
    root_texts: tuple[str, ...] = tuple(known_as) or (root_text,)
    if isinstance(patterns, RootedPatterns) and not known_as:
        real_root = patterns.real_spelling(_strip_candidate(Path(root_text)))
        if real_root is not None:
            # every entry is matched under both; `D:` alone would read as "the current
            # folder of D:"
            real_root = real_root + "/" if real_root.endswith(":") else real_root
            root_texts = (root_text, real_root)
    root_io = _io_path(root_text)
    try:
        # From the exact (\\?\) form: Win32 parsing of the plain form strips a trailing
        # space/dot and could name a sibling (#190 verifier pass 4).
        root_real = _real_path(root_io)
    except OSError:  # e.g. an invalid reparse point: never let the walk raise
        root_real = os.path.normcase(os.path.normpath(root_text))
    cover_once = all(_one_component_only(p) for p in ordered)
    covered_set = {root_real}
    # (texts, io, real, entered): texts = the path texts the directory is matched under (one,
    # except in match_junction_targets mode below a junction); entered = the junction targets on
    # this walk path (the full mode's cycle guard; unused by cover-once). The root is
    # deliberately NOT in it: a junction back to the root gets its one lap, as one to any
    # directory below it does, because that lap's text names real content inside the candidate
    # (#190 verifier pass 7).
    stack: list[tuple[tuple[str, ...], str, str, frozenset[str]]] = [
        (root_texts, root_io, root_real, frozenset())
    ]
    budget = _JUNCTION_WALK_BUDGET
    # The rest of the tree is still walked after an unreadable directory, so a real match
    # elsewhere is reported as itself; the marker is returned only when nothing else matched.
    unreadable: str | None = None
    while stack:
        texts, current_io, current_real, entered = stack.pop()
        if tick is not None:
            tick()
        current = texts[0]
        if not cover_once and entered:  # listed through a junction
            budget -= 1
            if budget < 0:
                unreadable = unreadable or f"{UNREADABLE_PREFIX}{current} (too many junctions)>"
                continue
        prefixes = [_child_text_prefix(t) for t in texts]
        try:
            with os.scandir(current_io) as it:
                for entry in it:
                    unknown_type: OSError | None = None
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError as exc:  # its name is still matched first
                        is_dir, unknown_type = True, exc
                    for prefix in prefixes:
                        text = prefix + entry.name
                        # also as `name/`: `*/name/*` protects an empty folder `name` too
                        hit = _first_hit_any_form(ordered, text, f"{text}/" if is_dir else None)
                        if hit is not None:
                            return hit
                    if unknown_type is not None:
                        raise unknown_type  # fails closed below
                    if not is_dir:
                        # A symlink to a folder is not a directory to scandir. It is not gone
                        # through, but it can carry an exclusion as a junction does.
                        if entry.is_symlink() and not known_as:
                            links = [prefix + entry.name for prefix in prefixes]
                            hit = _junction_text_hit(entry.path, ordered) or _junction_carries(
                                entry.path, links, ordered
                            )
                            if hit is not None:
                                return hit
                        continue
                    child_texts = [os.path.join(t, entry.name) for t in texts]  # noqa: PTH118
                    child_io = os.path.join(current_io, entry.name)  # noqa: PTH118
                    child_entered = entered
                    if entry.is_junction():
                        if known_as:
                            continue
                        # Where it leads is matched as text first: a junction into an excluded
                        # folder is a match, and nothing behind it is looked at (ADR-0058).
                        # So is one that an exclusion is written through, or that leads to a
                        # folder above an excluded one: it is not gone through to find that out.
                        hit = _junction_text_hit(entry.path, ordered) or _junction_carries(
                            entry.path, child_texts, ordered
                        )
                        if hit is not None:
                            return hit
                        try:
                            os.stat(entry.path)  # noqa: PTH116 -- the extended-length str scandir gave
                        except (FileNotFoundError, NotADirectoryError):
                            continue  # dangling: nothing beneath it, deleting it removes a link
                        except OSError:
                            pass  # unknown: try to walk it, so listing it fails closed below
                        try:
                            child_real = _real_path(entry.path)
                            target_text = _real_path_text(entry.path)
                        except OSError:
                            unreadable = unreadable or f"{UNREADABLE_PREFIX}{child_texts[0]}>"
                            continue
                        # The target as it really is, also as `target/` (a path-shaped
                        # `*/proj/*` needs the separator).
                        plain = _strip_candidate(Path(target_text))
                        hit = _first_hit_any_form(ordered, plain, plain + "/") or place_below(
                            _posix(plain), ordered
                        )
                        if hit is not None:
                            return hit
                        if match_junction_targets:
                            # From here on its content is matched under that real text AND the
                            # junction's own (a pattern may name either).
                            if target_text not in child_texts:
                                child_texts.append(target_text)
                            if len(child_texts) > _MAX_PATH_ALIASES:
                                unreadable = (
                                    unreadable
                                    or f"{UNREADABLE_PREFIX}{child_texts[0]} (too many aliases)>"
                                )
                                continue
                        if cover_once:
                            if _within(child_real, covered_set):
                                continue  # listed at its real place (or fails closed there)
                            covered_set.add(child_real)
                        else:
                            if child_real in entered:
                                continue  # a cycle on this walk path
                            child_entered = entered | {child_real}
                    else:
                        child_real = os.path.join(current_real, os.path.normcase(entry.name))  # noqa: PTH118
                        if cover_once and child_real in covered_set:
                            continue  # back into a covered tree (e.g. via a junction above it)
                    stack.append((tuple(child_texts), child_io, child_real, child_entered))
        except (FileNotFoundError, NotADirectoryError):
            # The ROOT missing or being a file (callers pass top-level temp/crash-dump FILES
            # too): nothing below it, its own path was already matched above, as before.
            if current == root_texts[0]:
                return None
            unreadable = unreadable or f"{UNREADABLE_PREFIX}{current}>"
        except OSError:
            unreadable = unreadable or f"{UNREADABLE_PREFIX}{current}>"
    return unreadable


def _link_target(path: str) -> str:
    """The stored target of a link as POSIX text; a relative one (symlinks only) is made whole."""
    target = os.readlink(path)  # noqa: PTH115 -- the extended-length str scandir gave
    if not os.path.splitdrive(target)[0]:  # `..\x`, or `\x` on the same drive
        whole = os.path.join(os.path.dirname(path), target)  # noqa: PTH118, PTH120
        target = os.path.normpath(whole)
    return _posix(target).rstrip("/")


def _is_link(path: str) -> bool:
    return os.path.isjunction(path) or os.path.islink(path)  # noqa: PTH114 -- the exact path


def _junction_text_hit(path: str, patterns: Sequence[str]) -> str | None:
    """The first pattern the junction's stored target matches; the target is not touched."""
    try:
        plain = _link_target(path)
    except OSError:
        return None  # the checks that follow fail closed
    return _first_hit_any_form(patterns, plain, plain + "/")


def _junction_carries(path: str, texts: Sequence[str], patterns: Sequence[str]) -> str | None:
    """For a deletion: the first pattern that is written through the junction `path` (known as
    `texts`) or names a place below its stored target. Nothing is looked at behind it."""
    places = [_posix(text) for text in texts]
    with contextlib.suppress(OSError):  # the checks that follow fail closed
        places.append(_link_target(path))
    return next(filter(None, (place_below(p, patterns) for p in places)), None)


def _one_component_only(pattern: str) -> bool:
    """True when `pattern` can only match inside a single path component: `*lit*` with no
    wildcard and no separator in `lit`. A glob `*`/`?`/`[...]` matches separators in fnmatch,
    so `*link*data*` spans directories (#190 verifier pass 6); regexes are never treated so."""
    if pattern.startswith("re:"):
        return False
    literal = _compile_pattern(pattern).literal
    return literal is not None and "/" not in literal and "\\" not in literal


def _within(real: str, roots: set[str]) -> bool:
    """`real` equals or lies under one of `roots` (all `_real_path` forms). Walks up `real`'s
    parents, O(depth), not O(len(roots)): 5,000 outside targets made the pairwise check
    quadratic (#190 verifier pass 5)."""
    while True:
        if real in roots:
            return True
        parent = os.path.dirname(real)  # noqa: PTH120 -- str in, str out
        if parent == real:
            return False
        real = parent


def _real_path(path: str) -> str:
    """`os.path.realpath`, without the extended-length prefix realpath keeps on `\\\\?\\` input,
    case-folded, so real paths from plain and prefixed inputs compare equal."""
    return os.path.normcase(_real_path_text(path))


def _real_path_text(path: str) -> str:
    """`_real_path` before case-folding: the text a pattern is matched against."""
    real = os.path.realpath(path)
    if real.startswith("\\\\?\\UNC\\"):
        real = "\\\\" + real[8:]
    elif real.startswith("\\\\?\\"):
        real = real[4:]
    return real


def real_path_text(path: str) -> str:
    """Where `path` really is, also past 260 characters."""
    return _real_path_text(_io_path(path))


def _child_text_prefix(directory: str) -> str:
    """The text `pathlib` gives a child of `directory`, minus the child's name. Taken from
    pathlib itself with a placeholder name (one `Path` per DIRECTORY, not per entry) because its
    normalisation is not plain concatenation: a root of `.` drops the leading `./` (children read
    `proj`, not `./proj`), a drive-relative `D:` keeps no slash (`D:proj`), an extended-length
    prefix is stripped. A verifier found the concatenation version diverging on exactly those
    roots; this one is the old text by construction."""
    probe = _strip_candidate(Path(os.path.join(directory, "x")))  # noqa: PTH118 -- same join scandir uses
    return probe[:-1]


_LONG_PATH_CHARS = 240  # Windows' limits are 248 for a folder and 260 for a file


def _also_resolved(path: Path) -> Path | None:
    """The other form of a path so long that `_canonical_path` asks for it in the extended form:
    `resolve()` follows no junction there, but it drops a trailing dot or space, as Windows does."""
    if len(str(path)) < _LONG_PATH_CHARS or _is_unc_network_path(path):
        return None
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _either_matches(written: Path, canonical: Path, patterns: Sequence[str]) -> bool:
    resolved = _also_resolved(written)
    return _any_pattern_matches(canonical, patterns) or (
        resolved is not None and _any_pattern_matches(resolved, patterns)
    )


def _canonical_path(path: Path) -> Path:
    r"""D13 second pass: resolves `path` to its OS-canonical real-path form BEFORE any
    pattern/UNC-form check, collapsing every "different string, same physical file" alias
    mechanism into the one form the rest of this module actually compares against a
    drive-letter-form pattern -- 8.3 short names (`C:\PROGRA~1` -> `C:\Program Files`),
    `subst`'d drive letters, NTFS junctions/symlinks a scan or a user-supplied custom path (e.g.
    `api.service._build_user_selected_candidate`) walks into, `net use`-mapped network drives
    that loop back to a local admin share, and cosmetic trailing dots/spaces Windows silently
    strips at the Win32 API layer. Collapses roughly six separate alias classes into one fix
    instead of a growing special-case list per alias form -- see the D13-second-pass block in
    `tests/test_safety.py` for the empirical proof of each case this closes.

    Skipped entirely (returns `path` unchanged, `resolve()` never called) when `path` is ALREADY
    in UNC network-share form: `_is_unc_network_path` already blanket-denies every UNC form
    wherever this function's result is checked, so resolving it here would only ever add real
    network I/O for zero safety benefit -- empirically confirmed to cost ~1.3s for a
    syntactically-valid but unreachable hostname, and unboundedly longer for a genuinely
    slow/unresponsive one, which this safety-critical path must never block on.

    `resolve()` (i.e. `resolve(strict=False)`, the default) is used deliberately: it never
    requires the full path to exist -- `path_is_protected_root` is documented as running against
    restore *destinations* that don't exist yet. Empirically confirmed: for a nonexistent tail
    appended to an existing (possibly `subst`/junction-aliased) prefix, `resolve()` still
    canonicalizes the existing prefix via a live OS call and appends the nonexistent remainder
    verbatim -- exactly the semantics this safety check needs. Also empirically confirmed that
    `resolve()` never raises `WinError 3`/`FileNotFoundError` for a path past the classic
    260-character MAX_PATH limit the way bare `os.stat`/`Path.exists()` do (D12's whole reason
    for existing) -- past that depth it silently falls back to non-verifying string
    normalization, the same safe non-raising shape it already has for a nonexistent tail, so this
    can never reintroduce D12's silently-dropped-subtree failure mode.

    Any other `OSError` `resolve()` raises (e.g. a drive letter that doesn't exist at all) is
    swallowed and `path` is returned unresolved -- this function's failure mode is "fall back to
    today's plain-pattern-match behavior for this one path", never "crash the safety evaluation"
    or "silently treat the path as unconditionally safe".

    Deliberately NOT applied to `_has_path_segment` checks (`.ssh`, `node_modules`) or extension
    checks in `_builtin_deny` -- a junction/symlink could equally alias into a `.ssh` directory,
    but closing that is a distinct, broader change to which checks canonicalize and is tracked as
    a documented follow-up, not silently expanded into this fix's scope (D13 is specifically
    about `protected_roots`/`docker_wsl_roots`/deny/allow pattern matching).
    """
    if _is_unc_network_path(path):
        return path
    try:
        if os.name == "nt" and path.is_absolute() and len(str(path)) >= _LONG_PATH_CHARS:
            # `resolve()` follows no junction past 260 characters unless asked in this form
            return Path(_real_path_text(_io_path(str(path))))
        return path.resolve()
    except OSError:
        return path


def _is_unc_network_path(path: Path) -> bool:
    r"""True for any path expressed in UNC network-share form (`\\host\share\...`), including
    the `\\?\UNC\host\share\...` extended-length form -- False for every drive-letter path,
    including one carrying the `\\?\` extended-length-path prefix (`\\?\C:\...`, D12's local
    MAX_PATH bypass, a completely different mechanism -- see `scanner.long_path`).

    D13: `DEFAULT_PROTECTED_ROOTS`/`DEFAULT_DOCKER_WSL_ROOTS` are entirely drive-letter-form glob
    patterns matched against `path.as_posix()` (`_pattern_matches`). A UNC administrative-share
    alias of the exact same file (`\\localhost\C$\Windows\...`, `\\127.0.0.1\C$\...`, or any other
    hostname alias for "this machine") produces a `.as_posix()` string (`//localhost/C$/...`)
    that never matches a `C:/Windows/*`-style pattern, even though it denotes the identical
    on-disk file -- so every pattern-based deny check silently passed it. `path.drive` is used
    (not `.as_posix()`/`str()`) because it isolates exactly the prefix that distinguishes "UNC
    share" from "drive letter" without needing to reparse separators by hand.
    """
    drive = path.drive.lower()
    if not drive.startswith("\\\\"):
        return False
    if drive.startswith("\\\\?\\"):
        # Extended-length prefix: only the `\\?\UNC\...` form is a real network share in its
        # long-path-safe spelling. `\\?\<drive-letter>:` (e.g. `\\?\C:`) is a normal local path
        # that merely opted into the length-limit bypass -- must NOT be treated as UNC.
        return drive.startswith("\\\\?\\unc\\")
    return True


def _has_path_segment(path: Path, segment: str) -> bool:
    segment_lower = segment.lower()
    return any(part.lower() == segment_lower for part in path.parts)


def _matched_finance_token(record: FileRecord, tokens: Sequence[str]) -> str | None:
    name = record.path.name.lower()
    for token in tokens:
        if token.lower() in name:
            return token
    return None


class SafetyValidator:
    """Deny-first gate. Runs before any file enters the candidate pipeline (spec principle 3).

    Precedence, highest wins: built-in deny > user deny-list > built-in review-only >
    user allow-list > default eligible. Nothing below built-in deny can ever override it,
    including the user allow-list.
    """

    def __init__(self, config: Config) -> None:
        self._safety = config.safety
        self._dev_artifacts_enabled = config.categories.dev_artifacts.enabled
        # ADR-0039: `[safety] deny` + one glob per `[exclusions] project_names` entry.
        written = written_exclusion_patterns(config)
        self._user_exclusions = CurrentPatterns(written)
        # Files come by the thousand from the same folders: the last answers, for one list.
        self._folders: tuple[tuple[str, ...], dict[Path, str | None]] = ((), {})
        # ADR-0054: every pipeline that can walk or delete is built around a validator, so a
        # config without exclusions stops here, before anything is read.
        require_exclusions(written, "check files for safety")
        self._agent_artifacts = config.categories.agent_artifacts

    def take_over(self, newer: SafetyValidator) -> None:
        """Applies a newer config to this object, so that work already holding it (an apply, an
        analysis) checks against the new exclusion list from its next file on (ADR-0059)."""
        self.__dict__.update(newer.__dict__)

    @property
    def agent_artifacts_settings(self) -> AgentArtifactsConfig:
        """`[categories.agent_artifacts]` as this validator was built from (idle window, clone
        name patterns): the apply-time re-proof must use the same values as detection."""
        return self._agent_artifacts

    @property
    def exclusion_patterns(self) -> tuple[str, ...]:
        """The live user deny/exclusion patterns this validator enforces (for callers that need
        the same list outside `evaluate`, e.g. the regenerable tier and the apply report), with
        the real location of every folder in it as it is at this call."""
        return self._user_exclusions.fresh()

    def path_exclusion(self, path: Path, *, is_dir: bool = False) -> str | None:
        """The user pattern that `path` or a folder above it matches, as written or as it really
        is. Says nothing about what is below it. The text comes first: an excluded path is not
        looked at."""
        patterns = self._user_exclusions.recent()
        hit = self._own_or_above(path, patterns, is_dir=is_dir)
        if hit is None:
            hit = self._own_or_above(_canonical_path(path), patterns, is_dir=is_dir)
        if hit is None and (resolved := _also_resolved(path)) is not None:
            hit = self._own_or_above(resolved, patterns, is_dir=is_dir)
        return hit

    def _own_or_above(self, path: Path, patterns: tuple[str, ...], *, is_dir: bool) -> str | None:
        hit = first_matching_pattern(path, patterns, is_dir=is_dir)
        if hit is not None:
            return hit
        asked_for, known = self._folders
        if asked_for != patterns or len(known) > 50_000:
            known = {}
            self._folders = (patterns, known)
        new: list[Path] = []
        for folder in path.parents:
            if folder in known:
                hit = known[folder]
                break
            new.append(folder)
            hit = first_matching_pattern(folder, patterns, is_dir=True)
            if hit is not None:
                break
        known.update(dict.fromkeys(new, hit))
        return hit

    def held_tree_exclusion(self, held: Path, original: Path) -> str | None:
        """The user pattern matched by anything in `held`, a folder that was moved here from
        `original`: something in it can have been excluded since. Matched under the old path, as
        recorded and as it really is; where the copy is kept says nothing about what it is."""
        forms = (original, _canonical_path(original), _also_resolved(original))
        names = [_posix(str(_strip_candidate(f))).rstrip("/") for f in forms if f is not None]
        return subtree_exclusion_match(
            held, self._user_exclusions.recent(), known_as=tuple(dict.fromkeys(names))
        )

    def text_exclusion(self, path: Path) -> str | None:
        """The user pattern that the text of `path`, or of a folder above it, matches; the disk is
        not asked about it."""
        return self._own_or_above(path, self._user_exclusions.recent(), is_dir=False)

    def exclusion_match(
        self,
        path: Path,
        *,
        is_dir: bool = False,
        lexical: bool = False,
        match_junction_targets: bool = False,
        removes_links: bool = False,
    ) -> str | None:
        """The user deny/exclusion pattern `path` matches, as written or canonicalised like in
        `evaluate`, one that a folder above it matches, or -- for a directory -- one matched by
        anything beneath it; else None.
        Stat-free for files; a directory costs one name-only subtree walk, and only when any
        pattern is configured. Never consults the built-in deny list or the allow-list.

        `lexical=True` matches the path text exactly as given, without `resolve()`: a junction
        stays the name the user excluded instead of turning into its target (relocate's
        original path is a junction after a move, B8 M-B). Default off: every other caller
        keeps the canonicalised behaviour.

        `match_junction_targets=True` also matches the real path of every junction met on the
        walk (see `subtree_exclusion_match`): for callers about to run git there, because git for
        Windows lists a junction's content as the repository's own. Default off.

        `removes_links=True`: `path` is about to be removed, so if it is a link itself, an exclusion
        that is written through it, or that lies behind it, counts too, also when nothing is there
        now. Default off: after a relocation the old place is a link that stays."""
        patterns = self._user_exclusions.recent()
        if not patterns:
            return None
        # As written first: a folder excluded by a name that is a junction keeps that protection
        # for the files in it, whose real path no longer has the name.
        hit = self._own_or_above(path, patterns, is_dir=is_dir)
        if hit is not None:
            return hit
        canonical = path if lexical else _canonical_path(path)
        hit = self._own_or_above(canonical, patterns, is_dir=is_dir)
        resolved = None if lexical else _also_resolved(path)
        if hit is None and resolved is not None:
            hit = self._own_or_above(resolved, patterns, is_dir=is_dir)
        if hit is None and removes_links and _is_link(_io_path(str(path))):
            own = [str(path), str(_canonical_path(path.parent) / path.name)]
            hit = _junction_carries(_io_path(str(path)), own, patterns)
        if hit is None and is_dir:
            hit = subtree_exclusion_match(
                canonical, patterns, match_junction_targets=match_junction_targets
            )
            # resolve() parses through Win32, which strips a trailing space/dot: for `sp ` it
            # can name a clean sibling `sp` while the deleter (exact name) acts on `sp `. Walk
            # the exact path too whenever the two differ (#190 verifier pass 4, pre-existing).
            if hit is None and str(path) != str(canonical):
                hit = subtree_exclusion_match(
                    path, patterns, match_junction_targets=match_junction_targets
                )
            if (
                hit is None
                and resolved is not None
                and str(resolved) not in (str(canonical), str(path))
            ):
                hit = subtree_exclusion_match(
                    resolved, patterns, match_junction_targets=match_junction_targets
                )
        return hit

    def evaluate(self, record: FileRecord, *, look_inside: bool = True) -> SafetyResult:
        """`look_inside=False`: judge a folder by its path alone, for one that is no longer there;
        whatever is at that path now is something else."""
        # D13 second pass: resolved ONCE per record (not once per pattern -- `_canonical_path`
        # is a real OS call, and every pattern-based check below, built-in and user-configured
        # alike, shares this single canonical form) so an alias of `record.path` (subst'd drive,
        # junction/symlink, 8.3 short name, mapped network drive, trailing dot/space) is caught
        # by every pattern list, not just `protected_roots`/`docker_wsl_roots`.
        canonical_path = _canonical_path(record.path)

        blocked, exemption = self._builtin_deny(record, canonical_path)
        if blocked is not None:
            return blocked

        if _any_pattern_matches(canonical_path, self._safety.deny):
            return SafetyResult(
                record=record,
                verdict=Verdict.BLOCKED,
                reason_code=REASON_USER_DENY_LIST,
                rationale=(
                    "Path matches a user-configured deny-list pattern in config.toml "
                    "[safety.deny] — blocked regardless of any allow-list entry."
                ),
            )

        # ADR-0039: `[exclusions] project_names` (and, for a directory candidate, a user pattern
        # matched by anything INSIDE it -- deleting the directory would delete that content).
        exclusion_hit = (
            self.exclusion_match(record.path, is_dir=record.is_dir, removes_links=True)
            if look_inside
            else self.path_exclusion(record.path, is_dir=record.is_dir)
        )
        if exclusion_hit is not None and exclusion_hit.startswith(UNREADABLE_PREFIX):
            return SafetyResult(
                record=record,
                verdict=Verdict.BLOCKED,
                reason_code=REASON_USER_EXCLUSION,
                rationale=(
                    f"Part of this directory could not be read ({exclusion_hit[1:-1]}), so it "
                    "cannot be checked against your exclusions in config.toml "
                    "[exclusions]/[safety] — kept rather than risk deleting excluded content."
                ),
            )
        if exclusion_hit is not None:
            return SafetyResult(
                record=record,
                verdict=Verdict.BLOCKED,
                reason_code=REASON_USER_EXCLUSION,
                rationale=(
                    f"Path (or, for a directory, something inside it) matches the user "
                    f"exclusion '{exclusion_hit}' from config.toml [exclusions]/[safety] — "
                    "off-limits to every cleanup, blocked regardless of any allow-list entry."
                ),
            )

        finance_token = _matched_finance_token(record, self._safety.finance_tokens)
        # Exactly as written: the other accent form may protect more, never permit more.
        allow_hit = (
            _first_hit(tuple(self._safety.allow), _strip_candidate(canonical_path)) is not None
        )

        if finance_token is not None:
            if allow_hit:
                return SafetyResult(
                    record=record,
                    verdict=Verdict.ELIGIBLE,
                    reason_code=REASON_USER_ALLOW_LIST_OVERRIDE,
                    rationale=(
                        f"Filename matches finance/tax/legal pattern (token: '{finance_token}') "
                        "but is explicitly allow-listed in config.toml [safety.allow] — "
                        "promoted from review-only to eligible."
                    ),
                )
            return SafetyResult(
                record=record,
                verdict=Verdict.REVIEW_ONLY,
                reason_code=REASON_FINANCE_LEGAL_DOCUMENT,
                rationale=(
                    f"Filename matches a finance/tax/legal document pattern "
                    f"(token: '{finance_token}') — routed to manual review, never auto-quarantined."
                ),
            )

        if allow_hit:
            return SafetyResult(
                record=record,
                verdict=Verdict.ELIGIBLE,
                reason_code=REASON_USER_ALLOW_LIST,
                rationale=(
                    "Path matches a user-configured allow-list pattern in config.toml "
                    "[safety.allow] — eligible for the normal candidate pipeline."
                ),
            )

        if exemption is not None:
            reason_code, rationale = exemption
            return SafetyResult(
                record=record,
                verdict=Verdict.ELIGIBLE,
                reason_code=reason_code,
                rationale=rationale,
            )

        return SafetyResult(
            record=record,
            verdict=Verdict.ELIGIBLE,
            reason_code=REASON_DEFAULT_ELIGIBLE,
            rationale=(
                "No protected-root, git-repo, protected-extension, database/VM, "
                "cloud-placeholder, deny-list, or finance-document rule matched — eligible "
                "for the normal candidate pipeline."
            ),
        )

    def filter_candidates(self, records: Iterable[FileRecord]) -> list[SafetyResult]:
        return [self.evaluate(record) for record in records]

    def path_is_protected_root(self, path: Path) -> bool:
        """Pattern-only check usable when no `FileRecord`/stat is available — e.g.
        `executor.restore_batch` validating a restore *destination* that doesn't exist yet (the
        file is about to be recreated there, so there's nothing to stat).

        Checks only the two `_builtin_deny` sub-checks that need no live stat or git-repo state
        (`protected_roots`, `docker_wsl_roots`), plus the UNC-network-path check (D13, also stat-
        free) — not the full `evaluate()` precedence chain (extensions, cloud-placeholder, finance
        tokens, user allow/deny lists all either need a stat or accept an ambiguity that's fine for
        a proactive scan decision but not for a last-resort "never write here" restore guard, where
        a false negative is the only acceptable failure mode and a false positive just means one
        restore item is refused).

        D13 second pass: `_canonical_path` is `resolve(strict=False)` under the hood, which is
        exactly the "doesn't need to exist" semantics this call site already depended on for
        `path` itself (a not-yet-recreated restore destination) — see that function's docstring
        for the empirical proof it never raises for a nonexistent tail.
        """
        cfg = self._safety
        canonical_path = _canonical_path(path)
        return (
            _is_unc_network_path(canonical_path)
            or _either_matches(path, canonical_path, cfg.protected_roots)
            or _either_matches(path, canonical_path, cfg.docker_wsl_roots)
        )

    def _builtin_deny(
        self, record: FileRecord, canonical_path: Path
    ) -> tuple[SafetyResult | None, _Exemption | None]:
        cfg = self._safety

        # D13: checked before every pattern-based deny list (protected_roots, docker_wsl_roots,
        # and any future one) — a UNC network-share path (or, D13 second pass, a non-UNC alias
        # that RESOLVES to one, e.g. a `net use`-mapped drive looping back to a local admin
        # share) can alias any drive-letter path those lists are trying to protect without ever
        # matching a drive-letter-form glob pattern (see `_is_unc_network_path`'s docstring).
        # This tool is a local-disk cleanup tool: every real local file is always reachable via
        # its drive letter too, so a UNC form is never required to reach anything this tool
        # legitimately needs to touch — blanket-denying the entire class is strictly safer than
        # trying to enumerate every "this machine" alias (localhost/127.0.0.1/::1/the real
        # hostname/`.`), which would itself be an incomplete and fragile allowlist. Checking
        # `canonical_path` (not `record.path`) here catches both: an already-UNC input passes
        # through `_canonical_path` unresolved (identical to pass 1's behavior), and a
        # drive-letter input that RESOLVES to UNC form is now caught too.
        if _is_unc_network_path(canonical_path):
            return self._blocked(
                record,
                REASON_UNC_NETWORK_PATH,
                "Path is expressed in UNC network-share form (\\\\host\\share\\... or its "
                "\\\\?\\UNC\\host\\share\\... extended-length form), or resolves to one (e.g. a "
                "net-use-mapped drive letter pointing at a local admin share) — blocked outright "
                "rather than pattern-matched, because a UNC alias (including a localhost/loopback "
                "administrative share like \\\\localhost\\C$\\...) can reference the exact same "
                "on-disk file as a protected drive-letter path without ever matching that path's "
                "drive-letter-form deny pattern. A drive letter always reaches any real local "
                "file, so no legitimate scan/apply/restore target ever requires UNC form.",
            ), None

        if _either_matches(record.path, canonical_path, cfg.protected_roots):
            return self._blocked(
                record,
                REASON_PROTECTED_SYSTEM_ROOT,
                "Path lies under a protected Windows system root (Windows, Program Files, "
                "ProgramData, or an AppData binary directory), directly or via an OS-level alias "
                "(subst'd drive, NTFS junction/symlink, 8.3 short name, or trailing dot/space) "
                "that resolves into one — never auto-quarantine eligible.",
            ), None

        exemption: _Exemption | None = None
        if record.git_repo_root is not None:
            in_node_modules = _has_path_segment(record.path, "node_modules")
            exempt = in_node_modules and record.git_repo_clean and self._dev_artifacts_enabled
            if not exempt:
                if in_node_modules and not record.git_repo_clean:
                    return self._blocked(
                        record,
                        REASON_GIT_NODE_MODULES_DIRTY,
                        f"Path is inside 'node_modules' of git repo '{record.git_repo_root}', but "
                        "the repo working tree is not clean, so the dev-artifacts exemption does "
                        "not apply — blocked as an in-repo file.",
                    ), None
                return self._blocked(
                    record,
                    REASON_IN_GIT_REPOSITORY,
                    f"Path is inside a git repository rooted at '{record.git_repo_root}' — "
                    "in-repo files are blocked from automated quarantine to protect repository "
                    "integrity.",
                ), None
            exemption = (
                REASON_DEV_ARTIFACTS_NODE_MODULES_EXEMPT,
                f"Path is inside 'node_modules' under a clean git repository "
                f"('{record.git_repo_root}') with the dev-artifacts category enabled, so the "
                "in-repo block does not apply — eligible for the normal candidate pipeline.",
            )

        if record.ext in cfg.protected_extensions:
            return self._blocked(
                record,
                REASON_PROTECTED_EXTENSION,
                f"Extension '{record.ext}' is in the protected credential/secret extension list "
                "(e.g. .kdbx, .pem, .key) — blocked to prevent deleting secrets or credentials.",
            ), None

        if _has_path_segment(record.path, ".ssh"):
            return self._blocked(
                record,
                REASON_SSH_DIRECTORY,
                "Path contains a '.ssh' directory segment — blocked to prevent deleting SSH keys "
                "or credentials.",
            ), None

        if record.ext in cfg.database_extensions:
            return self._blocked(
                record,
                REASON_DATABASE_FILE,
                f"Extension '{record.ext}' identifies a database file — blocked to prevent data "
                "loss.",
            ), None

        if record.ext in cfg.vm_extensions:
            return self._blocked(
                record,
                REASON_VM_IMAGE,
                f"Extension '{record.ext}' identifies a virtual machine disk image — blocked to "
                "prevent data loss.",
            ), None

        if _either_matches(record.path, canonical_path, cfg.docker_wsl_roots):
            return self._blocked(
                record,
                REASON_DOCKER_WSL_ROOT,
                "Path is under a Docker/WSL data root, directly or via an OS-level alias that "
                "resolves into one — blocked to prevent corrupting container or WSL distro "
                "state.",
            ), None

        if record.is_cloud_placeholder:
            return self._blocked(
                record,
                REASON_CLOUD_PLACEHOLDER,
                "File is a cloud-only placeholder (not synced locally) — deleting it frees no "
                "local space and destroys the cloud copy.",
            ), None

        return None, exemption

    @staticmethod
    def _blocked(record: FileRecord, reason_code: str, rationale: str) -> SafetyResult:
        return SafetyResult(
            record=record, verdict=Verdict.BLOCKED, reason_code=reason_code, rationale=rationale
        )
