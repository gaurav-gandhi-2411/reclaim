from __future__ import annotations

# ADR-0054: exclusions fail closed. Nothing in this product may walk, list or stat the disk while
# the user's exclusion list is empty or was never loaded.
#
# Why it exists: on 26 Dec 2026 a timing script called the weekly clean's own functions directly.
# They took `excluded_patterns=()` as a silent default, so the run read sizes and dates in folders
# the owner had excluded (the fourth slip of this kind). An empty list looked exactly like "this
# user has no exclusions". It no longer can: the shipped config.toml starts with a non-empty list,
# so an empty one always means "not loaded", and every walker refuses it.
#
# Stdlib only, and it must stay that way: the always-on tray imports it (ADR-0052 RAM budget).
import os
import tomllib
from collections.abc import Iterable
from pathlib import Path

from reclaim.safety_env import running_under_pytest

# The one explicit way to run without a list: the repo-root conftest sets it for hermetic tests.
# Honoured only under pytest, so a variable left behind in a shell cannot disarm the product.
HERMETIC_ENV_VAR = "RECLAIM_HERMETIC_TEST"

_loaded = False


class ExclusionsNotLoadedError(RuntimeError):
    """The exclusion list is empty or was never loaded, so nothing may be walked."""


def hermetic_test() -> bool:
    return os.environ.get(HERMETIC_ENV_VAR) == "1" and running_under_pytest()


def usable(patterns: Iterable[str]) -> bool:
    """At least one pattern that names something (`""`, `*` and `**` do not)."""
    return any(isinstance(p, str) and p.strip(" *?") for p in patterns)


def require_exclusions(patterns: Iterable[str], what: str) -> None:
    """Raises unless `patterns` holds at least one real pattern. Every function that is handed an
    exclusion list calls this before its first filesystem call."""
    global _loaded  # process-wide on purpose: see `require_loaded`
    if usable(patterns):
        _loaded = True
        return
    if hermetic_test():
        return
    raise ExclusionsNotLoadedError(
        f"refusing to {what}: the exclusion list is empty or was not loaded, so protected "
        "folders cannot be recognised"
    )


def require_loaded(what: str) -> None:
    """For the low-level listing helpers, which are handed one folder and no list: raises unless
    a non-empty list has already been accepted in this process. Cheap enough to call per folder."""
    if _loaded or hermetic_test():
        return
    raise ExclusionsNotLoadedError(
        f"refusing to {what}: no exclusion list has been loaded in this process"
    )


def refusal_text(config_path: Path) -> str:
    """What a person has to do. One wording for every command."""
    problem = "has no exclusion list" if config_path.is_file() else "was not found"
    return (
        f"{config_path} {problem}. Nothing was read or changed, because protected folders could "
        "not be recognised. Add at least one name to that file and run this again, for example:\n"
        "[exclusions]\n"
        'project_names = [".ssh", ".gnupg"]'
    )


def names_in_config(config_path: Path) -> list[str]:
    """The raw `[exclusions] project_names` and `[safety] deny` entries, read with the stdlib only
    (for the tray, which must not import the config models). Unreadable means empty: refused."""
    try:
        with config_path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError, RecursionError):
        return []
    found: list[str] = []
    for table, key in (("exclusions", "project_names"), ("safety", "deny")):
        section = data.get(table)
        values = section.get(key) if isinstance(section, dict) else None
        if isinstance(values, list):
            found.extend(v for v in values if isinstance(v, str))
    return found
