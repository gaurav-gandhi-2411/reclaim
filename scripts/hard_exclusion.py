from __future__ import annotations

# Structural guard for the owner's HARD EXCLUSION (permanent, set 2026-10-02): operator tools must
# never open, list or stat anything inside fr-en-transformer, shipdoc-extract or intent-router.
#
# Three slips happened because exclusion was checked AFTER touching the filesystem, or by a
# substring that missed the projects' worktrees. The rule here: exclusion is decided from the path
# STRING alone, before any call that can touch the filesystem (scandir on the dir, stat/is_dir/
# is_file/is_symlink/inode on an entry), and a walk refuses an excluded root outright.
#
# Roots and output paths are ALLOWLISTED, not blocklisted: after abspath the path must be exactly
# `X:\...` on a drive whose QueryDosDeviceW mapping is a HarddiskVolume (or a checked `subst`).
# Every other form (UNC, `\\?\NAME` DOS devices, GUID names, GLOBALROOT, `\\.\`) is refused, since
# per-user DOS devices (DefineDosDeviceW, no admin) can alias any of them onto an excluded dir.
#
# Prefixes, not names: the projects' worktrees and siblings do not carry the full project name.
# Real top-level dirs under ml-projects include `fr-en-transformer-staging`,
# `fr-en-transformer-wt-v022`, 25 `fr-en-wt-*` worktrees (e.g. `fr-en-wt-eval`) and
# `intent-router-prep`. A bare "fr-en-transformer" substring match missed all `fr-en-wt-*` dirs
# (the 18 Dec 2026 uv-cache measurement stat'ed files in 15 of their venvs).
#
# Over-exclusion is accepted and deliberate: ANY path component, at any depth, that starts with a
# prefix (case-insensitive) is treated as excluded, including a non-project dir that merely happens
# to be named e.g. `fr-en-notes`. A false positive only means a tool skips a directory; a false
# negative is a hard-rule breach.
import ctypes
import os
import re
import stat
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

EXCLUDED_PREFIXES: tuple[str, ...] = ("fr-en-", "intent-router", "shipdoc")
# A component that CONTAINS a full project name is excluded too: copies and backups of a project
# (`backup-fr-en-transformer-20261004-110527`, a session scratch dir named after the project)
# hold its data. Found by the 19 Dec real-machine dry run, which walked such a backup.
# `_` and spaces count as `-`, and a name counts wherever it stands in a component
# (27 Dec 2026): underscore spellings, a shortened name and path slugs were missed before.
EXCLUDED_NAMES: tuple[str, ...] = ("fr-en-", "intent-router", "shipdoc")

_DEFAULT_SKIP_NAMES = frozenset({".git", "node_modules", "__pycache__"})
_VENV_MARKER = "pyvenv.cfg"
_SHORT_NAME = re.compile(r"~\d+(?:\.[^.]*)?[ .]*$")  # `X~1` and `X~1.EXT`; `X.~1` ends in `~1` too
_DRIVE_SPEC = re.compile(r"[A-Za-z]:")
_ROOT_FORM = re.compile(r"[A-Za-z]:\\")  # the ONLY accepted root form: `X:\` + components
_DRIVE_RELATIVE = re.compile(r"[A-Za-z]:(?![\\/])")  # `C:x`, `C:`: depends on a per-drive cwd
_BAD_COMPONENT_CHARS = re.compile(r'[<>"|?*:\x00-\x1f]')
_DOS_DEVICE_STEM = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]|CONIN\$|CONOUT\$)", re.I)
_LOCAL_VOLUME = re.compile(r"\\Device\\HarddiskVolume\d+", re.IGNORECASE)
_LONG_PREFIX = "\\\\?\\"  # lstat through this form works past MAX_PATH (259 characters)
_MAX_SUBST_DEPTH = 8  # a subst chain this long is a loop or an attack: refuse


class ExcludedPathError(ValueError):
    """A tool was asked to touch a path inside a hard-excluded project."""


