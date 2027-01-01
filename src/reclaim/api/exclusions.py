from __future__ import annotations

# ADR-0059: the excluded folders count from the moment config.toml changes, whoever wrote it. The
# dashboard server and the assistant server call `refresh_and_check` before they answer.
import contextlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import structlog

from reclaim.branding import PRODUCT_NAME
from reclaim.config import (
    Config,
    Written,
    config_signature,
    load_config,
    written_exclusion_patterns,
)
from reclaim.excluded_rows import collapse_excluded_rows
from reclaim.exclusion_watch import ExclusionWatch
from reclaim.index import ScanIndex
from reclaim.safety import SafetyValidator
from reclaim.safety_env import assert_not_real_profile_under_pytest

if TYPE_CHECKING:
    from reclaim.api.state import AppState

logger = structlog.get_logger(__name__)

# "work": scans, cleans or applies. "index": shows rows of the index.
RequestKind = Literal["work", "index"]

# How long a change waits for a running scan, duplicate check or analysis to stop.
CANCEL_WAIT_SECONDS = 20.0
_LOCK_WAIT_SECONDS = 5.0
_INDEX_BUSY_TIMEOUT_MS = 3_000
_NEVER_SEEN = (-1, -1, -1)  # no file has this signature

STILL_RUNNING = (
    "Something that started before the change is still stopping. The folder is excluded; its "
    "entries are tidied away before the next scan or list."
)
INDEX_NOT_UPDATED = (
    "The index could not be updated yet. The folder is excluded; its entries are tidied away "
    "before the next scan or list."
)
TIDYING = (
    f"{PRODUCT_NAME} is still removing a newly excluded folder's entries from its index. "
    "Wait a moment and try again."
)

_WORK_ROUTES = frozenset(
    {
        "/api/scan",
        "/api/scan/full-drive",
        "/api/scan/my-files",
        "/api/candidates/warm",
        "/api/clean/regenerable",
        "/api/apply",
        "/api/ai/analyze",
        "/api/relocate/plan",
        "/api/relocate/move",
    }
)
_WORK_SUFFIXES = ("/delete-old", "/claim", "/approve")
_INDEX_ROUTES = frozenset(
    {
        "/api/summary",
        "/api/treemap",
        "/api/candidates",
        "/api/duplicate-clusters/review",
        "/api/clean/one-click-summary",
    }
)


def kind_of_request(method: str, path: str) -> RequestKind | None:
    if method == "POST" and (path in _WORK_ROUTES or path.endswith(_WORK_SUFFIXES)):
        return "work"
    return "index" if method == "GET" and path in _INDEX_ROUTES else None


def is_current(state: AppState) -> bool:
    """Cheap enough for every request: one stat, no lock."""
    return (
        state.config_problem is None
        and config_signature(state.config_path) == state.config_signature
    )


def problem_for(state: AppState, kind: RequestKind) -> bool:
    return state.collapse_pending or (kind == "work" and state.config_problem is not None)


def own_write(state: AppState, written: Written | None) -> None:
    """After a switch the server wrote itself and applies in memory: no need to read the file
    again, unless someone else had written it first. Call with `state.config_lock` held."""
    if written and state.config_problem is None and written.before == state.config_signature:
        state.config_signature = written.after


def watch_for_run(state: AppState) -> ExclusionWatch:
    """For a clean or a move that starts now: config.toml against the very config this process has
    loaded. Take it before the run reads any pattern."""
    with state.config_lock:
        # while the file cannot be used, the first look reads it again and finds that out
        signature = _NEVER_SEEN if state.config_problem else state.config_signature
        return ExclusionWatch(state.config_path, state.config, signature)


def watch_for_computing(state: AppState) -> ExclusionWatch:
    """`watch_for_run` for work a change may be waiting to see stop (the warm-up, and whoever
    holds the candidates cache): it never takes `config_lock`, which the change holds while it
    waits."""
    # The signature first: `_adopt` publishes it last, so the config read after it is never
    # older. An old signature only makes the first look read the file again.
    signature = _NEVER_SEEN if state.config_problem else state.config_signature
    with state.lock:
        config = state.config
    return ExclusionWatch(state.config_path, config, signature)


def _marker(state: AppState) -> Path:
    # Beside the index: it says something about that index, and it outlives a restart.
    return state.db_path.with_name(state.db_path.name + ".tidy-pending")


def mark_collapse_pending(state: AppState) -> bool:
    """Notes on disk that the index may hold rows of an excluded folder. True when this call made
    the note. One that cannot be written does not stop the exclusion."""
    marker = _marker(state)
    assert_not_real_profile_under_pytest(marker, operation="write the tidy marker")
    try:
        if marker.exists():
            return False
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("wb") as fh:
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        logger.warning("config.tidy_marker_failed", error_type=type(exc).__name__)
        return False
    return True


def drop_collapse_marker(state: AppState) -> None:
    marker = _marker(state)
    assert_not_real_profile_under_pytest(marker, operation="remove the tidy marker")
    with contextlib.suppress(OSError):  # left behind, it only means one more tidy-up
        marker.unlink(missing_ok=True)


