from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes
import os
import re
import secrets
import stat
import sys
import threading
import time
import tomllib
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

import structlog

if sys.platform == "win32":
    import msvcrt

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from reclaim.branding import PRODUCT_NAME
from reclaim.exclusion_guard import usable
from reclaim.exclusion_locations import (
    is_remote_drive,
    leads_to_network,
    real_locations,
    with_real_locations,
)
from reclaim.mode import current_mode
from reclaim.models import SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS, Mode
from reclaim.rename_hold import RENAME_HOLD_WAITS_S, is_hold
from reclaim.safety_env import assert_not_real_profile_under_pytest
from reclaim.toml_edit import append_string, remove_string

logger = structlog.get_logger(__name__)

# ADR-0027 (schema versioning): the config shape as of introducing `schema_version` — bump
# whenever a top-level or category field is added/removed/changed in a way that would otherwise
# be invisible to a reader of an older release.
# Bumped 1 -> 2: `TempAndBrowserCachesConfig.min_temp_root_age_hours` (the temp-root age-guard
# field, see its own comment below) is a new category field per the discipline stated above --
# a config.toml genuinely older than this addition never wrote that key, and per ADR-0027 this is
# exactly the "add a field with a default" case the versioning scheme exists to make routine, not
# breaking (the field's own safe default, `24.0 * 7`, means no reader/writer version-skew
# scenario is introduced by this bump alone).
CONFIG_SCHEMA_VERSION = 2

# ADR-0027: every config/category class below sets `extra="ignore"` (never `"allow"`) —
# config.toml is parsed into `Config` and consulted in-memory (`load_effective_config`'s
# `model_copy` calls layer `mode`/`categories` overrides on top), but the app never writes a
# `Config`/category config back to config.toml, so there is no read-modify-write cycle for an
# unrecognized key to be lost from the way there is for `executor.QuarantineManifestEntry`.
# An unrecognized top-level/category/category-field key is tolerated (logged, not raised) ONLY
# when config.toml's own `schema_version` genuinely claims to be newer than
# `CONFIG_SCHEMA_VERSION` — see `_check_unknown_config_keys`. Without that claim, an unrecognized
# key still raises `UnknownConfigKeyError`, same as `extra="forbid"` did before this ADR — a
# security requirement `evals/test_ai_safety_gate.py` depends on (a hand-edited config.toml must
# never be able to smuggle an AI-related category/field into the deterministic pipeline just
# because it's unrecognized), not merely a stylistic preference.

# Absolute defaults for production; SafetyValidator tests substitute a fixture-relative
# list so real C:\Windows etc. are never touched during development (spec: never scan or
# modify the real disk during development).
DEFAULT_PROTECTED_ROOTS: tuple[str, ...] = (
    "C:/Windows",
    "C:/Windows/*",
    "C:/Program Files",
    "C:/Program Files/*",
    "C:/Program Files (x86)",
    "C:/Program Files (x86)/*",
    "C:/ProgramData",
    "C:/ProgramData/*",
    "*/AppData/Local/Programs/*",
    "*/AppData/Local/Microsoft/WindowsApps/*",
)

# Leading "*/" patterns are user-profile-relative and match under any root, so tests
# don't need to override these even when protected_roots is substituted for fixtures.
DEFAULT_DOCKER_WSL_ROOTS: tuple[str, ...] = (
    "*/AppData/Local/Docker/*",
    "*/AppData/Local/Packages/*WSL*/*",
    "*/ProgramData/Docker/*",
    "//wsl$/*",
)

DEFAULT_PROTECTED_EXTENSIONS: tuple[str, ...] = (
    ".kdbx",
    ".ppk",
    ".pem",
    ".key",
    ".pfx",
    ".crt",
    ".gpg",
)

DEFAULT_DATABASE_EXTENSIONS: tuple[str, ...] = (".db", ".sqlite", ".mdf")
DEFAULT_VM_EXTENSIONS: tuple[str, ...] = (".vhdx", ".vmdk", ".qcow2")

# P0 fix (2026-08 audit, temp-sweep age-guard finding): hard floor for
# `TempAndBrowserCachesConfig.min_temp_root_age_hours` -- never configurable below this,
# regardless of what a hand-edited config.toml requests. Without a floor, a misconfigured (or
# adversarially set) value of e.g. `0` would silently defeat the whole guard and put this back
# to the exact unconditional-sweep behavior this fix exists to close. 24h, not 0h: a genuinely
# fresh temp file (installer mid-extraction, active download, running app scratch state) is
# almost always resolved (completed or abandoned) well within a day; this is the same order of
# magnitude as `preflight.check_file_in_use`'s own protection window, just closing the gap that
# check cannot (a file momentarily unlocked between writes at the exact instant of apply).
MIN_TEMP_ROOT_AGE_HOURS_FLOOR = 24.0

DEFAULT_FINANCE_TOKENS: tuple[str, ...] = (
    "tax",
    "1099",
    "w2",
    "w-2",
    "invoice",
    "receipt",
    "statement",
    "contract",
    "agreement",
    "legal",
    "irs",
)


# P0 fix (2026-08 session, live-reproduced): `os.environ.get("TEMP")` (and, in principle, any
# other env-derived path this module resolves) can come back already in Windows' 8.3 short-name
# (DOS alias) form -- confirmed live this session on a real machine with a 16-character username,
# where `%TEMP%` resolved to `C:/Users/RECLAI~1/AppData/Local/Temp` while `%USERPROFILE%`/
# `%LOCALAPPDATA%` correctly resolved long-form on the same account. The scanner always indexes
# real long-form paths (`FindFirstFileW` never returns 8.3 names), so a detector pattern built
# from an unresolved short-form path can structurally never match anything in the index --
# `detect_temp_and_browser_caches` silently proposed zero `windows_temp` candidates, permanently,
# for any affected user, with no error anywhere (confirmed via the real production SQL query and
# a real packaged `reclaim.exe` dry-run apply report). `_resolve_long_path` below fixes this at
# the source, for every caller of `_win_path`, not just the one confirmed-affected env var.

_MAX_PATH = 260  # Win32's traditional MAX_PATH; not exposed by `ctypes.wintypes`, so defined
# locally -- same convention `preflight.py`'s own local Win32 constants use. Only an initial
# buffer size here: `_resolve_long_path` retries with a larger, exactly-sized buffer if
# `GetLongPathNameW` itself reports a longer result is needed, so this never truncates.


def _resolve_long_path(path: str) -> str:
    """Resolves `path` to its Windows long-form path via `GetLongPathNameW`, converting any 8.3
    (DOS short-name) path component back to its real long form -- e.g.
    `C:\\Users\\RECLAI~1\\AppData\\Local\\Temp` -> `C:\\Users\\reclaimuser\\AppData\\Local\\Temp`.
    Real Win32 call, same `ctypes.WinDLL(..., use_last_error=True)` convention `preflight.py`
    uses elsewhere in this codebase.

    Fails safe -- returns `path` UNCHANGED -- on any failure: not on Windows (no `ctypes.WinDLL`),
    the path doesn't exist yet (a plausible state for an env-derived root before the first real
    scan/apply touches it), or any other Win32 error. Matches this codebase's established "never
    crash on this class of environment probe" convention (`elevation.is_elevated`,
    `update_check.check_for_update`) -- a path that can't be long-form-resolved is exactly as
    usable as it was before this function existed, never worse.
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        # Not on Windows -- same "no real Win32 concept here" case `elevation.is_elevated`
        # documents for its own equivalent probe (e.g. a non-Windows dev/CI environment).
        return path
    kernel32.GetLongPathNameW.restype = ctypes.wintypes.DWORD
    kernel32.GetLongPathNameW.argtypes = [
        ctypes.wintypes.LPCWSTR,
        ctypes.wintypes.LPWSTR,
        ctypes.wintypes.DWORD,
    ]
    buf_len = _MAX_PATH
    buf = ctypes.create_unicode_buffer(buf_len)
    length = kernel32.GetLongPathNameW(path, buf, buf_len)
    if length == 0:
        # Failed outright -- most commonly ERROR_FILE_NOT_FOUND for a root that doesn't exist
        # yet. Fall back to the original, unresolved value rather than raising.
        return path
    if length > buf_len:
        # Buffer was too small; `length` is the actually-required size (Win32 contract for this
        # call) -- retry once with a correctly-sized buffer rather than returning a truncated
        # path.
        buf = ctypes.create_unicode_buffer(length)
        length = kernel32.GetLongPathNameW(path, buf, length)
        if length == 0:
            return path
    return buf.value


def _win_path(env_var: str, fallback: str) -> str:
    """Resolves a Windows env var to a posix-form, long-form path string, falling back to a
    literal default when the env var is unset (e.g. a CI runner or dev session missing a profile
    var) so the Stage 3 category defaults are still deterministic in that case.

    Long-form resolution (`_resolve_long_path`) runs BEFORE the posix conversion below -- see
    that function's docstring for why an unresolved 8.3 short-form value here would silently
    break every detector pattern built from it."""
    value = os.environ.get(env_var)
    return Path(_resolve_long_path(value)).as_posix() if value else fallback


def _default_package_cache_paths() -> list[str]:
    """Real default Windows locations for package download caches. Global caches, so —
    unlike dev-artifact directories — these need no project-manifest-adjacency check.

    Model-weight caches (HuggingFace hub, torch hub, Ollama) are deliberately NOT here — see
    `_default_model_cache_paths` / ADR-0003. Re-acquiring a package cache costs a `pip install`;
    re-acquiring a 100+GB model checkpoint, or one that's gated/private/fine-tuned and may not
    be re-downloadable at all, is a different order of recovery cost and gets its own category
    with vaulted (never direct-delete) retention.
    """
    local_appdata = _win_path("LOCALAPPDATA", "C:/Users/Default/AppData/Local")
    userprofile = _win_path("USERPROFILE", "C:/Users/Default")
    return [
        f"{local_appdata}/pip/Cache",
        # P1 fix (2026-08 audit): npm's real cache root is %LOCALAPPDATA%\npm-cache, not
        # %APPDATA% (Roaming) — confirmed via `npm config get cache` on a real machine. The old
        # Roaming-based path left a real, sizable (7+ GiB observed) npm cache invisible to this
        # detector on every default install.
        f"{local_appdata}/npm-cache",
        f"{local_appdata}/uv/cache",
        f"{local_appdata}/Yarn/Cache",
        # Judgment call: only the user-profile conda pkgs cache is covered by default (the
        # alternative "<conda-install>/pkgs" location can't be derived without querying a
        # running conda installation) — a user can add it via [categories.package_caches.paths]
        # in config.toml if their conda install lives elsewhere.
        f"{userprofile}/.conda/pkgs",
        # Global caches, not project-adjacent dev artifacts (see the [categories] docstring on
        # `.gradle`/`.m2` in the spec for why these two live here, not in dev-artifact detection).
        f"{userprofile}/.m2/repository",
        f"{userprofile}/.gradle/caches",
    ]


def _default_model_cache_paths() -> list[str]:
    """Real default Windows locations for ML model-weight caches (ADR-0003). Split out from
    `_default_package_cache_paths` because these hold the multi-GB-to-100+GB artifacts whose
    recovery cost (bandwidth, time, and sometimes gated/private auth that may no longer be
    available) is nothing like a package manager's re-download."""
    userprofile = _win_path("USERPROFILE", "C:/Users/Default")
    return [
        f"{userprofile}/.cache/huggingface/hub",
        # P1 fix (2026-08 audit): HF's `datasets` and `xet` cache subdirectories are separate
        # from `hub` and were previously invisible to this detector — 40.9 GiB combined observed
        # on a real machine between the two. Same recovery-cost profile as `hub` (bandwidth,
        # possibly gated/private), so they belong in the same vaulted category, not package_caches.
        f"{userprofile}/.cache/huggingface/datasets",
        f"{userprofile}/.cache/huggingface/xet",
        f"{userprofile}/.cache/torch/hub",
        f"{userprofile}/.ollama/models",
    ]