def is_excluded(path: str | os.PathLike[str]) -> bool:
    """True if any component of `path` starts (case-insensitively) with an excluded prefix, or
    contains a full excluded project name anywhere (a backup or copy of the project).

    Pure string logic: no filesystem call of any kind. Handles `\\\\?\\` / `\\\\.\\` prefixes,
    forward and back slashes, trailing separators and mixed case.
    """
    text = os.fspath(path).replace("/", "\\")
    prefixes = tuple(p.lower() for p in EXCLUDED_PREFIXES)
    names = tuple(n.lower() for n in EXCLUDED_NAMES)
    for part in text.split("\\"):
        # The added "-" makes a component that ENDS in `fr-en` count like `fr-en-...`.
        low = re.sub(r"[_\s]", "-", part.lower()) + "-"
        if part and (low.startswith(prefixes) or any(n in low for n in names)):
            return True
    return False


def _may_hide_excluded(component: str) -> bool:
    """An 8.3 short name whose stem fits an excluded name (`INTENT~1`, `IN3F2A~1`); others, such
    as a CI runner's `RUNNER~1`, are fine."""
    if not _SHORT_NAME.search(component):
        return False
    stem = re.sub(r"[_\s]", "-", component.split("~", 1)[0].lower())
    hashed = re.fullmatch(r"([^0-9a-f].|.[^0-9a-f]|..)[0-9a-f]{4}", stem)
    for name in (*EXCLUDED_PREFIXES, *EXCLUDED_NAMES):
        plain = name.lower()
        if plain.startswith(stem) or (hashed is not None and plain.startswith(stem[:2])):
            return True
    return False


def require_ready(*arguments: str) -> None:
    """The first call of every operator tool (ADR-0054), before it parses anything: raises when the
    exclusion list is empty, or when an argument or the current directory names an excluded
    project. Pure string work, so a refusal happens before any filesystem call."""
    if not any(p.strip() for p in EXCLUDED_PREFIXES) or not any(n.strip() for n in EXCLUDED_NAMES):
        raise ExcludedPathError("refusing to start: the hard-exclusion list is empty")
    for argument in (*arguments, os.getcwd()):  # noqa: PTH109 -- a str is all this needs
        for part in re.split(r"[=,;]", os.fspath(argument)):
            text = os.path.abspath(part) if part else ""  # noqa: PTH100 -- string only
            components = text.replace("/", "\\").split("\\")
            if is_excluded(part) or is_excluded(text) or any(map(_may_hide_excluded, components)):
                raise ExcludedPathError(f"refusing to start: {argument!r} is a protected project")


def has_short_name_component(path: str | os.PathLike[str]) -> bool:
    """True if any component looks like an 8.3 short name (`INTENT~1`, `PROJ~2.D`, `X.~1`).

    Pure string logic. A short name hides the long name the exclusion prefixes are matched on, and
    expanding it (GetLongPathName) would touch the target, so such paths are refused outright.
    """
    text = os.fspath(path).replace("/", "\\")
    return any(_SHORT_NAME.search(part) for part in text.split("\\"))


def _after_unc(rest: str) -> str:
    """Drop the `server\\share` part of a UNC path (the text after its leading backslashes)."""
    parts = rest.split("\\", 2)
    return parts[2] if len(parts) == 3 else ""


def _strip_drive_spec(path: str) -> str:
    """The path text after its drive spec (`C:`, `\\\\?\\C:`, `\\\\?\\UNC\\srv\\share`, `\\\\srv`).

    Pure string logic. The drive colon is the only colon a path may carry; whatever follows this
    is checked for further colons (NTFS stream syntax such as `::$INDEX_ALLOCATION`).
    """
    text = path.replace("/", "\\")
    if text.startswith(("\\\\?\\", "\\\\.\\")):
        text = text[4:]
        if text[:4].upper() == "UNC\\":
            return _after_unc(text[4:])
    elif text.startswith("\\\\"):
        return _after_unc(text[2:])
    return text[2:] if _DRIVE_SPEC.match(text) else text