def restore_collapse_pending(state: AppState) -> None:
    """At the start of a server: a tidy-up an earlier process did not finish."""
    state.collapse_pending = _marker(state).exists()


def refresh_and_check(state: AppState, kind: RequestKind | None) -> str | None:
    """Reads the file again when it changed; returns why a request of `kind` has to be refused."""
    refresh_config(state)
    if kind == "work" and state.config_problem is not None:
        return state.config_problem
    if kind is not None and state.collapse_pending:
        with state.config_lock:
            if state.collapse_pending and not _collapse(state):
                return TIDYING
    return None


def refresh_config(state: AppState) -> list[str]:
    """Takes a changed config.toml into use. Returns what is left to do, in words for the user.
    A file that cannot be used leaves the list in memory as it is and sets
    `state.config_problem`."""
    with state.config_lock:
        signature = config_signature(state.config_path)
        if signature == state.config_signature and state.config_problem is None:
            return []
        try:
            if signature is None:
                raise FileNotFoundError("the file was not found")  # noqa: TRY301
            config = load_config(state.config_path)
            validator = SafetyValidator(config)  # refuses a file without a list
        except Exception as exc:  # whatever is wrong with the file, the old list stays
            news = state.config_problem is None or signature != state.config_signature  # once
            if news:
                logger.warning("config.reload_failed", error_type=type(exc).__name__)
            state.config_problem = (
                f"{PRODUCT_NAME} cannot use its settings file, so it will not scan or clean "
                f"until the file is fixed. Open {state.config_path}, correct it and try again. "
                f"Folders excluded before stay excluded. ({str(exc)[:200]})"
            )
            state.config_signature = signature
            if news:  # what runs with the old list stops too
                _cancel_running_work(state)
            return []
        left = _adopt(state, config, validator)
        # last: until here, other requests wait for the lock instead of going ahead
        state.config_signature = signature
        state.config_problem = None
        return left


def _adopt(state: AppState, config: Config, validator: SafetyValidator) -> list[str]:
    """Brings `config` into use; when folders were added, stops what runs with the old list, drops
    what was computed with it and tidies the index. The order is ADR-0059's."""
    with state.lock:
        old = state.config
    before = set(written_exclusion_patterns(old))
    after = set(written_exclusion_patterns(config))
    added = bool(after - before)
    if added:
        mark_collapse_pending(state)
        state.collapse_pending = True
    # the validator first: whoever reads the new config never gets the old patterns with it
    state.safety.take_over(validator)
    with state.lock:
        state.config = config
    if before == after:
        return []
    left: list[str] = []
    for step, failure in (
        (_stop_running_work, STILL_RUNNING) if added else (None, ""),
        (_drop_computed, INDEX_NOT_UPDATED),
        (_collapse, INDEX_NOT_UPDATED) if added else (None, ""),
    ):
        if step is None:
            continue
        try:
            done = step(state)
        except Exception:  # the list is in force already; a later step must still be tried
            logger.warning("config.exclusion_step_failed", step=step.__name__, exc_info=True)
            done = False
        if not done and failure not in left:
            left.append(failure)
    return left


def _wait_until(idle: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + CANCEL_WAIT_SECONDS
    while not idle():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _cancel_running_work(state: AppState) -> None:
    """Asks a running scan, analysis and warm-up to stop."""
    from reclaim.api import service  # service imports this module

    with state.lock:
        if state.scan_status.status == "running":
            state.cancel_scan_event.set()
        if state.ai_status.status == "running":
            state.ai_cancel_event.set()
    service.cancel_candidates_warm(state)


def _stop_running_work(state: AppState) -> bool:
    _cancel_running_work(state)
    return _wait_until(
        lambda: (
            state.scan_status.status != "running"
            and state.ai_status.status != "running"
            and state.candidates_warm_status.status != "computing"
        )
    )


def _drop_computed(state: AppState) -> bool:
    from reclaim.api.state import AIAnalysisStatus

    with state.lock:
        state.ai_clusters = []
        if state.ai_status.status != "running":
            state.ai_status = AIAnalysisStatus()
    # Held by a computation that has not stopped yet: what it stores is keyed to the old config
    # and is never served.
    if not state.candidates_cache_lock.acquire(timeout=_LOCK_WAIT_SECONDS):
        return True
    try:
        state.candidates_cache = None
        state.candidates_clusters_cache = None
        state.candidates_cache_generation = None
        state.candidates_cache_key = None
    finally:
        state.candidates_cache_lock.release()
    return True


def _collapse(state: AppState) -> bool:
    """Each excluded folder in the index becomes its one row. Rows only: no folder is opened.
    Not while a scan writes: it could put the rows back."""
    if state.scan_status.status == "running":
        return False
    try:
        with ScanIndex(state.db_path, busy_timeout_ms=_INDEX_BUSY_TIMEOUT_MS) as index:
            collapse_excluded_rows(index, state.safety.exclusion_patterns)
    except Exception:  # a locked or broken index must not undo the exclusion
        logger.warning("config.exclusion_collapse_failed", exc_info=True)
        return False
    state.collapse_pending = False
    drop_collapse_marker(state)
    with state.physical_size_cache_lock:
        state.physical_size_cache.clear()
    return True