def _default_browser_and_thumbnail_cache_paths() -> list[str]:
    local_appdata = _win_path("LOCALAPPDATA", "C:/Users/Default/AppData/Local")
    return [
        f"{local_appdata}/Google/Chrome/User Data/*/Cache",
        f"{local_appdata}/Microsoft/Edge/User Data/*/Cache",
        f"{local_appdata}/Mozilla/Firefox/Profiles/*/cache2",
        f"{local_appdata}/Microsoft/Windows/Explorer/thumbcache_*.db",
    ]


def _default_temp_roots() -> list[str]:
    temp = _win_path("TEMP", "C:/Users/Default/AppData/Local/Temp")
    return [temp, "C:/Windows/Temp"]


def _default_crash_dump_paths() -> list[str]:
    local_appdata = _win_path("LOCALAPPDATA", "C:/Users/Default/AppData/Local")
    return [
        f"{local_appdata}/CrashDumps",
        "C:/ProgramData/Microsoft/Windows/WER",
    ]


class SafetyConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    deny: list[str] = Field(default_factory=list)
    allow: list[str] = Field(default_factory=list)
    protected_roots: list[str] = Field(default_factory=lambda: list(DEFAULT_PROTECTED_ROOTS))
    docker_wsl_roots: list[str] = Field(default_factory=lambda: list(DEFAULT_DOCKER_WSL_ROOTS))
    protected_extensions: list[str] = Field(
        default_factory=lambda: list(DEFAULT_PROTECTED_EXTENSIONS)
    )
    database_extensions: list[str] = Field(
        default_factory=lambda: list(DEFAULT_DATABASE_EXTENSIONS)
    )
    vm_extensions: list[str] = Field(default_factory=lambda: list(DEFAULT_VM_EXTENSIONS))
    finance_tokens: list[str] = Field(default_factory=lambda: list(DEFAULT_FINANCE_TOKENS))
    # ADR-0003: recovery cost, not category, is what should gate permanent deletion. Any single
    # candidate at or above this size is forced from `retention_days=None` (direct-delete) to
    # vaulted, regardless of which category it belongs to — protects against a future
    # direct-delete category (or a misconfigured one) reaching an unboundedly expensive-to-
    # redo item. 1GB default: generous enough to leave small, genuinely-cheap-to-rebuild cache
    # files on the fast direct-delete path, strict enough to catch the model/large-archive case
    # that motivated this guard.
    direct_delete_size_guard_bytes: int = 1024 * 1024 * 1024
    # Retention window applied only when the guard above fires — independent of the category's
    # own `retention_days` (which is `None` by construction whenever this guard is reachable).
    direct_delete_size_guard_retention_days: int = 30
    # ADR-0032 (P0-K1a/M1 cost-budget follow-up): a SECOND, independent guard, keyed on entry
    # count rather than bytes — protects against a directory candidate whose live full-subtree
    # re-verification re-walk (M1) would cost more wall-clock than a human waiting on `apply`
    # should have to, even when the candidate is small in bytes or `size_guard_exempt`. Default
    # 87,882: the real, measured crossing point against the ~15s absolute re-walk budget, using
    # the WORST (not median) observed per-entry rate from a real disposable mirror of this
    # machine's `%LOCALAPPDATA%\npm-cache` (88,864 files, 11,205 dirs) — see
    # `executor._DEFAULT_DIRECT_DELETE_ENTRY_COUNT_GUARD`'s own comment for the full derivation.
    direct_delete_entry_count_guard: int = 87_882


class PackageCachesConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 fix (2026-08 audit): default-ON. This category is one of the four in
    # `models.REBUILDABLE_CATEGORY_GROUPS` — the codebase's own pre-existing boundary for
    # "deterministically rebuildable, no vault needed" — so leaving it off by default meant a
    # fresh install could produce zero candidates forever with no discoverable fix. See the
    # `CategoriesConfig` docstring below for the full default-ON rationale.
    enabled: bool = True
    paths: list[str] = Field(default_factory=_default_package_cache_paths)
    # ADR-0001: `None` -> direct permanent delete on apply (no vault, no send2trash); an int ->
    # vault + manifest + restore, with `purge` eligible once that many days have passed.
    # Package caches redownload deterministically at negligible cost, so they default to `None`.
    # Model-weight caches are NOT covered here — see `ModelCachesConfig` / ADR-0003.
    retention_days: int | None = None
    # ADR-0003 addendum: package-manager caches (pip/npm/uv/yarn/conda/.m2/.gradle) are exempt
    # from `safety.direct_delete_size_guard_bytes` regardless of size — the guard exists to
    # protect expensive-to-recover items, and re-fetching public package artifacts on the next
    # build/install is the cheapest possible recovery, not an expensive one. Without this
    # exemption a large pip/uv/gradle cache gets vaulted (no immediate disk-free gain) purely
    # because of its size, even though its actual recovery cost never justified that caution.
    size_guard_exempt: bool = True


class ModelCachesConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 (2026-08 audit): stays OFF by default, deliberately, unlike the other three vaulted
    # rebuildable-adjacent categories. Model weights are NOT in `models.REBUILDABLE_CATEGORY_
    # GROUPS` for a real reason (see `retention_days` below): a gated/private/fine-tuned
    # checkpoint may not be re-downloadable at all once original access has lapsed, and this
    # category is also one of `models.SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS` — forced off in SAFE
    # mode regardless of this flag on every fresh install anyway. No case for default-ON here.
    enabled: bool = False
    paths: list[str] = Field(default_factory=_default_model_cache_paths)
    # ADR-0003: individual model-weight files by extension, matched under the SAME `paths` roots
    # only (never a disk-wide sweep) — defense in depth for a cache layout the whole-directory
    # match above doesn't fully cover (e.g. a user-added custom root, or a hub layout variant).
    model_extensions: list[str] = Field(default_factory=lambda: [".safetensors", ".ckpt", ".bin"])
    # ADR-0003: unlike every other package/dev-artifact cache, model weights default to VAULTED
    # (30-day) retention, never `None`. Re-acquiring a model checkpoint can cost hours of
    # bandwidth for a multi-GB-to-100+GB file, and a gated/private/fine-tuned/manually-pushed
    # model may not be re-downloadable at all if the original access has lapsed — "rebuildable"
    # was being decided by path type, not real rebuild cost, and this corrects that.
    retention_days: int | None = 30


class TempAndBrowserCachesConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 fix (2026-08 audit): default-ON — see the `CategoriesConfig` docstring below for the
    # full rationale. One of `models.REBUILDABLE_CATEGORY_GROUPS` and, unlike dev_artifacts/
    # model_caches/duplicates, NOT forced off in SAFE mode — so this is one of the categories
    # that actually produces real candidates on a fresh, never-configured install.
    enabled: bool = True
    cache_paths: list[str] = Field(default_factory=_default_browser_and_thumbnail_cache_paths)
    temp_roots: list[str] = Field(default_factory=_default_temp_roots)
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore.
    # Browser/temp caches regenerate automatically, so they default to `None`.
    retention_days: int | None = None
    # P0 fix (2026-08 audit, temp-sweep age-guard finding): `temp_roots`' direct children
    # (`%TEMP%`/`C:\Windows\Temp`) previously had NO age check anywhere -- a file written seconds
    # ago (an in-progress installer's temp extraction, an active browser download's partial
    # file, a running application's scratch state) was exactly as eligible for direct-delete as a
    # year-old leftover. This is a DETECTION-TIME guard, independent of (and a real gap-closer
    # for) `preflight.check_file_in_use`'s APPLY-TIME lock probe: the lock probe only fires if
    # another process holds a conflicting handle at the exact instant of apply, so a file that is
    # momentarily unlocked between writes (e.g. an installer closing and reopening the same file
    # across extraction steps) is invisible to it -- an age floor means that file is never even
    # proposed as a candidate in the first place, closing the race window at its source rather
    # than trying to catch it at apply time. `detect_temp_and_browser_caches` is the only detector
    # this applies to (whole-directory browser/thumbnail cache matches under `cache_paths` are
    # unaffected, matching the scope of the original finding). Default 7 days: matches the manual
    # mtime filter this project's own Track A cleanup used on this exact directory -- the shipped
    # default had drifted more aggressive than what was manually judged safe. See
    # `MIN_TEMP_ROOT_AGE_HOURS_FLOOR` for the hard minimum this can never be configured below.
    min_temp_root_age_hours: float = 24.0 * 7

    @field_validator("min_temp_root_age_hours")
    @classmethod
    def _enforce_min_temp_root_age_floor(cls, value: float) -> float:
        """Hard reject (not a silent clamp) for a value below `MIN_TEMP_ROOT_AGE_HOURS_FLOOR` --
        same hard-reject posture `_check_unknown_config_keys` already uses elsewhere in this
        module for a config value that would otherwise silently defeat a safety guard. Clamping
        instead would let a user believe they'd configured e.g. `0.1` and get quiet, different-
        than-requested behavior with no signal anything was overridden; raising surfaces the
        misconfiguration immediately, at config-load time, rather than as a later data-loss
        incident."""
        if value < MIN_TEMP_ROOT_AGE_HOURS_FLOOR:
            raise ValueError(
                f"categories.temp_and_browser_caches.min_temp_root_age_hours must be >= "
                f"{MIN_TEMP_ROOT_AGE_HOURS_FLOOR} (got {value}) -- a lower value would defeat "
                "the guard against sweeping just-written temp files (in-progress installers, "
                "active downloads, running application scratch state)"
            )
        return value


class CrashDumpsConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 fix (2026-08 audit): default-ON — see the `CategoriesConfig` docstring below for the
    # full rationale. One of `models.REBUILDABLE_CATEGORY_GROUPS` and NOT forced off in SAFE
    # mode, so this produces real candidates on a fresh, never-configured install.
    enabled: bool = True
    paths: list[str] = Field(default_factory=_default_crash_dump_paths)
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore.
    # Crash dumps/WER reports are diagnostic-only, so they default to `None`.
    retention_days: int | None = None


class OldInstallersConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # Spec: review-queue by default, auto-quarantine only if the user explicitly opts in.
    # P0-2 (2026-08 audit): stays OFF by default — vaulted/reversible (retention_days=30 below)
    # but not deterministically rebuildable (may need a fresh download) and not in `models.
    # REBUILDABLE_CATEGORY_GROUPS`; see the `CategoriesConfig` docstring for the line drawn here.
    enabled: bool = False
    max_age_days: int = 90
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore,
    # `purge`-eligible after that many days. Installers aren't deterministically rebuildable
    # (may need a re-download), so they default to the 30-day vaulted retention.
    retention_days: int | None = 30


class LargeLogsConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 (2026-08 audit): stays OFF by default — a log file may hold information a user still
    # wants, not deterministically rebuildable, not in `models.REBUILDABLE_CATEGORY_GROUPS`. See
    # the `CategoriesConfig` docstring for the line drawn here.
    enabled: bool = False
    min_size_bytes: int = 50 * 1024 * 1024
    stale_days: int = 30
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore,
    # `purge`-eligible after that many days. Logs have no rebuild command, so they default to
    # the 30-day vaulted retention.
    retention_days: int | None = 30


class DevArtifactsConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 fix (2026-08 audit): default-ON. One of `models.REBUILDABLE_CATEGORY_GROUPS`, every
    # candidate is manifest-adjacency-gated (`detect_dev_artifacts` — package.json/pyproject.
    # toml/Cargo.toml/etc. must sit in the parent directory, or nothing is proposed, not even
    # Tier B), and the node_modules-in-repo exemption this flag also controls only ever applies
    # to a git repo with a CLEAN working tree (`safety.py`). Note this is effectively a no-op on
    # every fresh install regardless: `dev_artifacts` is also in `models.
    # SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS`, so `load_effective_config` forces it back off while
    # the app is in its default SAFE mode — this default only takes effect once a user explicitly
    # opts into POWER mode (typed-confirmation gate, `mode.switch_to_power_mode`). Kept True here
    # anyway rather than False, so a POWER-mode user doesn't ALSO need to hand-edit config.toml
    # for this specific category on top of already passing the typed confirmation.
    enabled: bool = True
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore.
    # Dev artifacts (node_modules, .venv, target/, ...) are rebuildable from an adjacent
    # manifest, so they default to `None`.
    retention_days: int | None = None


class ArchivePairsConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 (2026-08 audit): stays OFF by default — vaulted/reversible but the archive can't be
    # reconstructed from anything else and isn't in `models.REBUILDABLE_CATEGORY_GROUPS`. See
    # the `CategoriesConfig` docstring for the line drawn here.
    enabled: bool = False
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore,
    # `purge`-eligible after that many days. The archive itself isn't reconstructable from
    # anything else, so it defaults to the 30-day vaulted retention.
    retention_days: int | None = 30


class AgentArtifactsConfig(BaseModel):
    """Stale AI-agent leftovers (docs/specs/agent-artifacts.md): finished git worktrees,
    throwaway verify clones and idle agent scratch. Other tools' data, not Reclaim's caches, so
    OFF until the owner enables it; forced off in SAFE mode (`models.SAFE_MODE_FORCED_OFF_
    CATEGORY_GROUPS`) because removal is a vault move. Always Tier B (the user clicks)."""

    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    enabled: bool = False
    # Vault retention. Always an int: these are never permanently deleted on apply.
    retention_days: int = Field(default=14, ge=1)
    # Scratch must be idle this long (newest content mtime) and so must a session transcript.
    idle_days: float = Field(default=7.0, ge=1.0)
    # Directory-name globs (case-insensitive) of standalone throwaway clones.
    clone_name_patterns: list[str] = Field(default_factory=lambda: ["*-verify*", "_verify*"])


class DuplicatesConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # P0-2 (2026-08 audit): stays OFF by default — deciding which copy of a duplicate to keep is
    # a human judgment call the keep-heuristic can get wrong, not just a byte-identical delete;
    # also in `models.SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS` (forced off in SAFE mode regardless)
    # and not in `models.REBUILDABLE_CATEGORY_GROUPS`. See the `CategoriesConfig` docstring for
    # the line drawn here.
    enabled: bool = False
    # ADR-0001: `None` -> direct permanent delete on apply; an int -> vault + manifest + restore,
    # `purge`-eligible after that many days. A duplicate's bytes only exist in the kept copy
    # elsewhere, so it defaults to the 30-day vaulted retention.
    retention_days: int | None = 30
    # Materiality gate (2026-07-17 real-disk finding): a size bucket is only ever hashed if its
    # *theoretical* best-case reclaim — (member_count - 1) * size, i.e. every non-kept member
    # turning out to be an exact duplicate — clears this floor. On one real `C:\`, 80% of files
    # shared a size with another file, but the collision list was dominated by empty/near-empty
    # files (333K zero-byte files, thousands of 2/4/17/41/83/110-byte files) whose full bucket
    # could never reclaim anything material even in the best case. Hashing them wasted I/O for
    # zero possible benefit. Default 1MB: generous enough not to skip any bucket with real
    # reclaim potential, strict enough to skip the tiny-file noise that dominated collision
    # counts without dominating collision bytes.
    min_reclaim_bytes: int = 1024 * 1024


class CategoriesConfig(BaseModel):
    """P0-2 fix (2026-08 audit) — default-ON decision, recorded once here rather than repeated
    per category: every category shipped `enabled=False` with no default `config.toml` anywhere
    (repo or installer), so a first-time user following the advertised "Clean My Computer" flow
    got zero results, forever, with no discoverable fix short of hand-authoring TOML.

    The line drawn: default-ON is reserved for exactly the four categories already named in
    `models.REBUILDABLE_CATEGORY_GROUPS` — `dev_artifacts`, `package_caches`,
    `temp_and_browser_caches`, `crash_dumps` — a boundary this codebase already defined and
    already uses for `retention_days=None` (direct permanent delete, no vault/human review
    needed) because the owning tool deterministically redownloads/regenerates them. Reusing that
    exact boundary rather than inventing a new one means "default-ON" and "direct-delete-safe"
    stay the same four categories, not two different lists that could drift.

    Every other category stays OFF by default: `model_caches` (gated/private/fine-tuned weights
    may not be re-downloadable at all) and `duplicates` (which copy to keep is a human judgment
    call) are both also in `models.SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS`, forced off in SAFE mode
    regardless of this flag; `old_installers`/`archive_pairs`/`large_logs` are vaulted (30-day
    retention, reversible) but not deterministically rebuildable and each needs a human call this
    audit didn't judge safe to make on a user's behalf by default (an installer they might still
    need, an archive whose extraction integrity isn't re-verified, a log that might hold
    information they want) — vaulted-and-reversible is a real mitigation, but it's not the same
    property as "the tool can rebuild this exact content on its own," which is what the four
    default-ON categories can all actually claim.

    Practical effect on a fresh, never-configured install (default SAFE mode): `package_caches`,
    `temp_and_browser_caches`, and `crash_dumps` are NOT in `SAFE_MODE_FORCED_OFF_CATEGORY_
    GROUPS`, so all three produce real candidates immediately. `dev_artifacts` IS forced back off
    by SAFE mode regardless of its own `enabled=True` default here — its default only takes
    effect once a user explicitly opts into POWER mode (see `DevArtifactsConfig.enabled`).
    """

    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    dev_artifacts: DevArtifactsConfig = Field(default_factory=DevArtifactsConfig)
    package_caches: PackageCachesConfig = Field(default_factory=PackageCachesConfig)
    model_caches: ModelCachesConfig = Field(default_factory=ModelCachesConfig)
    temp_and_browser_caches: TempAndBrowserCachesConfig = Field(
        default_factory=TempAndBrowserCachesConfig
    )
    crash_dumps: CrashDumpsConfig = Field(default_factory=CrashDumpsConfig)
    old_installers: OldInstallersConfig = Field(default_factory=OldInstallersConfig)
    archive_pairs: ArchivePairsConfig = Field(default_factory=ArchivePairsConfig)
    large_logs: LargeLogsConfig = Field(default_factory=LargeLogsConfig)
    # Spec lists exact duplicates under "auto-quarantine eligible" (Tier-A-capable, gated like
    # every other category) but the Decision Policy's Tier B example also names "duplicate
    # clusters" — resolved the same way as every other category: Tier-A-capable, default off,
    # so by default duplicates land in Tier B exactly as that example describes.
    duplicates: DuplicatesConfig = Field(default_factory=DuplicatesConfig)
    agent_artifacts: AgentArtifactsConfig = Field(default_factory=AgentArtifactsConfig)


class UpdateCheckConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # Opt-in, default OFF. PRIVACY.md states plainly that Reclaim makes no outbound network
    # calls and does not check for updates automatically -- an unannounced background GitHub API
    # call on every dashboard start would break that promise, so this stays off unless a user
    # explicitly sets `enabled = true` here. When true, `reclaim.update_check.check_for_update`
    # makes exactly one thing possible: a single best-effort GET to GitHub's public releases API
    # for this repo's latest tag (no file/scan/user data in the request), cached in-process for
    # ~24h, 2.5s timeout, zero retries, and never able to block or slow any real user action --
    # see that module's docstring for the full behavior. PRIVACY.md's "Updates" section is kept
    # in sync with this field.
    enabled: bool = False


class NotificationsConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # Opt-in, default OFF -- same reasoning as UpdateCheckConfig just above: a background
    # Task-Scheduler-triggered toast a user never asked for would be a surprise, not a feature.
    # When true, `reclaim check-disk-space` (invoked by the per-user scheduled task the
    # installer registers -- see packaging/reclaim.iss) measures free space on the Windows
    # system drive and fires a native toast once usage crosses `disk_threshold_percent`, subject
    # to the debounce/snooze state in `reclaim.notifications` -- see that module's docstring for
    # the full reliability posture (never raises, mirrors `update_check`).
    enabled: bool = False
    # Percent of the drive used (not free) at or above which a crossing is reported -- matches
    # the audit brief's "80% threshold" framing directly, expressed as "used" (not "free") since
    # that's the more common way disk-space alerts are phrased to end users.
    disk_threshold_percent: float = 80.0
    # Debounce: minimum wall-clock hours between two notifications for a threshold that stays
    # crossed across multiple scheduled-task runs. The scheduled task itself runs a few times a
    # day (see reclaim.iss), so without this a user gets re-notified every single run until they
    # free up space -- this is the "don't re-fire every scheduled run" requirement (R5 spec).
    renotify_after_hours: float = 24.0
    # How many days a single Snooze button click suppresses further checks for.
    snooze_days: int = 7


class AutoCleanConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # Opt-in, default OFF (ADR-0034): a recurring background delete is exactly the kind of thing a
    # user must choose, not discover. When true the Settings-tab toggle has registered a per-
    # account weekly Task Scheduler entry (see reclaim.autoclean_schedule) that runs
    # `reclaim auto-clean --apply --notify --scheduled` -- the regenerable safe tier ONLY
    # (reclaim.regenerable's closed allow-list). `--scheduled` re-reads this flag at run time, so a
    # stale task left behind after the user toggled this off does nothing.
    enabled: bool = False


class RegenerableConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # ADR-0034 addendum "pytest temp": delete `%TEMP%\pytest-of-<user>\pytest-<N>` folders whose
    # newest file is over 7 days old. OFF by default and not offered in the one-click/weekly clean
    # until the user turns it on, because pytest keeps the runs of EVERY project that user tests
    # in that one folder and Reclaim cannot tell whose run a given folder is -- so it cannot prove
    # none belongs to a project on the `[exclusions]` list. Turn on only if none of the projects
    # you test is one you are protecting (or protect them with a `[safety] deny` path pattern).
    pytest_temp: bool = False


class DedupConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # ADR-0040: after a COMPLETED full scan (and, once, shortly after dashboard start when the
    # candidates cache is cold) warm the candidates cache -- the duplicate hash pass -- in the
    # background at low OS priority, so the dashboard is ready when the user opens it instead of
    # making them wait. Cancelled automatically by a new scan or by shutdown; hashes already
    # computed are kept. Set false to warm only on demand (first dashboard open).
    warm_after_scan: bool = True


_EXCLUSION_NAME_FORBIDDEN_CHARS = "/\\*?[]"


class ExclusionsConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # Project/folder NAMES the user has declared permanently off-limits to every Reclaim delete
    # path (ADR-0039). Each name is a case-insensitive substring token matched against the whole
    # path -- so it covers the project tree, its worktrees (`<name>-wt-x`), venvs, envs, caches,
    # AND temp scratch directories whose name embeds the project (`...-ml-projects-<name>`).
    # Empty by default: the product ships with no opinion about anyone's projects.
    project_names: list[str] = Field(default_factory=list)

    @field_validator("project_names")
    @classmethod
    def _names_are_plain_tokens(cls, names: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in names:
            name = raw.strip()
            # A separator or glob metacharacter would silently turn a name into a different
            # pattern than the user wrote; an empty token would match every path. Fail loudly.
            if not name or any(ch in name for ch in _EXCLUSION_NAME_FORBIDDEN_CHARS):
                raise ValueError(
                    f"[exclusions] project_names entry {raw!r} must be a plain, non-empty name "
                    "(no path separators or glob characters); use [safety] deny for globs"
                )
            cleaned.append(name)
        return cleaned


class GrowthConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # Disk growth attribution (ADR-0046): a read-only, budgeted sampler of folder sizes that
    # explains what grew. `enabled` gates only the background snapshot; the CLI report still
    # works on whatever has been stored.
    enabled: bool = True
    # The anomaly TOAST ("your disk is growing fast") is opt-in, off on every machine (owner
    # decision 2026-11-02): it is experimental and has not been evaluated on real snapshot history.
    # Collection (`enabled`) stays on so that history accrues; the alert is re-evaluated on ~4 weeks
    # of it before any default-on proposal (ADR-0046 addendum).
    alert_enabled: bool = False
    # One shared IO budget per snapshot: wall seconds and listed directory entries.
    budget_seconds: float = Field(default=120.0, gt=0)
    budget_entries: int = Field(default=3_000_000, gt=0)
    min_interval_hours: float = Field(default=3.0, gt=0)
    # Anomaly floors: a window must grow at least this many GiB AND this percent of the volume.
    abs_floor_gib: float = Field(default=5.0, gt=0)
    share_floor_pct: float = Field(default=2.0, ge=0)
    # Window freshness (spec 1.5): a window's start sample may be at most window + max_start_slack_h
    # old (6 h = 1.5x the 4-hourly snapshot cadence) and the newest sample at most max_end_age_h
    # old; otherwise that window reports "insufficient data" instead of growth over a gap.
    max_start_slack_h: float = Field(default=6.0, ge=0)
    max_end_age_h: float = Field(default=1.0, ge=0)
    # The same newest-sample limit for the "what changed" VIEW (API, CLI report, panel), which is
    # not an alert. 6 h = the 4-hourly snapshot cadence + 2 h of slack: with max_end_age_h = 1 h
    # the view would say "insufficient data" for about 3 of every 4 hours between snapshots. The
    # view shows the data's as-of time, so an older figure is never passed off as current.
    view_max_end_age_h: float = Field(default=6.0, ge=0)
    # One level below each of these is sized as "top-level folders"; "~" is expanded at use.
    project_roots: list[str] = Field(default_factory=lambda: ["~/ml-projects"])


class StorageConfig(BaseModel):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    # ADR-0041: directory that holds the scan index (reclaim_index.sqlite3 and its -wal/-shm) and,
    # because it is defined as "next to the index", the dashboard channel file. The index is the
    # one large, regenerable file Reclaim writes (11 GB for 12.8M entries); this lets it live on a
    # roomier volume than the install. NOT the quarantine vault: the vault must stay on the volume
    # of the files it holds so a quarantine is a same-volume rename, never a cross-volume copy.
    # Empty = the install's own `data/` folder (the old behaviour).
    index_dir: str = ""

    @field_validator("index_dir")
    @classmethod
    def _index_dir_is_absolute(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        # A relative path would resolve against whichever CWD a scheduled task / protocol handler
        # happens to start in (the P0 class app_paths.data_root exists to prevent), so the same
        # config would point serve and the weekly task at two different indexes. Fail loudly.
        if Path(value).suffix.lower() in {".sqlite3", ".sqlite", ".db"}:
            raise ValueError(
                f"[storage] index_dir {value!r} must be a directory, not an index file path"
            )
        if not Path(value).is_absolute() or ".." in Path(value).parts:
            raise ValueError(
                f"[storage] index_dir {value!r} must be an absolute path without '..' segments"
            )
        return value


class Config(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")  # ADR-0027: see module docstring above

    storage: StorageConfig = Field(default_factory=StorageConfig)
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    categories: CategoriesConfig = Field(default_factory=CategoriesConfig)
    update_check: UpdateCheckConfig = Field(default_factory=UpdateCheckConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    autoclean: AutoCleanConfig = Field(default_factory=AutoCleanConfig)
    regenerable: RegenerableConfig = Field(default_factory=RegenerableConfig)
    exclusions: ExclusionsConfig = Field(default_factory=ExclusionsConfig)
    dedup: DedupConfig = Field(default_factory=DedupConfig)
    growth: GrowthConfig = Field(default_factory=GrowthConfig)
    # Stage 2: resolved by `load_config` from `reclaim.mode.current_mode()` (the mode-change
    # log), never read from config.toml directly — a hand-edited config file must never be the
    # thing that silently disables the safety boundary. Defaults to `Mode.SAFE` here too (not
    # just in `load_config`) so a bare `Config()` construction — every existing test, any future
    # caller that doesn't go through `load_config` — is the conservative default, never an
    # accidental power-mode config.
    mode: Mode = Mode.SAFE
    # ADR-0027: absent (pre-versioning or otherwise unversioned) config.toml files validate with
    # this defaulting to `CONFIG_SCHEMA_VERSION` (deliberately coupled, unlike
    # `QuarantineManifestEntry.schema_version` -- see ADR-0027's "second, easy-to-miss consequence
    # of the bump" section for why that model decouples and this one does not: `Config` is never
    # re-serialized back to config.toml, so there is no read-modify-write cycle for a missing key
    # to be mislabeled across, and treating an unversioned file as "current" rather than a frozen
    # historical version is a deliberate, documented trade-off, not an oversight).
    # A hand-edited config.toml is never expected to set this itself; it exists for a future
    # release's migration logic, not as a user-facing knob.
    schema_version: int = Field(default=CONFIG_SCHEMA_VERSION)


class UnknownConfigKeyError(ValueError):
    """Raised by `_check_unknown_config_keys` when `config.toml` has a key this version of the
    code doesn't recognize AND the file doesn't declare itself as coming from a newer schema
    version -- see that function's docstring for why this is a hard reject, not a warning, in
    that specific case."""


def _check_unknown_config_keys(data: dict[str, Any], *, allow_unknown: bool) -> None:
    """Scans `config.toml`'s raw top-level/category/category-field keys against what this
    version of the code recognizes.

    `allow_unknown=True` (the file's own declared `schema_version` is genuinely higher than
    `CONFIG_SCHEMA_VERSION` -- see `load_config`): logs and continues. ADR-0027's forward-compat
    goal only ever covers *this exact scenario* -- a real newer release of this same project
    adding a field, where the reader can tell from the version number that's what happened.

    `allow_unknown=False` (no such claim): RAISES `UnknownConfigKeyError` instead of merely
    logging. This is deliberately the same hard-reject `extra="forbid"` gave before ADR-0027 --
    `evals/test_ai_safety_gate.py`'s adversarial tests require exactly this (a hand-edited
    config.toml trying to smuggle in an `ai_`-named category or field must be rejected outright,
    never silently absorbed with only a log line no one is guaranteed to read) and a first
    version of this ADR broke that security boundary by tolerating ALL unknown keys
    unconditionally, version claim or not -- fixed here by scoping the tolerance to only the
    case it was actually meant for."""
    unknown_top = sorted(set(data) - set(Config.model_fields))
    categories_raw = data.get("categories")
    unknown_categories = (
        sorted(set(categories_raw) - set(CategoriesConfig.model_fields))
        if isinstance(categories_raw, dict)
        else []
    )
    unknown_fields_by_category: dict[str, list[str]] = {}
    if isinstance(categories_raw, dict):
        for category_name, category_data in categories_raw.items():
            field = CategoriesConfig.model_fields.get(category_name)
            if field is None or not isinstance(category_data, dict):
                continue
            category_model = field.annotation
            if not (isinstance(category_model, type) and issubclass(category_model, BaseModel)):
                continue
            unknown_fields = sorted(set(category_data) - set(category_model.model_fields))
            if unknown_fields:
                unknown_fields_by_category[category_name] = unknown_fields

    if not (unknown_top or unknown_categories or unknown_fields_by_category):
        return

    if allow_unknown:
        if unknown_top:
            logger.warning("config.unknown_keys_ignored", scope="top_level", keys=unknown_top)
        if unknown_categories:
            logger.warning(
                "config.unknown_keys_ignored", scope="categories", keys=unknown_categories
            )
        for category_name, unknown_fields in unknown_fields_by_category.items():
            logger.warning(
                "config.unknown_keys_ignored",
                scope=f"categories.{category_name}",
                keys=unknown_fields,
            )
        return

    all_unknown = [
        *unknown_top,
        *unknown_categories,
        *(field for fields in unknown_fields_by_category.values() for field in fields),
    ]
    raise UnknownConfigKeyError(
        f"config.toml has unrecognized key(s) {all_unknown} and does not declare a "
        f"schema_version newer than {CONFIG_SCHEMA_VERSION} -- refusing to load rather than "
        "silently ignore an unrecognized key with no forward-compat justification for it "
        "(extra='ignore' only ever applies once a genuinely newer schema_version is declared)."
    )


def apply_safe_mode_category_overrides(categories: CategoriesConfig) -> CategoriesConfig:
    """Forces every group in `SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS` off regardless of what was
    requested, leaving every other category's `enabled` flag untouched. Iterates the shared
    frozenset (rather than hardcoding the three names here too) so there is exactly one
    definition of "which categories are forced off in safe mode," matching this module's own
    `REBUILDABLE_CATEGORY_GROUPS` discipline in models.py.

    Safe mode restricts WHICH categories can ever produce a candidate at all;
    `executor.apply_batch`'s mode-aware routing separately restricts HOW anything from an
    enabled category can ever be deleted — two independent layers, neither a substitute for
    the other."""
    updates = {
        group: getattr(categories, group).model_copy(update={"enabled": False})
        for group in SAFE_MODE_FORCED_OFF_CATEGORY_GROUPS
    }
    return categories.model_copy(update=updates)


def exclusion_patterns(config: Config) -> list[str]:
    """Every user pattern that makes a path untouchable by any Reclaim delete path: `[safety]
    deny` plus one `*<name>*` glob per `[exclusions] project_names` entry (ADR-0039). Shared by
    `SafetyValidator` (generic pipeline) and the regenerable tier so both honour one list.

    An entry that names a folder reached through a junction, a `subst` drive or a short name is
    followed by that folder's real location, looked up at each call (ADR-0058 addendum)."""
    return with_real_locations(written_exclusion_patterns(config))


def written_exclusion_patterns(config: Config) -> list[str]:
    """The list as the user wrote it, without real locations. Only for code that keeps its own
    up-to-date ones (`SafetyValidator`): anything else would miss a folder behind a junction.

    A folder written without `/*` matches itself only, so its contents follow as an entry of their
    own, after all written ones: a message names what the user wrote where that matches too. What
    else an entry can mean comes last."""
    denied = [_without_long_path_prefix(entry) for entry in config.safety.deny]
    names = [f"*{name.lower()}*" for name in config.exclusions.project_names]
    also = [form for entry in config.safety.deny for form in _other_readings(entry)]
    return [*denied, *names, *_contents(denied), *also, *_contents(also)]


def _contents(entries: list[str]) -> list[str]:
    return [
        entry.rstrip("/\\") + "/*"
        for entry in entries
        if not entry.startswith("re:") and not entry.endswith("*") and entry.strip(" *?/\\")
    ]


def _other_readings(raw: str) -> list[str]:
    """What the user can have meant with a deny entry besides what it says as a pattern. Only ever
    added to it: the pattern stays in force as written, and nothing is refused, because an entry
    nobody can read would otherwise either protect nothing in silence or stop the app."""
    entry = _unquoted(raw)
    if entry[:3].lower() == "re:":
        return _other_regexes(raw, entry)
    # Two folders in one entry, `D:/a; D:/b`. A comma is common in names: only before a path.
    # The quotes can be around each of them or around all.
    parts = [entry, *_SEPARATOR.split(raw), *_SEPARATOR.split(entry)]
    forms = [_expanded(_plain(_unquoted(part))) for part in dict.fromkeys(parts)]
    forms = [other for form in forms for other in (form, _tidied(form))]
    forms += [form.replace("/**/", "/") for form in forms if "/**/" in form]
    # Windows' way to write "everything", also files without a dot
    forms += [form[:-2] for form in forms if form.endswith("/*.*")]
    # `[` is legal in a folder name and special in a pattern: `D:/[old] mine` is meant as written.
    forms += [re.sub(r"\[\[\]|\[", "[[]", form) for form in forms if "[" in form]
    written = _without_long_path_prefix(raw)
    return [
        form
        for form in dict.fromkeys(forms)
        if form not in (written, written.replace("\\", "/"))
        # Without a name in it (`*/` tidied is `*`, `/[a-z]*`) a reading would protect everything,
        # and a regular expression is one only where the user says so.
        and re.sub(r"\[[^\[\]]+\]", "", form).strip(" ./*?:")
        and not form.startswith("re:")
    ]


# `[;]` is a `;` in a folder's name, as it is written for a folder added in Settings: no separator.
_SEPARATOR = re.compile(
    r"""(?!(?<=\[)[;,]\])(?:[;,](?=[\s"']*(?:[A-Za-z]:[/\\]|[~%]|//|\\\\))|;|,\s*$)"""
)
# a `;`, `,` or a space that is not the plain one, written as itself: see `_entry_for`
_ESCAPED = re.compile(r"\[([;,%]|[^\S ])\]")
# `"D:\temp"` in double quotes is TOML for "D:", a tab and "emp". No name on Windows can hold one.
_EATEN_BY_TOML = str.maketrans({"\b": "/b", "\t": "/t", "\n": "/n", "\f": "/f", "\r": "/r"})


def _plain(text: str) -> str:
    text = text.translate(_EATEN_BY_TOML)
    return _without_long_path_prefix(text).replace("\\", "/").removeprefix("file:///")


def _unquoted(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


_UNRELATED = ("c:/q/1.a", "//z/0", "d:/_ -")


def _other_regexes(raw: str, entry: str) -> list[str]:
    """`RE:` or a space before `re:`, and `\\\\` for the separator, which is always `/` here."""
    written = raw.startswith("re:")
    body = raw[3:] if written else entry[3:]
    bodies = [body.replace("\\\\", "/")] if "\\\\" in body else []
    if not written:
        bodies.insert(0, body)
    out = []
    for each in bodies:
        try:
            # One that matches everything was not meant.
            if not re.search(each, "") and not all(re.search(each, p) for p in _UNRELATED):
                out.append("re:" + each)
        except (re.error, OverflowError, RecursionError):
            continue
    return out


def _expanded(text: str) -> str:
    if "%" in text.replace("[%]", ""):  # `[%]` is a `%` in a folder's name
        text = os.path.expandvars(text).replace("\\", "/")
    if text == "~" or text.startswith("~/"):
        text = os.path.expanduser(text).replace("\\", "/")  # noqa: PTH111 -- a pattern, not a path
    return text


def _tidied(text: str) -> str:
    """The entry as a whole path: without doubled slashes, `.`, `..` and the dots and spaces that
    Windows drops at the end of a name; one that names no drive counts for every folder."""
    lead = "//" if text.startswith("//") else "/" if text.startswith("/") else ""
    parts: list[str] = []
    for part in text.split("/"):
        if part == ".." and len(parts) > 1 and not set(parts[-1]) & set("*?["):
            parts.pop()
        elif part not in ("", ".", ".."):
            parts.append(part if set(part) & set("*?") else part.rstrip(" .") or part)
    if not parts:
        return ""
    if lead == "/":
        lead = "?:/"
    elif not lead and re.match(r"[A-Za-z]:[^*?\[]", parts[0]):
        parts[0] = parts[0][:2] + "/" + parts[0][2:]  # `D:mine`
    elif not lead and ":" not in parts[0] and not parts[0].startswith("*"):
        # `Photos`, `Photos*`; with less of a name in it, `D*/x` is a pattern and says it all
        literal = re.sub(r"\[[^\]]*\]|[*?]", "", parts[0])
        if literal == parts[0] or len(literal) > 2 or not set(parts[0]) & set("*?"):
            lead = "*/"
    return lead + "/".join(parts)


def _without_long_path_prefix(entry: str) -> str:
    r"""`\\?\D:\x` as `D:/x`: paths are compared without that prefix, so the entry never matched."""
    text = entry.replace("\\", "/")
    if text.lower().startswith("//?/unc/"):
        return "//" + text[len("//?/unc/") :]
    return text.removeprefix("//?/") if text.startswith("//?/") else entry


def load_config(path: Path | None) -> Config:
    """Load config from a TOML file, or return built-in defaults if `path` is None/missing.

    Pure TOML parsing only — does NOT resolve the live mode or apply any safe-mode category
    override. Every existing caller (the huge majority of this test suite; any internal code
    that needs "exactly what config.toml says," no policy layered on top) keeps working
    unchanged. Real end-user entry points (the CLI, the dashboard) must call
    `load_effective_config` instead — see its docstring for why the two are kept separate.

    ADR-0027: an unrecognized top-level/category/category-field key only ever gets tolerated
    (logged, not raised) when config.toml's own `schema_version` genuinely claims to be newer
    than `CONFIG_SCHEMA_VERSION` — a real signal this came from a newer release of this project,
    not a typo or an adversarial hand-edit. Absent that claim, an unrecognized key raises
    `UnknownConfigKeyError` — the same hard-reject `extra="forbid"` gave before ADR-0027, and a
    requirement `evals/test_ai_safety_gate.py` depends on (see `_check_unknown_config_keys`).
    """
    if path is None or not path.exists():
        return Config()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    declared_schema_version = data.get("schema_version", CONFIG_SCHEMA_VERSION)
    claims_newer_schema = (
        isinstance(declared_schema_version, int) and declared_schema_version > CONFIG_SCHEMA_VERSION
    )
    _check_unknown_config_keys(data, allow_unknown=claims_newer_schema)
    config = Config.model_validate(data)
    if config.schema_version > CONFIG_SCHEMA_VERSION:
        logger.warning(
            "config.newer_schema_version_detected",
            config_path=str(path),
            known_schema_version=CONFIG_SCHEMA_VERSION,
            encountered_schema_version=config.schema_version,
        )
    return config


def load_effective_config(path: Path | None, *, mode: Mode | None = None) -> Config:
    """`load_config(path)`, then layers Stage 2's safety-boundary policy on top: this is what
    the CLI and the dashboard call, never `load_config` directly, for anything that will
    actually drive candidate generation or apply/purge against a real disk.

    `mode` resolves from `reclaim.mode.current_mode()` (the mode-change log) when not given
    explicitly — the explicit override exists for tests and any caller that already knows the
    live mode without re-reading the log, never for silently overriding it in production.
    Whenever the resolved mode is SAFE, `apply_safe_mode_category_overrides` is applied to the
    returned config's categories, regardless of what config.toml itself requested — deliberately
    kept as a separate function from `load_config` (rather than baked into it) so the hundreds
    of existing tests/call sites exercising plain TOML-parsing behavior are never silently
    affected by a mode this function alone is responsible for resolving.
    """
    config = load_config(path)
    resolved_mode = mode if mode is not None else current_mode()
    categories = (
        apply_safe_mode_category_overrides(config.categories)
        if resolved_mode == Mode.SAFE
        else config.categories
    )
    return config.model_copy(update={"mode": resolved_mode, "categories": categories})


# --- P0-2 fix (2026-08 audit): persisting a category toggle from the in-app Settings tab -------
#
# This project has no TOML *writer* dependency -- only `tomllib` (stdlib, read-only). Rather than
# adding one (out of scope for this fix; see the PR description) or hand-rolling a full
# parse-mutate-reserialize round trip (real risk of losing a user's own comments/formatting
# elsewhere in the file), `_set_category_enabled_in_toml_text` is a narrow, targeted text patch:
# find-or-create the `[categories.<category>]` section, find-or-insert its `enabled = ...` line,
# touch nothing else. Every other section/comment/blank line in the file passes through verbatim.

_ENABLED_LINE_RE = re.compile(r"^[ \t]*enabled[ \t]*=[ \t]*(?:true|false)[ \t]*(#.*)?$")


class ConfigEditError(ValueError):
    """A Settings toggle refused to write config.toml because the text patch would not have
    produced exactly the one intended change (e.g. a hand-edited file that defines the section
    as an inline table or dotted keys). The file is left untouched."""


# One writer at a time in this process (the dashboard answers requests on several threads).
_WRITE_LOCK = threading.Lock()
# How long a write waits for another process's write.
_CONFIG_LOCK_WAIT_S = 5.0


def _read_text(path: Path, *, newline: str | None) -> str:
    if not path.exists():
        return ""
    with path.open("r", encoding="utf-8", newline=newline) as fh:
        return fh.read()


Signature = tuple[int, int, int] | None


def config_signature(path: Path) -> Signature:
    """Time, size and file id: a file replaced within one clock tick still differs. None when
    there is no file."""
    try:
        found = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return (0, 0, 0)  # there, but not to be looked at: reading it says why
    return (found.st_mtime_ns, found.st_size, found.st_ino)


@dataclass(frozen=True, slots=True)
class Written:
    """The file's signature before and after a write of this process: a caller whose loaded copy
    matches `before` knows that the file at `after` is that copy plus its own change."""

    before: Signature
    after: Signature


def _update_config_text(
    config_path: Path, change: Callable[[str], str], *, newline: str | None = None
) -> Written | None:
    """Read, change, write. The new text is written beside the file and then put in its place, so
    that a reader, or a crash, never meets half a file: half a config.toml is an exclusion list
    with entries missing. When another program wrote the file meanwhile, the change is made again
    on what it wrote. `newline=""` keeps every line ending as it is."""
    assert_not_real_profile_under_pytest(config_path, operation="write the config")
    config_path.parent.mkdir(parents=True, exist_ok=True)
    target = Path(os.path.realpath(config_path))  # a linked config.toml stays a link
    with _WRITE_LOCK, _locked_against_other_processes(target):
        for _attempt in range(3):
            signature = config_signature(target)
            before = _read_text(target, newline=newline)
            new = change(before)
            if new == before:
                return None
            tmp = target.with_name(f".config_{secrets.token_hex(8)}.tmp")
            try:
                with tmp.open("x", encoding="utf-8", newline=newline) as fh:
                    fh.write(new)
                    fh.flush()
                    os.fsync(fh.fileno())
                written = Written(signature, config_signature(tmp))

                def unchanged(old: str = before, seen: Signature = signature) -> bool:
                    return (
                        _read_text(target, newline=newline) == old
                        and config_signature(target) == seen
                    )

                if _replace_waiting_out_a_hold(tmp, target, unchanged):
                    return written
            finally:
                tmp.unlink(missing_ok=True)
    raise ConfigEditError("config.toml kept changing while it was being saved; try again")


def _replace_waiting_out_a_hold(source: Path, target: Path, unchanged: Callable[[], bool]) -> bool:
    """False, with nothing replaced, once `target` is no longer what `source` was made from:
    whoever held it may have written it. Asked again after every wait."""
    for wait in (*RENAME_HOLD_WAITS_S, None):
        try:
            if not unchanged():
                return False
            assert_not_real_profile_under_pytest(target, operation="replace the config")
            source.replace(target)
            return True  # noqa: TRY300 -- the loop ends here
        except OSError as exc:
            if wait is None or not is_hold(exc):
                raise
            time.sleep(wait)
    raise AssertionError("unreachable")


@contextlib.contextmanager
def _locked_against_other_processes(target: Path) -> Iterator[None]:
    """One writer of `target` at a time across processes, by a lock on a small file beside it.
    Windows lets go of the lock when its process ends, so a file left behind means nothing.
    The file is removed after use, because the uninstaller does not know it. Windows refuses
    that while another writer has it open, so nobody can hold a lock on a removed file.
    Elsewhere there is no lock: the program runs on Windows only."""
    if sys.platform != "win32":
        yield
        return
    lock = target.with_name(target.name + ".lock")
    fh = _open_locked(lock)
    try:
        yield
    finally:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        fh.close()
        assert_not_real_profile_under_pytest(lock, operation="remove the config lock")
        with contextlib.suppress(OSError):
            lock.unlink()


def _why_never_locked(lock: Path) -> str | None:
    """Why waiting would not help; None when the refusal can be another writer's doing."""
    if lock.is_dir():
        return f"there is a folder named {lock.name} beside it"
    probe = lock.with_name(f"{lock.name}.{uuid.uuid4().hex}")
    assert_not_real_profile_under_pytest(probe, operation="write beside the config")
    try:
        # Windows removes it on closing, also when another program has it open by then
        os.close(os.open(probe, os.O_CREAT | os.O_EXCL | getattr(os, "O_TEMPORARY", 0)))
    except PermissionError:
        return "Windows does not let this account create files in its folder"
    except OSError:
        return None
    return None


def _open_locked(lock: Path) -> BinaryIO:
    assert_not_real_profile_under_pytest(lock, operation="make the config lock")
    deadline = time.monotonic() + _CONFIG_LOCK_WAIT_S
    while True:
        try:
            fh = lock.open("ab")  # can fail for a moment while the last writer removes it
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                fh.close()
                raise
            return fh  # noqa: TRY300 -- the loop ends here
        except OSError as exc:
            why = _why_never_locked(lock) if isinstance(exc, PermissionError) else None
            if why is not None:
                raise ConfigEditError(f"config.toml cannot be saved: {why}") from exc
            if time.monotonic() >= deadline:
                raise ConfigEditError(
                    "config.toml is being saved by another program; try again"
                ) from exc
            time.sleep(0.002)  # often: a writer saving back to back leaves only short gaps


def _is_header(line: str, header: str) -> bool:
    """`[section]` with optional surrounding whitespace and an optional trailing `# comment`
    (a bare table header cannot contain `#`, so splitting on the first one is exact)."""
    return line.split("#", 1)[0].strip() == header


def _checked_toggle_text(old: str, new: str, table: tuple[str, ...], key: str, value: bool) -> str:
    """Fail closed: `new` must parse, and parse to exactly `old` with `table.key = value` set.
    Anything else (an unparsable original, a duplicated section, a key that landed elsewhere)
    raises `ConfigEditError` instead of writing a config that would stop Reclaim loading it."""
    try:
        expected = tomllib.loads(old)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditError(
            f"config.toml is not valid TOML, so it was not changed ({exc}); fix it by hand"
        ) from exc
    node: dict[str, Any] = expected
    for part in table:
        child = node.setdefault(part, {})
        if not isinstance(child, dict):
            raise ConfigEditError(f"config.toml defines {'.'.join(table)} in an unexpected form")
        node = child
    node[key] = value
    try:
        actual = tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditError(
            f"config.toml could not be updated safely ({exc}); set "
            f"[{'.'.join(table)}] {key} = {str(value).lower()} by hand"
        ) from exc
    if actual != expected:
        raise ConfigEditError(
            f"config.toml could not be updated safely; set "
            f"[{'.'.join(table)}] {key} = {str(value).lower()} by hand"
        )
    return new


def _bool_key_line_re(key: str) -> re.Pattern[str]:
    """`_ENABLED_LINE_RE` for an arbitrary key: anchored at the line start, so a longer key
    that merely ends in `key` (`alert_enabled` vs `enabled`) never matches."""
    return re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*=[ \t]*(?:true|false)[ \t]*(#.*)?$")


def _set_category_enabled_in_toml_text(text: str, category: str, *, enabled: bool) -> str:
    """Pure text transform -- no file I/O, no schema validation (callers validate `category`
    against `CategoriesConfig.model_fields` themselves; see `set_category_enabled` below) -- so
    this is trivially unit-testable against hand-written TOML fixtures."""
    section_header = f"[categories.{category}]"
    value_literal = "true" if enabled else "false"
    enabled_line = f"enabled = {value_literal}\n"

    lines = text.splitlines(keepends=True)
    start_idx = next((i for i, line in enumerate(lines) if _is_header(line, section_header)), None)

    if start_idx is None:
        # Section doesn't exist yet -- append a fresh one at EOF, on its own blank-line-separated
        # block so it never gets visually merged with whatever was already there.
        if not text:
            return f"{section_header}\n{enabled_line}"
        prefix = text if text.endswith("\n") else text + "\n"
        return f"{prefix}\n{section_header}\n{enabled_line}"

    # Section exists -- its body runs until the next top-level/nested `[...]` header or EOF.
    end_idx = next(
        (i for i in range(start_idx + 1, len(lines)) if lines[i].strip().startswith("[")),
        len(lines),
    )
    for i in range(start_idx + 1, end_idx):
        if _ENABLED_LINE_RE.match(lines[i]):
            lines[i] = enabled_line
            return "".join(lines)

    # Section exists but has no `enabled = ...` line of its own yet (relying on the built-in
    # default) -- insert one immediately after the header.
    lines.insert(start_idx + 1, enabled_line)
    return "".join(lines)


def set_category_enabled(config_path: Path, category: str, *, enabled: bool) -> Written | None:
    """Persists one category's `enabled` flag to `config_path`'s on-disk TOML text, creating the
    file (and its parent directory) if it doesn't exist yet. Raises `ValueError` for a `category`
    that isn't a real `CategoriesConfig` field — the same hard-reject `_check_unknown_config_keys`
    gives a hand-edited config.toml, applied here at the write boundary instead of the read one."""
    if category not in CategoriesConfig.model_fields:
        raise ValueError(f"unknown category {category!r}")
    return _update_config_text(
        config_path,
        lambda text: _checked_toggle_text(
            text,
            _set_category_enabled_in_toml_text(text, category, enabled=enabled),
            ("categories", category),
            "enabled",
            enabled,
        ),
    )


# BH5 (2026-08-26 audit): R5's toast notification shipped with no way for a real user to turn it
# on -- packaging/config.default.toml never wrote a `[notifications]` section at all (so a fresh
# install's on-disk config.toml has none either), and no Settings-tab toggle existed to write one
# in. `NotificationsConfig.enabled` correctly defaults to `False` (a background Task-Scheduler-
# triggered toast nobody asked for would be a surprise -- see that class's own docstring), but
# "opt-in" only means something if there's a real way to opt IN. The one account this trip's
# result showed `enabled=true` got there from an undocumented manual TOML edit in an earlier
# session, not any product-provided path -- confirmed directly: `disk_threshold_percent=50.0` in
# that trip's Step 10 output matches no default anywhere in this codebase (the shipped default is
# 80.0), which only a manual edit could have produced.
#
# Generalised to `_set_section_enabled_in_toml_text` when the third call site (the weekly
# auto-clean toggle, ADR-0034) arrived -- the "abstract on the third occurrence" threshold. The
# per-category variant above is left as-is (it addresses a nested `[categories.<name>]` header).
def _set_section_enabled_in_toml_text(
    text: str, section: str, *, enabled: bool, key: str = "enabled"
) -> str:
    """Pure text transform -- same shape as `_set_category_enabled_in_toml_text`, applied to one
    top-level `[<section>]` (notifications, autoclean, growth) instead of a per-category one.
    `key` is the boolean key to write (default `enabled`); it is matched exactly, so `enabled`
    and `alert_enabled` in one section never match each other."""
    section_header = f"[{section}]"
    value_literal = "true" if enabled else "false"
    enabled_line = f"{key} = {value_literal}\n"
    key_re = _ENABLED_LINE_RE if key == "enabled" else _bool_key_line_re(key)

    lines = text.splitlines(keepends=True)
    start_idx = next((i for i, line in enumerate(lines) if _is_header(line, section_header)), None)

    if start_idx is None:
        if not text:
            return f"{section_header}\n{enabled_line}"
        prefix = text if text.endswith("\n") else text + "\n"
        return f"{prefix}\n{section_header}\n{enabled_line}"

    end_idx = next(
        (i for i in range(start_idx + 1, len(lines)) if lines[i].strip().startswith("[")),
        len(lines),
    )
    for i in range(start_idx + 1, end_idx):
        if key_re.match(lines[i]):
            lines[i] = enabled_line
            return "".join(lines)

    lines.insert(start_idx + 1, enabled_line)
    return "".join(lines)


def _set_notifications_enabled_in_toml_text(text: str, *, enabled: bool) -> str:
    """Pure text transform for the single `[notifications]` section (named wrapper kept so its
    existing callers/tests are unchanged)."""
    return _set_section_enabled_in_toml_text(text, "notifications", enabled=enabled)


def set_notifications_enabled(config_path: Path, *, enabled: bool) -> Written | None:
    """Persists the `[notifications]` section's `enabled` flag to `config_path`'s on-disk TOML
    text, creating the file (and its parent directory) if it doesn't exist yet -- the write side
    of the Settings-tab notifications toggle (BH5)."""
    return _update_config_text(
        config_path,
        lambda text: _checked_toggle_text(
            text,
            _set_notifications_enabled_in_toml_text(text, enabled=enabled),
            ("notifications",),
            "enabled",
            enabled,
        ),
    )


def set_autoclean_enabled(config_path: Path, *, enabled: bool) -> Written | None:
    """Persists the `[autoclean]` section's `enabled` flag to `config_path`'s on-disk TOML text,
    creating the file (and its parent directory) if it doesn't exist yet -- the write side of the
    Settings-tab weekly auto-clean toggle (ADR-0034), built exactly like
    `set_notifications_enabled`."""
    return _update_config_text(
        config_path,
        lambda text: _checked_toggle_text(
            text,
            _set_section_enabled_in_toml_text(text, "autoclean", enabled=enabled),
            ("autoclean",),
            "enabled",
            enabled,
        ),
    )


def set_growth_alert_enabled(config_path: Path, *, enabled: bool) -> Written | None:
    """Persists `[growth] alert_enabled` (the opt-in growth-anomaly toast) to `config_path`'s
    on-disk TOML text, creating the file if needed. Writes only the `alert_enabled` key: the
    `[growth] enabled` snapshot-collection flag is never touched."""
    return _update_config_text(
        config_path,
        lambda text: _checked_toggle_text(
            text,
            _set_section_enabled_in_toml_text(text, "growth", enabled=enabled, key="alert_enabled"),
            ("growth",),
            "alert_enabled",
            enabled,
        ),
    )


# --- ADR-0059: excluded folders, managed from Settings ------------------------------------------

_PATH_AFTER_SEPARATOR = re.compile(r"""[;,]\s*["']*(?:[A-Za-z]:[/\\]|//)""")
_NOT_IN_A_NAME = re.compile(r"""[*?"<>|\x00-\x1f\x7f]""")
_LOCKED_REASON = "This entry is set in config.toml and can only be changed there."


class ExclusionChangeError(ValueError):
    """The change to the excluded folders is refused; the message says why. Nothing was written."""


@dataclass(frozen=True, slots=True)
class ListedExclusion:
    entry: str  # as written in config.toml
    shown: str
    removable: bool
    is_name: bool


@dataclass(frozen=True, slots=True)
class AddedExclusion:
    entry: str
    folder: str  # POSIX, as asked for
    changed: bool
    covered_by: str | None = None
    real_place: str | None = None


@dataclass(frozen=True, slots=True)
class RemovedExclusion:
    entry: str
    folder: str
    covered_by: str | None = None
    # where the folder really is, when only its own path is still excluded
    bare_place: str | None = None


def plain_folder(entry: str) -> str | None:
    """The one folder a `[safety] deny` entry names (`C:/a/b`), or None for a pattern, a `re:`
    entry, a bare name, a share, a whole drive, or several paths in one entry."""
    text = _without_long_path_prefix(entry).replace("\\", "/")
    if not re.match(r"[A-Za-z]:/", text) or _PATH_AFTER_SEPARATOR.search(text):
        return None
    marked = _ESCAPED.sub(r"\1", text.replace("[[]", "\x00"))
    if "[" in marked or "*" in marked or "?" in marked:
        return None
    literal = marked.replace("\x00", "[").rstrip("/")
    return None if len(literal) <= 2 or _NOT_IN_A_NAME.search(literal) else literal


def listed_exclusions(config: Config) -> list[ListedExclusion]:
    out = []
    for entry in dict.fromkeys(config.safety.deny):
        folder = plain_folder(entry)
        shown = entry if folder is None else folder.replace("/", "\\")
        out.append(ListedExclusion(entry, shown, folder is not None, is_name=False))
    out += [
        ListedExclusion(name, name, removable=False, is_name=True)
        for name in dict.fromkeys(config.exclusions.project_names)
    ]
    return out


def _one_by_one(config: Config) -> list[tuple[str, Config]]:
    return [(e, Config(safety=SafetyConfig(deny=[e]))) for e in config.safety.deny] + [
        (name, Config(exclusions=ExclusionsConfig(project_names=[name])))
        for name in config.exclusions.project_names
    ]


def covering_entry(config: Config, folder: str, places: Iterable[str] = ()) -> str | None:
    """The first entry of the list that excludes `folder` as it is written, and `places`, where
    its links and short names lead. A place counts when that same entry leads to it, or when any
    entry is written for it: one that only another link leads to is lost with that link."""
    # safety.py imports this module
    from reclaim.safety import directory_is_excluded

    ones = _one_by_one(config)
    written = [written_exclusion_patterns(one) for _, one in ones]
    bare = [p for p in places if not any(directory_is_excluded(p, each) for each in written)]
    for (entry, one), patterns in zip(ones, written, strict=True):
        if directory_is_excluded(folder, patterns) and (
            not bare or all(directory_is_excluded(p, exclusion_patterns(one)) for p in bare)
        ):
            return entry
    return None


def _folder_as_written(text: str) -> str:
    """The text of a folder to add as `C:/a/b`; raises for what is not a full local path."""
    # Only what is never part of a name is taken off: a no-break space can be.
    raw = text.lstrip(" \t\r\n").rstrip("\t\r\n")
    quoted = raw.rstrip(" ")
    if len(quoted) >= 2 and quoted[0] == quoted[-1] == '"':  # "Copy as path" in Explorer
        raw = quoted[1:-1].lstrip(" ")
    raw = _without_long_path_prefix(raw).replace("\\", "/")
    if raw.startswith("//"):
        raise ExclusionChangeError("A network folder cannot be added. Choose a folder on this PC.")
    if _NOT_IN_A_NAME.search(raw):
        raise ExclusionChangeError(
            'A folder path cannot contain * ? " < > | or control characters.'
        )
    if not re.match(r"[A-Za-z]:(/|$)", raw) or ":" in raw[2:]:
        raise ExclusionChangeError("Type the full path of a folder, for example D:\\Photos.")
    parts: list[str] = []
    for part in raw[3:].split("/"):
        if part == "..":
            del parts[-1:]
        elif part not in ("", "."):
            # Windows drops them when it opens a path: `foo.` would be taken for `foo`.
            if part != part.rstrip(" ."):
                raise ExclusionChangeError(
                    f'"{part}" ends in a dot or a space. Windows leaves those out of a path, so '
                    "this would name another folder. Rename the folder, or add the folder above it."
                )
            parts.append(part)
    return f"{raw[0].upper()}:/" + "/".join(parts)


def _entry_for(folder: str) -> str:
    """The `[safety] deny` entry that names `folder` and nothing else. `[` is special in a
    pattern, a `;` or `,` can be read as the border between two folders, and an entry is stripped
    of outer spaces when it is read."""
    entry = folder.replace("[", "[[]").replace("%", "[%]")
    entry = _SEPARATOR.sub(lambda m: f"[{m[0][0]}]{m[0][1:]}", entry)
    return f"{entry[:-1]}[{entry[-1]}]" if entry[-1].isspace() else entry


def _refuse_too_wide(places: list[str]) -> None:
    """Refuses a drive root, the Windows and Program Files folders, and the user's profile folder
    or anything above it."""
    system = [
        _win_path(name, "")
        for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
    ]
    system += ["C:/Windows", "C:/Program Files", "C:/Program Files (x86)"]
    systems = {s.replace("\\", "/").rstrip("/").casefold() for s in system if s}
    home = str(Path.home()).replace("\\", "/").rstrip("/")
    homes = [h.casefold() for h in (home, *real_locations(home))]
    for place in places:
        folded = place.rstrip("/").casefold()
        if len(folded) <= 2:
            raise ExclusionChangeError("A whole drive cannot be excluded. Choose a folder on it.")
        if folded in systems:
            raise ExclusionChangeError(
                "The Windows and Program Files folders cannot be added. "
                f"{PRODUCT_NAME} already "
                "protects them."
            )
        if any(h == folded or h.startswith(folded + "/") for h in homes):
            raise ExclusionChangeError(
                "Your user folder, or a folder above it, cannot be added: nothing would be left "
                "to clean. Choose a folder inside it."
            )


def _real_place(folder: str) -> str | None:
    """Where `folder` really is, when a link or a short name leads somewhere else."""
    if is_remote_drive(folder[:2]):
        return None  # not asked: a server that is gone can take a minute
    # The real location comes first, then the steps on the way there.
    return next(iter(real_locations(folder)), None)


def _folder_to_add(config: Config, text: str) -> AddedExclusion:
    """What adding `text` to the list would do. The disk is asked about the folder itself only,
    and not even that when it is on the list. Inside a listed folder it is: a link in there leads
    to files that the listed folder does not cover."""
    folder = _folder_as_written(text)
    shown = folder.replace("/", "\\")
    entry = _entry_for(folder)
    if len(folder) <= 3:
        _refuse_too_wide([folder])
    if is_remote_drive(folder[:2]):
        raise ExclusionChangeError("A network drive cannot be added. Choose a folder on this PC.")
    same = [
        e for e in config.safety.deny if (plain_folder(e) or "").casefold() == folder.casefold()
    ]
    covered = covering_entry(Config(safety=SafetyConfig(deny=same)), folder)
    if covered is not None:
        return AddedExclusion(entry, folder, changed=False, covered_by=covered)
    to_network = "This folder leads to a network folder. Choose a folder on this PC."
    if leads_to_network(folder):
        raise ExclusionChangeError(to_network)
    try:
        # The extended form, or a path over 260 characters is not found.
        is_folder = stat.S_ISDIR(Path("\\\\?\\" + os.path.normpath(folder)).stat().st_mode)
    except FileNotFoundError as exc:
        raise ExclusionChangeError(f"There is no folder at {shown}.") from exc
    except OSError as exc:
        raise ExclusionChangeError(f"{shown} cannot be opened: {exc.strerror}.") from exc
    if not is_folder:
        raise ExclusionChangeError(f"{shown} is a file. Add the folder that holds it.")
    places = real_locations(folder)
    if any(p.startswith("//") or is_remote_drive(p[:2]) for p in places):
        raise ExclusionChangeError(to_network)
    _refuse_too_wide([folder, *places])
    real_place = _real_place(folder)
    # Covered only through a link or a short name: it is written, as that can be pointed
    # elsewhere.
    covered = covering_entry(config, folder, places)
    if covered is not None:
        return AddedExclusion(
            entry, folder, changed=False, covered_by=covered, real_place=real_place
        )
    return AddedExclusion(entry, folder, changed=True, real_place=real_place)


def _deny_changed_text(old: str, new: str, deny: list[str]) -> str:
    """Fail closed, like `_checked_toggle_text`: `new` must be `old` with `[safety] deny` set to
    `deny` and nothing else different."""
    try:
        expected = tomllib.loads(old)
        actual = tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditError(f"config.toml could not be updated safely ({exc})") from exc
    safety = expected.setdefault("safety", {})
    if not isinstance(safety, dict):
        raise ConfigEditError("config.toml defines safety in an unexpected form")
    safety["deny"] = deny
    if actual != expected:
        raise ConfigEditError("config.toml could not be updated safely; edit [safety] deny by hand")
    return new


def _parsed_for_change(text: str) -> Config:
    """The list as the file holds it now. A missing or empty file is not written to: a new one
    would replace a lost list with a list of one."""
    if not text.strip():
        raise ConfigEditError("config.toml was not found or is empty, so it was not changed")
    try:
        return Config.model_validate(tomllib.loads(text))
    except (ValueError, RecursionError) as exc:
        raise ConfigEditError(
            f"config.toml cannot be read, so it was not changed ({exc}); fix it by hand"
        ) from exc


def _write_exclusions(config_path: Path, change: Callable[[str], str]) -> None:
    try:
        _update_config_text(config_path, change, newline="")
    except (OSError, UnicodeError) as exc:
        raise ConfigEditError(f"config.toml could not be saved: {exc}") from exc


def add_excluded_folder(config_path: Path, text: str) -> AddedExclusion:
    """Adds one folder to `[safety] deny`. Nothing is written when it is already covered."""
    outcome: list[AddedExclusion] = []

    def change(old: str) -> str:
        config = _parsed_for_change(old)
        added = _folder_to_add(config, text)
        outcome[:] = [added]
        if not added.changed:
            return old
        new = append_string(old, "safety", "deny", added.entry)
        return _deny_changed_text(old, new, [*config.safety.deny, added.entry])

    _write_exclusions(config_path, change)
    return outcome[0]


def remove_excluded_folder(config_path: Path, entry: str) -> RemovedExclusion:
    """Removes one plain folder from `[safety] deny`, given as it is listed."""
    # safety.py imports this module
    from reclaim.safety import directory_is_excluded

    outcome: list[RemovedExclusion] = []

    def change(old: str) -> str:
        config = _parsed_for_change(old)
        if entry not in config.safety.deny:
            locked = entry in config.exclusions.project_names
            raise ExclusionChangeError(
                _LOCKED_REASON if locked else "That folder is not on the list any more."
            )
        folder = plain_folder(entry)
        if folder is None:
            raise ExclusionChangeError(_LOCKED_REASON)
        left = [e for e in config.safety.deny if e != entry]
        if not usable([*left, *config.exclusions.project_names]):
            raise ExclusionChangeError(
                "This is the last excluded folder. "
                f"{PRODUCT_NAME} does not run without at least one; "
                "add another folder first."
            )
        after = config.model_copy(
            update={"safety": config.safety.model_copy(update={"deny": left})}
        )
        ones = [(e, exclusion_patterns(one)) for e, one in _one_by_one(after)]

        def excluded_by(place: str) -> str | None:
            return next((e for e, patterns in ones if directory_is_excluded(place, patterns)), None)

        # What counts is where the files are: a place on the way there has none of its own.
        real = _real_place(folder)
        by, real_by = excluded_by(folder), None if real is None else excluded_by(real)
        bare = real if real_by is None else None
        outcome[:] = [RemovedExclusion(entry, folder, by or real_by, bare)]
        return _deny_changed_text(old, remove_string(old, "safety", "deny", entry), left)

    _write_exclusions(config_path, change)
    return outcome[0]