def has_colon_component(path: str | os.PathLike[str]) -> bool:
    """True if the path text after the drive spec contains `:` (an NTFS alternate-stream form).

    `INTENT~1::$INDEX_ALLOCATION` and `INTENT~1:$I30:$INDEX_ALLOCATION` open the directory of the
    8.3 name yet slip past the `~N` check; no legitimate component carries a colon.
    """
    return ":" in _strip_drive_spec(os.fspath(path))


def require_not_excluded(path: str | os.PathLike[str]) -> None:
    """Raise ExcludedPathError if `path` is excluded; call before any filesystem access.

    Pure string work: the path is made absolute (`os.path.abspath`, so `.`, `..\\..`, `C:name`
    and `C:` resolve against the current directory, which may be inside a project) and both
    forms are checked. Any `:` after the drive spec (NTFS stream syntax) and any `~N` (8.3 short
    name) component is refused: pass the long name.
    """
    raw = os.fspath(path)
    if "\0" in raw:  # abspath/lstat would raise a bare ValueError; refuse with our own error
        raise ExcludedPathError(f"refusing path with an embedded NUL character: {raw!r}")
    absolute = os.path.abspath(raw)  # noqa: PTH100 -- Path.resolve() touches the filesystem
    for form in (raw, absolute):
        if is_excluded(form):
            raise ExcludedPathError(f"refusing hard-excluded path: {raw} (resolves to {absolute})")
        if has_colon_component(form):
            raise ExcludedPathError(
                f"refusing path with a ':' after the drive (NTFS stream syntax): {raw}"
            )
        if has_short_name_component(form):
            raise ExcludedPathError(
                f"refusing path with an 8.3 short-name component (~N): {raw}; "
                "pass the long name, it cannot be expanded without touching the target"
            )


def _ancestor_chain(absolute: str) -> list[str]:
    """Every ancestor of `absolute` from the drive root down, ending with `absolute` itself."""
    drive, rest = os.path.splitdrive(absolute)
    parts = [p for p in rest.replace("/", "\\").split("\\") if p]
    chain = [drive + "\\"]
    for part in parts:
        chain.append(chain[-1].rstrip("\\") + "\\" + part)
    return chain


def _query_dos_device(letter: str) -> list[str] | None:
    """Every string of the multi-sz DOS device mapping of drive `letter`; None if unmapped.

    QueryDosDeviceW returns the active mapping FIRST and any definitions stacked underneath it
    after. It queries the DOS device table only: it does not open or stat anything on the drive.
    """
    size = 32768
    buf = ctypes.create_unicode_buffer(size)
    n = ctypes.windll.kernel32.QueryDosDeviceW(f"{letter}:", buf, size)
    if n == 0:
        return None
    return [s for s in buf[:n].split("\0") if s]


def _check_drive(letter: str, depth: int) -> None:
    """Refuse a drive letter that is not a plain local volume or a safe `subst` of one.

    `subst X: <dir>` (or DefineDosDeviceW with a raw target) maps a letter onto a directory with no
    admin rights, so `X:\\` can BE an excluded project while its path string says nothing. The
    FIRST multi-sz string is the active mapping: a local volume, or a `\\??\\X:\\dir` subst whose
    target is string-checked (and its ancestors link-checked) like any root. Every further string
    (a definition stacked underneath) must itself be a plain local volume, else refuse: the
    conservative choice. Network/redirector drives and anything else are refused.
    """
    if depth > _MAX_SUBST_DEPTH:
        raise ExcludedPathError(f"refusing drive {letter}: subst chain too deep")
    targets = _query_dos_device(letter)
    if not targets:
        raise ExcludedPathError(f"refusing drive {letter}: cannot resolve it (QueryDosDeviceW)")
    for extra in targets[1:]:
        if not _LOCAL_VOLUME.fullmatch(extra):
            raise ExcludedPathError(
                f"refusing drive {letter}: stacked mapping {extra!r} under {targets[0]!r} is not "
                "a plain local volume"
            )
    target = targets[0]
    if _LOCAL_VOLUME.fullmatch(target):
        return
    if target.startswith("\\??\\") and _DRIVE_SPEC.match(target[4:]):
        try:
            _require_safe(target[4:], depth + 1)
        except ExcludedPathError as exc:
            raise ExcludedPathError(
                f"refusing drive {letter}: subst target {target[4:]}: {exc}"
            ) from exc
        return
    raise ExcludedPathError(
        f"refusing drive {letter}: maps to {target!r}, which is not a local volume or a "
        "subst of a local path (network/redirector drives cannot be checked)"
    )


def _allowlisted_form(raw: str, absolute: str) -> str:
    """Return `absolute` in the one accepted form `X:\\...`, or raise. Pure string work.

    ALLOWLIST, not blocklist: three namespace bypasses in a row (`subst`, `\\\\?\\NAME` DOS
    devices, GUID names) came from blocklisting shapes. A leading `\\\\?\\X:\\` is normalised to
    `X:\\`; whatever is not a drive letter, a colon, a backslash and components is refused: UNC,
    `\\\\?\\UNC\\`, `\\\\.\\`, GLOBALROOT, `Volume{...}`, DOS device names (CON, NUL,
    PhysicalDrive, pipes), drive-relative `C:x` and forward-slash namespace forms.
    """
    if _DRIVE_RELATIVE.match(raw):
        raise ExcludedPathError(
            f"refusing drive-relative path {raw!r}: it depends on a per-drive current directory; "
            "pass an absolute path of the form X:\\..."
        )
    text = absolute
    if text.startswith("\\\\?\\") and _ROOT_FORM.match(text[4:]):
        text = text[4:]
    if not _ROOT_FORM.match(text):
        raise ExcludedPathError(
            f"refusing path {raw!r} (resolves to {absolute!r}): only X:\\... (or \\\\?\\X:\\...) "
            "is accepted; UNC shares and device/namespace paths (\\\\.\\, GLOBALROOT, Volume{...}, "
            "DOS device names) cannot be judged from a string"
        )
    for part in text[3:].split("\\"):
        stem = part.split(".")[0].rstrip(" ")
        if (
            part in (".", "..")
            or part.endswith((".", " "))
            or _BAD_COMPONENT_CHARS.search(part)
            or _DOS_DEVICE_STEM.fullmatch(stem)
        ):
            raise ExcludedPathError(
                f"refusing path {raw!r}: component {part!r} is a dot segment, a DOS device name "
                "or carries a character that is not valid in a file name"
            )
    return text


class SafeRoot(str):
    """A validated absolute root. `file_id` is (st_ino, st_dev) from the final lstat, if it exists.

    Walks pass it as the root's `expected_id`, so an ancestor swapped after validation is caught
    at the root's first scan (the root is then a different object).
    """

    file_id: tuple[int, int] | None

    def __new__(cls, value: str, file_id: tuple[int, int] | None = None) -> SafeRoot:
        obj = super().__new__(cls, value)
        obj.file_id = file_id
        return obj


def require_safe_root(path: str | os.PathLike[str]) -> SafeRoot:
    """Validate a root / output path before use; return its absolute form (a `SafeRoot` str).

    1. `require_not_excluded` (pure string: abspath, exclusion, `:` streams, `~N`).
    2. ALLOWLIST (pure string): after abspath the path must be exactly `X:\\...` (a leading
       `\\\\?\\X:\\` is normalised); every other form is refused (see `_allowlisted_form`).
    3. The drive letter is resolved with QueryDosDeviceW (no access to the target): every string of
       the mapping must be a HarddiskVolume, except that the active (first) one may be a `subst`
       target, which is checked like a root itself (steps 1-4, recursively); all else is refused.
    4. `lstat` (through the `\\\\?\\` form, so long paths work) each ancestor from the drive down
       (non-excluded strings by step 1, so statting them is allowed) and the path itself; refuse if
       any is a reparse point (junction/symlink), since an innocent name can point into a project.
       Only a genuine not-found (winerror 2) ends the walk (an output dir that is still to be
       created); winerror 3, access denied and every other lstat error refuse (fail closed).
       The path's own (st_ino, st_dev) is returned on the result as `file_id`.

    Residual: after a mid-walk drive remap or ancestor swap, the file-id comparison made at a
    walk's first scan costs one `lstat` inside the (then different) target: no scan, no yield.
    """
    return _require_safe(path, 0)


def _require_safe(path: str | os.PathLike[str], depth: int) -> SafeRoot:
    require_not_excluded(path)
    raw = os.fspath(path)
    absolute = _allowlisted_form(raw, os.path.abspath(raw))  # noqa: PTH100 -- pure string work
    _check_drive(absolute[0], depth)
    file_id: tuple[int, int] | None = None
    chain = _ancestor_chain(absolute)
    for p in chain:
        try:
            # `\\?\` form so a path past MAX_PATH is checked, not mistaken for "does not exist".
            st = os.lstat(_LONG_PREFIX + p)
        except OSError as exc:
            # Only a genuine not-found (ERROR_FILE_NOT_FOUND) on this component ends the walk:
            # every ancestor above it was already checked, so the rest is an output dir still to be
            # created. winerror 3 (path not found: a parent is "missing" yet it was just lstat'ed),
            # 267, access denied and anything else cannot be told apart from a hidden link: refuse.
            if isinstance(exc, FileNotFoundError) and getattr(exc, "winerror", None) == 2:
                break
            raise ExcludedPathError(f"cannot verify {p} is not a link ({exc}); refusing") from exc
        if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ExcludedPathError(
                f"refusing {absolute}: {p} is a junction/symlink (its target is not checked)"
            )
        if p is chain[-1]:
            file_id = (st.st_ino, st.st_dev)
    return SafeRoot(absolute, file_id)


@dataclass(frozen=True, slots=True)
class Entry:
    """A non-excluded, non-reparse directory entry (one lstat taken, after the exclusion check)."""

    name: str
    path: str
    is_dir: bool
    is_file: bool
    size: int
    file_id: tuple[int, int] | None = None  # (st_ino, st_dev) of a directory, for the TOCTOU check


Counters = defaultdict[str, int]


def guarded_listdir(directory: str, counters: Counters | None = None) -> list[Entry]:
    """List `directory`; excluded entries are dropped by path BEFORE any method is called on them.

    Raises ExcludedPathError if `directory` is excluded or is/sits under a reparse point (see
    `require_safe_root`), before scandir. Reparse-point entries are reported in counters and not
    returned (never followed).
    """
    safe = require_safe_root(directory)
    return _listdir(safe, counters, getattr(safe, "file_id", None))


def _listdir(
    directory: str,
    counters: Counters | None = None,
    expected_id: tuple[int, int] | None = None,
) -> list[Entry]:
    """guarded_listdir for a directory already validated (walk roots; children by string).

    TOCTOU: the parent's listing said "plain directory" (with `expected_id` recorded then), but it
    may have been swapped for a junction since. So `lstat` it right before scanning and skip it
    (counted as reparse_points_skipped) if it is now a reparse point or is a different object
    (st_ino/st_dev differ). A residual race window between this `lstat` and `os.scandir` remains
    (a swap inside it is still followed); closing it needs handle-based enumeration (open the dir
    with FILE_FLAG_OPEN_REPARSE_POINT, verify, enumerate through that handle).
    """
    if is_excluded(directory):
        raise ExcludedPathError(f"refusing hard-excluded path: {directory}")
    cnt: Counters = counters if counters is not None else defaultdict(int)
    try:
        before = os.lstat(directory)
    except OSError:
        cnt["unreadable_dirs"] += 1
        return []
    if before.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or (
        expected_id is not None and (before.st_ino, before.st_dev) != expected_id
    ):
        cnt["reparse_points_skipped"] += 1
        return []
    try:
        it = os.scandir(directory)
    except OSError:
        cnt["unreadable_dirs"] += 1
        return []
    out: list[Entry] = []
    with it:
        for e in it:
            if is_excluded(e.path):  # path string only: nothing below runs for excluded entries
                cnt["excluded_entries_skipped"] += 1
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                cnt["unstatable"] += 1
                continue
            if st.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                cnt["reparse_points_skipped"] += 1
                continue
            file_id = None
            if stat.S_ISDIR(st.st_mode):
                # DirEntry.stat() has st_ino/st_dev == 0 on Windows; only a real lstat has them.
                try:
                    full = os.lstat(e.path)
                except OSError:
                    cnt["unstatable"] += 1
                    continue
                if full.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    cnt["reparse_points_skipped"] += 1
                    continue
                file_id = (full.st_ino, full.st_dev)
            out.append(
                Entry(
                    name=e.name,
                    path=e.path,
                    is_dir=stat.S_ISDIR(st.st_mode),
                    is_file=stat.S_ISREG(st.st_mode),
                    size=st.st_size,
                    file_id=file_id,
                )
            )
    return out


def guarded_walk(
    root: str, *, include_dirs: bool = False, counters: Counters | None = None
) -> Iterator[Entry]:
    """Yield regular files (and directories when `include_dirs`) under `root`.

    Never follows reparse points, never enters or stats an excluded entry, and refuses an
    excluded `root`, or one that is/sits under a junction or symlink, outright (ExcludedPathError).
    """
    safe = require_safe_root(root)
    stack: list[tuple[str, tuple[int, int] | None]] = [(safe, getattr(safe, "file_id", None))]
    while stack:
        directory, expected_id = stack.pop()
        for entry in _listdir(directory, counters, expected_id):
            if entry.is_dir:
                stack.append((entry.path, entry.file_id))
                if include_dirs:
                    yield entry
            elif entry.is_file:
                yield entry


def _norm(path: str) -> str:
    return path.lower().replace("/", "\\").rstrip("\\")


def _under(path: str, prefix: str) -> bool:
    """Component-aware: path equals prefix or starts with prefix plus a separator."""
    return path == prefix or path.startswith(prefix + "\\")


def find_venvs(
    home: str,
    skip: Sequence[str] = (),
    *,
    max_depth: int = 6,
    skip_names: frozenset[str] = _DEFAULT_SKIP_NAMES,
    counters: Counters | None = None,
) -> list[str]:
    """Dirs holding pyvenv.cfg under `home` (depth <= max_depth), never entering excluded paths.

    `skip` is a list of path prefixes (e.g. the cache dir) that are not searched. A venv's own
    subtree is not searched for nested venvs. A prefix matches whole path components only (the dir
    itself or a descendant, never a sibling sharing the leading characters). Refuses an excluded
    or link-reached `home` (see `require_safe_root`).
    """
    skip_low = tuple(_norm(s) for s in skip)
    found: list[str] = []
    safe = require_safe_root(home)
    stack: list[tuple[str, int, tuple[int, int] | None]] = [
        (safe, 0, getattr(safe, "file_id", None))
    ]
    while stack:
        d, depth, expected_id = stack.pop()
        if is_excluded(d) or any(_under(_norm(d), s) for s in skip_low):
            continue
        entries = _listdir(d, counters, expected_id)
        if any(e.name == _VENV_MARKER for e in entries):
            found.append(d)
            continue
        if depth >= max_depth:
            continue
        stack.extend(
            (e.path, depth + 1, e.file_id) for e in entries if e.is_dir and e.name not in skip_names
        )
    return sorted(found)
